"""Prepare redacted CN gameplay fixtures from local PNG files. Never opens ADB."""
import argparse
import json
import re
from pathlib import Path

from PIL import Image

LIBRARY = Path(__file__).resolve().parent / 'game_samples'
SIZE = (1280, 720)
# Fixed rectangles from reviewed screenshots, independent of candidate button definitions.
BAR = [(561, 19, 602, 55), (605, 0, 741, 54), (803, 0, 948, 54)]
SHIPYARD = [(2, 114, 97, 157), (916, 116, 1034, 151), (1035, 141, 1280, 194)]
SHIPYARD += [(x, 687, x + 47, 719) for x in range(323, 1279, 181)]
SHOP_BALANCE = [(935, 156, 1060, 191)]
DIALOG = [(448, 494, 530, 535), (749, 493, 830, 534)]
REGIONS = {
    'campaign': BAR + [(1032, 20, 1136, 54)],
    'masked': BAR + [(1032, 20, 1136, 54)],
    'event': [(1192, 105, 1280, 135)],
    'build': [(115, 10, 182, 46), (810, 19, 930, 55), (848, 99, 944, 141),
              (1027, 598, 1229, 661)] + [(x, 611, x + 78, 670) for x in (258, 467, 676, 885)],
    'build_count': [(506, 243, 861, 301)],
    'build_queue': [(631, 354, 708, 418), (1112, 91, 1270, 151)]
                   + [(18, y, 84, y + 85) for y in (124, 222, 320, 418)],
    'main_white': [(707, 20, 787, 53), (1115, 514, 1204, 572)],
    'shipyard_dev': SHIPYARD + [(1024, 421, 1278, 470)],
    'shipyard_entry': SHIPYARD + [(935, 501, 1043, 538)],
    'shipyard_fate': SHIPYARD + [(1000, 445, 1278, 493)],
    'shop': SHOP_BALANCE + [(1032, 20, 1136, 54)],
    'shop_merit': SHOP_BALANCE,
    'shop_guild': SHOP_BALANCE,
    'shop_medal': SHOP_BALANCE,
    'shop_core': SHOP_BALANCE,
    'yellow': [(1034, 23, 1132, 52)],
    'action': [(884, 214, 956, 247)] + [(x, 359, x + 78, 391) for x in (362, 535, 708, 881)],
    'check_ap_popup': [(833, 224, 871, 256), (367, 525, 545, 588), (735, 525, 913, 588)],
    # page_* retains only the page marker. check_* exercises controls and numbers separately.
    'page_campaign_menu': [(349, 434, 507, 511)],
    'page_campaign': [(174, 73, 207, 103)],
    'page_fleet': [(1038, 636, 1249, 707)],
    'page_main_white': [(1126, 524, 1193, 562)],
    'page_exercise': [(1059, 335, 1210, 387)],
    'page_daily': [(17, 651, 73, 703)],
    'page_event': [(117, 58, 212, 114)],
    'page_os': [(607, 12, 633, 39)],
    'page_archives': [(89, 36, 120, 75)],
    'page_reward': [(233, 104, 293, 165)],
    'page_mission': [(114, 9, 179, 44)],
    'page_guild': [(115, 10, 205, 44)],
    'page_commission': [(116, 11, 181, 44)],
    'page_tactical': [(116, 9, 237, 43)],
    'page_battle_pass': [(695, 655, 729, 690)],
    'page_event_list': [(117, 10, 238, 44)],
    'page_dock': [(115, 9, 181, 44)],
    'page_research': [(112, 10, 176, 44)],
    'page_shipyard': [(3, 126, 88, 153)],
    'page_meta': [(114, 9, 215, 40)],
    'page_storage': [(114, 9, 181, 45)],
    'page_reshmenu': [(115, 10, 180, 44)],
    'page_dormmenu': [(255, 482, 340, 592)],
    'page_dorm': [(943, 595, 1011, 659)],
    'page_meowfficer': [(136, 11, 218, 43)],
    'page_academy': [(115, 9, 181, 44)],
    'page_game_room': [(977, 12, 1028, 58)],
    'page_shop': [(143, 18, 198, 49)],
    'page_munitions': [(54, 356, 110, 400)],
    'page_supply_pack': [(54, 227, 110, 270)],
    'page_build': [(115, 10, 181, 45)],
    'page_mail': [(122, 18, 174, 48)],
    'check_guild_notice': [(419, 440, 626, 495), (652, 440, 859, 495)],
    'check_battle_pass': [(1032, 563, 1278, 650)],
    'check_chapter16': [(171, 254, 400, 355), (405, 410, 648, 514), (792, 295, 1052, 395),
                        (515, 137, 784, 227)],
    'check_commission': [(18, 117, 86, 197), (22, 217, 86, 294)],
    'check_commission_result': [(462, 83, 597, 182)],
    'check_daily': [(510, 95, 596, 151)],
    'check_dock': [(466, 10, 615, 48)],
    'check_dorm': [(88, 648, 191, 704)],
    'check_dorm_food': [(812, 260, 994, 303), (390, 400, 504, 484), (519, 400, 633, 484),
                        (648, 400, 762, 484), (777, 400, 891, 484), (906, 400, 1020, 484),
                        (1035, 400, 1149, 484)],
    'check_dorm_info': [(1030, 575, 1200, 672)],
    'check_event_a1': [(248, 185, 560, 349)],
    'check_exercise': [(1070, 95, 1211, 132), (1141, 135, 1213, 169)],
    'check_game_room': [(1050, 17, 1135, 54)],
    'check_item': [(529, 202, 751, 259)],
    'check_meow': [(705, 546, 824, 590), (1006, 657, 1082, 691), (1159, 13, 1267, 54)],
    'check_meow_info': [(1066, 585, 1269, 673)],
    'check_meta': [(846, 327, 998, 398)],
    'check_meta_done': [(846, 327, 998, 398)],
    'check_mission': [(1017, 0, 1130, 61), (1061, 108, 1170, 199)],
    'check_research': [(76, 144, 123, 183), (291, 112, 342, 154), (506, 79, 561, 124),
                       (751, 112, 802, 154), (996, 144, 1043, 183), (74, 272, 255, 334),
                       (289, 258, 495, 330), (501, 245, 734, 322), (750, 257, 954, 328),
                       (995, 271, 1172, 334), (108, 501, 311, 559), (327, 530, 530, 584),
                       (546, 558, 749, 609), (787, 530, 990, 584), (1028, 501, 1231, 559)],
    'check_research_queue': [(111, 10, 236, 46), (149, 599, 281, 645), (1222, 266, 1280, 428)],
    'check_research_slots': [(0, 227, 55, 476)],
    'check_reward': [(95, 16, 183, 114), (254, 15, 340, 112), (434, 12, 510, 115)],
    'check_reward_nav': [(553, 67, 673, 177), (394, 244, 541, 313), (392, 387, 541, 451)],
    'check_shop_pack': [(142, 15, 200, 51), (0, 214, 152, 280), (210, 587, 433, 653), (643, 0, 824, 61)],
    'check_shop_start': [(142, 15, 200, 51), (0, 214, 152, 280)],
    'check_storage': [(235, 641, 328, 708), (996, 640, 1098, 711), (1107, 641, 1260, 711)],
    'check_tactical': [(398, 346, 1260, 434)],
    'check_tactical_done': [(382, 469, 893, 558), (341, 169, 553, 222)],
    'check_map': [(743, 648, 927, 713)],
    'check_build_result': [(534, 187, 746, 235)],
    'check_combat': [(1152, 34, 1205, 64)],
    'check_login': [(1208, 647, 1274, 715)],
    'check_exchange': [(138, 11, 255, 47)],
    'check_rerun': [(31, 659, 74, 702)],
    'check_beacon': [(1045, 637, 1185, 680), (930, 99, 1035, 134)],
    # Keep the warnings and buttons but omit all ship names.
    'check_emotion': DIALOG + [(733, 311, 811, 343), (709, 347, 812, 379)],
    'check_emotion_short': DIALOG + [(709, 311, 787, 343), (697, 347, 800, 379)],
    'check_emotion_one': DIALOG + [(613, 311, 691, 343), (649, 347, 752, 379)],
    'check_withdraw': DIALOG + [(555, 329, 725, 362)],
    'check_reconnect': DIALOG + [(456, 311, 813, 381)],
    'check_maintenance': DIALOG + [(576, 329, 704, 361)],
}


