"""Exercise coin readers with real crops and preprocessing, without a device or OCR server."""
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import numpy as np
from PIL import Image


if __name__ == '__main__':
    from _offline_env import prepare_standalone

    root = prepare_standalone()
    from module.config import server
    if len(sys.argv) != 2 or sys.argv[1] not in server.VALID_SERVER:
        sys.exit('Expected a server: cn, en, jp or tw')
    server.server = sys.argv.pop()  # Readers bind their language and colors at import time.

from module.campaign import assets, campaign_status
from module.config import server
from module.gacha.gacha_reward import RewardGacha
from module.ocr import ocr
from module.shipyard import assets as shipyard_assets
from module.shipyard.shipyard_reward import RewardShipyard
from module.ui.page import page_main_white


class DashboardConfig:
    def __init__(self, **settings):
        self.__dict__.update(settings)
        self.data = {'Dashboard': {'Coin': {'Value': 0, 'Limit': 0}, 'Cube': {'Value': 0}}}
        self.modified = {}
        self.writes = []

    def update(self):
        self.writes.append(self.modified.copy())
        self.modified.clear()


class TestCoinOCR(unittest.TestCase):
    def setUp(self):
        self.device = SimpleNamespace(image=np.zeros((720, 1280, 3), dtype=np.uint8))
        model = Mock()
        self.recognize = model.atomic_ocr_for_single_lines
        language = 'azur_lane_jp' if server.server == 'jp' else 'azur_lane'
        models = patch.object(ocr, 'OCR_MODEL', SimpleNamespace(**{language: model}))
        models.start()
        self.addCleanup(models.stop)

    def check_crop(self, index, button, color):
        left, top, right, bottom = button.area
        args, _ = self.recognize.call_args_list[index]
        image, = args[0]
        self.assertEqual(image.shape, (bottom - top, right - left))
        # A pixel matching the expected digit color becomes black.
        self.assertEqual(image[0, 0], 0, (button.name, color))

    def test_dashboard_assets(self):
        for symbol in ('OCR_COIN_LIMIT', 'OCR_GEM', 'OCR_OIL_LIMIT'):
            path = getattr(assets, symbol).raw_file[server.server]
            self.assertEqual(Path(path).stem, symbol)
            self.assertTrue(Path(path).is_file(), path)

    def test_shipyard(self):
        task = object.__new__(RewardShipyard)
        task.device = self.device
        task.ui_ensure = Mock()
        task.ui_goto = Mock()
        task.shipyard_set_focus = Mock(return_value=False)  # Stop before buying blueprints.
        for white in (False, True):
            with self.subTest(white=white):
                task.ui_page_appear = Mock(return_value=white)
                button = shipyard_assets.MAIN_OCR_COIN if white else assets.OCR_COIN
                color = 255 if white else (201 if server.server == 'jp' else 239)
                self.device.image.fill(0)
                left, top = button.area[:2]
                self.device.image[top, left] = color
                self.recognize.reset_mock()
                self.recognize.return_value = ['4200']
                task.shipyard_run(series=1, index=1, count=1)
                task.ui_page_appear.assert_called_once_with(page_main_white)
                self.assertEqual(task._coin_count, 4200)
                self.assertEqual(self.recognize.call_count, 1)
                self.check_crop(0, button, color)

    def test_shipyard_region(self):
        obj = object.__new__(RewardShipyard)
        obj.config = DashboardConfig(SERVER=server.server)
        obj.device = self.device
        obj.device.stuck_record_add = Mock()
        # Every server must still accept its original asset.
        with Image.open(shipyard_assets.SHIPYARD_LEVEL_NOT_ENOUGH_DEV.file) as frame:
            self.device.image = np.array(frame.convert('RGB'))
        self.assertTrue(obj._shipyard_cannot_strengthen())
        # Only CN accepts the extra Chinese warning.
        case = Path(__file__).resolve().parent / 'game_samples/shipyard_dev_level_gate.png'
        with Image.open(case) as frame:
            self.device.image = np.array(frame)
        self.assertEqual(obj._shipyard_cannot_strengthen(), server.server == 'cn')

    def test_campaign(self):
        task = object.__new__(campaign_status.CampaignStatus)
        task.device = self.device
        task.appear = Mock(return_value=True)
        normal = 201 if server.server == 'jp' else 247
        for background, color in [(assets.OCR_OIL_CHECK.color, normal), ((59, 59, 64), 165)]:
            with self.subTest(background=background):
                task.config = DashboardConfig()
                self.device.image.fill(color)
                x1, y1, x2, y2 = assets.OCR_OIL_CHECK.button
                self.device.image[y1:y2, x1:x2] = background
                self.recognize.reset_mock()
                self.recognize.side_effect = [['4200'], ['8000']]
                self.assertEqual(task.get_coin(update=True), 4200)
                self.check_crop(0, assets.OCR_COIN, color)
                self.check_crop(1, assets.OCR_COIN_LIMIT, color)
                write, = task.config.writes
                self.assertEqual(write['Dashboard.Coin.Value'], 4200)
                self.assertEqual(write['Dashboard.Coin.Limit'], 8000)
                self.assertIsInstance(write['Dashboard.Coin.Record'], datetime)

    def test_gacha(self):
        for tickets, gold, orders, cubes in [(0, 9500, 2, 76), (1, 9500, 1, 78),
                                             (2, 9500, 0, 80), (0, 1200, 0, 80)]:
            with self.subTest(tickets=tickets, gold=gold):
                task = object.__new__(RewardGacha)
                task.device = self.device
                task.config = DashboardConfig(Gacha_Pool='event', Gacha_UseTicket=True,
                                              Gacha_Amount=2, Gacha_UseDrill=False)
                task.ui_goto_gacha = Mock()
                task.gacha_flush_queue = Mock()
                task.gacha_goto_pool = Mock(return_value='event')
                task.appear = Mock(return_value=True)
                task.gacha_prep = Mock(side_effect=bool)
                task.gacha_submit = Mock()
                color = 201 if server.server == 'jp' else 239
                self.device.image.fill(color)
                self.recognize.reset_mock()
                self.recognize.side_effect = [[str(gold)], ['80'], [str(tickets)]]
                self.assertEqual(task.gacha_run(), bool(tickets or orders))
                self.assertEqual(task.gacha_submit.call_count, int(bool(tickets)) + int(bool(orders)))
                self.check_crop(0, assets.OCR_COIN, color)
                self.assertEqual(task.gacha_prep.call_args_list, [call(tickets), call(orders)])
                self.assertEqual(task.build_coin_count, gold - orders * 1500)
                self.assertEqual(task.build_cube_count, cubes)
                write, = task.config.writes
                self.assertEqual(write['Dashboard.Cube.Value'], cubes)
                self.assertIsInstance(write['Dashboard.Cube.Record'], datetime)


if __name__ == '__main__':
    if Path(campaign_status.__file__).resolve() != (root / 'module/campaign/campaign_status.py').resolve():
        sys.exit('Imported campaign_status from a different worktree')
    unittest.main()
