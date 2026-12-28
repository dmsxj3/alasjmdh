"""Offline regression checks. Run this file from the candidate repository root."""
import json
import sys
import unittest
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

if __name__ == '__main__':
    from _offline_env import prepare_standalone

    prepare_standalone()

from module.campaign.run import CampaignRun
from module.coalition.coalition import Coalition
from module.combat.auto_search_combat import AutoSearchCombat
from module.config import utils
from module.config.deep import deep_set
from module.gacha import gacha_reward
from module.log_res.log_res import LogRes
from module.os_handler import action_point, os_status
from module.raid.raid import Raid
from module.shop import shop_status


class Config:
    def __init__(self, **settings):
        self.data = json.loads(Path('config/template.json').read_bytes())
        self.modified = {}
        self.__dict__.update(settings)
        self.scheduler = Mock()
        self.task_delay = self.scheduler.delay
        self.task_call = self.scheduler.call
        self.task_stop = self.scheduler.stop

    def update(self):
        for key, value in self.modified.items():
            deep_set(self.data, key, value)
        self.modified.clear()


def task(cls, **settings):
    obj = object.__new__(cls)
    obj.config = Config(**settings)
    obj.device = SimpleNamespace(image=None)
    return obj


class TestResources(unittest.TestCase):
    def test_last_sample_before_save(self):
        config = Config()
        coin = config.data['Dashboard']['Coin']
        coin.update(Value=13000, Limit=80000)
        LogRes(config).Coin = {'Value': 9000, 'Limit': 75000}
        LogRes(config).Coin = {'Value': 13000, 'Limit': 80000}
        LogRes(config).Cube = 55
        LogRes(config).Cube = 0
        config.update()
        self.assertEqual((coin['Value'], coin['Limit']), (13000, 80000))
        self.assertEqual(config.data['Dashboard']['Cube']['Value'], 0)

    def test_unsubmitted_build(self):
        for tickets in (0, 1):
            with self.subTest(tickets=tickets):
                obj = task(gacha_reward.RewardGacha, Gacha_Pool='event', Gacha_Amount=2,
                           Gacha_UseTicket=True, Gacha_UseDrill=False)
                obj.ui_goto_gacha = obj.gacha_flush_queue = Mock()
                obj.gacha_goto_pool = Mock(return_value='event')
                obj.appear = Mock(return_value=True)
                obj.gacha_prep = Mock(side_effect=[bool(tickets), False])
                obj.gacha_submit = Mock()
                with patch.object(gacha_reward.OCR_COIN, 'ocr', return_value=102487), \
                        patch.object(gacha_reward.OCR_BUILD_CUBE_COUNT, 'ocr', return_value=2819), \
                        patch.object(gacha_reward.OCR_BUILD_TICKET_COUNT, 'ocr', return_value=tickets):
                    self.assertEqual(obj.gacha_run(), bool(tickets))
                self.assertEqual(obj.gacha_submit.call_count, tickets)
                self.assertEqual(obj.config.data['Dashboard']['Cube']['Value'], 2819)
                self.assertEqual(obj.build_coin_count, 102487)

    def test_action_point_json(self):
        obj = task(action_point.ActionPointHandler, OS_ACTION_POINT_BOX_USE=True)
        items = [SimpleNamespace(amount=n) for n in (9000, 3, 2, 1)]
        with patch.object(action_point.ACTION_POINT_ITEMS, 'predict', return_value=items), \
                patch.object(action_point.OCR_ACTION_POINT_REMAIN, 'ocr', return_value=100):
            obj.action_point_update()
        with patch.object(utils, 'atomic_write') as save:
            utils.write_file('offline.json', obj.config.data['Dashboard'])
        data = json.loads(save.call_args[0][1])
        self.assertEqual(data['Oil']['Value'], 9000)
        self.assertEqual(data['ActionPoint']['Total'], 360)

    def test_shop(self):
        obj = task(shop_status.ShopStatus)
        for name, reader, group in [('gold_coins', 'GOLD_COINS', 'Coin'), ('gems', 'GEMS', 'Gem'),
                                    ('medal', 'MEDAL', 'Medal'), ('merit', 'MERIT', 'Merit'),
                                    ('guild_coins', 'GUILD_COINS', 'GuildCoin'), ('core', 'CORE', 'Core')]:
            with self.subTest(group=group):
                with patch.object(getattr(shop_status, 'OCR_SHOP_' + reader), 'ocr', return_value=123):
                    getattr(obj, 'status_get_' + name)()
                self.assertEqual(obj.config.data['Dashboard'][group]['Value'], 123)
                self.assertIsInstance(obj.config.data['Dashboard'][group]['Record'], datetime)

    def test_os_shop(self):
        obj = task(os_status.OSStatus)
        obj.loop = Mock(return_value=[None])
        for in_shop in (True, False):
            obj.appear = Mock(return_value=in_shop)
            with patch.object(os_status.OCR_SHOP_YELLOW_COINS, 'ocr', return_value=1800), \
                    patch.object(os_status.OCR_OS_SHOP_PURPLE_COINS, 'ocr', return_value=250), \
                    patch.object(os_status.OCR_SHOP_PURPLE_COINS, 'ocr', return_value=200):
                obj.os_shop_get_coins()
            obj.config.update()
            self.assertEqual(obj.config.data['Dashboard']['YellowCoin']['Value'], 1800)
            self.assertEqual(obj.config.data['Dashboard']['PurpleCoin']['Value'], 250 if in_shop else 200)

    def test_pt_only_on_event_maps(self):
        for command, stage, samples in [('Main', '16-3', 0), ('GemsFarming', 'campaign_16_3', 0),
                                        ('GemsFarming', 'd3', 1), ('Event', 'd3', 1),
                                        ('Raid', 'hard', 1), ('Coalition', 'sp', 1)]:
            with self.subTest(command=command, stage=stage):
                obj = task(CampaignRun, Scheduler_Command=command, Campaign_Name=stage, EventGeneral_PtLimit=0)
                obj.get_event_pt = Mock(return_value=123)
                self.assertFalse(obj.event_pt_limit_triggered())
                self.assertEqual(obj.get_event_pt.call_count, samples)
        obj = task(CampaignRun, Scheduler_Command='Event', EventGeneral_PtLimit='10,000')
        obj.get_event_pt = Mock(return_value=10000)
        obj._disable_tasks = Mock()
        self.assertTrue(obj.event_pt_limit_triggered())
        obj._disable_tasks.assert_called_once()


