"""Worker-to-UI observations and read-only diagnostics. No live ADB calls."""
import json
import multiprocessing
import os
import queue
import subprocess
import threading
import unittest
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np

if __name__ in ('__main__', '__mp_main__'):
    from _offline_env import prepare_standalone

    prepare_standalone()

from module.config.deep import deep_set
from module.log_res.log_res import LogRes, ResourceSample
from module.mod_handler import mod_prefs as prefs
from module.ocr.ocr import Digit
from module.webui.setting import State

with patch('module.webui.fake_pil_module.import_fake_pil_module'):
    from module.webui import app
    from module.webui.process_manager import ProcessManager


def profile():
    return json.loads(Path('config/template.json').read_bytes())


def emit_from_worker(out):
    LogRes.bind_worker('probe', out)
    cfg = NS(config_name='probe', data=profile(), modified={})
    LogRes(cfg, 'Campaign').Oil = 500


class TestObservations(unittest.TestCase):
    def setUp(self):
        self.config = NS(config_name='one', data=profile(), modified={})
        self.queue = queue.Queue()
        LogRes.bind_worker('one', self.queue)
        self.addCleanup(LogRes.bind_worker, None, None)

    def test_same_value_without_disk(self):
        cfg = self.config
        LogRes(cfg, 'Shop').Coin = 6700
        for k, v in cfg.modified.items():
            deep_set(cfg.data, k, v)
        cfg.modified.clear()
        old = cfg.data['Dashboard']['Coin']['Record']
        LogRes(cfg, 'Campaign').Coin = 6700
        self.assertEqual(cfg.modified, {})
        self.assertEqual(cfg.data['Dashboard']['Coin']['Record'], old)
        self.assertEqual(self.queue.get_nowait().source, 'Shop')
        self.assertEqual(self.queue.get_nowait().source, 'Campaign')
        cfg.config_name = 'two'
        LogRes(cfg, 'Shop').Coin = 6700
        self.assertTrue(self.queue.empty())

    def test_blank_and_zero(self):
        reader = Digit((0, 0, 2, 2))
        self.config.data['Dashboard']['Gem']['Value'] = 10
        image = np.zeros((2, 2, 3), dtype=np.uint8)
        model = Mock()
        model.atomic_ocr_for_single_lines.side_effect = [[''], ['0'], ['', '2', '3', '4']]
        with patch('module.ocr.ocr.OCR_MODEL', NS(azur_lane=model)):
            amount = reader.ocr(image)
            LogRes(self.config, 'Shop', reader).Gem = amount
            self.assertTrue(self.queue.empty())
            self.assertFalse(self.config.modified)
            amount = reader.ocr(image)
            LogRes(self.config, 'Shop', reader).Gem = amount
            reader = Digit([])
            amounts = reader.ocr([image] * 4, direct_ocr=True)
            LogRes(self.config, 'ActionPoint', reader).Oil = amounts[0]
        self.assertEqual(self.queue.get_nowait().amount, 0)
        self.assertTrue(self.queue.empty())
        self.assertEqual(self.config.modified['Dashboard.Gem.Value'], 0)

    def test_full_queue_does_not_block_save(self):
        LogRes.bind_worker('one', queue.Queue(maxsize=1))
        LogRes(self.config, 'Shop').Coin = 10
        LogRes(self.config, 'Shop').Coin = 20
        self.assertEqual(self.config.modified['Dashboard.Coin.Value'], 20)

    def test_campaign_captures_balance_before_limit(self):
        from module.campaign.run import CampaignRun

        task = object.__new__(CampaignRun)
        task.config = self.config
        self.config.data['Dashboard']['Coin']['Limit'] = 8000
        task.device = NS(image=np.zeros((720, 1280, 3), dtype=np.uint8))
        task._bar_color = lambda: (82, 82, 82)
        model = Mock()
        # A missing capacity figure must not hide a legible balance.
        model.atomic_ocr_for_single_lines.side_effect = [['4800'], ['']]
        with patch('module.ocr.ocr.OCR_MODEL', NS(azur_lane=model)):
            self.assertEqual(task.get_coin(), 4800)
        self.assertNotIn('Dashboard.Coin.Limit', self.config.modified)
        self.assertEqual(self.config.data['Dashboard']['Coin']['Limit'], 8000)
        sample = self.queue.get_nowait()
        self.assertEqual((sample.group, sample.amount, sample.source), ('Coin', 4800, 'Campaign'))

    def test_oil_captures_balance_before_limit(self):
        from module.campaign.run import CampaignRun

        task = object.__new__(CampaignRun)
        task.config = self.config
        self.config.data['Dashboard']['Oil']['Limit'] = 16000
        task.device = NS(image=np.zeros((720, 1280, 3), dtype=np.uint8))
        task._bar_color = lambda: (82, 82, 82)
        task.appear = lambda *args, **kwargs: True
        model = Mock()
        model.atomic_ocr_for_single_lines.side_effect = [['9000'], ['']]
        with patch('module.ocr.ocr.OCR_MODEL', NS(azur_lane=model)):
            self.assertEqual(task.get_oil(), 9000)
        self.assertNotIn('Dashboard.Oil.Limit', self.config.modified)
        self.assertEqual(self.config.data['Dashboard']['Oil']['Limit'], 16000)
        sample = self.queue.get_nowait()
        self.assertEqual((sample.group, sample.amount, sample.source), ('Oil', 9000, 'Campaign'))

    def test_queue_isolation(self):
        with patch.object(State, 'manager', NS(Queue=lambda: self.queue)):
            manager = ProcessManager('one')
        manager._process = NS(pid=os.getpid(), is_alive=lambda: not self.queue.empty())
        self.queue.put('log line')
        LogRes(self.config, 'Build').record('Cube', 99, estimated=True)
        self.queue.put(ResourceSample(-1, 'Cube', 10, datetime.now(), 'Build', False))
        manager._thread_log_queue_handler()
        self.assertEqual(manager.renderables, ['log line'])
        self.assertFalse(manager.dashboard_samples)
        manager._process.is_alive = lambda: True
        self.assertEqual(manager.dashboard_samples['Cube'].amount, 99)
        self.assertTrue(manager.dashboard_samples['Cube'].estimated)

    def test_worker_queue(self):
        ctx = multiprocessing.get_context('spawn')
        with ctx.Manager() as manager:
            messages = manager.Queue()
            worker = ctx.Process(target=emit_from_worker, args=(messages,))
            worker.start()
            try:
                sample = messages.get(timeout=25)
                worker.join(timeout=10)
                self.assertEqual(worker.exitcode, 0)
                self.assertEqual((sample.pid, sample.group, sample.amount, sample.source),
                                 (worker.pid, 'Oil', 500, 'Campaign'))
            finally:
                if worker.is_alive():
                    worker.terminate()
                    worker.join()

    def test_original_caption_ignores_live_sample(self):
        cfg = self.config
        cfg.data['Dashboard']['Coin'].update(Value=500, Record=datetime(2026, 2, 1))
        data = {}
        obj = NS(alas_config=cfg, alas=NS(dashboard_samples=data),
                 _log=NS(first_display=True, last_display_time={}))
        text = Mock()
        now = datetime(2026, 2, 2, 14, 3, 0)

        def render():
            text.reset_mock()
            app.AlasGUI._update_dashboard(obj, groups_to_display=['Coin'])
            return text.call_args[0][0] if text.called else ''

        with patch.multiple(app, use_scope=lambda *a, **k: nullcontext(), put_row=Mock(),
                            put_column=Mock(), put_text=text, put_scope=Mock(), put_html=Mock(),
                            t=lambda key: key), patch.object(app, 'datetime', wraps=datetime) as clock:
            clock.now.return_value = now
            caption = render()
            self.assertIn('Gui.Overview.Coin - ', caption)
            data['Coin'] = ResourceSample(1, 'Coin', 500, now, 'Shop', False)
            self.assertEqual(render(), '')
            data['Coin'] = data['Coin']._replace(when=now - timedelta(seconds=1))
            self.assertEqual(render(), '')
            data['Coin'] = data['Coin']._replace(amount=999)
            self.assertEqual(render(), '')
            cfg.data['Dashboard']['Coin'].update(Value=0, Record=None)
            data['Coin'] = data['Coin']._replace(amount=0)
            self.assertIn('Gui.Overview.Coin', render())


