# Fork 行为清单

适用分支：**两线** = `dev` 与 `master`；**dev** = 仅开发线。`ziyong` 继承获准发布的 `dev` 提交，不另维护一套。下面是行为锚点，不是“没列出的文件可以覆盖”的白名单。

| ID | 分支 | 必须保住的行为 | 源码 / 调用方（从仓库根定位） | 如何验收候选 |
|---|---|---|---|---|
| CFG | 两线 | 生成配置后 Dashboard 资源组及四语显示名不丢。活动选项取自活动表，不是仅扫描目录。 | `module/config/argument/{dashboard,argument,gui}.yaml`、`module/config/config_updater.py`、`campaign/Readme.md` | 解析 YAML：`Dashboard` 为非空 list，合并前的资源不能少。以该列表为子集检查 `module/config/argument/args.json` 和 `config/template.json` 的顶层 `Dashboard`；对照 `module/config/config_generated.py` 的资源字段及 `module/config/i18n/*.json` 四语的 `Gui.Overview.<资源组>` 与 `Gui.Button.DashboardON` / `Gui.Button.DashboardOFF`（不得为未译键名；`Gui.Overview.Dashboard` 系未渲染占位键）。检查实际 `deep_iter(dashboard_and_task, min_depth=1, depth=3)` 调用，不算注释；两线分别跑生成器。 |
| LOG | 两线 | `LogRes` 更新值和记录时间；战斗前后的改动、建造与购物等处的即时刷新不能被延迟或丢弃。 | `module/log_res/log_res.py`；`module/campaign/{campaign_status,campaign_event,run}.py`、`module/combat/auto_search_combat.py`、`module/{gacha/gacha_reward,shop/shop_status,os_handler/action_point,os_handler/os_status,raid/raid,coalition/coalition}.py` | 对照 `F` 跟踪每个受影响的资源：采样 → `config.modified` → 对应实例的 `update()`；分别核对 `run.py` 战前 `self.config`、战后 `self.campaign.config`，以及原先立即写盘的调用点。不能仅证明 `LogRes` 类仍在。 |
| UI | 两线 | 日志页能切换仪表盘；简略/完整视图和桌面、移动、明暗样式仍有对应实现。 | `module/webui/{app,widgets,pin}.py`、`module/config/utils.py`、`assets/gui/css/{alas,alas-pc,alas-mobile,dark-alas,light-alas}.css` | 从切换回调跟到 `alas_update_dashboard`，对照 `F` 核查布局和主题选择器仍匹配；上游同名 CSS 按规则段合并，不整份覆盖。未实际检查画面不声称已做 GUI 验证。 |
| OCR | 两线 | `OCR_COIN_LIMIT`、`OCR_GEM`、`OCR_OIL_LIMIT` 三符号及源图保留；不同服可合法共用 CN 图片。 | `module/campaign/assets.py`、`assets/cn/campaign/`、`module/campaign/campaign_status.py`、`module/shop/shop_status.py` | 逐符号核对四服映射；两个 LIMIT 的采样调用不能丢，`OCR_GEM` 无直接调用也不是删除理由。扫描候选 `module/**/assets.py`、`campaign/**/assets.py` 的所有 `./assets/` 字面路径（含 GIF），按 Git 跟踪路径**区分大小写**验存在，断链必须为 0。等价副本也不能顺手删；另获批准后才核相同字节、全部引用已迁移、无断链。 |
| BAL | 两线 | TaskBalancer 依仪表盘金币判定；未开启或未触发不得切任务。 | `module/campaign/campaign_event.py`：`triggered_task_balancer`、`handle_task_balancer` | 用假配置断言：开关关、金币为 0、不合资格、金币等于或超过阈值均不调度；开关开、任务合资格且 `0 < 金币 < 阈值` 时，依次 `task_delay(minute=5)` → `task_call(配置目标)` → `task_stop()`，各一次。 |
| FALL | dev | 活动结束/失效时，刷紧急委托从非主线退回 `16-3`，不把它变成所有任务的默认关卡。 | `module/campaign/campaign_event.py`：`_reset_gems_farming`、`GEMS_FARMING_FALLBACK_STAGE`；`campaign/campaign_main/campaign_16_3.py` | 三种输入：目标任务且为活动图 → 写 `16-3` 与 `campaign_main`；已在主线 → 不写；非目标任务 → 不写。检查关卡文件仍可定位。 |
| MOD | dev | 每轮调度先处理倍率再执行任务；启动纠偏只做一次，`RequestHumanTakeover` 通知并退出，不进入任务。未分组任务沿用已有决定，无历史不动作；不把小游戏硬列为强制关闭。 | `alas.py` 调度循环、`module/mod_handler/{mod_handler,mod_overlay,mod_prefs,mod_ui}.py`、`dev_tools/mod_*.py` | 核对 `check_on_startup`（首次）→ `check_then_set`（每次）→ `self.run`；人工接管异常不能落入普通告警后继续。跑离线套件，保留各后端既有回读、失败及未配置分支；不能把模拟 E2E 当真实调度证明。 |
| MOD-CFG | dev | Tool 菜单可进入 ModHandler；任务、默认值、状态面板和四语翻译连通。 | `module/config/argument/{argument,task}.yaml`、`module/webui/app.py:refresh_mod_handler_state`、配置生成器 | 检查 `menu.json` 的 `Tool.tasks` 含 `ModHandler`，`args.json` 与 `config/template.json` 都有 `ModHandler.ModHandler`，对每个参数按 `module/config/utils.py:parse_value(value, data)` 归一化 `args.json` 的值，再与模板和 `config_generated.py` 比较；例如未配置的 `UiOpenPoint` 在 args 中是空串，在模板/Python 中是 `null`/`None`，不应强改。逐语对照 `Task.ModHandler.name`；状态栏走只读查询，设备不可用不得假报开启或关闭。 |
| STORY | dev | 活动剧情「杀游戏跳过战斗」解锁为可开关选项（默认开启）；关闭时不杀游戏、等待战斗结算。 | `module/config/argument/{argument,override}.yaml`、`module/eventstory/eventstory_base.py`、配置生成器 | 核对 `override.yaml` 不再锁定 `EventStory.EventStory.SkipBattle`；`args.json` 为 `checkbox` 且 `option` 含 `[true, false]`；假配置验证 `SkipBattle=True/False` 时 `allow_event_battle_kill_game` 分别返回 `True/False` 且 `event_20260908_cn` 仍为 `False`。 |
| META | 两线 | 保留仪表盘来源致谢；开发线额外保护私有产物的忽略规则及本规范入口。 | `README.md`；仅 dev：`.gitignore`、`AGENTS.md`、`FORK_MODS.md`、`LESSONS.md` | 两线查致谢仍指向 `Zuosizhu/Alas-with-Dashboard`；dev 核 `AGENTS.md`、`FORK_MODS.md`、`LESSONS.md` 存在且可定位，并用 `git check-ignore` 核对 `config/mod_handler/`、`.git_corrupt_bak_*/`、`_modhandler_bak/`、`_alas_wip_backup_*/`、`dev_tools/.mod_snapshots/` 五项逐一命中；master 用 `git ls-tree -r --name-only <候选树T或提交C> -- AGENTS.md FORK_MODS.md LESSONS.md` 核输出为空。 |

