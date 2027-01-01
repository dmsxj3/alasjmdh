"""Offline replay with the real ALAS button templates and a simulated material inventory."""
import json
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'campaign'))
from _offline_env import prepare_standalone

prepare_standalone(real_ocr=True)
from alas import AzurLaneAutoScript
from module.base.utils import load_image
from module.config.config import AzurLaneConfig, Function
from module.config.config_generated import GeneratedConfig
from module.shop.assets import AMOUNT_MINUS, AMOUNT_PLUS
from module.storage import box_disassemble as box
from module.storage.assets import MATERIAL_CHECK, MATERIAL_STABLE_CHECK
from module.submodule.utils import get_available_func

TASK = 'EquipmentBoxDisassemble'
SAMPLES = Path(__file__).parent / 'game_samples'


def read(path):
    return json.loads(Path(path).read_bytes())


class TestEquipmentBoxes(unittest.TestCase):
    def setUp(self):
        self.tool = object.__new__(box.EquipmentBoxDisassemble)
        self.tool.config = GeneratedConfig()
        self.tool.interval_timer = {}
        self.tool.ui_goto_storage = Mock()
        self.tool._wait_until_storage_stable = Mock()
        self.tool.wait_until_stable = Mock()
        self.tool.device = Mock()
        self.tool.device.click.side_effect = self.click
        self.tool.device.multi_click.side_effect = self.multi_click
        self.tool.device.screenshot.side_effect = self.screenshot
        self.pages = [[]]
        self.index = 0
        self.opened = []
        self.starts = []
        self.names = []
        self.labels = load_image(SAMPLES / 'counts-5.png')
        self.blank = self.full = self.single = False
        self.preview_error = 0
        self.moves = 0
        self.scroll = self.replace(box, 'MATERIAL_SCROLL')
        self.scroll.appear.side_effect = lambda main: len(self.pages) > 1
        self.scroll.at_top.side_effect = lambda main: self.index == 0
        self.tool._previous_material_page = lambda: self.show_page(self.index - 1)
        self.scroll.set_bottom.side_effect = lambda main: self.show_page(len(self.pages) - 1)
        self.replace(box.Digit, 'ocr', autospec=True, side_effect=self.ocr)
        self.log = self.replace(box, 'logger')

    def replace(self, obj, name, **kwargs):
        p = patch.object(obj, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def configure(self, tier, mode='all', amount=100, keep=100):
        for key, value in [('Mode', mode), ('Amount', amount), ('Keep', keep)]:
            setattr(self.tool.config, f'EquipmentBoxT{tier}_{key}', value)

    def show(self, *buttons):
        self.image = np.zeros((720, 1280, 3), dtype=np.uint8)
        for b in buttons:
            x, y, right, bottom = b.area
            self.image[y:bottom, x:right] = load_image(b.file, b.area)
        self.tool.device.image = self.image

    def icon(self, tier, x, y):
        template = self.tool._storage_box_template(tier).image
        h, w = template.shape
        self.image[y:y + h, x:x + w] = template[:, :, None]

    def show_page(self, index):
        self.index = index
        self.show(MATERIAL_CHECK)
        for i, (tier, _) in enumerate(self.pages[index]):
            x = 177 + 159 * i
            self.icon(tier, x, 153)
            faction = self.names[index][i] if self.names else i
            source = (177, 336, 494, 653)[faction % 4]
            self.image[228:252, x-24:x+45] = self.labels[583:607, source-24:source+45]

    def screenshot(self):
        self.moves += 1
        if self.moves > 120:
            self.fail(f'Unexpected screen loop: {self.tool.device.click.call_args_list[-4:]}')

    def ocr(self, reader, image):
        reader.first_result_valid = True
        if isinstance(reader, box.AmountOcr):
            values = [self.pages[self.index][(x - 217) // 159][1] for x, _, _, _ in reader.buttons]
            return values if len(values) > 1 else values[0]
        if reader is box.BOX_STOCK:
            return self.stock
        if reader is box.BOX_REMAIN:
            reader.first_result_valid = not self.blank
            return self.stock - self.amount + self.preview_error
        self.assertEqual(reader.buttons, [box.BOX_AMOUNT_OCR.area])
        return self.amount

    def multi_click(self, button, n, interval):
        self.assertIn(button, (AMOUNT_PLUS, AMOUNT_MINUS))
        self.amount += n if button == AMOUNT_PLUS else -n

    def click(self, button):
        if button.name.startswith('TEMPLATE_BOX_T'):
            self.slot = (button.area[0] - 177) // 159
            self.tier, self.stock = self.pages[self.index][self.slot]
            self.show(box.BOX_USE)
            if self.tier == 3:
                x, y, right, bottom = box.BOX_USE.area
                self.image[y:bottom, x - 146:right - 146] = self.image[y:bottom, x:right]
                self.image[y:bottom, x:right] = 0
            self.icon(self.tier, 408, 328)
        elif button == box.BOX_USE:
            self.assertEqual(button.button[0], 604 if self.tier == 3 else 750)
            self.starts.append((self.tier, self.stock))
            self.reward = False
            self.amount = 1
            if self.full:
                self.show(box.EQUIPMENT_FULL)
            elif self.single:
                self.show(box.GET_ITEMS_1)
            else:
                self.show(box.BOX_AMOUNT_CONFIRM, box.AMOUNT_MAX, AMOUNT_PLUS, AMOUNT_MINUS)
        elif button == box.AMOUNT_MAX:
            self.amount = min(self.stock, 100)
        elif button == box.BOX_AMOUNT_CONFIRM:
            self.show(box.GET_ITEMS_1)
        elif button == box.MATERIAL_ENTER:
            if self.full or self.reward:
                self.show_page(self.index)
            else:
                self.tool.device.image = load_image(SAMPLES / 't2-selected.png')
        elif button == box.EQUIP_CONFIRM:
            self.show(box.EQUIP_CONFIRM_2)
        elif button == box.EQUIP_CONFIRM_2:
            self.opened.append((self.tier, self.amount))
            page = self.pages[self.index]
            if self.amount == self.stock:
                page.pop(self.slot)
                if self.names:
                    self.names[self.index].pop(self.slot)
            else:
                page[self.slot] = (self.tier, self.stock - self.amount)
            self.reward = True
            self.show(box.GET_ITEMS_2)
        elif button in (box.BOX_CLOSE, box.BOX_CANCEL):
            self.show_page(self.index)
        else:
            self.fail(f'Unexpected click: {button}')

    def run_tool(self, *pages):
        self.pages = list(pages)
        self.names = [list(range(len(page))) for page in pages]
        self.show_page(0)
        self.tool.run()

    def test_default_and_invalid_config_do_not_open_storage(self):
        self.tool.run()
        self.configure(1)
        for amount, keep in [(0, 100), (1.5, 0), (1, -1), (None, 1), (1, 'bad')]:
            self.configure(2, 'fixed', amount, keep)
            self.tool.run()
        self.tool.ui_goto_storage.assert_not_called()

    def replay_result(self, frames):
        # Real CN dialog regions, including repeated screenshots before a click takes effect.
        def replay(skip_first):
            self.show(box.BOX_AMOUNT_CONFIRM)
            yield self.image
            for name in frames:
                self.tool.device.image = load_image(SAMPLES / (name + '.png'))
                yield self.tool.device.image
            self.show(MATERIAL_CHECK)
            yield self.image

        self.tool.loop = replay
        self.tool._set_box_amount = Mock(return_value=True)
        self.tool.device.click.side_effect = None
        self.assertTrue(self.tool._open_batch(104, 1))
        return [c[0][0].name for c in self.tool.device.click.call_args_list]

    def test_select_all_then_elite_warning(self):
        clicks = self.replay_result(['t3-inspection', 't3-inspection', 't3-selected', 't3-selected',
                                     't3-confirm', 't3-confirm', 't3-salvage'])
        self.assertEqual(clicks, ['BOX_USE', 'BOX_AMOUNT_CONFIRM', 'BOX_SELECT_ALL',
                                  'EQUIP_CONFIRM', 'SR_SSR_CONFIRM', 'EQUIP_CONFIRM_2'])

    def test_already_selected_elite_is_not_toggled(self):
        clicks = self.replay_result(['t3-selected', 't3-confirm', 't3-salvage'])
        self.assertEqual(clicks, ['BOX_USE', 'BOX_AMOUNT_CONFIRM', 'EQUIP_CONFIRM',
                                  'SR_SSR_CONFIRM', 'EQUIP_CONFIRM_2'])

    def test_multi_row_elite_popup_is_not_the_material_preview(self):
        clicks = self.replay_result(['t3-selected', 't3-100-confirm', 't3-100-confirm', 't3-100-salvage'])
        self.assertEqual(clicks, ['BOX_USE', 'BOX_AMOUNT_CONFIRM', 'EQUIP_CONFIRM',
                                  'SR_SSR_CONFIRM', 'EQUIP_CONFIRM_2'])

    def test_normal_selection_skips_elite_warning(self):
        clicks = self.replay_result(['t2-selected', 't3-salvage'])
        self.assertEqual(clicks, ['BOX_USE', 'BOX_AMOUNT_CONFIRM', 'EQUIP_CONFIRM', 'EQUIP_CONFIRM_2'])

    def test_elite_warning_needs_current_batch_selection(self):
        clicks = self.replay_result(['t3-confirm', 't2-selected', 't3-salvage'])
        self.assertNotIn('SR_SSR_CONFIRM', clicks)

    def test_fixed_per_faction_largest_first(self):
        self.configure(1, 'fixed', 100)
        self.run_tool([(1, 200), (1, 199), (1, 500), (1, 216)])
        self.assertEqual(self.starts, [(1, 500), (1, 216), (1, 200)])
        self.assertEqual(self.pages, [[(1, 100), (1, 199), (1, 400), (1, 116)]])
        self.assertEqual(self.tool.opened, {1: 300})

    def test_total_per_tier_uses_only_largest_when_sufficient(self):
        for tier, amount in enumerate((6, 5, 7), 1):
            self.configure(tier, 'total', amount)
        self.run_tool(*[[(tier, n) for n in (300, 210, 400, 200)] for tier in (3, 2, 1)])
        self.assertEqual(self.starts, [(1, 400), (2, 400), (3, 400)])
        self.assertEqual(self.opened, [(1, 6), (2, 5), (3, 7)])
        self.log.attr.assert_any_call('Total opened', 18)

    def test_total_across_pages_and_batches_uses_remaining(self):
        self.configure(1, 'total', 125)
        self.pages = [[(1, 130)], [(1, 205)]]
        self.names = [[0], [1]]
        self.show_page(0)
        self.tool.run()
        self.assertEqual(self.opened, [(1, 100), (1, 5), (1, 20)])
        self.assertEqual(self.pages, [[(1, 110)], [(1, 100)]])

    def test_total_respects_each_reserve_and_reports_shortfall(self):
        self.configure(2, 'total', 8)
        self.run_tool([(2, 103), (2, 101), (2, 100), (2, 90)])
        self.assertEqual(self.opened, [(2, 3), (2, 1)])
        self.log.attr.assert_any_call('T2 total opened', '4/8')

    def test_total_and_per_faction_are_independent(self):
        self.configure(1, 'fixed', 5)
        self.configure(2, 'total', 5)
        self.configure(3, 'all', keep=100)
        self.run_tool([(1, 300), (1, 150), (2, 300), (2, 150), (3, 103)])
        self.assertEqual(self.tool.opened, {1: 10, 2: 5, 3: 3})

    def test_invalid_total_does_not_open_storage(self):
        for amount in (None, -1, 0, 1.2, True):
            self.configure(1, 'total', amount)
            self.tool.run()
        self.tool.ui_goto_storage.assert_not_called()

    def test_equal_counts_are_distinct_and_do_not_repeat(self):
        self.configure(2, 'fixed', 25)
        self.run_tool([(2, 175), (2, 175), (2, 150), (2, 124)])
        self.assertEqual(self.pages, [[(2, 150), (2, 150), (2, 125), (2, 124)]])
        self.assertEqual(self.tool.opened, {2: 75})

    def test_every_amount_from_one_through_one_hundred(self):
        for n in range(1, 101):
            with self.subTest(amount=n):
                self.stock, self.amount = 500, 1
                self.show(box.BOX_AMOUNT_CONFIRM, box.AMOUNT_MAX, AMOUNT_PLUS, AMOUNT_MINUS)
                self.assertTrue(self.tool._set_box_amount(self.stock, n))
                self.assertEqual(self.amount, n)

    def test_requested_amount_with_four_factions(self):
        for n in (1, 5, 25, 30, 100):
            with self.subTest(amount=n):
                self.moves = 0
                self.configure(2, 'fixed', n)
                self.run_tool([(2, 600), (2, 300), (2, 400), (2, 500)])
                self.assertEqual(self.tool.opened, {2: 4 * n})
                self.assertEqual(self.pages[0], [(2, s - n) for s in (600, 300, 400, 500)])

    def test_max_then_partial_and_summary(self):
        self.configure(2, 'fixed', 350)
        self.run_tool([(2, 500)])
        self.assertEqual(self.opened, [(2, 100)] * 3 + [(2, 50)])
        self.assertEqual(self.tool.device.multi_click.call_count, 1)
        self.log.attr.assert_any_call('Total opened', 350)
        self.log.attr.assert_any_call('Completed batches', 4)

    def test_keep_per_faction_and_skip_gold(self):
        self.configure(3)
        self.run_tool([(3, 91), (3, 26), (3, 104), (3, 78), (4, 300)])
        self.assertEqual(self.opened, [(3, 4)])
        self.assertEqual(self.pages[0][2:], [(3, 100), (3, 78), (4, 300)])

    def test_pages_and_independent_targets(self):
        self.configure(1, 'fixed', 8)
        self.configure(2, 'fixed', 12)
        self.pages = [[(1, 209), (2, 102)], [], [(1, 109), (2, 120)]]
        self.names = [[2, 3], [], [0, 1]]
        self.show_page(0)
        self.tool.run()
        self.assertEqual(self.starts, [(1, 209), (1, 109), (2, 120)])
        self.assertEqual(self.tool.opened, {1: 16, 2: 12})

    def test_overlapping_pages_do_not_count_the_same_faction_twice(self):
        self.pages = [[(2, 215), (2, 520)], [(2, 520), (2, 422)]]
        self.names = [[0, 1], [1, 2]]
        self.show_page(0)
        self.assertEqual(sorted(n for _, n in self.tool._scan_boxes({2: ('total', 100, 100)})[2]), [215, 422, 520])

    def test_three_tiers_each_process_four_stacks_once(self):
        for tier in (1, 2, 3):
            self.configure(tier, 'fixed', 100)
        self.run_tool(*[[(tier, n) for n in (300, 210, 400, 200)] for tier in (3, 2, 1)])
        self.assertEqual(self.starts, [(tier, n) for tier in (1, 2, 3) for n in (400, 300, 210, 200)])
        self.assertEqual(self.tool.opened, {1: 400, 2: 400, 3: 400})
        self.assertEqual(self.tool.batches, 12)

    def test_all_mode_ignores_fixed_limit(self):
        self.configure(2, 'all', 1, 0)
        self.run_tool([(2, 102), (2, 3), (4, 99)])
        self.assertEqual(self.opened, [(2, 100), (2, 2), (2, 3)])
        self.assertEqual(self.pages, [[(4, 99)]])

    def test_blank_remaining_does_not_mean_zero(self):
        self.configure(1, 'all', keep=0)
        self.blank = True
        self.run_tool([(1, 10)])
        self.assertFalse(self.opened)
        self.tool.device.click.assert_called_with(box.BOX_CANCEL)

    def test_max_unchanged_can_recover_once(self):
        self.configure(2, 'fixed', 100)
        for missed in (1, 2):
            with self.subTest(missed=missed):
                self.tool.device.click.reset_mock()
                taps = []

                def click(button):
                    if button == box.AMOUNT_MAX:
                        taps.append(button)
                        if len(taps) <= missed:
                            return
                    self.click(button)

                self.tool.device.click.side_effect = click
                self.run_tool([(2, 25999)])
                self.assertEqual(len(taps), 2)
                buttons = [c[0][0] for c in self.tool.device.click.call_args_list]
                self.assertEqual(buttons.count(box.BOX_AMOUNT_CONFIRM), int(missed == 1))
                self.assertEqual(buttons.count(box.BOX_CANCEL), int(missed == 2))
                self.assertEqual(self.tool.opened[2], 100 if missed == 1 else 0)

    def test_wrong_preview_or_excess_selection_cancels(self):
        self.configure(2, 'fixed', 3)
        self.preview_error = -1
        self.run_tool([(2, 200)])
        self.preview_error = 0
        self.tool._handle_use_box_amount = Mock(return_value=4)
        self.run_tool([(2, 200)])
        self.assertFalse(self.opened)
        self.assertEqual(self.tool.opened, {2: 0})
        self.assertNotIn(box.BOX_AMOUNT_CONFIRM, [c[0][0] for c in self.tool.device.click.call_args_list])

    def test_storage_full_never_uses_inventory(self):
        self.configure(1)
        self.configure(2)
        self.full = True
        self.run_tool([(1, 110), (2, 110)])
        self.assertFalse(self.opened)
        self.assertEqual(self.tool.batches, 0)
        self.tool.device.click.assert_called_with(box.MATERIAL_ENTER)

    def test_single_box_both_possible_screens(self):
        self.configure(3, 'all', keep=0)
        for self.single in (False, True):
            self.run_tool([(3, 1)])
            self.assertEqual(self.tool.opened, {3: 1})
        self.assertEqual(self.opened, [(3, 1), (3, 1)])

    def test_wrong_tier_on_detail_cannot_open(self):
        self.configure(3)
        self.tool.image_crop = Mock(return_value=np.zeros((135, 135, 3), dtype=np.uint8))
        self.run_tool([(3, 200)])
        self.assertFalse(self.opened)
        self.tool.device.click.assert_called_with(box.BOX_CLOSE)

    def test_real_t5_and_clipped_label_do_not_match(self):
        self.image = load_image(MATERIAL_STABLE_CHECK.file)
        self.tool.device.image = self.image
        self.icon(2, 177, 580)
        for rarity in (1, 2, 3):
            self.assertEqual(list(self.tool._boxes_in_page(rarity)), [])

    def test_detail_protects_reserve_if_list_overreads(self):
        self.configure(3)
        self.replace(box.AmountOcr, 'ocr', return_value=190)
        self.run_tool([(3, 90)])
        self.assertFalse(self.opened)
        self.tool.device.click.assert_called_with(box.BOX_CLOSE)

    def test_process_dispatch_binds_config_and_finishes(self):
        with patch('module.webui.fake_pil_module.import_fake_pil_module'):
            from module.webui import process_manager as pm
        config = read('config/template.json')
        config[TASK]['EquipmentBoxT2'].update(Mode='fixed', Amount=2)
        self.pages = [[(2, 105)]]
        self.show_page(0)
        self.replace(AzurLaneConfig, 'read_file', return_value=config)
        write = self.replace(AzurLaneConfig, 'write_file')
        self.replace(AzurLaneAutoScript, 'device', new=self.tool.device)
        self.replace(box.EquipmentBoxDisassemble, 'early_ocr_import')
        self.replace(box.EquipmentBoxDisassemble, 'ui_goto_storage')
        self.replace(box.EquipmentBoxDisassemble, '_wait_until_storage_stable')
        self.replace(pm, 'set_file_logger')
        self.replace(pm, 'set_func_logger')
        self.replace(pm, 'remove_fake_pil_module')
        log = self.replace(pm, 'logger')
        pm.ProcessManager.run_process('boxes_test', TASK, Mock())
        log.exception.assert_not_called()
        log.info.assert_called_with('[boxes_test] exited. Reason: Finish\n')
        write.assert_not_called()
        self.assertEqual(self.opened, [(2, 2)])


class TestBoxScreenshots(unittest.TestCase):
    def test_max_unchanged_real_preview(self):
        tool = object.__new__(box.EquipmentBoxDisassemble)
        tool.device = Mock()
        tool.interval_timer = {}
        tool.device.image = load_image(SAMPLES / 'max-unchanged.png')
        tool.wait_until_stable = Mock()
        self.assertEqual(box.BOX_AMOUNT.ocr(tool.device.image), 1)
        self.assertEqual(box.BOX_REMAIN.ocr(tool.device.image), 25998)
        self.assertFalse(tool._set_box_amount(25999, 100))
        self.assertEqual(tool.device.click.call_args_list, [call(box.AMOUNT_MAX)] * 2)
        tool.device.click.reset_mock()
        self.assertFalse(tool._set_box_amount(25100, 100))
        tool.device.click.assert_called_once_with(box.AMOUNT_MAX)

    def test_short_scroll_thumb_cannot_jump_a_box_row(self):
        tool = object.__new__(box.EquipmentBoxDisassemble)
        tool.device = Mock()
        tool._wait_until_storage_stable = Mock()
        for moved in (True, False):
            with self.subTest(moved=moved):
                tool.device.reset_mock()
                tool.device.image = load_image(SAMPLES / 'scroll-before.png')
                def screenshot():
                    if moved:
                        tool.device.image = load_image(SAMPLES / 'scroll-after.png')
                tool.device.screenshot.side_effect = screenshot
                tool._previous_material_page()
                start, end = tool.device.swipe.call_args[0]
                self.assertEqual(start[0], end[0])
                self.assertTrue(1257 <= start[0] <= 1263)
                self.assertTrue(474 <= start[1] <= 482)
                self.assertEqual(start[1] - end[1], 41)
                if moved:
                    tool.device.click_record_remove.assert_called_once_with(box.MATERIAL_SCROLL.name)
                else:
                    tool.device.click_record_remove.assert_not_called()

    def test_quantities(self):
        self.assertEqual(box.BOX_STOCK.ocr(load_image(SAMPLES / 'stock-5.png')), 31086)
        for digits, remaining in [(1, 3), (4, 2073), (5, 30986)]:
            image = load_image(SAMPLES / f'remain-{digits}.png')
            self.assertEqual(box.BOX_AMOUNT.ocr(image), 100)
            self.assertEqual(box.BOX_REMAIN.ocr(image), remaining)

    def test_real_counts_and_faction_labels(self):
        tool = object.__new__(box.EquipmentBoxDisassemble)
        tool.device = Mock()
        labels = []
        for file, tier, expected in [
            ('counts-5', 1, [31086, 31684, 31534, 31880]),
            ('counts-4', 1, [2173, 2181, 2199, 2267]),
            ('counts-2', 2, [25921, 26116, 25999]),
            ('counts-5', 2, [25928]),
            ('counts-purple', 3, [91, 26, 103, 78]),
        ]:
            tool.device.image = load_image(SAMPLES / (file + '.png'))
            boxes = sorted(tool._boxes_in_page(tier), key=lambda pair: pair[0].area[0])
            self.assertEqual(len(boxes), len(expected), file)
            self.assertEqual(tool._box_counts(boxes), expected)
            if not labels:
                labels = [label for _, label in boxes]
            for i, (_, label) in enumerate(boxes):
                matches = [j for j, old in enumerate(labels) if tool._same_faction(label, old)]
                self.assertEqual(matches, [3 if len(boxes) == 1 else i], file)


class TestBoxConfig(unittest.TestCase):
    def test_research_e_keeps_its_own_disassembly_path(self):
        from module.research.research import RewardResearch, page_research
        self.assertIs(RewardResearch.storage_disassemble_equipment, box.StorageHandler.storage_disassemble_equipment)
        research = Mock()
        project = Mock(genre='E', equipment_amount=15)
        RewardResearch.research_project_start_with_requirements(research, project)
        self.assertEqual(research.method_calls, [
            call.research_project_start(project, add_queue=False),
            call.storage_disassemble_equipment(amount=15),
            call.ui_ensure(page_research),
            call.research_project_list_init(),
            call.research_project_start(project, add_queue=True),
        ])

    def test_manual_only_and_translations(self):
        self.assertIn(TASK, get_available_func())
        menu = read('module/config/argument/menu.json')['Tool']
        self.assertEqual(menu['page'], 'tool')
        self.assertIn(TASK, menu['tasks'])
        template = read('config/template.json')[TASK]
        self.assertFalse(Function(template).enable)
        args = read('module/config/argument/args.json')[TASK]
        groups = ['EquipmentBoxT1', 'EquipmentBoxT2', 'EquipmentBoxT3']
        self.assertEqual(list(args), groups + ['Storage'])
        for group in groups:
            self.assertEqual(template[group], dict(Mode='skip', Amount=100, Keep=100))
            self.assertEqual(args[group]['Mode']['option'], ['skip', 'fixed', 'total', 'all'])
            for name, value in template[group].items():
                self.assertEqual(getattr(GeneratedConfig, group + '_' + name), value)
                self.assertEqual(args[group][name]['value'], value)
        for lang in ('zh-CN', 'zh-TW', 'en-US', 'ja-JP'):
            text = read(f'module/config/i18n/{lang}.json')
            self.assertNotIn(TASK, text['Task'][TASK]['name'])
            for group in groups:
                self.assertNotIn(group + '.', str(text[group]))
                for mode in ('skip', 'fixed', 'total', 'all'):
                    self.assertNotEqual(text[group]['Mode'][mode], mode)

    def test_tool_page_start_stop(self):
        from pywebio import session
        from pywebio.session.threadbased import ThreadBasedSession
        with patch('module.webui.fake_pil_module.import_fake_pil_module'):
            from module.webui import app
        web = ThreadBasedSession(None, {})
        web.register_thread(threading.current_thread())
        self.addCleanup(web.close, nonblock=True)
        gui = object.__new__(app.AlasGUI)
        gui.alive, gui.scope = True, {}
        gui.alas_name, gui.alas_mod = 'boxes_test', 'alas'
        gui.ALAS_MENU = read('module/config/argument/menu.json')
        gui.ALAS_ARGS = read('module/config/argument/args.json')
        gui.alas_overview = Mock()
        gui.alas_config = Mock()
        gui.alas_config.read_file.return_value = read('config/template.json')
        with patch.object(session, '_active_session_cls', [ThreadBasedSession]), \
                patch.object(app, 't', lambda key, *a: key), patch.object(app.RichLog, 'get_width', return_value=80):
            for gui.is_mobile in (False, True):
                gui.alas = Mock(alive=False)
                gui.task_handler = Mock()
                gui.alas_set_menu()
                tools = next(c['spec']['data']['contents'] for c in web.get_task_commands()
                             if c.get('spec', {}).get('data', {}).get('title') == 'Menu.Tool.name')
                button = next(b for b in tools if b['buttons'][0]['label'] == f'Task.{TASK}.name')
                web.callbacks[button['callback_id']][0](0)
                page = str(web.get_task_commands())
                for tier in (1, 2, 3):
                    for field in ('Mode', 'Amount', 'Keep'):
                        self.assertIn(f'{TASK}_EquipmentBoxT{tier}_{field}', page)
                gui.alas.start.assert_not_called()
                switch = gui.task_handler.add.call_args_list[0][0][0]
                next(switch)
                for gui.alas.alive, action in [(False, 'Start'), (True, 'Stop')]:
                    next(switch)
                    commands = web.get_task_commands()
                    self.assertIn('Gui.Button.' + action, str(commands))
                    web.callbacks[list(web.callbacks)[-1]][0](0)
                gui.alas.start.assert_called_once_with(TASK)
                gui.alas.stop.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