class TestBalancer(unittest.TestCase):
    def prepare(self, cls, old, new):
        command = {CampaignRun: 'Event', Raid: 'Raid', Coalition: 'Coalition'}[cls]
        obj = task(cls, TaskBalancer_Enable=True, TaskBalancer_CoinLimit=10000,
                   TaskBalancer_TaskCall='Main2', Scheduler_Command=command, Campaign_Event='event_test',
                   StopCondition_ReachLevel=False, StopCondition_GetNewShip=False, StopCondition_OilLimit=500)
        obj.config.data['Dashboard']['Coin']['Value'] = old
        obj.run_limit = 0
        obj.run_count = 1
        obj.get_oil = Mock(return_value=8000)
        obj.config.SERVER = 'cn'
        obj._bar_color = Mock(return_value=(82, 82, 82))
        obj._get_num = Mock(side_effect=[new, 111600])
        obj.campaign = SimpleNamespace(auto_search_oil_limit_triggered=False,
                                       auto_search_coin_limit_triggered=False,
                                       event_pt_limit_triggered=lambda: False)
        return obj

    def assert_actions(self, obj, switch):
        expected = [call.delay(minute=5), call.call('Main2'), call.stop()] if switch else []
        self.assertEqual(obj.config.scheduler.mock_calls, expected)

    def test_use_current_balance(self):
        for cls in (CampaignRun, Raid, Coalition):
            for old, new in ((13000, 9000), (9000, 13000), (9000, 10000)):
                with self.subTest(task=cls.__name__, old=old, new=new):
                    obj = self.prepare(cls, old, new)
                    options = {'coin_check': True} if cls is Raid else {}
                    with patch.object(shop_status.OCR_SHOP_GEMS, 'ocr', return_value=100):
                        stop = obj.triggered_stop_condition(oil_check=True, **options)
                    self.assertEqual(stop, new < 10000)
                    self.assert_actions(obj, new < 10000)
                    self.assertEqual(obj._get_num.call_count, 2)

    def test_auto_search_uses_child_sample(self):
        for old, new in ((13000, 9000), (9000, 13000), (9000, 0)):
            with self.subTest(old=old, new=new):
                obj = self.prepare(CampaignRun, old, new)
                child = task(AutoSearchCombat, TaskBalancer_Enable=True, TaskBalancer_CoinLimit=10000,
                             Scheduler_Command='Event', Campaign_Event='event_test')
                obj.campaign = child
                child.get_coin = Mock(return_value=new)
                child.auto_search_watch_coin()
                self.assertEqual(obj.triggered_stop_condition(oil_check=False), 0 < new < 10000)
                self.assert_actions(obj, 0 < new < 10000)

    def test_guards(self):
        for enabled, folder, amount in [(False, 'event', 1), (True, 'campaign_main', 1),
                                        (True, 'event', 0), (True, 'event', -1), (True, 'event', None)]:
            with self.subTest(enabled=enabled, folder=folder, amount=amount):
                obj = self.prepare(CampaignRun, amount, 0)
                obj.config.TaskBalancer_Enable = enabled
                obj.config.Campaign_Event = folder
                obj.handle_task_balancer()
                self.assert_actions(obj, False)


