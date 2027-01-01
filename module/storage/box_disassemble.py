from module.base.button import Button
from module.base.utils import area_offset, rgb2gray
from module.combat.assets import GET_ITEMS_1, GET_ITEMS_2
from module.logger import logger
from module.ocr.ocr import Digit
from module.retire.assets import EQUIP_CONFIRM, EQUIP_CONFIRM_2, SR_SSR_CONFIRM
from module.shop.assets import AMOUNT_MAX
from module.statistics.item import AmountOcr
from module.storage.assets import BOX_AMOUNT_CONFIRM, BOX_AMOUNT_OCR, BOX_USE, EQUIPMENT_FULL, MATERIAL_ENTER
from module.storage.storage import MATERIAL_SCROLL, StorageFull, StorageHandler

BOX_STOCK = Digit((443, 403, 530, 434), letter=(255, 226, 59), name='BoxStock')
BOX_REMAIN = Digit((418, 228, 481, 253), letter=(255, 226, 59), name='BoxRemain')
BOX_AMOUNT = Digit(BOX_AMOUNT_OCR, letter=(239, 239, 239))
BOX_CANCEL = Button(area=(), color=(), button=(405, 616, 474, 645), name='BOX_CANCEL')
BOX_CLOSE = Button(area=(), color=(), button=(878, 185, 911, 212), name='BOX_CLOSE')
BOX_SELECT_ALL = Button(area=(171, 595, 184, 608), color=(64, 72, 90), button=(171, 595, 184, 608),
                        name='BOX_SELECT_ALL')
BOX_LIMIT = 100


class EquipmentBoxDisassemble(StorageHandler):
    """Manual tool. Only disassemble the equipment offered by the box result dialog."""

    def _boxes_in_page(self, rarity, keep):
        template = self._storage_box_template(rarity)
        boxes = template.match_multi(rgb2gray(self.device.image), similarity=0.9)
        # The label may be visible before the quantity clears the bottom bar.
        boxes = [b for b in boxes if 55 <= b.area[1] and b.area[1] + 69 <= 638]
        if not boxes:
            return
        boxes.sort(key=lambda b: (b.area[1] // 10, b.area[0]))
        # Exclude the bright edge of the box to the left of the white digits.
        areas = [area_offset((40, 43, 91, 69), b.area[:2]) for b in boxes]
        counts = AmountOcr(areas, threshold=96, name='BoxCounts').ocr(self.device.image)
        if len(boxes) == 1:
            counts = [counts]
        for button, count in zip(boxes, counts):
            if count > keep or not count:
                yield button

    def _box_detail(self):
        # The Use button moves to the center when Combine is unavailable.
        return self.appear(BOX_USE, offset=(-330, -20, 20, 20))

    def _set_box_amount(self, stock, amount):
        if amount == min(stock, BOX_LIMIT) and amount > 1 and self.appear_then_click(AMOUNT_MAX, offset=(40, 50)):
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

    def _process_page(self, rarity, target, keep):
        while target is None or self.opened[rarity] < target:
            for button in self._boxes_in_page(rarity, keep):
                self.ui_click(button, check_button=self._box_detail, appear_button=self._storage_in_material,
                              skip_first_screenshot=True)
                icon = rgb2gray(self.image_crop((373, 268, 508, 403)))
                stock = BOX_STOCK.ocr(self.device.image)
                if stock <= 0 or not self._storage_box_template(rarity).match(icon, similarity=0.9):
                    logger.warning(f'Cannot verify T{rarity} box or stock')
                    self.device.click(BOX_CLOSE)
                    return False
                if stock <= keep:
                    self.ui_click(BOX_CLOSE, check_button=self._storage_in_material, appear_button=self._box_detail,
                                  skip_first_screenshot=True)
                    continue

                amount = min(stock - keep, BOX_LIMIT)
                if target is not None:
                    amount = min(amount, target - self.opened[rarity])
                logger.info(f'T{rarity} stock={stock}, opening={amount}, left={stock - amount}')
                if not self._open_batch(stock, amount):
                    return False
                self.opened[rarity] += amount
                self.batches += 1
                logger.attr(f'T{rarity} opened', f'{self.opened[rarity]}/{target or "all"}')
                # A depleted stack moves the following boxes. Locate them again.
                self._wait_until_storage_stable()
                break
            else:
                break
        return True

    def _scan_boxes(self, tasks):
        # Start at the T1 end. Process all selected tiers in one pass.
        self._wait_until_storage_stable()
        if MATERIAL_SCROLL.appear(main=self) and MATERIAL_SCROLL.set_bottom(main=self):
            self._wait_until_storage_stable()
        while 1:
            for rarity, (target, keep) in tasks.items():
                if not self._process_page(rarity, target, keep):
                    logger.warning('Stopped before confirming this batch')
                    return
            if all(self.opened[tier] == target for tier, (target, _) in tasks.items()):
                return
            if not MATERIAL_SCROLL.appear(main=self) or MATERIAL_SCROLL.at_top(main=self):
                logger.info('No more boxes above reserve')
                return
            MATERIAL_SCROLL.prev_page(main=self)
            self._wait_until_storage_stable()

    def run(self):
        logger.hr('Equipment box disassembly', level=1)
        tasks = {}
        for rarity in (1, 2, 3):
            group = f'EquipmentBoxT{rarity}'
            mode = getattr(self.config, f'{group}_Mode')
            if mode == 'skip':
                continue
            target = getattr(self.config, f'{group}_Amount') if mode == 'fixed' else None
            keep = getattr(self.config, f'{group}_Keep')
            if mode not in ('fixed', 'all') or type(keep) is not int or keep < 0 or \
                    (mode == 'fixed' and (type(target) is not int or target <= 0)):
                logger.warning(f'Invalid T{rarity} settings: mode={mode}, amount={target}, keep={keep}')
                return
            tasks[rarity] = (target, keep)
            logger.info(f'T{rarity} target={target or "all"}, keep per faction={keep}')
        if not tasks:
            logger.info('No box tiers selected')
            return

        self.ui_goto_storage()
        self._storage_enter_material()
        self.opened = dict.fromkeys(tasks, 0)
        self.batches = 0
        try:
            self._scan_boxes(tasks)
        except StorageFull:
            logger.warning('Storage full, leaving existing equipment untouched')
        logger.hr('Equipment box summary', level=2)
        for rarity, count in self.opened.items():
            target, _ = tasks[rarity]
            logger.attr(f'T{rarity} opened', f'{count}/{target or "all"}')
        logger.attr('Total opened', sum(self.opened.values()))
        logger.attr('Completed batches', self.batches)
