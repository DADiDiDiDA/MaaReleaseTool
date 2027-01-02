# 更新记录 · maa 发布器 (MaaReleaseTool)

本文件收录功能与核查轮次的更新记录，新的在前。本项目**无版本号体系**，
以核查轮次与日期迭代；每轮的完整技术细节见 [README.md](README.md) 对应章节，
架构与硬约束见 [PROJECT.md](PROJECT.md)。

- 当前状态：必须管理员运行 + 错误处理完善 + 启动异常记录提示（2027-01-02）；全量审计（无版本变更）+ 发布前预检清单 + 发版失败项重试 + 草稿落盘 + 统一诊断已实现（2026-12-31）；项目列表与右侧操作区窄宽自适应

> **给 AI 的阅读提示**：本文件是变更索引，具体实现细节以 README 对应轮次章节与代码为准。
> 硬约束（预演严格只读、发版事务性、不 `reset --hard` 等）见 PROJECT.md §4。

## 2027-01-02（二）：crash.log 启动提示

- **启动异常记录提示**：`src/diag.py` 新增 `crash_recent()`——只读检查 `logs/crash.log` 最近 24 小时内是否有新异常（返回最后一条记录标题行与文件位置，超长行截断 200 字符）；`run()` 窗口显示后延迟 2.5 秒检测，有记录才写进运行日志「⚠ 检测到异常记录 · …」——异常多发生在上一次会话，只写日志等于没人发现。
- **验证**：新增仓库根 `verify_enh_20270102.py` 9 项全过（crash_recent 全分支 + 启动提示接线源断言）；`verify_admin_20270102.py`、`verify_smoke.py`、`check_docs.py` 回归通过。

## 2027-01-02：必须管理员运行 + 错误处理完善

- **必须管理员运行**：`src/MaaReleaseTool.spec` 加 `uac_admin=True`（exe 清单 `requireAdministrator`，启动弹 UAC，拒绝无法运行）；`src/diag.py` 新增 `is_admin()` / `elevation_command()`（`ENTRY_SCRIPT="main.py"`）/ `relaunch_as_admin()`；`src/maa_gui.py` 新增 `_ensure_admin()` 并在 `run()` 最前执行——源码方式未提权时用 `ShellExecuteW("runas")` 以管理员身份重启自己（`--elevated-retry` 防循环，拒绝 UAC 或提权失败退出码 5 并弹窗）；`src/main.py` 改为调用 `maa_gui.run_guarded()`。
- **错误处理完善**：`diag.write_crash_text()` 统一写 `logs/crash.log`（1MB 轮转）；新增 `diag.install_thread_hooks()`（`threading.excepthook` + `sys.unraisablehook`，幂等且链住已有钩子），`run()` 启动时安装；`run_guarded()` 捕获启动/运行异常写 crash.log 并弹窗后退出码 1（`main.py` 与直接跑 `maa_gui.py` 两条入口都走它）。
- **验证**：新增仓库根 `verify_admin_20270102.py` 全过；`verify_smoke.py`、`check_docs.py`、ruff 通过；重新打包部署 `MaaReleaseTool.exe` + `_internal/`（旧版移入回收站）。

## 2027-01-01：初始化首次发版 + README 修正

- **初始化首次发版**：操作区「① 同步 / 发版」新增同名动作（`maa_core.init_first_release()`）——远端无 `v*` tag（首次发版）时删除本地遗留、远端不存在的 `v*` tag；远端已有 tag 而 `interface.json` 版本落后时把 `version` 对齐到远端最新 tag（保留后缀与排版）。只改本地 tag / 版本号，不提交、不推送、不动其它文件；先弹确认框；远端查询失败不改动；`dry=True` 只报告不落盘。解决新克隆 / 迁移仓库（本地带旧 tag、远端无 tag、版本被重置为 1.0.0）预检「版本倒退 + tag 冲突」同时失败的问题。
- **README 修正**：§十七 发版历史路径改为程序目录（与 §二 / §十二 代码一致）；§五 补「仓库根目录 → 选择…」与排除文件夹「清空」；§二 输出面板补运行日志 5000 行上限；新增 §二十 初始化首次发版（原「给 AI 看的边界」顺延为 §二十一）；FAQ 补首次发版预检失败处理；`.gitignore` 忽略 `release_history.json`。
- **验证**：`verify_smoke.py` 新增「初始化首次发版」5 项断言全过；`check_docs.py`、`ruff` 通过；重新打包覆盖 `MaaReleaseTool.exe` + `_internal/`（旧版移入回收站）。

