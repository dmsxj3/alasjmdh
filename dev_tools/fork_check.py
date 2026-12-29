"""Check a candidate offline with generated configuration, synthetic and real game frames."""
import argparse
import ast
import json
import subprocess
import sys
from pathlib import Path

import yaml

DASHBOARD = 'module/config/argument/dashboard.yaml'
COIN_TEST = Path(__file__).resolve().parents[1] / 'tests/campaign/test_coin_ocr.py'
DASHBOARD_TEST = COIN_TEST.with_name('test_dashboard.py')
GAME_TEST = COIN_TEST.with_name('test_game_samples.py')
STATUS_TEST = COIN_TEST.with_name('test_dashboard_status.py')
EMOTION_TEST = COIN_TEST.with_name('test_low_emotion.py')


def git(*args):
    return subprocess.check_output(['git', *args]).decode('utf-8')


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def load(path):
    return json.loads(Path(path).read_bytes())


def check_dashboard(base, dev):
    groups = yaml.safe_load(Path(DASHBOARD).read_bytes())['Dashboard']
    require(isinstance(groups, list) and groups, 'Dashboard must be a non-empty list')
    original = yaml.safe_load(git('show', base + ':' + DASHBOARD))['Dashboard']
    removed = sorted(set(original) - set(groups))
    require(not removed, 'Removed dashboard groups: ' + ', '.join(removed))

    args = load('module/config/argument/args.json')['Dashboard']
    template = load('config/template.json')['Dashboard']
    code = ast.parse(Path('module/config/config_generated.py').read_bytes())
    generated = next((n for n in code.body if isinstance(n, ast.ClassDef) and n.name == 'GeneratedConfig'), None)
    require(generated is not None, 'Missing GeneratedConfig class')
    fields = {target.id for node in generated.body if isinstance(node, ast.Assign)
              for target in node.targets if isinstance(target, ast.Name)}
    for group in groups:
        for field in ('Value', 'Color', 'Record'):
            require(field in args.get(group, {}) and field in template.get(group, {})
                    and f'{group}_{field}' in fields, f'Missing dashboard field: {group}.{field}')

    labels = [('Overview', groups), ('Button', ['DashboardON', 'DashboardOFF'])]
    if dev:
        definitions = yaml.safe_load(Path('module/config/argument/gui.yaml').read_bytes())
        labels.append(('Overview', ['Observed', 'Estimated', 'Changed']))
        for section in ('ResourceSource', 'DeviceStatus'):
            require(definitions.get(section), f'Missing GUI definitions: {section}')
            labels.append((section, definitions[section]))
    for lang in ('en-US', 'ja-JP', 'zh-CN', 'zh-TW'):
        gui = load(f'module/config/i18n/{lang}.json')['Gui']
        for section, keys in labels:
            for key in keys:
                name = f'Gui.{section}.{key}'
                value = gui[section].get(key)
                require(isinstance(value, str) and value.strip() and value.strip() != name,
                        f'{lang}: missing translation for {name}')
    print(f'OK: {len(groups)} dashboard groups, four languages, base {base[:10]}')


def check_assets():
    tracked = set(git('ls-files', '-z').split('\0'))
    files = sorted(p for p in tracked if p.startswith(('module/', 'campaign/')) and p.endswith('/assets.py'))
    refs = set()
    for path in files:
        for node in ast.walk(ast.parse(Path(path).read_bytes(), filename=path)):
            # Python 3.7 parses strings as Str, newer Python uses Constant.
            value = node.value if isinstance(node, ast.Constant) else getattr(node, 's', None)
            if isinstance(value, str) and value.startswith('./assets/'):
                refs.add(value[2:])
    require(refs, 'No asset literals found: check the scan scope')
    missing = sorted(p for p in refs if p not in tracked or not Path(p).is_file())
    require(not missing, 'Missing assets: ' + ', '.join(missing))
    for symbol in ('OCR_COIN_LIMIT', 'OCR_GEM', 'OCR_OIL_LIMIT'):
        require(f'assets/cn/campaign/{symbol}.png' in refs, 'Missing OCR reference: ' + symbol)
    print(f'OK: {len(files)} asset modules, {len(refs)} distinct paths')


def check_game_samples():
    # The library lives in dev. The code and model being tested come from cwd.
    root = GAME_TEST.parents[2]
    library = GAME_TEST.parent / 'game_samples'
    print(f'Checking real CN screenshots: {library}', flush=True)
    required = [GAME_TEST, GAME_TEST.with_name('game_samples.py'), library / 'cases.json']
    required.extend(library.glob('*.png'))
    tracked = set(git('-C', str(root), 'ls-files', '-z', '--', 'tests/campaign').split('\0'))
    for path in required:
        require(path.relative_to(root).as_posix() in tracked, f'Untracked test input: {path}')
    result = subprocess.run([sys.executable, '-B', str(GAME_TEST)])
    require(result.returncode == 0, 'Real screenshot OCR regression failed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', default='HEAD', help='Pre-change commit for dashboard comparison')
    options = parser.parse_args()
    require(not git('rev-parse', '--show-prefix').strip(), 'Run from the candidate repository root')
    base = git('rev-parse', '--verify', options.base + '^{commit}').strip()
    print(f'Checking {Path.cwd()} at {git("rev-parse", "--short", "HEAD").strip()}')
    dev = bool(git('ls-tree', '--name-only', base, '--', 'module/mod_handler'))
    check_dashboard(base, dev)
    check_assets()
    result = subprocess.run([sys.executable, '-B', str(DASHBOARD_TEST)])
    require(result.returncode == 0, 'Dashboard behavior checks failed')
    check_game_samples()
    if dev:
        result = subprocess.run([sys.executable, '-B', str(STATUS_TEST)])
        require(result.returncode == 0, 'Dashboard or device status regression failed')
        result = subprocess.run([sys.executable, '-B', str(EMOTION_TEST)])
        require(result.returncode == 0, 'CN low morale protection regression failed')
    # Use fresh interpreters so server-specific readers and asset caches cannot leak across cases.
    for server in ('cn', 'en', 'jp', 'tw'):
        print(f'Checking coin OCR: {server}', flush=True)
        result = subprocess.run([sys.executable, '-B', str(COIN_TEST), server])
        require(result.returncode == 0, f'Coin OCR failed for {server}')


if __name__ == '__main__':
    main()
