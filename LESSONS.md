# Fork 实证经验与避坑记录

> 仅留在 `dev`（及经批准发布的 `ziyong`），**不带进 `master`**；合并窗口内不动本文件，待当轮合并收尾后再在 `dev` 独立提交。
> 只记跨任务可复用的真实踩坑（**现象 / 根因 / 正确做法**），不写流水账；通用红线提炼进 [AGENTS.md](AGENTS.md)，个人魔改行为记入 [FORK_MODS.md](FORK_MODS.md)。
> **销账规则**：已被提炼进规范正文或与当前代码/环境不符的条目立即删除；同一主题超过 3 条时合并。

---

## 环境与工具链

### Windows PowerShell 调用 `toolkit\Git\bin\bash.exe -c` 的引号与中文路径陷阱
- **现象**：在 PowerShell 5.1 中把带空格的双引号（如 `echo "=== CHECK ==="`）或中文文件名（如 `启动ALAS-16384.bat`、`config/71测试.json`）直接内联传给 `bash.exe -c '...'` 时，原生参数解析会拆断引号导致输出截断或乱码。
- **根因**：PowerShell 向外部原生程序传递含内层双引号的字符串参数时不会按 POSIX shell 规则保留转义，且跨进程命令行编码易受控制台代码页影响。
- **正确做法**：不先套一层 shell——系统 `PATH` 可用时直接调 `git`，否则优先直接调 `toolkit\Git\cmd\git.exe` 与 `toolkit\python.exe`；确需多行 Bash 脚本或中文路径处理时，将 `.sh` 写到**仓库工作树之外**的系统临时目录（如 `$TEMP`、`/tmp` 或会话 scratch 目录）执行并用完删除，**严禁在仓库内留下未跟踪临时脚本**（避免违反 `AGENTS.md` §2 前置干净检查）。

