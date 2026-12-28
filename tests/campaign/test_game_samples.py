"""Replay reviewed game pixels through the current worktree's readers and local model."""
import json
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import numpy as np
from PIL import Image, ImageChops

WORKTREE = Path.cwd().resolve()

if __package__:
    from .game_samples import LIBRARY, redact
else:
    from game_samples import LIBRARY, redact

if __name__ == '__main__':
    from _offline_env import prepare_standalone

    prepare_standalone(real_ocr=True)

from module.campaign.run import CampaignRun
from module.config import server
from module.config.deep import deep_set
from module.gacha import gacha_reward
from module.os_handler.action_point import ActionPointHandler
from module.os_handler.os_status import OSStatus
from module.shipyard.assets import SHIPYARD_GO_FATE
from module.shipyard.shipyard_reward import RewardShipyard
from module.shop.shop_status import ShopStatus
from module.ui.page import page_build, page_main_white


class ReplayConfig:
    SERVER = 'cn'
    BUTTON_OFFSET = (20, 20)
    Gacha_Pool = 'event'
    Gacha_Amount = 1
    Gacha_UseTicket = Gacha_UseDrill = False
    OS_ACTION_POINT_BOX_USE = True

    def __init__(self):
        self.data = json.loads(Path('config/template.json').read_bytes())
        self.modified = {}
        # Ensure a real zero also has to travel through the writeback path.
        for group in self.data['Dashboard'].values():
            if 'Value' in group:
                group['Value'] = -1

    def update(self):
        for path, value in self.modified.items():
            deep_set(self.data, path, value)
        self.modified.clear()


def task(cls, image, config):
    obj = object.__new__(cls)
    obj.config = config
    obj.interval_timer = {}
    obj.device = SimpleNamespace(image=image, screenshot=lambda: None,
                                 sleep=lambda *args: None, stuck_record_add=lambda *args: None)
    return obj


