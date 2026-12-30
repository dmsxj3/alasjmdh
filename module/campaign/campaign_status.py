import datetime
import re

import cv2
import numpy as np

import module.config.server as server

from module.base.timer import Timer
from module.base.utils import color_similar, get_color
from module.campaign.assets import OCR_COIN as OCR_COIN_AREA
from module.campaign.assets import OCR_COIN_LIMIT, OCR_EVENT_PT, OCR_OIL, OCR_OIL_CHECK, OCR_OIL_LIMIT
from module.logger import logger
from module.ocr.ocr import Digit, Ocr
from module.ui.ui import UI
from module.log_res.log_res import LogRes

# Gacha and shipyard import this reader. Campaign sampling selects colors per frame.
OCR_COIN = Digit(OCR_COIN_AREA, name='OCR_COIN',
                 letter=(201, 201, 201) if server.server == 'jp' else (239, 239, 239), threshold=128)


class PtOcr(Ocr):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, lang='azur_lane', alphabet='X0123456789', **kwargs)

    def pre_process(self, image):
        """
        Args:
            image (np.ndarray): Shape (height, width, channel)

        Returns:
            np.ndarray: Shape (width, height)
        """
        # MIN(r, g, b) of the inverted image == inverted MAX(r, g, b)
        r, g, b = cv2.split(image)
        cv2.max(r, g, dst=r)
        cv2.max(r, b, dst=r)
        cv2.bitwise_not(r, dst=r)
        # Remove background, 0-192 => 0-255
        cv2.convertScaleAbs(r, alpha=255 / 192, dst=r)
        return r


OCR_PT = PtOcr(OCR_EVENT_PT)


class CampaignStatus(UI):
    def get_event_pt(self, update=False):
        """
        Returns:
            int: PT amount, or 0 if unable to parse
        """
        pt = OCR_PT.ocr(self.device.image)

        res = re.search(r'X(\d+)', pt)
        if res:
            pt = int(res.group(1))
            logger.attr('Event_PT', pt)
            LogRes(self.config, 'Event').Pt = pt
        else:
            logger.warning(f'Invalid pt result: {pt}')
            pt = 0
        if update:
            self.config.update()
        return pt

    def get_coin(self, skip_first_screenshot=True, update=False):
        """
        Returns:
            int: Coin amount
        """
        _coin = {}
        self._balance_reader = None
        self._ocr_valid = {}
        timeout = Timer(1, count=2).start()
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if timeout.reached():
                logger.warning('Get coin timeout')
                break

            value = self._get_num(OCR_COIN_AREA, 'OCR_COIN')
            limit = self._get_num(OCR_COIN_LIMIT, 'OCR_COIN_LIMIT')
            _coin = {'Value': value}
            if self._ocr_valid.get('OCR_COIN_LIMIT', True):
                _coin['Limit'] = limit
            if _coin['Value'] >= 100:
                break
        LogRes(self.config, 'Campaign', getattr(self, '_balance_reader', None)).Coin = _coin
        if update:
            self.config.update()

        return _coin['Value']

    def _get_oil(self):
        return self._get_num(OCR_OIL, 'OCR_OIL')

    def _bar_color(self):
        self.appear(OCR_OIL_CHECK)
        return get_color(self.device.image, OCR_OIL_CHECK.button)

    @staticmethod
    def _bar_dimmed(color):
        # A second CN overlay dims the oil icon from 82 to about 49.
        return color_similar(color, (59, 59, 64)) or (
            server.server == 'cn' and color_similar(color, (50, 50, 50), threshold=5))

    def _get_num(self, _button, name):
        color = self._bar_color()
        if color_similar(color, OCR_OIL_CHECK.color):
            # Original color
            if server.server != 'jp':
                ocr = Digit(_button, name=name, letter=(247, 247, 247), threshold=128)
            else:
                ocr = Digit(_button, name=name, letter=(201, 201, 201), threshold=128)
        elif self._bar_dimmed(color):
            # With black overlay
            ocr = Digit(_button, name=name, letter=(165, 165, 165), threshold=128)
        else:
            logger.warning(f'Unexpected OCR_OIL_CHECK color')
            ocr = Digit(_button, name=name, letter=(247, 247, 247), threshold=128)

        if _button is OCR_OIL or _button is OCR_COIN_AREA:
            self._balance_reader = ocr
        result = ocr.ocr(self.device.image)
        self._ocr_valid[name] = getattr(ocr, 'first_result_valid', True)
        return result

    def get_oil(self, skip_first_screenshot=True, update=False):
        """
        Returns:
            int: Oil amount
        """
        _oil = {}
        self._balance_reader = None
        self._ocr_valid = {}
        timeout = Timer(1, count=2).start()
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if not self.appear(OCR_OIL_CHECK, offset=(10, 2)):
                logger.info('No oil icon')
                self.device.sleep(1)

            if timeout.reached():
                logger.warning('Get oil timeout')
                break

            value = self._get_num(OCR_OIL, 'OCR_OIL')
            limit = self._get_num(OCR_OIL_LIMIT, 'OCR_OIL_LIMIT')
            _oil = {'Value': value}
            if self._ocr_valid.get('OCR_OIL_LIMIT', True):
                _oil['Limit'] = limit
            if _oil['Value'] >= 100:
                break
        LogRes(self.config, 'Campaign', getattr(self, '_balance_reader', None)).Oil = _oil
        if update:
            self.config.update()

        return _oil['Value']

    def is_balancer_task(self):
        """
        Returns:
             bool: If is event task but not daily event task
        """
        tasks = [
            'Event',
            'Event2',
            'Raid',
            'Coalition',
            'GemsFarming',
        ]
        command = self.config.Scheduler_Command
        if command in tasks:
            if self.config.Campaign_Event == 'campaign_main':
                return False
            else:
                return True
        else:
            return False
