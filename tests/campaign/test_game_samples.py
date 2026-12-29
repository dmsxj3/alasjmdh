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
    from .game_samples import LIBRARY, REGIONS, redact
else:
    from game_samples import LIBRARY, REGIONS, redact

if __name__ == '__main__':
    from _offline_env import prepare_standalone

    prepare_standalone(real_ocr=True)

from module.campaign.campaign_ui import CampaignUI
from module.campaign.run import CampaignRun
from module.combat.assets import GET_ITEMS_1
from module.combat.combat import Combat
from module.commission.assets import COMMISSION_DAILY, COMMISSION_URGENT, EXP_INFO_S_REWARD
from module.config import server
from module.config.config import TaskEnd
from module.config.config_manual import ManualConfig
from module.config.deep import deep_set
from module.daily.daily import OCR_REMAIN
from module.dorm.dorm import OCR_SLOT, RewardDorm
from module.exercise.exercise import OCR_EXERCISE_REMAIN, OCR_PERIOD_REMAIN
from module.freebies.battle_pass import BattlePass, REWARD_RECEIVE_WHITE
from module.freebies.supply_pack import FREE_SUPPLY_PACK, SupplyPack_250814
from module.gacha import gacha_reward
from module.handler.assets import GUILD_POPUP_CANCEL, LOGIN_CHECK
from module.handler.info_handler import POPUP_CANCEL, POPUP_CONFIRM
from module.meowfficer.buy import MEOWFFICER, MEOWFFICER_COINS
from module.meowfficer.train import MEOWFFICER_CAPACITY
from module.meta_reward.meta_reward import BeaconReward, SYNC_ENTER
from module.minigame.minigame import OCR_COIN as OCR_GAME_COIN
from module.os_ash.assets import BEACON_REWARD, META_INNER_PAGE_DAMAGE
from module.os_handler.action_point import ActionPointHandler
from module.os_handler.assets import ACTION_POINT_CANCEL, EXCHANGE_CHECK
from module.os_handler.os_status import OSStatus
from module.research.project import get_research_finished, research_detect
from module.research.rqueue import OCR_QUEUE_REMAIN, QUEUE_CLAIM_REWARD, ResearchQueue
from module.retire.enhancement import OCR_DOCK_AMOUNT
from module.reward.reward import COIN, EXP, MISSION_MULTI, OIL, Reward
from module.shipyard.assets import SHIPYARD_GO_FATE
from module.shipyard.shipyard_reward import RewardShipyard
from module.shop.shop_status import ShopStatus
from module.storage.ui import StorageUI
from module.tactical.tactical_class import ADD_NEW_STUDENT, RewardTacticalClass
from module.ui.assets import DORM_INFO, MEOWFFICER_INFO
from module.ui.page import Page, page_build, page_main, page_main_white, page_supply_pack
from module.ui.ui import UI
from module.ui_white.assets import RERUN_SELECT_CHECK, REWARD_2_WHITE, REWARD_GOTO_COMMISSION_WHITE


class ScreenConfig:
    SERVER = 'cn'
    STAGE_ENTRANCE = ManualConfig.STAGE_ENTRANCE
    BUTTON_OFFSET = (20, 20)


