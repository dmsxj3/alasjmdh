import cv2

from module.base.button import Button
from module.base.utils import area_offset, extract_white_letters, rgb2gray
from module.combat.assets import GET_ITEMS_1, GET_ITEMS_2
from module.logger import logger
from module.ocr.ocr import Digit
from module.retire.assets import EQUIP_CONFIRM, EQUIP_CONFIRM_2, SR_SSR_CONFIRM
from module.shop.assets import AMOUNT_MAX
from module.statistics.item import AmountOcr
from module.storage.assets import BOX_AMOUNT_CONFIRM, BOX_AMOUNT_OCR, BOX_USE, EQUIPMENT_FULL, MATERIAL_ENTER
from module.storage.storage import MATERIAL_SCROLL, StorageFull, StorageHandler

BOX_STOCK = Digit((443, 403, 530, 434), letter=(255, 226, 59), name='BoxStock')
BOX_REMAIN = Digit((414, 228, 481, 253), letter=(255, 226, 59), name='BoxRemain')
BOX_AMOUNT = Digit(BOX_AMOUNT_OCR, letter=(239, 239, 239))
BOX_CANCEL = Button(area=(), color=(), button=(405, 616, 474, 645), name='BOX_CANCEL')
BOX_CLOSE = Button(area=(), color=(), button=(878, 185, 911, 212), name='BOX_CLOSE')
BOX_SELECT_ALL = Button(area=(171, 595, 184, 608), color=(64, 72, 90), button=(171, 595, 184, 608),
                        name='BOX_SELECT_ALL')
BOX_LIMIT = 100