### `toolkit\python.exe`（3.7.6）默认无 `pytest`、旧版 `numpy` 缺 `default_rng`，且仓库无 `collection/` 截图
- **现象**：上游新增/修改的 `tests/`（如 `tests/island/*`、`tests/island_handler/*`、`tests/os_shop/test_port_shop_screenshots.py`）运行 `python -m pytest` 报 `No module named pytest`；部分测试（如 [tests/os/test_globe_detection.py](tests/os/test_globe_detection.py)）还调用 `np.random.default_rng`（NumPy ≥ 1.17），在内置 `numpy==1.16.6` 下即使脱离 `pytest` 也会触发 `AttributeError`；带 `@image(...)` 装饰器的测试依赖 `collection/` 下的真实游戏截图（被 `.gitignore` 忽略，仓库不附带）。
- **根因**：项目内置 Python 3.7.6 未预装 `pytest` 且打包 `numpy==1.16.6`（`module/` 运行时代码仍兼容 3.7.6 / 1.16.6），而系统较新的 Python（如 3.14）缺少 `numpy`/`opencv-python`/`Pillow`/`PyYAML` 等 ALAS 运行依赖。
- **正确做法**：语法可用 `toolkit\python.exe` 的 `compile()` 与 `json.load()` 校验，无 `pytest` 依赖的独立测试（如 [tests/base/test_decorator.py](tests/base/test_decorator.py)）可直接导入函数运行；纯 Python 等价验证遇到 `default_rng` 时仅在仓外临时脚本用 `np.random.RandomState(...).randint(...)` 替代，不修改上游测试源码。如需跑纯逻辑 `pytest` 套件，必须先请用户拍板是否允许安装，且若用 `pip --target` 装到临时隔离目录（不污染 `toolkit\`），必须钉版本 **`pytest<8`**（`7.4.x` 是最后支持 Python 3.7 的版本，`pytest>=8.0` 要求 Python `>=3.8`），绝不把缺失 `collection/` 的截图测试当成已通过。

### 同一套 SciPy 在 Windows 桌面能用，打包应用启动的快检却报 DLL 加载失败

- **现象**　内置 Python 3.7.6 从部分 Windows 打包应用启动时，导入 SciPy 1.4.1 的 `minpack2` 或 `_fblas` 报错。同一解释器从普通桌面启动可以通过相同测试。
- **根因**　这版 SciPy 把自己的 `.libs` 追加到 `PATH`。继承应用包身份的进程按 [Windows 打包应用的 DLL 搜索顺序](https://learn.microsoft.com/en-us/windows/win32/dlls/dynamic-link-library-search-order) 查找依赖，默认不查 `PATH`。可用 `GetCurrentPackageFullName` 核对实际执行测试的 Python 子进程。
- **正确做法**　从候选根目录运行 [快检](dev_tools/fork_check.py)。[独立测试入口](tests/campaign/_offline_env.py) 在每个受影响的子进程里临时指定随解释器安装的 SciPy 目录，导入后恢复。诊断日常挂机时另用普通桌面启动的解释器加载登录、委托及地图模块，避免只看 GUI 能否打开就判断依赖正常。
- **实图 OCR**　真实模型还会加载 MXNet。其 DLL 也依赖 `PATH`，同一打包环境能触发 `WinError 126`。实图回放入口在受影响的测试进程中临时指定内置 `mxnet` 目录，导入后恢复。无需修改系统或挂机配置。

### Windows PowerShell 5.1 单行输出拆串与变量大小写不敏感陷阱
- **现象**：在 PowerShell 5.1 中用 `$B = (& $git merge-base --all ...)` 接取仅 1 行输出后按 `$B[0]` 取值会得到首字符（如 `'e'`）；同一脚本中使用 `$t` 与 `$T` 时后者会静默覆盖前者。
- **根因**：PowerShell 5.1 变量名不区分大小写，且外部命令仅输出 1 行时标准输出赋值为 `String` 而非数组，索引 `[0]` 会按字符切片。
- **正确做法**：接取可能只返回 1 行的 Git 输出统一用 `@(& $git ...)` 强制转数组并核 `.Count`；脚本内绝不依赖大小写区分变量名。

---

## 配置、UI 与验收测试

### `GeneratedConfig` 仪表盘字段名不是 `Dashboard_*`
- **现象**：`module/config/argument/args.json` 和 `config/template.json` 中仪表盘字段在顶层 `Dashboard.<组>.Value`，按此拼接去查 `GeneratedConfig.Dashboard_Oil_Value` 会失败。
- **根因**：[module/config/config_updater.py](module/config/config_updater.py) 的 `generate_code()` 是遍历 `argument.yaml` 的分组名扁平生成的。
- **正确做法**：核对 [module/config/config_generated.py](module/config/config_generated.py) 时应检查 `<Group>_Value`、`<Group>_Color`、`<Group>_Record`（例如 `Oil_Value`）。

### `Button.file` 与 `Button.raw_file` 的区服映射差异
- **现象**：验收 [module/campaign/assets.py](module/campaign/assets.py) 四服图片路径时，访问 `OCR_COIN_LIMIT.file['cn']` 会触发 `TypeError: string indices must be integers`。
- **根因**：[module/base/button.py](module/base/button.py) 中 `Button.file` 是按当前 `server` 解析后的单条路径字符串，四服字典存在 `Button.raw_file` 中。
- **正确做法**：校验多服映射请读取 `btn.raw_file[server]`。

### 同名的金币区域与识别器

- **现象**：建造能正常读取金币，科研船坞仍可能在非白色主页报 `'Button' object has no attribute 'ocr'`。白色主页使用另一套识别器，单测该分支会漏报。
- **根因**：[资产模块](module/campaign/assets.py) 的 `OCR_COIN` 表示区域。若[战役状态模块](module/campaign/campaign_status.py) 直接导出这个区域，只在[建造模块](module/gacha/gacha_reward.py) 包装成 `Digit`，[船坞](module/shipyard/ui.py) 拿到的仍是区域。
- **正确做法**：调整导出符号时先查所有导入方。战役内用 `OCR_COIN_AREA` 取区域，向建造和船坞导出 `OCR_COIN` 识别器。测试保留调用方的 `.ocr()` 和预处理，只替换模型输出，避免模拟对象掩盖类型错误。

### 读数正确，切任务时却用了旧余额

- **现象**：物资从 13,000 降到 9,000，设定低于 10,000 转主线，活动图仍继续。反向跨过阈值也能误切。
- **根因**：[资源记录](module/log_res/log_res.py) 先写 `modified`，保存前 `data` 仍可能是上次读数。[战役入口](module/campaign/run.py) 和关卡还各有一份配置，关卡保存后入口的内存值也不会自动刷新。
- **正确做法**：用当次采样值判断。离线测试分别构造两份配置，让旧值和新值从两个方向跨过阈值，检查真实调度调用顺序。另测一次保存前连续采样且末次回到初值的情况。

### 导入 `module.*` 会修改工作目录并在 `log/` 落日志文件
- **现象**：离线校验脚本一旦 `import module.*`，哪怕只读资产定义，也会在仓库 `log/` 下新增当日日志文件（如 `python -` 时会生成 `log/2026-12-04_-.txt`，`python -c` 时为 `log/2026-12-04_-c.txt`）并打印 `START` 横幅。
- **根因**：[module/logger.py](module/logger.py) 模块顶层会执行 `os.chdir(...)` 切换到仓库根目录，且当且仅当 `sys.modules` 里已有 `'pytest'` 时才跳过 `logger.set_file_logger()`；Python 的 `-B` 选项只禁用 `__pycache__`，不能阻止日志写盘。
- **正确做法**：离线脚本启动时加 `-B` 避免生成 `.pyc`，并尽量避免无意中引入 `module.logger`；若必须导入且不想写 `./log/`，可在导入前显式在进程内注入 `sys.modules.setdefault('pytest', None)`（或在测试结束后确认/清理新增测试日志）。

### `alas.css` 与 `app.py` 的 `--dashboard-help--` 选择器写法
- **现象**：[module/webui/app.py](module/webui/app.py) 中存在三连字符 `style="---dashboard-help--"`，而 [assets/gui/css/alas.css](assets/gui/css/alas.css) 与主题 CSS 中写的是 `*[style*="--dashboard-help--"]`（两连字符）。
- **根因**：CSS 属性子串选择器 `*=` 会匹配包含 `--dashboard-help--` 的任意字符串，因此三连字符写法实际命中该规则。
- **正确做法**：核查 `UI` 项时以实际 CSS 规则 `--dashboard-help--`、`--dashboard-limit--`、`--dashboard-value--`、`--dashboard-total--` 和 `#pywebio-scope-dashboard` 为准，勿顺手重改现有样式字符串以免制造无关 diff。

