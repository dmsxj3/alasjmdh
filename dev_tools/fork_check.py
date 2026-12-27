"""Run dev's offline dashboard, asset and coin checks against the current worktree."""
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


def git(*args):
    return subprocess.check_output(['git', *args]).decode('utf-8')


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def load(path):
    return json.loads(Path(path).read_bytes())


def check_dashboard(base):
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

    for lang in ('en-US', 'ja-JP', 'zh-CN', 'zh-TW'):
        gui = load(f'module/config/i18n/{lang}.json')['Gui']
        for section, keys in [('Overview', groups), ('Button', ['DashboardON', 'DashboardOFF'])]:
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', default='HEAD', help='Pre-change commit for dashboard comparison')
    options = parser.parse_args()
    require(not git('rev-parse', '--show-prefix').strip(), 'Run from the candidate repository root')
    base = git('rev-parse', '--verify', options.base + '^{commit}').strip()
    print(f'Checking {Path.cwd()} at {git("rev-parse", "--short", "HEAD").strip()}')
    check_dashboard(base)
    check_assets()
    result = subprocess.run([sys.executable, '-B', str(DASHBOARD_TEST)])
    require(result.returncode == 0, 'Dashboard behavior checks failed')
    # Use fresh interpreters so server-specific readers and asset caches cannot leak across cases.
    for server in ('cn', 'en', 'jp', 'tw'):
        print(f'Checking coin OCR: {server}', flush=True)
        result = subprocess.run([sys.executable, '-B', str(COIN_TEST), server])
        require(result.returncode == 0, f'Coin OCR failed for {server}')


if __name__ == '__main__':
    main()
