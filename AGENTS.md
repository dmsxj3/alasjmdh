# ALAS fork：开发、审查与发布

`dev` 先改先测；`ziyong` 只运行已验收的版本，允许落后。操作规则只写在这里；个人行为只记在 [FORK_MODS.md](FORK_MODS.md)；实证避坑记在 [LESSONS.md](LESSONS.md)。普通修改读相关 ID；合并上游检查目标分支的全部适用 ID。

## 1 · 先确认操作对象与权限

- 看 `git rev-parse --show-toplevel`、`git --no-optional-locks status -sb`、`git worktree list`、`git remote -v`。`origin` 的读取和推送地址都应指向 `dmsxj3/alasjmdh`；`upstream` 是 `LmeSzinc/AzurLaneAutoScript`，永不推送。
- `workbuddy-ai/workbuddyai/AzurLaneAutoScript` 是开发克隆，主工作树保持 `dev`；`WorkBuddy/workbuddy/AzurLaneAutoScript` 是运行克隆，保持 `ziyong`。运行目录不写业务、不跑生成器、不切分支。`master` 是独立仪表盘线，不从 `dev` 整并。
- 两套克隆的固定参数（**跑错实例就会动到正在挂机的号**，操作前对照）：

  | 克隆 | 分支 | WebuiPort | 模拟器 Serial | 实例文件 |
  |---|---|---|---|---|
  | 开发 `workbuddy-ai/workbuddyai/AzurLaneAutoScript` | `dev` | 22277 | `127.0.0.1:16384` | `config/71测试.json` |
  | 运行 `WorkBuddy/workbuddy/AzurLaneAutoScript` | `ziyong` | 22267 | `127.0.0.1:16416` | `config/自用.json` |

- 两套克隆的 `config/deploy.yaml` 都是 `AutoUpdate: true`（开发线跟踪 `Branch: dev`，运行线跟踪 `Branch: ziyong`）。GUI 每 5 分钟比对 HEAD 与所跟踪分支：**HEAD 一旦短暂离开该分支就会报「有新版可用」，且报过之后锁死不自愈**（需重启 GUI）。所以切分支、同步 `master` 一律在候选工作树做，不在主工作树动 HEAD。
- **审查只读：** 看本地对象用 `git show <已核验SHA>:<路径>`；查线上头用 `git ls-remote`。纯审查任务不得为了读规则 checkout 文件、fetch、暂存、回写、提交或 push。
- **改动与合并可直接落地，`ziyong` 须另行审核：** 普通开发默认在 `dev` 进行（仅用户点名改仪表盘线时才动 `master`）；`dev` / `master` 的合规改动与上游合并在全部适用检查通过后可直接提交、更新本地并推送 `origin`，无需二次放行。**`ziyong` 发布仍须你审核并明确授权，不得顺带推送。**
- 不自动 stash、clean、reset --hard、强推或强移分支。不要动实例配置、用户暂存项及私有文件：`dev_tools/gm_{capture,drive,ocr,s,scan}.py`、`dev_tools/q.py`、`启动ALAS-16384.bat`、`提交到dev.bat`。存在的按原始字节记前后哈希，不存在的不补建。只暂存点名路径。

## 2 · 合并上游：固定两端，只在候选工作树合

1. 在开发克隆确认无未完成的 Git 操作、无跟踪文件改动/暂存项、无不明未跟踪文件。**合并上游默认 `dev` 与 `master` 两线并做**（用户点名单线时只做该线）；**两线必须各自独立建候选工作树、各自记录 `F/U/T/C`，严禁共用工作树**，也严禁把 `dev` 改动或三份规范文档带进 `master`。先留住开发根路径 `DEVROOT=$(git rev-parse --show-toplevel)`、`PY="$DEVROOT/toolkit/python.exe"`；以下变量和命令使用 Git Bash，跨终端需重设并复核。
2. 对当前 `TARGET` 执行 `git fetch origin && git fetch upstream`，失败即停。取 `F=$(git rev-parse "refs/remotes/origin/$TARGET")`、`U=$(git rev-parse refs/remotes/upstream/master)`；线上 `ls-remote` 必须对应这两个 SHA。操作 `dev` 时本地 `dev` 必须等于 `F`；操作 `master` 不要求创建或切到本地 `master`，规则从开发线读取，不复制进 master。禁止用一条线的验收结果替代另一条。
3. `B=$(git merge-base --all "$F" "$U")` 必须恰好一个 SHA；`B=U` 表示无新上游，直接报告。分别看 `git diff --name-status -M "$B" "$F"` 和 `git diff --name-status -M "$B" "$U"`，重命名看两端。把 fork 差异逐项对应保护 ID，并查上游是否搬走调用方；未知本地行为先问，不能默认取上游。
4. 选未用过的 `BACKUP`、`CAND` 分支名与新目录 `WT`。`git branch "$BACKUP" "$F" && git worktree add -b "$CAND" "$WT" "$F"`。进入候选根目录，确认 HEAD=`F`、状态干净后，执行 `git merge --no-ff --no-commit "$U"`。只在这里解决冲突；非冲突错误即停。
5. 用 `git ls-files -u` 查冲突；`git show :1:<路径>` / `:2:<路径>` / `:3:<路径>` 分别读共同版本、fork、上游（删除侧可能没有条目）。混合文件逐符号合两侧意图。保护行为被删、改名、改签名、改调度顺序，二进制双方都改，或须舍弃任一侧行为：**停并报 ID、路径、双方意图和待决定事项**。不整批选边，不因上游没有而删除。零文本冲突也要验行为。

