"""Replay reviewed game pixels through the current worktree's readers and local model."""
import json
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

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
from module.shipyard.shipyard_reward import RewardShipyard
from module.shop.shop_status import ShopStatus
from module.ui.page import page_main_white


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
    def replay(self, scene, image):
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
            return {'Coin': obj._shipyard_get_coin()}
        elif scene == 'build':
            obj = task(gacha_reward.RewardGacha, image, cfg)
            obj.ui_goto_gacha = obj.gacha_flush_queue = Mock()
            obj.gacha_goto_pool = Mock(return_value='event')
            obj.gacha_prep = Mock(return_value=False)
            obj.gacha_submit = Mock(side_effect=AssertionError('Unexpected order'))
            self.assertFalse(obj.gacha_run())
            results.update(BuildCoin=obj.build_coin_count, Cube=obj.build_cube_count)
        elif scene == 'event':
            results['Pt'] = task(CampaignRun, image, cfg).get_event_pt(update=True)
        elif scene == 'shop':
            results['Coin'] = task(ShopStatus, image, cfg).status_get_gold_coins()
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

    def test_game_samples(self):
        self.assertEqual(server.server, 'cn')
        self.assertEqual(Path.cwd().resolve(), WORKTREE)
        self.assertEqual(Path(gacha_reward.__file__).resolve(), WORKTREE / 'module/gacha/gacha_reward.py')
        cases = json.loads((LIBRARY / 'cases.json').read_bytes())
        self.assertEqual(set(cases), {f.stem for f in LIBRARY.glob('*.png')})
        scenes = {case['scene'] for case in cases.values()}
        self.assertFalse({'campaign', 'masked', 'yellow'} - scenes, 'Missing required real scenes')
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
                    actual = self.replay(scene, np.array(img))
                self.assertEqual(actual, case['expected'])
                print(f'OK: real OCR {name} ({scene})')


if __name__ == '__main__':
    unittest.main()