## 2027-01-01：项目列表与右侧操作区窄宽自适应

- **项目列表窄宽自适应**：`ProjectItemDelegate` 改为从右往左的两段排版（`_layout(show_status)`）——
  优先保证项目名与版本号完整，云端状态放不下时先截断、再整段隐藏（旧实现会把项目名压成
  「Co…」「MaydayTo…」）。修复最小宽度 980 下长项目名显示不全的问题。
- **去掉重复的 ✓**：干净项目的云端状态本身以 `✓` 结尾（如 `☁ v1.0.5 ✓`），右侧不再重复画独立
  `✓`；云端状态为空或空间不足被隐藏时才回退显示 `✓`。
- **右侧操作区随窗口收窄**：`resizeEvent` 调用 `_sync_right_panel_width()`，窗口宽度 < 1140 时
  操作区由 300 收为 270（仍完整容纳最长按钮 / 复选框文案），多出的宽度让给项目列表与输出面板。
- **验证**：980×620 / 1120×700 / 1440×960、明暗双主题截图核对；`ruff` 与 `verify_smoke.py` 全绿。

## 2026-12-31：全量审计（无版本变更）

- 静态检查（含未使用导入 / 变量）0 告警；verify_smoke 全绿；全仓库无 `import *`，跨文件同名函数均在各自模块内使用、非冲突。
- 草稿落盘复测：保存 / 同名自动 `_2` 不覆盖 / 空内容返回空串，全部符合约定。
- 真实仓库只读预检复测：远端 / 分支 / 工作区检查正常，缺失 `assets/interface.json` 按预期报告（部署形态中 assets 在 exe 同级）；`format_preflight` 接收预检结果列表。

## 2026-12-31：发布前预检清单 + 发版失败项重试 + 草稿落盘 + 统一诊断

- **发布前预检清单**：新增 `maa_core.preflight_project(repo, min_one=True)`（逐项 6 检查：remote / branch / worktree / version / tag / interface，返回 `checks=[{id,label,status,detail}]`）与 `format_preflight(infos)`；界面「① 同步 / 发版」区新增按钮——线程池并行只读检查，输出「■ 项目  ✅ 预检通过 / ❌ 预检未通过」与每项图标（✅ / ⚠ / ❌），结果同时渲染到右侧预览区。**只读**，不改仓库。
- **同步发版先预检**：`_start_release()` 对每个项目先跑 `preflight_project`——有 fail 项直接跳过 `release_project`（不改仓库），日志逐项列出失败原因并标记「发布前预检未通过」；warn 项记录但照常发版；单项目失败不影响其他项目。
- **重试上次发版失败项**：记录上次发版失败的项目路径，新增「重试上次发版失败项 (N)」按钮（无失败项自动禁用）；点击只重跑失败项目（已成功的不会重复处理），已不存在的目录自动忽略并提示。
- **发布说明草稿落盘**：新增 `save_changelog_draft(project_texts)`——「生成发布说明草稿」除复制剪贴板外，把各项目草稿写入 `drafts/` 目录（`发布说明草稿_<时间>.md`，同名自动加 `_2` / `_3`，原子写），日志给出文件路径。
- **日志与诊断（跨程序统一）**：新增 `src/diag.py`——`log_dir()`（`APP_DIR/logs`）、`install_crash_hook()`（未捕获异常追加 `crash.log`）、`collect()`（最近 7 天日志 + 脱敏 `config.json` 摘要打成 zip，token 自动替换为 ***）；操作区新增「④ 诊断」：打开日志目录 / 导出诊断包。
- **常驻回归脚本**：新增仓库根 `verify_smoke.py`（ruff + 文档一致性 + 版本推算 / JSONC / 诊断包断言）与 `check_docs.py`（交叉引用 / 最新条目 / 本地链接一致性）。
- **验证**：专属 86 项断言全过（真实临时 git 仓库 + 裸远端测预检 11 场景 / 草稿落盘 14 项 / GUI 渲染与转义 / 发版拦截与重试只处理失败项）；跨程序回归全过；`verify_smoke.py` 全绿；ruff 通过。