class ReplayConfig(ScreenConfig):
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

    @staticmethod
    def frozen(cls, image, cfg):
        obj = task(cls, image, cfg)
        obj.device.has_cached_image = True
        obj.device.screenshot = Mock(side_effect=AssertionError('Unexpected screenshot retry'))
        return obj

    def replay_page(self, scene, image, cfg):
        obj = self.frozen(UI, image, cfg)
        page = Page.all_pages[scene]
        # The white home screen is a variant of the main page in the navigation graph.
        primary = page_main if page == page_main_white else page
        self.assertIs(obj.ui_get_current_page(), primary)
        return {'Recognized': int(obj.ui_page_appear(page))}

    def transition(self, obj, button, next_scene):
        # Only the first expected click can advance the frame. Endless retries fail immediately.
        def advance(target):
            self.assertIs(target, button)
            with Image.open(LIBRARY / (next_scene + '.png')) as frame:
                obj.device.image = np.array(frame)

        obj.device.click = Mock(side_effect=advance)
        obj.device.screenshot = Mock(side_effect=[None])

    def read_with_text(self, reader, image, expected):
        # Inspect the real model once, before Digit/Duration map invalid text to zero.
        model = reader.cnocr
        recognize = model.atomic_ocr_for_single_lines
        lines = []

        def observe(*args, **kwargs):
            result = recognize(*args, **kwargs)
            lines.extend(''.join(chars) for chars in result)
            return result

        with patch.object(model, 'atomic_ocr_for_single_lines', observe):
            value = reader.ocr(image)
        self.assertEqual(lines, [expected])
        return value

    def test_blank_is_not_a_printed_zero(self):
        blank = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.assertEqual(self.read_with_text(OCR_GAME_COIN, blank, ''), 0)
        self.assertEqual(self.read_with_text(OCR_QUEUE_REMAIN, blank, '').total_seconds(), 0)

    def replay_research(self, scene, image, cfg):
        obj = self.frozen(ResearchQueue, image, cfg)
        if scene == 'research':
            projects = research_detect(image)
            self.assertEqual([(p.series, p.name) for p in projects], [
                ('S9', 'G-412-MI'), ('S9', 'E-315-MI'), ('S9', 'D-737-MI'),
                ('S9', 'T-384-MI'), ('S7', 'D-790-MI')])
            self.assertTrue(all(p.valid for p in projects))
            return {'Projects': len(projects), 'Finished': get_research_finished(image) + 1}
        if scene == 'research_slots':
            status = [obj._queue_status_detect(b) for b in obj.queue_status_grids.buttons]
            return {'Finished': status.count('finished'), 'Empty': obj.get_queue_slot()}
        self.assertEqual(scene, 'research_queue')
        duration = self.read_with_text(OCR_QUEUE_REMAIN, image, '00:00:00')
        return {'InQueue': int(obj.is_in_queue()), 'Claim': int(obj.appear(QUEUE_CLAIM_REWARD)),
                'Seconds': int(duration.total_seconds())}

    def replay_dialog(self, scene, image, cfg):
        obj = self.frozen(Combat, image, cfg)
        buttons = {'CancelButton': int(obj.appear(POPUP_CANCEL, offset=obj._popup_offset)),
                   'ConfirmButton': int(obj.appear(POPUP_CONFIRM, offset=obj._popup_offset))}
        warning = scene.startswith('emotion')
        dev = (WORKTREE / 'module/mod_handler').is_dir()
        modes = ('calculate', 'ignore', 'calculate_ignore') if dev or warning else ('calculate',)
        for mode in modes:
            cfg.Emotion_Mode = mode
            obj = self.frozen(Combat, image, cfg)
            obj.device.click = Mock()
            if dev and warning:
                cfg.Campaign_Use2xBook = False
                cfg.task_delay = Mock()
                cfg.task_stop = Mock(side_effect=TaskEnd)
                obj.device.screenshot_interval_set = Mock()
                self.transition(obj, POPUP_CANCEL, 'page_campaign')
                with self.assertRaises(TaskEnd):
                    obj.handle_combat_low_emotion()
                obj.device.click.assert_called_once_with(POPUP_CANCEL)
                cfg.task_delay.assert_called_once()
            elif dev or mode == 'calculate':
                self.assertFalse(obj.handle_combat_low_emotion())
                obj.device.click.assert_not_called()
            else:
                # The independent dashboard branch retains upstream's opt-in modes.
                self.assertTrue(obj.handle_combat_low_emotion())
                obj.device.click.assert_called_once_with(POPUP_CONFIRM)
        return buttons

    def replay_control(self, scene, image, cfg):
        if scene == 'guild_notice':
            obj = self.frozen(UI, image, cfg)
            obj.device.click = Mock()
            dismissed = obj.ui_page_main_popups()
            obj.device.click.assert_called_once_with(GUILD_POPUP_CANCEL)
            return {'Dismissed': int(dismissed)}
        if scene == 'ap_popup':
            obj = self.frozen(ActionPointHandler, image, cfg)
            visible = obj.is_current_ap_visible()
            in_panel = obj._is_in_action_point()
            self.transition(obj, ACTION_POINT_CANCEL, 'page_os')
            obj.action_point_quit()
            obj.device.click.assert_called_once_with(ACTION_POINT_CANCEL)
            return {'CurrentVisible': int(visible), 'Panel': int(in_panel)}
        if scene == 'combat':
            return {'InBattle': int(bool(self.frozen(Combat, image, cfg).is_combat_executing()))}
        if scene == 'map':
            return {'InMap': int(self.frozen(Combat, image, cfg).is_in_map())}
        if scene.startswith('emotion') or scene in ('withdraw', 'reconnect', 'maintenance'):
            return self.replay_dialog(scene, image, cfg)
        if scene == 'build_result':
            obj = self.frozen(gacha_reward.RewardGacha, image, cfg)
            obj.device.click = Mock()
            return {'Finish': int(obj.appear(gacha_reward.BUILD_FINISH_RESULTS, offset=(20, 150))),
                    'Ship': int(obj.handle_get_items_ship())}
        if scene.startswith('research'):
            return self.replay_research(scene, image, cfg)
        if scene in ('chapter16', 'event_a1'):
            obj = self.frozen(CampaignUI, image, cfg)
            obj._get_stage_name(image)
            stages = {'16-1', '16-2', '16-3', '16-4'} if scene == 'chapter16' else {'a1'}
            self.assertEqual(set(obj.stage_entrance), stages)
            return {'Stages': len(obj.stage_entrance)}
        if scene == 'daily':
            return {'Remaining': OCR_REMAIN.ocr(image)}
        if scene == 'exercise':
            duration = OCR_PERIOD_REMAIN.ocr(image)
            return {'Remaining': OCR_EXERCISE_REMAIN.ocr(image), 'Days': duration.days, 'Seconds': duration.seconds}
        if scene == 'game_room':
            tokens = self.read_with_text(OCR_GAME_COIN, image, '0')
            return {'Tokens': tokens}
        if scene in ('dock', 'dorm'):
            reader = OCR_DOCK_AMOUNT if scene == 'dock' else OCR_SLOT
            used, free, total = reader.ocr(image)
            return {'Used': used, 'Free': free, 'Total': total}
        if scene == 'dorm_food':
            food, fill = self.frozen(RewardDorm, image, cfg).dorm_food_get()
            return {'Fill': fill, **{f'Food{item.feed}': item.amount for item in food}}
        if scene == 'meow':
            cats, _, capacity = MEOWFFICER_CAPACITY.ocr(image)
            orders, _, total = MEOWFFICER.ocr(image)
            return {'Cats': cats, 'Capacity': capacity, 'Orders': orders, 'Total': total,
                    'Coins': MEOWFFICER_COINS.ocr(image)}
        if scene == 'storage':
            return {'Material': int(self.frozen(StorageUI, image, cfg)._storage_in_material())}
        if scene == 'mission':
            return {'Multi': int(self.frozen(Reward, image, cfg)._reward_get_state() == MISSION_MULTI)}
        if scene in ('meta', 'meta_done'):
            obj = self.frozen(BeaconReward, image, cfg)
            notice = obj.meta_sync_notice_appear()
            if scene == 'meta':
                self.transition(obj, SYNC_ENTER, 'check_meta_done')
            received = obj.meta_sync_receive()
            if scene == 'meta':
                obj.device.click.assert_called_once_with(SYNC_ENTER)
            return {'Notice': int(notice), 'Received': int(received)}
        if scene in ('shop_start', 'shop_pack'):
            obj = self.frozen(SupplyPack_250814, image, cfg)
            button = page_supply_pack.check_button
            selected = int(obj.match_template_color(button, offset=(20, 20)))
            if scene == 'shop_start':
                self.transition(obj, button, 'check_shop_pack')
                obj.goto_supply_pack()
                obj.device.click.assert_called_once_with(button)
                return {'Selected': selected}
            return {'Selected': selected, 'FreePack': int(obj.supply_pack_find(FREE_SUPPLY_PACK)),
                    'Oil': obj.get_oil()}
        if scene == 'tactical_done':
            obj = self.frozen(RewardTacticalClass, image, cfg)
            obj.device.click = Mock()
            handled = obj.handle_popup_confirm('TACTICAL')
            obj.device.click.assert_called_once_with(POPUP_CONFIRM)
            return {'Continue': int(handled)}
        if scene == 'reward_nav':
            obj = self.frozen(BattlePass, image, cfg)
            return {'BattlePass': int(obj.battle_pass_red_dot_appear()),
                    'Commission': int(obj.appear(REWARD_GOTO_COMMISSION_WHITE, offset=(20, 20))),
                    'Tactical': int(obj.appear(REWARD_2_WHITE, offset=(20, 20)))}

        obj = self.frozen(UI, image, cfg)
        if scene == 'beacon':
            return {'Damage': int(obj.match_template_color(META_INNER_PAGE_DAMAGE, offset=(20, 20))),
                    'Claim': int(obj.appear(BEACON_REWARD, offset=(30, 30)))}
        if scene == 'login':
            return {'Login': int(obj.match_template_color(LOGIN_CHECK, offset=(30, 30)))}
        if scene == 'exchange':
            return {'Exchange': int(obj.appear(EXCHANGE_CHECK, offset=(30, 30)))}
        if scene == 'rerun':
            return {'Rerun': int(obj.appear(RERUN_SELECT_CHECK, offset=(30, 30)))}
        if scene == 'guild_notice':
            obj.device.click = Mock()
            dismissed = obj.ui_page_main_popups()
            obj.device.click.assert_called_once_with(GUILD_POPUP_CANCEL)
            return {'Dismissed': int(dismissed)}
        if scene == 'battle_pass':
            return {'Claim': int(obj.appear(REWARD_RECEIVE_WHITE, offset=(20, 20)))}
        if scene == 'tactical':
            found = obj.appear(ADD_NEW_STUDENT, offset=(800, 20))
            self.assertLess(ADD_NEW_STUDENT.button[2], 830, 'Matched a locked slot')
            return {'Add': int(found)}
        if scene == 'reward':
            return {'Oil': int(obj.appear(OIL, offset=(20, 50))), 'Coin': int(obj.appear(COIN, offset=(25, 50))),
                    'Exp': int(obj.appear(EXP, offset=(30, 50)))}
        if scene == 'commission':
            return {'Daily': int(obj.appear(COMMISSION_DAILY)), 'Urgent': int(obj.appear(COMMISSION_URGENT))}
        if scene == 'commission_result':
            return {'Result': int(obj.appear(EXP_INFO_S_REWARD))}
        if scene == 'item':
            return {'Items': int(obj.appear(GET_ITEMS_1))}
        if scene == 'dorm_info':
            return {'Confirm': int(obj.appear(DORM_INFO, offset=(30, 30), similarity=0.75))}
        if scene == 'meow_info':
            return {'Confirm': int(obj.appear(MEOWFFICER_INFO, offset=(30, 30)))}
        self.fail('Unknown control scene ' + scene)

    def replay(self, scene, image, expected):
        if scene.startswith('page_'):
            return self.replay_page(scene, image, ScreenConfig())
        if scene.startswith('check_'):
            return self.replay_control(scene[6:], image, ScreenConfig())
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
            results.update(zip(('Box20', 'Box50', 'Box100'), obj._action_point_box[1:]))
        else:
            self.fail('Unknown sample scene ' + scene)
        for key, amount in results.items():
            if key in cfg.data['Dashboard']:
                group = cfg.data['Dashboard'][key]
                self.assertEqual(group['Value'], amount, key)
                self.assertIsInstance(group['Record'], datetime, key)
        return results

    def test_shipyard_dev_level_gate(self):
        # The template and this fixture are from different days. All six inventories are empty.
        with Image.open(LIBRARY / 'shipyard_dev_level_gate.png') as frame:
            image = np.array(frame)
        obj = self.frozen(RewardShipyard, image, ReplayConfig())
        self.assertTrue(obj._shipyard_cannot_strengthen())
        obj._shipyard_ensure_index = Mock(side_effect=AssertionError('Attempted a locked selection'))
        obj._shipyard_buy_confirm = Mock(side_effect=AssertionError('Confirmed a locked purchase'))
        obj._coin_count = 100000
        obj._shipyard_bp_rarity = 'PR'
        obj._shipyard_buy(count=10)
        self.assertNotIn('Shipyard_LastRun', vars(obj.config))
        # Simulate acquiring a print without changing the locked screen.
        obj._shipyard_get_bp_count = Mock(return_value=1)
        obj._shipyard_use(index=1)
        obj._shipyard_ensure_index.assert_not_called()
        obj._shipyard_buy_confirm.assert_not_called()
        # A FATE heading must exclude the new DEV fallback even if its text matches.
        with Image.open(LIBRARY / 'shipyard_viii_level_gate.png') as fate:
            image[116:151, 916:1034] = np.array(fate)[116:151, 916:1034]
        self.assertEqual(obj._shipyard_get_append(), 'FATE')
        self.assertFalse(obj._shipyard_cannot_strengthen())
        image[116:151, 916:1034] = 0
        # Removing the warning leaves the full yellow bar, which must not block on its own.
        image[152:175, 1160:1280] = 0
        self.assertFalse(obj._shipyard_cannot_strengthen())

    def test_shipyard_unresponsive_selector(self):
        # No level warning, but the selector never moves. A real zero must
        # never reach confirmation, even if the game changes the warning again.
        with Image.open(LIBRARY / 'shipyard_ix_after_one.png') as frame:
            image = np.array(frame)
        for action in ('buy', 'use'):
            with self.subTest(action=action):
                obj = self.frozen(RewardShipyard, image, ReplayConfig())
                obj._coin_count = 100000
                obj.device.multi_click = Mock()
                obj.device.screenshot = Mock(side_effect=[None])
                obj._shipyard_buy_confirm = Mock(side_effect=AssertionError('Confirmed zero BPs'))
                if action == 'use':
                    self.assertFalse(obj._shipyard_use(index=3))
                else:
                    obj._shipyard_buy(count=10)
                obj.device.multi_click.assert_called_once()
                self.assertEqual(obj.device.multi_click.call_args[1]['n'], 1)
                self.assertNotIn('Shipyard_LastRun', vars(obj.config))
                self.assertEqual(obj._coin_count, 100000)

    def test_shipyard_adjustment(self):
        for count, readings, clicks, remaining in [
                (0, [], [], None), (-1, [], [], None), (1, [1], [], 0),
                (10, [0, 1, 9, 9], [('plus', 1), ('plus', 9), ('plus', 1)], 1),
                (3, [0, 1, 2, 3], [('plus', 1), ('plus', 2), ('plus', 1)], 0),
                (1, [5, 1], [('minus', 4)], 0), (2, [5, 5], [('minus', 3)], None),
                (3, [1, 0], [('plus', 2)], None)]:
            with self.subTest(count=count, readings=readings):
                obj = task(RewardShipyard, None, ScreenConfig())
                obj._shipyard_get_total = Mock(side_effect=[('plus', 'minus', n) for n in readings])
                obj.device.multi_click = Mock()
                self.assertEqual(obj._shipyard_ensure_index(count), remaining)
                self.assertEqual([(args[0], kw['n']) for args, kw in obj.device.multi_click.call_args_list], clicks)
                self.assertEqual(obj._shipyard_get_total.call_count, len(readings))

    def test_shipyard_inventory_must_decrease(self):
        for stock, purchases in [([5, 5], 0), ([5, 6], 0), ([5, 0], 1), ([0], 1)]:
            with self.subTest(stock=stock):
                obj = task(RewardShipyard, None, ScreenConfig())
                obj.ui_ensure = obj.ui_goto = Mock()
                obj._shipyard_get_coin = Mock(return_value=50000)
                obj.shipyard_set_focus = obj._shipyard_buy_enter = Mock(return_value=True)
                obj._shipyard_cannot_strengthen = Mock(return_value=False)
                obj._shipyard_get_bp_count = Mock(side_effect=stock)
                obj._shipyard_ensure_index = Mock(return_value=0)
                obj._shipyard_buy_confirm = Mock()
                obj._shipyard_buy = Mock()
                self.assertTrue(obj.shipyard_run(series=1, index=1, count=2))
                self.assertEqual(obj._shipyard_buy_confirm.call_count, len(stock) - 1)
                self.assertEqual(obj._shipyard_buy.call_count, purchases)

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
        required = set(REGIONS)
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
