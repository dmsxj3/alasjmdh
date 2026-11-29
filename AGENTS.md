# ALAS fork：开发、审查与发布

`dev` 先改先测；`ziyong` 只运行已验收的版本，允许落后。操作规则只写在这里；个人行为只记在 [FORK_MODS.md](FORK_MODS.md)。普通修改读相关 ID；合并上游检查目标分支的全部适用 ID。

## 1 · 先确认操作对象与权限

- 看 `git rev-parse --show-toplevel`、`git --no-optional-locks status -sb`、`git worktree list`、`git remote -v`。`origin` 的读取和推送地址都应指向 `dmsxj3/alasjmdh`；`upstream` 是 `LmeSzinc/AzurLaneAutoScript`，永不推送。
- `workbuddy-ai/workbuddyai/AzurLaneAutoScript` 是开发克隆，主工作树保持 `dev`；`WorkBuddy/workbuddy/AzurLaneAutoScript` 是运行克隆，保持 `ziyong`。运行目录不写业务、不跑生成器、不切分支。`master` 是独立仪表盘线，不从 `dev` 整并。
- 审查只读：看本地对象用 `git show <已核验SHA>:<路径>`；查线上头用 `git ls-remote`。不得为了读规则 checkout 文件、fetch、暂存、回写或 push。普通开发按用户指定范围改测；**合并、提交、推送、发布运行版不互相授权**。
- 不自动 stash、clean、reset --hard、强推或强移分支。不要动实例配置、用户暂存项及私有文件：`dev_tools/gm_{capture,drive,ocr,s,scan}.py`、`dev_tools/q.py`、`启动ALAS-16384.bat`、`提交到dev.bat`。存在的按原始字节记前后哈希，不存在的不补建。只暂存点名路径。

## 2 · 合并上游：固定两端，只在候选工作树合

1. 在开发克隆确认无未完成的 Git 操作、无跟踪文件改动/暂存项、无不明未跟踪文件。根据授权选 **TARGET=dev**（默认）或 **TARGET=master**。先留住开发根路径 `DEVROOT=$(git rev-parse --show-toplevel)`、`PY="$DEVROOT/toolkit/python.exe"`；以下变量和命令使用 Git Bash，跨终端需重设并复核。
2. `git fetch origin && git fetch upstream`，失败即停。取 `F=$(git rev-parse "refs/remotes/origin/$TARGET")`、`U=$(git rev-parse refs/remotes/upstream/master)`；线上 `ls-remote` 必须对应这两个 SHA。操作 `dev` 时本地 `dev` 必须等于 `F`；操作 `master` 不要求创建或切到本地 `master`，规则从开发线读取，不复制进 master。
3. `B=$(git merge-base --all "$F" "$U")` 必须恰好一个 SHA；`B=U` 表示无新上游，直接报告。分别看 `git diff --name-status -M "$B" "$F"` 和 `git diff --name-status -M "$B" "$U"`，重命名看两端。把 fork 差异逐项对应保护 ID，并查上游是否搬走调用方；未知本地行为先问，不能默认取上游。
4. 选未用过的 `BACKUP`、`CAND` 分支名与新目录 `WT`。`git branch "$BACKUP" "$F" && git worktree add -b "$CAND" "$WT" "$F"`。进入候选根目录，确认 HEAD=`F`、状态干净后，执行 `git merge --no-ff --no-commit "$U"`。只在这里解决冲突；非冲突错误即停。
5. 用 `git ls-files -u` 查冲突；`git show :1:<路径>` / `:2:<路径>` / `:3:<路径>` 分别读共同版本、fork、上游（删除侧可能没有条目）。混合文件逐符号合两侧意图。保护行为被删、改名、改签名、改调度顺序，二进制双方都改，或须舍弃任一侧行为：**停并报 ID、路径、双方意图和待决定事项**。不整批选边，不因上游没有而删除。零文本冲突也要验行为。

## 3 · 验的是候选内容，不是旧 HEAD

- **先审差异：** `git ls-files -u` 须为空；读 `git diff --cached -M "$F"` 和 `git diff --cached -M "$U"`（合入了什么、还保住了什么），再看未暂存差异。`git diff --cached --check` 须成功。只审本次范围，不夹带重排、清理或默认值调整。
- **配置：** 从候选根运行 `"$PY" -m module.config.config_updater`，判断进程退出码及 `update_file:` 收尾。首次差异按定义、活动表和旧译文逐项审；不能把意外输出一把暂存。确认并逐路径暂存预期输出后再跑；`git diff --exit-code` 且 `git ls-files --others --exclude-standard` 为空才算复跑无变化。还须跑清单末尾的配置/资产快检（两线通用），并核 CFG 的基线差异；`master` 也不能免。
- **资产/业务：** 按清单验 OCR、资源写回及任务切换；仅 `dev` 再跑 `"$PY" dev_tools/mod_handler_test.py`，所有子套件退出 0，并核真实调度接线和回落。改动的 `.py` 用项目 Python `compile()`、`.json` 用 `json.load()` 检查。上游批次涉及的测试用兼容环境运行，报告 skip/缺依赖；不连接真实实例补测。纯文档改动无需运行无关业务测试。
- **锁定验收结果：** 要求未合并条目、未暂存差异、意外未跟踪文件都为空；记录 `T=$(git write-tree)`（仅候选，不是只读审查命令）。报告 `F/U/T`、冲突与受保护 ID 的证据；失败或必要项未验证不放行。候选内容再变就重审受影响项并重新记录 `T`。

## 4 · 提交、推送与运行版分开放行

- **提交：** 获准后在候选提交，记 `C=$(git rev-parse HEAD)`；核 `git rev-parse "$C^{tree}"` 等于 `T`，第一、二父依次是 `F`、`U`。不符即停。对 `dev`，回开发主工作树复核当前分支是 `dev`、HEAD=`F` 且无新的跟踪改动，才 `git merge --ff-only "$C"`；不要对 `master` 在主工作树执行这一步。
- **推开发线：** 获准推对应 `TARGET` 后，重核线上旧头仍为 `F`、`C` 是已验提交。普通 `git push origin "$C:refs/heads/$TARGET"`，拒绝即停；用 `git ls-remote origin "refs/heads/$TARGET"` 核对结果。不推其他分支。
- **发运行版：** 只有明确授权发布 `ziyong` 后，才 `git fetch origin`，核 `origin/dev=C` 且 `git merge-base --is-ancestor origin/ziyong "$C"` 成功，再普通 `git push origin "$C:refs/heads/ziyong"` 并核远端头。运行克隆可能自动更新，推送本身就是发布；不替用户重启。需手动落到运行克隆时，先确认实例已停、分支 `ziyong`、工作树干净，再 fetch 并核 `origin/ziyong=C`、旧 HEAD 是 `C` 的祖先，最后 `git merge --ff-only "$C"`；已是 `C` 则不操作，任何分叉都停。