class TestGameSamples(unittest.TestCase):
    def replay_build_count(self, obj, popup, count):
        # Replay the real transition into the selector. The click swaps an in-memory
        # image, and there is no device or order submission in this test.
        with Image.open(LIBRARY / 'build_event.png') as frame:
            obj.device.image = np.array(frame)

        def open_selector(button):
            self.assertIs(button, gacha_reward.BUILD_SUBMIT_ORDERS)
            obj.device.image = popup

        obj.device.click = Mock(side_effect=open_selector)
        obj.device.screenshot = Mock(side_effect=[None])
        obj.handle_popup_confirm = Mock(return_value=False)
        with patch.object(gacha_reward, 'Timer') as timer:
            timer.return_value.start.return_value.reached.return_value = True
            self.assertTrue(obj.gacha_prep(count))
        obj.device.click.assert_called_once()
        return {'Count': gacha_reward.OCR_BUILD_SUBMIT_COUNT.ocr(popup)}

    def replay_shipyard(self, obj, scene, slots):
        self.assertTrue(obj._shipyard_in_ui())
        result = {f'BP{i}': obj._shipyard_get_bp_count(i) for i in range(1, slots + 1)}
        if scene == 'shipyard_entry':
            self.assertTrue(obj.appear(SHIPYARD_GO_FATE, offset=(20, 20)))
            return result

        self.assertEqual(obj._shipyard_get_append(), 'FATE' if scene == 'shipyard_fate' else 'DEV')
        result['Blocked'] = int(obj._shipyard_cannot_strengthen())
        # A frozen frame cannot progress to the next screen. Fail on the first retry.
        obj.device.screenshot = Mock(side_effect=AssertionError('Missing shipyard +/- controls'))
        _, _, result['Selected'] = obj._shipyard_get_total()
        return result

    def replay(self, scene, image, expected):
        cfg = ReplayConfig()
        results = {}
        if scene in ('campaign', 'masked'):
            obj = task(CampaignRun, image, cfg)
            results.update(Coin=obj.get_coin(), Oil=obj.get_oil())
            results['Gem'] = obj.status_get_gems()
            cfg.update()
            for key in ('Coin', 'Oil'):
                results[key + 'Limit'] = cfg.data['Dashboard'][key]['Limit']
            if scene == 'campaign':
                # A standard resource bar exercises the shipyard's non-white reader.
                shipyard = task(RewardShipyard, image, cfg)
                self.assertFalse(shipyard.ui_page_appear(page_main_white))
                self.assertEqual(shipyard._shipyard_get_coin(), results['Coin'])
        elif scene == 'main_white':
            obj = task(RewardShipyard, image, cfg)
            self.assertTrue(obj.ui_page_appear(page_main_white))
            obj.ui_ensure = Mock()
            obj.ui_goto = Mock()
            obj.shipyard_set_focus = Mock(return_value=False)
            self.assertTrue(obj.shipyard_run(series=1, index=1, count=1))
            obj.ui_goto.assert_called_once()
            return {'Coin': obj._coin_count}
        elif scene in ('shipyard_entry', 'shipyard_dev', 'shipyard_fate'):
            slots = 6 if 'BP6' in expected else 5
            return self.replay_shipyard(task(RewardShipyard, image, cfg), scene, slots)
        elif scene == 'build':
            obj = task(gacha_reward.RewardGacha, image, cfg)
            self.assertTrue(obj.ui_page_appear(page_build))
            self.assertTrue(obj.appear(gacha_reward.BUILD_SUBMIT_ORDERS))
            navbar = obj._gacha_bottom_navbar()
            results.update(Pool=navbar.get_active(obj) + 1, Pools=navbar.get_total(obj))
            cfg.Gacha_Pool = ('event', 'light', 'heavy', 'special')[results['Pool'] - 1]
            obj.ui_ensure = Mock()
            obj.gacha_flush_queue = Mock()
            obj.gacha_bottom_navbar_ensure = Mock()
            obj.gacha_prep = Mock(return_value=False)
            obj.gacha_submit = Mock(side_effect=AssertionError('Unexpected order'))
            self.assertFalse(obj.gacha_run())
            obj.gacha_prep.assert_has_calls([call(0), call(1)])
            results.update(BuildCoin=obj.build_coin_count, Cube=obj.build_cube_count)
        elif scene == 'build_count':
            return self.replay_build_count(task(gacha_reward.RewardGacha, image, cfg), image, expected['Count'])
        elif scene == 'build_queue':
            obj = task(gacha_reward.RewardGacha, image, cfg)
            obj.gacha_side_navbar_ensure = Mock()
            obj.device.screenshot = Mock(side_effect=AssertionError('Did not recognize empty queue'))
            obj.gacha_flush_queue()
            self.assertEqual(obj.gacha_side_navbar_ensure.call_args_list, [call(bottom=3), call(upper=1)])
            navbar = obj._gacha_side_navbar
            results.update(Empty=int(obj.appear(gacha_reward.BUILD_QUEUE_EMPTY, offset=(20, 20))),
                           Tab=navbar.get_active(obj) + 1, Tabs=navbar.get_total(obj))
        elif scene == 'event':
            results['Pt'] = task(CampaignRun, image, cfg).get_event_pt(update=True)
        elif scene == 'shop':
            obj = task(ShopStatus, image, cfg)
            results.update(Coin=obj.status_get_gold_coins(), Gem=obj.status_get_gems())
        elif scene.startswith('shop_'):
            group, read = {
                'shop_merit': ('Merit', ShopStatus.status_get_merit),
                'shop_guild': ('GuildCoin', ShopStatus.status_get_guild_coins),
                'shop_medal': ('Medal', ShopStatus.status_get_medal),
                'shop_core': ('Core', ShopStatus.status_get_core),
            }[scene]
            results[group] = read(task(ShopStatus, image, cfg))
        elif scene == 'yellow':
            results['YellowCoin'] = task(OSStatus, image, cfg).get_yellow_coins()
            cfg.update()
        elif scene == 'action':
            obj = task(ActionPointHandler, image, cfg)
            obj.action_point_update()
            results.update(Oil=obj._action_point_box[0], ActionPoint=obj._action_point_current,
                           Total=cfg.data['Dashboard']['ActionPoint']['Total'])
        else:
            self.fail('Unknown sample scene ' + scene)
        for key, amount in results.items():
            if key in cfg.data['Dashboard']:
                group = cfg.data['Dashboard'][key]
                self.assertEqual(group['Value'], amount, key)
                self.assertIsInstance(group['Record'], datetime, key)
        return results

    def test_shipyard_level_gate(self):
        # This frame has 65 blueprints but the game requires ship level 100.
        with Image.open(LIBRARY / 'shipyard_viii_level_gate.png') as frame:
            image = np.array(frame)
        obj = task(RewardShipyard, image, ReplayConfig())
        self.assertTrue(obj._shipyard_cannot_strengthen())
        obj._shipyard_ensure_index = Mock(side_effect=AssertionError('Attempted locked enhancement'))
        obj._shipyard_buy_confirm = Mock(side_effect=AssertionError('Unexpected confirmation'))
        obj._shipyard_use(index=1)
        obj._coin_count = 100000
        obj._shipyard_bp_rarity = 'PR'
        obj._shipyard_buy(count=1)
        obj._shipyard_ensure_index.assert_not_called()
        obj._shipyard_buy_confirm.assert_not_called()

        # Neither the heading, the red text nor the panel alone is sufficient.
        for bounds in [(916, 116, 1034, 151), (1035, 155, 1150, 175), (1035, 175, 1190, 202)]:
            with self.subTest(removed=bounds):
                left, top, right, bottom = bounds
                partial = image.copy()
                partial[top:bottom, left:right] = 0
                control = task(RewardShipyard, partial, ReplayConfig())
                self.assertFalse(control._shipyard_cannot_strengthen())

    def test_game_samples(self):
        self.assertEqual(server.server, 'cn')
        self.assertEqual(Path.cwd().resolve(), WORKTREE)
        self.assertEqual(Path(gacha_reward.__file__).resolve(), WORKTREE / 'module/gacha/gacha_reward.py')
        cases = json.loads((LIBRARY / 'cases.json').read_bytes())
        self.assertEqual(set(cases), {f.stem for f in LIBRARY.glob('*.png')})
        scenes = {case['scene'] for case in cases.values()}
        required = {'campaign', 'masked', 'yellow', 'main_white', 'shipyard_entry',
                    'shipyard_dev', 'shipyard_fate', 'build', 'build_count', 'build_queue',
                    'event', 'shop', 'shop_merit', 'shop_guild', 'shop_medal', 'shop_core'}
        self.assertFalse(required - scenes, f'Missing real scenes: {required - scenes}')
        pools = {c['expected']['Pool'] for c in cases.values() if c['scene'] == 'build'}
        self.assertTrue({1, 2, 3, 4} <= pools, 'Missing construction pool')
        counts = {c['expected']['Count'] for c in cases.values() if c['scene'] == 'build_count'}
        self.assertTrue({1, 10} <= counts, 'Missing single or ten-build selector')
        before = cases['shipyard_ix_choose_one']['expected']
        after = cases['shipyard_ix_after_one']['expected']
        self.assertEqual(before['Selected'], 1)
        self.assertEqual(after, dict(before, BP3=before['BP3'] - 1, Selected=0))
        self.assertTrue(any('BP6' in c['expected'] for c in cases.values()), 'Missing six-ship series')
        bars = [c['expected'] for c in cases.values() if c['scene'] in ('campaign', 'masked')]
        self.assertTrue(any(b['Gem'] == 0 for b in bars), 'Missing printed zero')
        self.assertTrue(any(b['Coin'] > b['CoinLimit'] for b in bars), 'Missing excess coins')
        self.assertTrue(any(b['Oil'] > b['OilLimit'] for b in bars), 'Missing excess oil')
        masked = [c['expected']['Gem'] for c in cases.values() if c['scene'] == 'masked']
        self.assertTrue(any(10 <= gem < 100 for gem in masked) and any(gem >= 100 for gem in masked),
                        'Missing dimmed two- or three-digit gems')
        tokens = [c['expected']['YellowCoin'] for c in cases.values() if c['scene'] == 'yellow']
        self.assertTrue(min(tokens) < 10000 and max(tokens) >= 100000, 'Missing token amount range')
        for name, case in cases.items():
            with self.subTest(sample=name):
                self.assertRegex(name, r'^[a-z][a-z0-9_]*$')
                self.assertEqual(set(case), {'scene', 'expected'})
                self.assertTrue(all(type(n) is int and n >= 0 for n in case['expected'].values()))
                scene = case['scene']
                with Image.open(LIBRARY / (name + '.png')) as img:
                    self.assertEqual(img.mode, 'RGB')
                    self.assertFalse(img.info, 'Unexpected metadata')
                    self.assertIsNone(ImageChops.difference(img, redact(img, scene)).getbbox(),
                                      'Pixels outside reviewed regions')
                    actual = self.replay(scene, np.array(img), case['expected'])
                self.assertEqual(actual, case['expected'])
                print(f'OK: real OCR {name} ({scene})')


if __name__ == '__main__':
    unittest.main()