class EquipmentBoxDisassemble(StorageHandler):
    """Manual tool. Only disassemble the equipment offered by the box result dialog."""

    def _boxes_in_page(self, rarity):
        template = self._storage_box_template(rarity)
        boxes = template.match_multi(rgb2gray(self.device.image), similarity=0.9)
        for button in boxes:
            x, y = button.area[:2]
            if y < 55 or y + 99 > 638:
                continue
            # The name under the icon distinguishes factions even when two stacks have the same count.
            label = self.image_crop(area_offset((-24, 75, 45, 99), (x, y)))
            yield button, extract_white_letters(label)

    @staticmethod
    def _same_faction(label, other):
        # Allow for small shifts of the Tech template relative to the text.
        return cv2.matchTemplate(label, other[3:-3, 3:-3], cv2.TM_CCOEFF_NORMED).max() > 0.78

    def _box_counts(self, boxes):
        areas = []
        for button, _ in boxes:
            origin = button.area[:2]
            # The bright box edge resembles a leading 1 on shorter counts.
            fifth = area_offset((30, 49, 37, 55), origin)
            left = 22 if self.image_color_count(fifth, color=(255, 255, 255), count=7) else 40
            areas.append(area_offset((left, 43, 91, 69), origin))
        counts = AmountOcr(areas, threshold=96, name='BoxCounts').ocr(self.device.image)
        return [counts] if len(areas) == 1 else counts

    def _box_detail(self):
        # The Use button moves to the center when Combine is unavailable.
        return self.appear(BOX_USE, offset=(-330, -20, 20, 20))

    def _set_box_amount(self, stock, amount):
        if amount == min(stock, BOX_LIMIT) and amount > 1 and self.appear_then_click(AMOUNT_MAX, offset=(40, 50)):
            self.wait_until_stable(BOX_AMOUNT_OCR, skip_first_screenshot=False)
            actual = BOX_AMOUNT.ocr(self.device.image)
            # The first MAX tap can land during the dialog animation, leaving the default of one.
            if actual == 1 and BOX_REMAIN.ocr(self.device.image) == stock - 1 \
                    and self.match_template_color(BOX_AMOUNT_CONFIRM, offset=(20, 20)) \
                    and self.appear_then_click(AMOUNT_MAX, offset=(40, 50)):
                self.wait_until_stable(BOX_AMOUNT_OCR, skip_first_screenshot=False)
                actual = BOX_AMOUNT.ocr(self.device.image)
        else:
            actual = self._handle_use_box_amount(amount)

        # In this dialog "Owned" is the balance AFTER the proposed opening.
        remain = BOX_REMAIN.ocr(self.device.image)
        if actual == amount and BOX_REMAIN.first_result_valid and remain == stock - amount:
            return True
        logger.warning(f'Box amount mismatch: stock={stock}, requested={amount}, selected={actual}, left={remain}')
        return False

    def _open_batch(self, stock, amount):
        """From box detail back to Materials. Never enter the equipment inventory."""
        self.interval_clear([GET_ITEMS_1, GET_ITEMS_2, BOX_SELECT_ALL, EQUIP_CONFIRM, SR_SSR_CONFIRM, EQUIP_CONFIRM_2])
        self.device.click(BOX_USE)
        submitted = False
        selection_sent = False
        confirmed = False
        for _ in self.loop(skip_first=False):
            if self.appear(EQUIPMENT_FULL, offset=(20, 20)):
                self.ui_click(MATERIAL_ENTER, check_button=self._storage_in_material, appear_button=EQUIPMENT_FULL,
                              retry_wait=3, skip_first_screenshot=True)
                raise StorageFull

            if not submitted and self.match_template_color(BOX_AMOUNT_CONFIRM, offset=(20, 20)):
                if not self._set_box_amount(stock, amount):
                    self.device.click(BOX_CANCEL)
                    return False
                self.device.click(BOX_AMOUNT_CONFIRM)
                submitted = True
                continue

            # A single remaining box may go straight to the result screen.
            if not submitted and stock != 1:
                continue
            if self.appear(GET_ITEMS_1, offset=(5, 5), interval=5) or \
                    self.appear(GET_ITEMS_2, offset=(5, 5), interval=5):
                self.device.click(MATERIAL_ENTER)
                continue
            if self.match_template_color(EQUIP_CONFIRM, offset=(20, 20), interval=5):
                # Elite gear can be unselected. Only tap the empty diamond, then verify its white center.
                if not self.image_color_count(BOX_SELECT_ALL, color=(255, 255, 255), count=30):
                    self.appear_then_click(BOX_SELECT_ALL, interval=5)
                    self.interval_clear(EQUIP_CONFIRM)
                    continue
                self.device.click(EQUIP_CONFIRM)
                selection_sent = True
                continue
            # CN: elite warning at y=488 or 533 (multiple rows), materials at y=554.
            if selection_sent and not confirmed and self.appear_then_click(
                    SR_SSR_CONFIRM, offset=(10, 60), interval=5):
                continue
            if self.appear_then_click(EQUIP_CONFIRM_2, offset=(20, 10), interval=5):
                self.interval_clear([GET_ITEMS_1, GET_ITEMS_2])
                confirmed = True
                continue
            if confirmed and self._storage_in_material() and not self.appear(EQUIP_CONFIRM_2, offset=(20, 20)):
                return True

    def _previous_material_page(self):
        # Varying the drag start independently of the end can skip an entire row on a short thumb.
        scroll = MATERIAL_SCROLL
        before = scroll.cal_position(main=self)
        left, y, right, _ = scroll.position_to_screen(before, random_range=(0, 0))
        x = (left + right) // 2
        distance = round(scroll.length * 0.6)
        self.device.swipe((x, y), (x, y - distance), name=scroll.name)
        self.device.screenshot()
        self._wait_until_storage_stable()
        # Only a verified advance counts as progress. Repeated swipes on a stuck page still trip ALAS.
        if scroll.appear(main=self) and before - scroll.cal_position(main=self) > scroll.drag_threshold:
            self.device.click_record_remove(scroll.name)

    def _material_pages(self):
        if MATERIAL_SCROLL.appear(main=self) and MATERIAL_SCROLL.set_bottom(main=self):
            self._wait_until_storage_stable()
        while 1:
            yield
            if not MATERIAL_SCROLL.appear(main=self) or MATERIAL_SCROLL.at_top(main=self):
                return
            self._previous_material_page()

    def _scan_boxes(self, tasks):
        stacks = {tier: [] for tier in tasks}
        self._wait_until_storage_stable()
        for _ in self._material_pages():
            for tier, seen in stacks.items():
                if len(seen) >= 4:
                    continue
                boxes = [(b, label) for b, label in self._boxes_in_page(tier)
                         if not any(self._same_faction(label, old) for old, _ in seen)]
                if not boxes:
                    continue
                for (_, label), count in zip(boxes, self._box_counts(boxes)):
                    if count > 0:
                        seen.append((label, count))
                        if len(seen) == 4:
                            break
            if all(len(seen) == 4 for seen in stacks.values()):
                break
        return stacks

    def _find_box(self, tier, label):
        # A consumed stack can move every subsequent box. Never reuse coordinates across openings.
        for button, current in self._boxes_in_page(tier):
            if self._same_faction(current, label):
                return button
        for _ in self._material_pages():
            for button, current in self._boxes_in_page(tier):
                if self._same_faction(current, label):
                    return button

    def _process_stack(self, tier, label, stock, amount):
        remaining = amount
        while remaining:
            button = self._find_box(tier, label)
            if not button:
                logger.warning(f'T{tier} box no longer visible, skipping remaining {remaining}')
                return
            self.ui_click(button, check_button=self._box_detail, appear_button=self._storage_in_material,
                          skip_first_screenshot=True)
            icon = rgb2gray(self.image_crop((373, 268, 508, 403)))
            actual = BOX_STOCK.ocr(self.device.image)
            if actual != stock or not self._storage_box_template(tier).match(icon, similarity=0.9):
                logger.warning(f'T{tier} box mismatch: expected stock={stock}, actual={actual}')
                self.ui_click(BOX_CLOSE, check_button=self._storage_in_material, appear_button=self._box_detail,
                              skip_first_screenshot=True)
                return
            batch = min(remaining, BOX_LIMIT)
            logger.info(f'T{tier} stock={stock}, opening={batch}, left={stock - batch}')
            if not self._open_batch(stock, batch):
                return False
            self.opened[tier] += batch
            self.batches += 1
            remaining -= batch
            stock -= batch
            logger.attr(f'T{tier} stack opened', f'{amount - remaining}/{amount}')
            self._wait_until_storage_stable()
        return True

    def _process_boxes(self, tasks):
        for tier, stacks in self._scan_boxes(tasks).items():
            mode, target, keep = tasks[tier]
            stacks.sort(key=lambda item: item[1], reverse=True)
            logger.attr(f'T{tier} stacks', [stock for _, stock in stacks])
            for label, stock in stacks:
                available = stock - keep
                if mode == 'total':
                    remaining = target - self.opened[tier]
                    if remaining <= 0:
                        break
                    amount = min(available, remaining)
                else:
                    amount = available if mode == 'all' else target
                if amount <= 0 or available < amount:
                    logger.info(f'Skip T{tier} stock={stock}, keep={keep}, target={target or "all"}')
                    continue
                if self._process_stack(tier, label, stock, amount) is False:
                    logger.warning('Stopped before confirming this batch')
                    return
            if mode == 'total':
                logger.attr(f'T{tier} total opened', f'{self.opened[tier]}/{target}')

    def run(self):
        logger.hr('Equipment box disassembly', level=1)
        tasks = {}
        for rarity in (1, 2, 3):
            group = f'EquipmentBoxT{rarity}'
            mode = getattr(self.config, f'{group}_Mode')
            if mode == 'skip':
                continue
            target = getattr(self.config, f'{group}_Amount') if mode != 'all' else None
            keep = getattr(self.config, f'{group}_Keep')
            if mode not in ('fixed', 'total', 'all') or type(keep) is not int or keep < 0 or \
                    (mode != 'all' and (type(target) is not int or target <= 0)):
                logger.warning(f'Invalid T{rarity} settings: mode={mode}, amount={target}, keep={keep}')
                return
            tasks[rarity] = (mode, target, keep)
            logger.info(f'T{rarity} mode={mode}, target={target or "all"}, keep per faction={keep}')
        if not tasks:
            logger.info('No box tiers selected')
            return

        self.ui_goto_storage()
        self._storage_enter_material()
        self.opened = dict.fromkeys(tasks, 0)
        self.batches = 0
        try:
            self._process_boxes(tasks)
        except StorageFull:
            logger.warning('Storage full, leaving existing equipment untouched')
        logger.hr('Equipment box summary', level=2)
        for rarity, count in self.opened.items():
            logger.attr(f'T{rarity} opened', count)
        logger.attr('Total opened', sum(self.opened.values()))
        logger.attr('Completed batches', self.batches)