def redact(image, scene):
    if image.size != SIZE:
        raise ValueError('Expected a landscape 1280x720 screenshot')
    sample = Image.new('RGB', SIZE)
    for rect in REGIONS[scene]:
        sample.paste(image.crop(rect).convert('RGB'), rect)
    return sample


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('scene', choices=REGIONS)
    parser.add_argument('name', help='Short case name, no account identifiers')
    parser.add_argument('expected', help='Manually verified JSON object, e.g. {"YellowCoin": 1234}')
    args = parser.parse_args()
    if not re.fullmatch('[a-z][a-z0-9_]*', args.name):
        parser.error('Use lower-case letters, digits and underscores')
    expected = json.loads(args.expected)
    if not isinstance(expected, dict) or not expected or any(
            type(n) is not int or n < 0 for n in expected.values()):
        parser.error('Expected a non-empty object of non-negative integers')
    manifest = LIBRARY / 'cases.json'
    cases = json.loads(manifest.read_bytes())
    if args.name in cases:
        parser.error('Case already exists')
    with Image.open(args.input) as frame:
        sample = redact(frame, args.scene)
    with (LIBRARY / (args.name + '.png')).open('xb') as out:
        sample.save(out, format='PNG', optimize=True)
    cases[args.name] = {'scene': args.scene, 'expected': expected}
    manifest.write_text(json.dumps(cases, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
