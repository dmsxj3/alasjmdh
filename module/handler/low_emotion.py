"""Stop a CN sortie on an actual morale warning, including late combat popups."""
from module.base.timer import Timer
from module.combat.assets import BATTLE_PREPARATION
from module.config import server
from module.exception import RequestHumanTakeover
from module.handler.assets import (AUTO_SEARCH_MENU_EXIT, LOW_EMOTION_CN, LOW_EMOTION_PENALTY_CN,
                                   POPUP_CANCEL, POPUP_CONFIRM, WITHDRAW_CONFIRM_CN)
from module.logger import logger
from module.map.assets import (FLEET_PREPARATION, MAP_PREPARATION, MAP_PREPARATION_CANCEL,
                               MAP_PREPARATION_HARD, WITHDRAW)
from module.ui.assets import BACK_ARROW, CAMPAIGN_CHECK, EVENT_CHECK, SP_CHECK


def is_low_emotion(image):
    # The number and length of ship names move "低心情" and "经验减半" between lines.
    # Match only inside the message, after both dialog buttons have been found.
    if server.server != 'cn':
        return False
    message = (338, 234, 945, 450)
    for text in (LOW_EMOTION_CN, LOW_EMOTION_PENALTY_CN):
        offset = tuple(edge - origin for edge, origin in zip(message, text.area))
        if text.match_luma(image, offset=offset):
            return True
    return False


def cancel_low_emotion(main):
    logger.warning('Low morale warning in game, cancel sortie and delay this task')
    main.device.click(POPUP_CANCEL)
    main.device.screenshot_interval_set()
    # The estimate has already proved optimistic. Allow a full run from zero
    # at the slowest recovery rate (2 per 6 min), without changing user settings
    # or attributing the warning to a possibly stale fleet index.
    battles = max(1, getattr(main, '_map_battle', 0))
    cost = battles * main.emotion.reduce_per_battle_before_entering
    main.config.task_delay(minute=max(30, (cost // 2 + 2) * 6))

    # Never send a generic confirmation here, even during a second warning.
    withdrawing = False
    retry = Timer(2).start()
    for _ in main.loop(skip_first=False, timeout=Timer(12)):
        if main.appear(POPUP_CANCEL, offset=main._popup_offset) \
                and main.appear(POPUP_CONFIRM, offset=main._popup_offset):
            if is_low_emotion(main.device.image):
                withdrawing = False
                if retry.reached():
                    main.device.click(POPUP_CANCEL)
                    retry.reset()
            elif withdrawing and main.appear(WITHDRAW_CONFIRM_CN, offset=(12, 40)):
                main.device.click(POPUP_CONFIRM)
                withdrawing = False
            continue

        if any(main.appear(button, offset=(20, 20)) for button in (CAMPAIGN_CHECK, EVENT_CHECK, SP_CHECK)):
            break
        if main.appear_then_click(AUTO_SEARCH_MENU_EXIT, offset=(250, 30), interval=2):
            continue
        if main.appear(BATTLE_PREPARATION, offset=(20, 20), interval=2):
            main.device.click(BACK_ARROW)
            continue
        if any(main.appear(button, offset=(20, 50), interval=2)
               for button in (FLEET_PREPARATION, MAP_PREPARATION, MAP_PREPARATION_HARD)):
            main.device.click(MAP_PREPARATION_CANCEL)
            continue
        if main.match_template_color(WITHDRAW, offset=(20, 20), interval=3):
            main.device.click(WITHDRAW)
            withdrawing = True
    else:
        if withdrawing or main.appear(POPUP_CANCEL, offset=main._popup_offset) \
                or main.appear(POPUP_CONFIRM, offset=main._popup_offset):
            logger.critical('Could not safely dismiss the sortie dialog, stopping without confirmation')
            raise RequestHumanTakeover
        logger.warning('No stage marker after cancel, leave navigation to the next task')

    main.config.task_stop('Low morale')