### 天运拟合的等级限制可能被漏认
- **现象**　国服科研八期页面有 65 张图纸，同时显示需要角色达到 100 级。两条线的旧代码都把这一帧判成可以继续强化。
- **根因**　原有模板只匹配整行英文。实图字距有变化，整行相似度约 0.48，低于 0.85 的阈值。只测满级的 MAX 提示无法发现问题。
- **正确做法**　保留旧模板。国服再联合检查天运拟合页标志、英文前缀和红色等级提示。用[受限实图](tests/campaign/game_samples/shipyard_viii_level_gate.png)验证购买和使用都在选择数量前停止，并和可以强化的画面对照。

### 普通开发的等级限制
- **现象**　开发等级 9/30，已提示需角色达到 10 级，脚本还在反复点加号和确认。三天的国服实图都能复现。
- **根因**　原模板是日文“で開放”，国服中文提示没有匹配模板。
- **正确做法**　把国服中文前缀单独交给原资产生成器，保留各服旧图。用不同日期的[受限画面](tests/campaign/game_samples/shipyard_dev_level_gate.png)和正常画面对照，等级不足时在选择数量前停止。
### 实图中的数字 0 和空读
- **现象**　游戏币和科研队列能读对，跨分支回放却因缺少 `first_result_valid` 失败。
- **根因**　该属性只服务于开发线的仪表盘。两线都会把空字符串和印出的零转换成相同的结果。
- **正确做法**　在测试里旁听原模型的同一次返回，分别断言原始字符和业务结果。加入空白图对照，避免跨分支测试依赖开发线的额外字段。

