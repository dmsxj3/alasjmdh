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
REGIONS = {
    'campaign': BAR + [(1032, 20, 1136, 54)],
    'masked': BAR + [(1032, 20, 1136, 54)],
    'event': [(1192, 105, 1280, 135)],
    'build': [(810, 19, 930, 55), (848, 99, 944, 141)],
    'main_white': [(707, 20, 787, 53), (1115, 514, 1204, 572)],
    'shop': [(966, 160, 1058, 193)],
    'yellow': [(1034, 23, 1132, 52)],
    'action': [(884, 214, 956, 247)] + [(x, 359, x + 78, 391) for x in (362, 535, 708, 881)],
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