## 2026-12-31：发版历史留痕 + 发布说明草稿生成

- **发版历史留痕**：新增 `maa_core.load_release_history()` / `record_release_history()` /
  `release_history_text()`——每次发版结束（成功 released / 失败 error）按项目写入
  `release_history.json`（模块上级目录，原子写，最多保留 200 条，坏文件自动留
  `.corrupt` 副本回空）。「① 同步 / 发版」区新增「查看发版历史」动作，弹日志展示最近
  50 条（✅ 成功 / ❌ 失败 + 时间 + 版本 / 原因）。
- **发布说明草稿生成**：新增 `maa_core.generate_changelog(repo, limit=30)`——取最新 tag
  （或最近 N 条）到 HEAD 的提交列表，生成「## 更新说明（基于 vX，N 个提交）」开头的
  Markdown 草稿；无新提交返回空串（不编造内容）。「① 同步 / 发版」区新增「生成发布说明
  草稿」动作：逐项目生成并输出日志，全部项目的草稿汇总复制进剪贴板，方便直接粘贴进
  GitHub Release 编辑框。
- **验证**：专属 17 项断言全过（历史增删 / 上限 200 / 原子写 / 坏文件 .corrupt 回空 /
  深目录、真实 git 仓库 changelog 有无 tag / limit / 空提交 / 非仓库、GUI 按钮与
  handler、released / error 均留痕）；ruff 通过。

## 2026-12-31：预演发版 + 令牌预检

- **预演发版（只演不写）**：「① 同步 / 发版」区新增动作。对全部项目走一遍与「同步发版」
  完全相同的预检流程，但**不改任何文件、不提交、不打 tag、不推送**；结尾汇总
  「可发版 N / 跳过 M / 预检失败 K，共 T 个项目（未修改任何文件、未提交、未打 tag、未推送）」。
  有提交算 1.0.1、未提交改动计入且保留、干净无新提交返回跳过、版本缺失预检报错不动仓库。
- **令牌预检**：新增 `validate_token(token, use_proxy, timeout)`（`GET /user` + Bearer）：
  空令牌不发请求直接返回；200 → 有效（显示账号名）；401 → 无效或已过期；403 → 拒绝或权限不足；
  其它 HTTP / 网络异常 → 「无法确认」。页面上填了令牌时 `on_release()` 发版前先预检——
  预检失败直接中止并写「已中止发版（未提交任何改动）」；不确定（网络异常）时警告但不拦。
- **界面**：「③ 检查 / 校验（只读）」区新增「检查令牌」按钮（留空令牌时只说明
  「发版走 gh CLI 本机凭据，不受影响」）；令牌输入框占位文案改为说明预检用途。
- **验证**：39 项断言全部通过（validate_token 各 HTTP 码 / URLError / 空令牌 / Bearer 头 /
  use_proxy 透传；真实 git 仓库 dry 不提交不打 tag 不改版本；UI 动作区按钮在位）；ruff 通过。

## 第十六轮核查（README §十六）

按 10 个角度核查，修复 12 项。要点：git / gh 超时改进程树终止（修复孙进程持有管道导致
超时形同虚设）；「直连」覆盖 git config 里的各类代理键；发版基线只取 `--merged HEAD`；
预发布排序按 semver 逐段比较等。

## 第十五轮核查（README §十五）

15 个角度核查，修复 6 项：Release tag 基线按版本号取最新、`+metadata` 不参与排序、
未使用图片引用匹配忽略大小写、镜像测速内容校验、「待推N」改警告色、单实例 last error 误判。

## 第九 ~ 十四轮（README §九 ~ §十四）

场景核查补强、流水线批量处理规则（post_delay / max_hit）、Release 检查网页回退通道、
tag 解析边界与预览标签时序、Release 返回值语义与云端状态配色。细节见 README 对应章节。