class TestDisplay(unittest.TestCase):
    def test_dashboard(self):
        with patch('module.webui.fake_pil_module.import_fake_pil_module'):
            from module.webui import app

        now = datetime(2026, 12, 1, 12)
        obj = SimpleNamespace(alas_config=Config(), _log=SimpleNamespace(
            last_display_time={}, first_display=True))
        groups = obj.alas_config.data['Dashboard']
        groups['Coin'].update(Record=now - timedelta(seconds=2), Value=13000, Limit=80000)
        groups['Pt'].update(Record=now - timedelta(seconds=2), Value=4000)
        text = Mock()
        with patch.multiple(app, use_scope=lambda *a, **kw: nullcontext(), put_text=text,
                            put_scope=Mock(), put_row=Mock(), put_html=Mock(), put_column=Mock(),
                            t=lambda x: x), patch.object(app, 'datetime', wraps=datetime) as clock:
            clock.now.return_value = now
            render = app.AlasGUI._update_dashboard
            render(obj, groups_to_display=['Coin'])
            text.reset_mock()
            groups['Coin'].update(Value=9000, Limit=81000)
            render(obj, groups_to_display=['Coin'])
            text.assert_any_call('9000')
            text.assert_any_call(' / 81000')
            text.reset_mock()
            render(obj, groups_to_display=['Coin'])
            text.assert_not_called()
            # Shop and OpSi may report a balance before a campaign reads its cap.
            for key, amount, limit in [('Coin', 12345, 80000), ('Oil', 9000, 16000)]:
                with self.subTest(resource=key):
                    groups[key].update(Value=amount, Record=now, Limit=0)
                    text.reset_mock()
                    render(obj, groups_to_display=[key])
                    self.assertEqual(text.call_args_list[:2], [call(str(amount)), call('')])
                    groups[key]['Limit'] = limit
                    text.reset_mock()
                    render(obj, groups_to_display=[key])
                    text.assert_any_call(f' / {limit}')
            render(obj, groups_to_display=['Pt'])
            text.assert_any_call('4000')
            self.assertEqual(app.timedelta_to_text({'s': 0}), '0Gui.Overview.SecondsAgo')
            self.assertEqual(app.timedelta_to_text(), 'Gui.Overview.NoData')


if __name__ == '__main__':
    if Path(gacha_reward.__file__).resolve() != (Path.cwd() / 'module/gacha/gacha_reward.py').resolve():
        sys.exit('Imported gacha from a different worktree')
    unittest.main()