## 3 · 验的是候选内容，不是旧 HEAD

- **先审差异：** `git ls-files -u` 须为空；读 `git diff --cached -M "$F"` 和 `git diff --cached -M "$U"`（合入了什么、还保住了什么），再看未暂存差异。`git diff --cached --check` 须成功（仅上游原有尾随空白可记为例外，不改上游文件，否则每次合并都要再解一次冲突）。只审本次范围，不夹带重排、清理或默认值调整。
- **区分上游适配和既有缺陷。** 发现阻塞项时，用同一离线用例核对该线原基线 `F` 和候选。仅合入上游后才需要的兼容处理可随合并提交，并说明原因。若 `F` 已能复现，暂停该线合并，按 §1 权限在该线单独修复、验收并推送。再从 §2 重新固定两端，新建候选复验，不沿用旧 `T`。非阻塞的无关问题另记，不混入合并。
- **配置：** 从候选根运行 `"$PY" -m module.config.config_updater`，判断进程退出码及 `update_file:` 收尾。首次差异按定义、活动表和旧译文逐项审；不能把意外输出一把暂存。确认并逐路径暂存预期输出后再跑；复跑须通过 `git diff --exit-code`，候选树 `git ls-files --others --exclude-standard` 须为空。普通开发在 dev 主树对照操作前清单核验未跟踪文件，保留 §1 私有文件。两线分别按 [FORK_MODS.md](FORK_MODS.md) 末尾运行候选快检并核对 CFG 基线差异。
- **实图回归**　每次合并上游都要从两条目标线各自的候选根目录运行下方清单里的 `fork_check.py`（单线任务只验目标线）。脚本使用开发主树的[脱敏样本库](tests/campaign/game_samples/README.md)和当前候选的代码、模型，逐张核对人工读数及适用的仪表盘写回。记录测试分支、样本通过情况和失败场景。漏跑、缺样本、模型无法加载或结果不符都按阻塞处理。不得用模拟读数替代，也不需要启动游戏。
- **资产/业务：** 按清单验 OCR、资源写回及任务切换；仅 `dev` 再跑 `"$PY" dev_tools/mod_handler_test.py`，所有子套件退出 0，并核真实调度接线和回落。改动的 `.py` 用项目 Python `compile()`、`.json` 用 `json.load()` 检查。上游批次涉及的测试用兼容环境运行，报告 skip/缺依赖；不连接真实实例补测。
- **格式约束（本仓库特有，违反即返工）：** `启动ALAS-16384.bat`、`提交到dev.bat` 是 **GBK**，用 UTF-8 读写会乱码；`module/**/assets.py` 是一行一个 `Button`/`Template` 的超长单行，只做定点增删，**不重排不换行**（否则整文件变全量 diff）；生成物（`module/config/argument/args.json`、`module/config/config_generated.py`、`config/template.json`）只能由生成器产出，不手改；四语 `module/config/i18n/*.json` 的**键结构**只能由生成器产出，**译文值**人工维护后须经生成器复跑校验不被回退且无额外差异。
- **必跑阻塞与环境限制分层：**
  - **必跑且阻塞：** 上游合并或代码/配置改动须跑完适用离线项（`git diff --cached --check`、`config_updater` 复跑无差异、清单末尾候选快检、改动文件 `compile()`/`json.load()`、`FORK_MODS.md` 适用保护 ID 的**代码级核验**：符号、调用链、资产路径与生成物一致性，以及仅 `dev` 的 `dev_tools/mod_handler_test.py`；局部普通修改跑相关 ID 与受影响离线项）；任一项失败、漏跑，或存在需人工裁决的冲突/取舍：停并报 `F/U/T` 与阻塞详情，**不提交不推送**。禁止用一条线的验收结果替代另一条。**纯文档改动豁免：** 仅改说明类 `*.md`（不含 `campaign/Readme.md`、`module/island/README.md` 等生成器输入文档）时，豁免 `config_updater`、候选快检与 `mod_handler_test.py`，仅需审差异、`git diff --cached --check` 与文档内链接/路径存在性校验。
  - **环境限制可跳过：** 仅上游额外测试缺 `pytest` 或外部 `collection/` 截图，以及未连接真机、未检查 GUI 画面，不阻塞 `dev` / `master`；但跳过项须按「**跳过项 / 原因 / 本批风险 / 建议补测**」逐条列出清单（实机画面/UI/OCR 实测跳过须标为**「未验证风险项」**），不得只写一句“受环境限制”。
