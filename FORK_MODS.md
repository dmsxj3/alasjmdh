# Fork 行为清单

适用分支：**两线** = `dev` 与 `master`；**dev** = 仅开发线。`ziyong` 继承获准发布的 `dev` 提交，不另维护一套。下面是行为锚点，不是“没列出的文件可以覆盖”的白名单。

| ID | 分支 | 必须保住的行为 | 源码 / 调用方（从仓库根定位） | 如何验收候选 |
|---|---|---|---|---|
| CFG | 两线 | 生成配置后 Dashboard 资源组及四语显示名不丢。活动选项取自活动表，不是仅扫描目录。 | `module/config/argument/{dashboard,argument,gui}.yaml`、`module/config/config_updater.py`、`campaign/Readme.md` | 解析 YAML：`Dashboard` 为非空 list，合并前的资源不能少。以该列表为子集检查 `module/config/argument/args.json` 和 `config/template.json` 的顶层 `Dashboard`；对照 `module/config/config_generated.py` 的资源字段及 `module/config/i18n/*.json` 四语的 `Gui.Overview.<资源组>` 与 `Gui.Button.DashboardON` / `Gui.Button.DashboardOFF`（不得为未译键名；`Gui.Overview.Dashboard` 系未渲染占位键）。检查实际 `deep_iter(dashboard_and_task, min_depth=1, depth=3)` 调用，不算注释；两线分别跑生成器。 |
| LOG | 两线 | `LogRes` 保留同一批次的最新读数和记录时间。战斗前后的改动、建造与购物等处的即时刷新不能被延迟或丢弃。建造按成功提交的魔方订单扣减，纯用券或准备失败保留实测数。主线跳过活动 PT，活动未设上限也记录 PT。 | `module/log_res/log_res.py`；`module/campaign/{campaign_status,campaign_event,run}.py`、`module/combat/auto_search_combat.py`、`module/{gacha/gacha_reward,shop/shop_status,os_handler/action_point,os_handler/os_status,raid/raid,coalition/coalition}.py` | 对照 `F` 跟踪每个受影响的资源：采样 → `config.modified` → 对应实例的 `update()`；分别核对 `run.py` 战前 `self.config`、战后 `self.campaign.config`，以及原先立即写盘的调用点。不能仅证明 `LogRes` 类仍在。 |
| UI | 两线 | 日志页能切换简略与完整仪表盘，支持桌面、移动和明暗主题。相对时间相同时，数值、上限与合计变化也要刷新。 | `module/webui/{app,widgets,pin}.py`、`module/config/utils.py`、`assets/gui/css/{alas,alas-pc,alas-mobile,dark-alas,light-alas}.css` | 从切换回调跟到 `alas_update_dashboard`，对照 `F` 核查布局和主题选择器仍匹配；上游同名 CSS 按规则段合并，不整份覆盖。未实际检查画面不声称已做 GUI 验证。 |
| OCR | 两线 | `OCR_COIN_LIMIT`、`OCR_GEM`、`OCR_OIL_LIMIT` 三符号及源图保留；不同服可合法共用 CN 图片。战役按画面选字色，建造和科研船坞能读取金币。 | `module/campaign/assets.py`、`assets/cn/campaign/`、`module/campaign/campaign_status.py`、`module/shop/shop_status.py`、`module/gacha/gacha_reward.py`、`module/shipyard/{ui,shipyard_reward}.py` | 运行下方快检，覆盖战役正常与遮罩画面、建造用券与消耗魔方、船坞白色及非白色主页。逐符号核对四服映射；两个 LIMIT 的采样调用不能丢，`OCR_GEM` 无直接调用也不是删除理由。扫描候选 `module/**/assets.py`、`campaign/**/assets.py` 的所有 `./assets/` 字面路径（含 GIF），按 Git 跟踪路径**区分大小写**验存在，断链必须为 0。等价副本也不能顺手删；另获批准后才核相同字节、全部引用已迁移、无断链。 |
| REAL | 两线 | 国服实图覆盖正常及深色遮罩资源栏、超上限、真实零值、大世界黄币、活动 PT 和商店货币。建造验证四池、数量弹窗和空队列。科研验证母港物资、图纸库存、强化前后差异、普通开发和天运拟合等级限制。另验导航、战斗、委托、科研队列、META、后宅、商店和行动力弹窗等实图。 | 仅 dev 存放 [样本与说明](tests/campaign/game_samples/README.md)、[回放](tests/campaign/test_game_samples.py) 与 [快检](dev_tools/fork_check.py)。两线各自提供业务代码和模型。 | 每次上游合并逐线跑快检。检查样本清单、脱敏范围、真实识别和写回。普通开发或天运拟合等级不足时，在选择数量前停止。游戏币与队列倒计时为 0 时核实原始字符。低心情实图回放只核对上游 calculate/ignore 两种分支。新发现的识别错误先用旧版复现，再纳入回放。 |
| COMMISSION | dev | 「工具 → 万油委托分析」只计刷紧急委托任务的主线 12-1 至 16-4 及活动 A/B/T 普通图，混有其他主线或活动出击的区间跳过。每次出击计入 10 油进图费。保留纯实测、含反推和同图均耗估算三列。默认排除有大世界战斗结束记录的区间，关闭筛选恢复全部可用区间。每份日志的提取结果缓存在 `log/.cache/commission/`，不写原日志。 | `module/webui/{app,commission}.py`、`dev_tools/commission_{log_analyzer,efficiency}.py` | 运行 `tests/test_commission_{log_analyzer,efficiency,webui}.py`。用旧版关卡标题加场次计数验证关卡归属。进图前因心情等待或换船退出时保留已完成场次，进图后中断仍排除整段。核对换日期后重新去重和计算均耗、追加后只重读变化的日志、重启后复用缓存。修改缓存字段或提取规则时更新 `_CACHE_VERSION`。 |
| BOX | dev | 「工具 → 装备箱分解」仅手动处理 T1～T3 科技箱。默认跳过，同级先开库存较多的阵营。每阵营默认留 100。每阵营指定数量不足则跳过该堆，同级合计按实际已开数跨堆补足。只分解本批装备，满仓不整理库存，科研 E 类不变。 | `module/storage/box_disassemble.py`、`alas.py`、`module/submodule/utils.py`、工具菜单和四语配置 | 运行 `tests/storage/test_box_disassemble.py`，核对两种计数模式、跨页去重、同量不同阵营、五位数库存、预览余量、满仓退出和科研调用。实图核对全选不反选、单行与多行精锐提示。回放与实测分别报告。 |
| BAL | 两线 | TaskBalancer 使用本次采集的仪表盘物资读数。战役和自律传递实时值，共斗和联合作战在资源栏可见时采样。关闭或未达到条件不切任务。 | `module/campaign/campaign_event.py`：`triggered_task_balancer`、`handle_task_balancer` | 用假配置断言：开关关、金币为 0、不合资格、金币等于或超过阈值均不调度；开关开、任务合资格且 `0 < 金币 < 阈值` 时，依次 `task_delay(minute=5)` → `task_call(配置目标)` → `task_stop()`，各一次。 |
| FALL | dev | 活动结束/失效时，刷紧急委托从非主线退回 `16-3`，不把它变成所有任务的默认关卡。 | `module/campaign/campaign_event.py`：`_reset_gems_farming`、`GEMS_FARMING_FALLBACK_STAGE`；`campaign/campaign_main/campaign_16_3.py` | 三种输入：目标任务且为活动图 → 写 `16-3` 与 `campaign_main`；已在主线 → 不写；非目标任务 → 不写。检查关卡文件仍可定位。 |
| MOD | dev | 每轮调度先处理倍率再执行任务；启动纠偏只做一次，`RequestHumanTakeover` 通知并退出，不进入任务。未分组任务沿用上次明确的决定，即使当时设备状态已经一致。无决定时不动作。不把小游戏硬列为强制关闭。 | `alas.py` 调度循环、`module/mod_handler/{mod_handler,mod_overlay,mod_prefs,mod_ui}.py`、`dev_tools/mod_*.py` | 核对 `check_on_startup`（首次）→ `check_then_set`（每次）→ `self.run`；人工接管异常不能落入普通告警后继续。跑离线套件，保留各后端既有回读、失败及未配置分支；不能把模拟 E2E 当真实调度证明。 |
| MOD-CFG | dev | Tool 菜单可进入 ModHandler；任务、默认值、状态面板和四语翻译连通。 | `module/config/argument/{argument,task}.yaml`、`module/webui/app.py:refresh_mod_handler_state`、配置生成器 | 检查 `menu.json` 的 `Tool.tasks` 含 `ModHandler`，`args.json` 与 `config/template.json` 都有 `ModHandler.ModHandler`，对每个参数按 `module/config/utils.py:parse_value(value, data)` 归一化 `args.json` 的值，再与模板和 `config_generated.py` 比较；例如未配置的 `UiOpenPoint` 在 args 中是空串，在模板/Python 中是 `null`/`None`，不应强改。逐语对照 `Task.ModHandler.name`；状态栏只读指定设备。显示端口、在线情况、游戏前后台和倍率状态。设备不可用时显示未知并解释原因，自动选择时须有唯一在线设备。刷新不改设置，不读取其他设备的倍率。 |
| STORY | dev | 活动剧情「杀游戏跳过战斗」解锁为可开关选项（默认开启）；关闭时不杀游戏、等待战斗结算。 | `module/config/argument/{argument,override}.yaml`、`module/eventstory/eventstory_base.py`、配置生成器 | 核对 `override.yaml` 不再锁定 `EventStory.EventStory.SkipBattle`；`args.json` 为 `checkbox` 且 `option` 含 `[true, false]`；假配置验证 `SkipBattle=True/False` 时 `allow_event_battle_kill_game` 分别返回 `True/False` 且 `event_20260908_cn` 仍为 `False`。 |
| META | 两线 | 保留仪表盘来源致谢；开发线额外保护私有产物的忽略规则及本规范入口。 | `README.md`；仅 dev：`.gitignore`、`AGENTS.md`、`FORK_MODS.md`、`LESSONS.md` | 两线查致谢仍指向 `Zuosizhu/Alas-with-Dashboard`；dev 核 `AGENTS.md`、`FORK_MODS.md`、`LESSONS.md` 存在且可定位，并用 `git check-ignore` 核对 `config/mod_handler/`、`.git_corrupt_bak_*/`、`_modhandler_bak/`、`_alas_wip_backup_*/`、`dev_tools/.mod_snapshots/` 五项逐一命中；master 用 `git ls-tree -r --name-only <候选树T或提交C> -- AGENTS.md FORK_MODS.md LESSONS.md` 核输出为空。 |

仅在个人行为新增、变更、迁移或获准退役时更新对应行。不把某次统计数字当成通过条件。

### 候选快检（两线分别执行，不连接设备）

在开发主树记录 `DEVROOT` 和 `PY`（见 [AGENTS.md](AGENTS.md) §2），进入要验收的工作树根目录。合并时用该线的 `F`，普通提交前可省略 `--base "$F"`，默认对比当前 `HEAD`。

```bash
"$PY" -B "$DEVROOT/dev_tools/fork_check.py" --base "$F"
```

[快检脚本](dev_tools/fork_check.py) 从当前工作树读取配置、Git 跟踪路径和业务代码，输出目录与基线。它核对资源字段、四语显示名及资产路径，运行[仪表盘行为测试](tests/campaign/test_dashboard.py)，再按四服分进程运行[金币回归测试](tests/campaign/test_coin_ocr.py)。脚本和测试留在 dev，验 master 时也从开发主树调用。

四服测试使用合成画面和模拟模型输出。快检还会用国服真实截图和本地模型回放，两线均须通过。开发线另测状态刷新和设备选择。活动表、译文语义、动态路径、其余调用链仍按上表检查。回放只证明已收录的画面，实机操作和真实调度另行标注验证状态。