class TestDevicePanel(unittest.TestCase):
    def setUp(self):
        self.cfg = profile()
        self.cfg['Alas']['Emulator']['Serial'] = 'A'
        self.cfg['ModHandler']['ModHandler'].update(OnKeys='a=1', OffKeys='a=0')
        self.gui = NS(alas_name='one', alas_mod='alas')
        for name, value in [('_adb_devices_static', ['A']), ('_adb_connect_static', False),
                            ('_game_status', 'Foreground'),
                            ('_adb_su_static', '<map><int name="a" value="1"/></map>')]:
            mock = patch.object(prefs, name, return_value=value)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)

    def read(self, force=True):
        app.AlasGUI.refresh_mod_handler_state(self.gui, self.cfg, 'ModHandler', force=force)
        return self.gui._device_status

    def test_explicit_and_cache(self):
        self.assertEqual(self.read()['option'], 'on')
        self.assertEqual(self.read(force=False)['game'], 'Foreground')
        self.assertEqual(self._adb_su_static.call_count, 1)
        self.assertEqual(self.read()['serial'], 'A')
        self.assertEqual(self._adb_su_static.call_count, 2)
        self.cfg['Alas']['Emulator']['Serial'] = 'B'
        self.assertEqual(self.read(force=False)['reason'], 'Offline')
        self._adb_connect_static.assert_called_once()
        self.assertEqual(self._adb_su_static.call_count, 2)
        self.assertEqual(self._game_status.call_count, 2)

    def test_auto_never_guesses(self):
        self.cfg['Alas']['Emulator']['Serial'] = 'auto'
        self.assertEqual(self.read()['serial'], 'A')
        for devices, reason in [(['A', 'B'], 'Multiple'), ([], 'NoDevice')]:
            self._adb_devices_static.return_value = devices
            self.assertEqual(self.read(force=False)['reason'], reason)
        self._game_status.assert_called_once()
        self._adb_su_static.assert_called_once()
        self._adb_connect_static.assert_not_called()

    def test_failures_and_privacy(self):
        for value, reason in [('', 'ReadFailed'), ('<map>', 'ParseFailed'),
                              ('<map><int name="a" value="12345"/></map>', 'NoMatch')]:
            self._adb_su_static.return_value = value
            result = self.read()
            self.assertEqual(result['reason'], reason)
            self.assertNotIn('12345', str(result))
        self._adb_su_static.side_effect = subprocess.TimeoutExpired('adb', 1)
        self.assertEqual(self.read()['reason'], 'Timeout')
        self._adb_devices_static.side_effect = OSError()
        self.assertEqual(self.read()['reason'], 'AdbError')

    def test_unconfigured(self):
        self.cfg['ModHandler']['ModHandler'].update(OnKeys='', OffKeys='')
        result = self.read()
        self.assertEqual(result['option'], 'unconfigured')
        self.assertEqual(result['game'], 'Foreground')
        self._adb_su_static.assert_not_called()

    def test_panel_refresh(self):
        # Real PyWebIO output and button callback in an isolated session. No browser or ADB.
        from pywebio import session
        from pywebio.session.threadbased import ThreadBasedSession

        web = ThreadBasedSession(None, {})
        web.register_thread(threading.current_thread())
        self.addCleanup(web.close, nonblock=True)
        gui = object.__new__(app.AlasGUI)
        gui.alas_name, gui.alas_mod = 'test', 'alas'
        gui.alas_config = NS(read_file=Mock(return_value=self.cfg))
        args = json.loads(Path('module/config/argument/args.json').read_bytes())
        state = args['ModHandler']['ModHandler']['CurrentState']
        class EmptyPin:
            def __getitem__(self, name):
                return None

        with patch.object(session, '_active_session_cls', [ThreadBasedSession]), \
                patch.object(app, 't', lambda key, *args: key), \
                patch.object(app, 'pin', EmptyPin()), \
                patch('subprocess.run', side_effect=AssertionError('Unexpected device access')):
            gui.refresh_mod_handler_state(self.cfg, 'ModHandler')
            gui.set_group(['ModHandler'], {'CurrentState': state}, self.cfg, 'ModHandler')
            initial = json.dumps(web.get_task_commands())
            self.assertIn('icon_on', initial)
            self.assertIn('Gui.DeviceStatus.Foreground', initial)
            self._adb_devices_static.return_value = ['B']
            click = next(iter(web.callbacks.values()))[0]
            click(0)
            updated = json.dumps(web.get_task_commands())
            self.assertIn('icon_unknown', updated)
            self.assertIn('Gui.DeviceStatus.Offline', updated)
            self.assertNotIn('icon_on', updated)
            gui.alas_name = 'other'
            click(0)
            gui.alas_config.read_file.assert_called_once_with('test')

    def test_status_config_uses_visible_unsaved_values(self):
        gui = object.__new__(app.AlasGUI)
        disk = profile()
        disk_on_keys = disk['ModHandler']['ModHandler']['OnKeys']
        gui.alas_config = NS(read_file=Mock(return_value=profile()))

        class VisiblePin:
            values = {
                'ModHandler_ModHandler_PackageName': 'game.visible',
                'ModHandler_ModHandler_PrefsFile': 'visible_prefs',
                'ModHandler_ModHandler_OffKeys': 'a=0',
                'ModHandler_ModHandler_OnKeys': 'a=2',
            }

            def __getitem__(self, name):
                return self.values.get(name)

        with patch.object(app, 'pin', VisiblePin()):
            config = gui._mod_handler_status_config('test')
        self.assertEqual(config['ModHandler']['ModHandler']['PackageName'], 'game.visible')
        self.assertEqual(config['ModHandler']['ModHandler']['PrefsFile'], 'visible_prefs')
        self.assertEqual(config['ModHandler']['ModHandler']['OnKeys'], 'a=2')
        self.assertEqual(disk['ModHandler']['ModHandler']['OnKeys'], disk_on_keys)


class TestForeground(unittest.TestCase):
    def test_game_process(self):
        for pid, focus, expected in [(b'1', b'mCurrentFocus=Window{a u0 game.cn/main}', 'Foreground'),
                                     (b'1', b'mCurrentFocus=Window{a u0 other.game.cn/main}', 'Background'),
                                     (b'1', b'', 'GameUnknown'), (b'', b'', 'Stopped')]:
            replies = [NS(stdout=pid, stderr=b'', returncode=0 if pid else 1), NS(stdout=focus)]
            with patch('subprocess.run', side_effect=replies) as run:
                self.assertEqual(prefs._game_status('A', 'game.cn', lambda t: t), expected)
                for call in run.call_args_list:
                    self.assertEqual(call[0][0][1:4], ['-s', 'A', 'shell'])


if __name__ == '__main__':
    unittest.main()