- **锁定验收结果：** 要求未合并条目、未暂存差异、意外未跟踪文件都为空；各自记录 `T=$(git write-tree)`（仅候选，不是只读审查命令）。候选内容再变就重审受影响项并重新记录 `T`。

## 4 · 提交、推送与运行版发布

- **提交与同步本地（`dev` / `master` 两线独立放行）：** 某条线全部必跑项通过并锁定 `T` 后即直接推进该线；**一线失败或受阻只停该线并汇报，不影响已全部通过的另一线提交与推送**。普通开发在开发主工作树 `dev` 提交；`master` 的普通改动及两条线的上游合并均在各自候选工作树提交，记 `C=$(git rev-parse HEAD)`，合并提交核 `git rev-parse "$C^{tree}"` 等于 `T`、第一/二父依次是 `F`、`U`（不符即停）。对 `dev` 合并，回开发主工作树复核当前分支是 `dev`、HEAD=`F` 且无新的跟踪改动后执行 `git merge --ff-only "$C"`；**不要对 `master` 在主工作树切分支或执行此步**。
- **推送 `dev` / `master`：** 提交并同步本地后直接推对应 `TARGET`（无需二次放行）。**合并**推送前重核线上旧头仍为 `F`、`C` 是已验提交；**普通提交**推送前确认待推提交已锁定且线上旧头未被他人推进；普通 `git push origin "$C:refs/heads/$TARGET"`（或 `dev` 主树普通提交后 `git push origin dev`），拒绝即停；用 `git ls-remote origin "refs/heads/$TARGET"` 核对结果，并在回复中列出各线 `F/U/T/C`（普通提交为基线与提交 SHA）及检查结论摘要。只推本次通过验收的 `TARGET`，绝不顺带推 `ziyong`。
- **发运行版（`ziyong` 需单独审核）：** `dev` / `master` 推送不代表放行 `ziyong`。只有用户审核并明确授权发布 `ziyong` 后，才 `git fetch origin`，核 `origin/dev=C` 且 `git merge-base --is-ancestor origin/ziyong "$C"` 成功，再普通 `git push origin "$C:refs/heads/ziyong"` 并核远端头。运行克隆可能自动更新，推送本身就是发布；不替用户重启。需手动落到运行克隆时，先确认实例已停、分支 `ziyong`、工作树干净，再 fetch 并核 `origin/ziyong=C`、旧 HEAD 是 `C` 的祖先，最后 `git merge --ff-only "$C"`；已是 `C` 则不操作，任何分叉都停。

## 5 · 经验教训实时记录

- **发现即记，但合并窗口先记账后落盘：** 遇到真实工具链限制、脚本反直觉细节或规范盲区并核实根因后，按「现象 / 根因 / 正确做法」精简记入开发克隆主工作树的 [LESSONS.md](LESSONS.md)（仅留 `dev` 与 `ziyong`，不带进 `master`）。平时开发/排障当场写；**一旦进入 §2～§4 的合并窗口（两线并做时须待 `dev` 与 `master` 均完成各自推送或当轮合并收尾为止；单线时到该线完成对应推送或收尾为止），候选树和主工作树里的 `AGENTS.md`、`FORK_MODS.md`、`LESSONS.md` 一律不动**（避免破坏候选 `T` 或因主树出现已跟踪改动而卡死 §4 前检），先在汇报/仓库外草稿记要点，当轮合并收尾后再另起独立 `Docs:` 提交统一补齐到 `dev`。
- **分工、销账与只读边界：** 通用硬红线进 `AGENTS.md`，个人魔改锚点进 `FORK_MODS.md`，可复用避坑进 `LESSONS.md`，互不重复抄写。已被提炼进前两份文档、或因环境/代码变更失效的条目立即删除，同主题超过 3 条时合并。仅在有写入授权的任务中直接改写文档；纯只读审查任务不改动工作树，只在回复中建议补充。