仅在个人行为新增、变更、迁移或获准退役时更新对应行。不把某次统计数字当成通过条件。

### 候选快检：配置与资产（不连设备）

在候选根按 `AGENTS.md` 设置 `PY`，两线均可直接运行。退出 0 只证明下面的断言成立；不能代替翻译对照、动态素材路径、GUI 或真实调度检查。

```bash
"$PY" -B - <<'PYCODE'
import ast, json, subprocess
from pathlib import Path
import yaml

def load(path):
    return json.loads(Path(path).read_bytes())

def require(ok, message):
    if not ok:
        raise SystemExit(message)

args = load('module/config/argument/args.json')
template = load('config/template.json')
groups = yaml.safe_load(Path('module/config/argument/dashboard.yaml').read_text(encoding='utf-8'))['Dashboard']
require(isinstance(groups, list) and groups, 'Dashboard must be a non-empty list')
for group in groups:
    for doc in (args, template):
        require(group in doc['Dashboard'] and 'Value' in doc['Dashboard'][group], 'Missing Dashboard value: ' + group)
tracked = {p.decode('utf-8') for p in subprocess.check_output(['git', 'ls-files', '-z']).split(b'\0') if p}
files = sorted(p for p in tracked if p.startswith(('module/', 'campaign/')) and p.endswith('/assets.py'))
refs = set()
for path in files:
    for node in ast.walk(ast.parse(Path(path).read_bytes(), filename=path)):
        if isinstance(node, ast.Str) and node.s.startswith('./assets/'):
            refs.add(node.s[2:])
require(refs, 'No asset literals found: check the scan scope')
missing = sorted(p for p in refs if p not in tracked or not Path(p).is_file())
require(not missing, 'Missing assets: ' + ', '.join(missing))
for symbol in ('OCR_COIN_LIMIT', 'OCR_GEM', 'OCR_OIL_LIMIT'):
    require('assets/cn/campaign/' + symbol + '.png' in refs, 'Missing OCR reference: ' + symbol)
print('OK: {} Dashboard groups, {} asset modules, {} distinct paths'.format(len(groups), len(files), len(refs)))
PYCODE
```