### META 同步前后的按钮文字不同
- **现象**　可领取时是“进行同步”，与“资讯同步”模板的相似度只有约 0.64，但实测同步正常。
- **根因**　脚本靠红点判断是否可领。同步完成后红点消失，按钮恢复为“资讯同步”，此时才用该模板判断退出。
- **正确做法**　核对同一操作前后的状态和实际调用分支。用两帧实图验证只点击一次并退出，不能凭单个模板分数降低阈值。

### 悬浮窗的存活时间必须按设备真实值核对
- **现象**　重装 JMBQ 后配置仍显示 20 秒，但面板展开时每次触摸都会重新计时，短时间观察会误以为它不会消失。历史报错图中面板确实挡住了游戏画面。
- **根因**　面板存活时间来自设备 prefs 的 -98，配置项只是下一次写入的目标。展开窗口、点击关闭窗口和拖动滑块都会刷新计时。
- **正确做法**　启动倍率后先读 -98，保持设备前台并等待窗口实际消失。窗口仍在时暂停识图，不能把超时直接当作游戏改版或倍率失败。

### 合成的遮罩颜色漏掉了真实读数错误
- **现象**　四服模拟测试全部通过，国服实图 `dimmed_bar` 的 12402 油、53501 物资和 952 钻却都读成 0，另一张图的 17 钻也读成 0。
- **根因**　较深遮罩下油图标的灰度接近 49，旧分支只覆盖了较亮的一档。钻石仍按明亮的黄色识别。模拟模型直接返回指定数字，无法证明真实字形可读。
- **正确做法**　从同一帧选取色方案，保留明亮画面与真实 0 作对照。用[实图回放](tests/campaign/test_game_samples.py)分别跑原基线和候选，预期数值由人读图确定。

### 开箱拆解页的「确定」不代表已选装备
- **现象**　国服单件紫装开箱后，连续点击「确定」仍停留在拆解选择页。
- **根因**　该批精锐装备默认未选，选中后还会在材料预览前出现「精锐以上」提示。
- **正确做法**　比较[未选](tests/storage/game_samples/t3-inspection.png)和[已选](tests/storage/game_samples/t3-selected.png)的「全部」菱形中心。仅勾空框，白色标记出现后提交。国服精锐提示的确认文字从单件的 y=488 下移到[多行](tests/storage/game_samples/t3-100-confirm.png)的 y=533，须与[材料确认](tests/storage/game_samples/t3-100-salvage.png)的 y=554 分开识别，否则会耗掉下一步的点击间隔。

### 科技箱的五位数库存
- **现象**　列表 31086 读成 1086，选择 100 后的预览余量 30986 读成 80986。
- **根因**　列表按四位数裁切，数量页也切掉了首位左边缘。列表直接放宽又会把浅色箱体读作前导 1。
- **正确做法**　列表按第五位的白色笔画调整左边界，预览保留完整首位。用[五位数](tests/storage/game_samples/counts-5.png)和[四位数](tests/storage/game_samples/counts-4.png)对照，单独核对[预览余量](tests/storage/game_samples/remain-5.png)。

### 材料仓库的短滑块
- **现象**　连续翻页跨过一行紫箱，随后触发同一按钮连点保护。
- **根因**　滑块高 68 像素时，计划移动 41 像素，起点和终点独立随机化后实际移动了 61 像素。相邻画面没有保留完整的箱名区域。
- **正确做法**　从滑块中心按实际高度计算位移，核实向前移动后只移除该滚动条的点击记录。用真实滑块画面同时回放前进和原地不动两种情况。

### MAX 后数量仍为 1
- **现象**　25999 个蓝箱点 MAX 后数量仍为 1，预览剩余 25998。
- **根因**　[实图](tests/storage/game_samples/max-unchanged.png)显示首次 MAX 没有生效，数字稳定也可能停留在默认值。
- **正确做法**　仅在数量页仍可见、选中 1 且余量为库存减 1 时补点一次 MAX，再核对数量与余量。仍不符则取消，不能重复提交开箱。
