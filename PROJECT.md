# Maa 批量发布工具（MaaReleaseTool）· AI 接手须知与项目地图

> 面向接手本项目的 AI / 新维护者。目标：5 分钟内建立系统模型、知道哪些约束不能破、改完怎么验证。
> 用户视角见 [README.md](README.md)；源码仓库 [DADiDiDiDA/MaaReleaseTool](https://github.com/DADiDiDiDA/MaaReleaseTool)。
> 版本口径：代码无独立版本号常量（以 git HEAD 为准），本文件不编造版本号。
> 正文 §1–§9 为当前事实（权威）；文末「附录」保留原《PROJECT.md》全文与逐轮核查记录，
> 章节编号沿用原版。附录与正文冲突时以正文与代码为准。

---

## 1. 30 秒看懂

| 问题 | 答案 |
| --- | --- |
| 解决什么 | 批量管理 `D:\Automate\Git-Maawork` 下的 MaaFramework 项目：提交/推送、按提交数递增版本并发版、给流水线节点补 `post_delay` / `max_hit`、检查未使用图片、校验 `interface.json`、检查 Release 与云端版本状态。交互模型：**扫描 → 勾选 → 预览 → 执行** |
| 不做什么 | 不做游戏日常检查或程序更新；加速站不支持 `git push`；不解析运行时拼接的图片资源路径；不校验 `[Anchor]` 锚点本身 |
| 入口在哪 | `src/main.py`（仅调用 `maa_gui.run()`）；GUI `src/maa_gui.py:530 MainWindow`；核心 `src/maa_core.py`（纯逻辑，不依赖 GUI）；Token 加密 `src/secure_store.py`；网络加速 `src/netaccel.py`；主题 `src/theme.py` |
| 关键风险 | 这是**会改写多个 git 仓库并推送/打 tag** 的工具：`preview_project()` 与 `dry=True` 必须严格只读；发版预检与失败回滚是硬约束，改代码前务必读 §4 |
| 配置与日志 | `config.json` 与 `logs/YYYY-MM-DD.log` 位于 `APP_DIR`（exe 同目录；源码运行时项目根），见 `src/maa_gui.py:51`；运行日志按天分文件、启动即清理，**最多保留 7 天**（`cleanup_old_logs()` `src/maa_gui.py:60`） |

## 2. 系统模型

**分层与线程模型**：

```
用户操作（勾选项目、点按钮）
  → MainWindow.on_xxx / _run(status, job)（src/maa_gui.py:1137）
  → 后台线程执行 job()，只调用 maa_core 纯函数与 log 回调
  → Bridge(QObject) 信号桥（log / refresh / preview）emit 回主线程
  → 主线程 _on_log / _on_refresh / _on_preview 更新控件、写 logs/YYYY-MM-DD.log
```

- `maa_core.py` 不依赖 GUI：只接收 `log` 回调与 `dry` 开关，可独立测试。
- 后台线程只 `emit`，不直接碰控件；`_closing` 标志阻止关闭期间的延迟信号触碰已销毁控件。
- 单任务互斥 `running`；扫描期间再点刷新走 `_refresh_pending` 排队，`_on_done()` 后补跑。

**核心数据流**：

```
find_projects(root, depth, exclude) → 每个子目录为一个项目（root 自身不作为项目）
  ├─ project_status / unpushed_count / build_commit_message（git status --porcelain -uall）
  ├─ read_version(interface.json) → calc_version(old, commits_since_tag)
  ├─ release_tags()（git tag --merged HEAD，按版本号降序）→ 发版基线
  ├─ remote_tags(mode) → cloud_version_status()（☁ 状态七类）
  ├─ add_post_delay / add_max_hit_jumpback / find_unused_images / validate_interface
  └─ check_release()（gh → GitHub API → github.com 网页通道三级级联）
发版事务：预检（detached HEAD / tag 冲突 / 版本倒退 / 无远端）→ auto_commit → 写 version → commit → tag → push（含补推缺失 tag）
```

## 3. 模块职责表

| 文件 | 职责 | 关键入口 |
| --- | --- | --- |
| `src/main.py` | 入口（仅 `maa_gui.run()`） | `:1`–`:6` |
| `src/diag.py` | 统一诊断：日志目录 `log_dir()`（`APP_DIR/logs`）、崩溃钩子写 `crash.log`、`collect()` 导出脱敏诊断包（最近 7 天日志 + 配置摘要）、`open_log_dir()`；不依赖 Qt | `log_dir()`、`install_crash_hook()`、`collect()` |
| `src/maa_gui.py` | PySide6 界面、自绘标题栏、项目列表与云端状态绘制、输出面板（预览/日志 自动切换）、线程调度、配置持久化、单实例、日志落盘与 7 天清理 | `DEFAULT_ROOT` `:46`、`WINDOW_TITLE` `:47`、`APP_DIR` `:51`、`LOG_DIR` `:55`、`cleanup_old_logs()` `:60`、`append_log_file()` `:76`、`acquire_single_instance()` `:118`、`Bridge` `:160`、`ProjectItemDelegate` `:311`、`MainWindow` `:530`、`_load_config()` `:626`、`_save_config()` `:710`、`_run()` `:1137`、`refresh_projects()` `:1170`、`on_release()` `:1469`、`on_preview()` `:1529`、`run()` `:1692` |
| `src/maa_core.py` | 纯业务核心：git 封装与进程树超时、版本计算与读写、发版事务、commit 信息、流水线改写、图片/格式校验、Release 三通道、云端状态、镜像与网络模式 | `VERSION_RE` `:54`、`REF_KEYS` `:60`、`_run_tree()` `:108`、`_configured_proxy_keys()` `:141`、`git()` `:160`、`git_push()` `:213`、`find_projects()` `:288`、`project_status()` `:357`、`loads_relaxed()` `:458`、`_version_match()` `:531`、`_top_level_version_span()` `:582`、`read_version()` `:656`、`write_version()` `:665`、`calc_version()` `:686`、`release_tags()` `:720`、`remote_tags()` `:771`、`cloud_version_status()` `:807`、`build_commit_message()` `:930`、`push_project()` `:1055`、`release_project()` `:1098`、`resource_dirs()` `:1255`、`add_post_delay()` `:1420`、`collect_jumpback_refs()` `:1452`、`add_max_hit_jumpback()` `:1511`、`find_unused_images()` `:1573`、`validate_interface()` `:1663`、`check_release_web()` `:1805`、`check_release()` `:1887`、`preview_project()` `:2012`、`validate_token(token, use_proxy, timeout)`（GET api.github.com/user + Bearer；空令牌不发请求返回 ok=False；200 → 有效（账号 x）；401 → 无效过期；403 → 拒绝/权限不足；其它 HTTP / 网络异常 → ok=None 无法确认） |
| `src/secure_store.py` | Token 的 Windows DPAPI 加密/解密（`dpapi:v1:<base64>`，`UI_FORBIDDEN`） | `PREFIX` `:13`、`protect()` / `unprotect()` |
| `src/netaccel.py` | 社区加速节点拉取与镜像测速（只读用途，不用于 push） | `fetch_community_nodes()`、`probe_mirrors()` |
| `src/theme.py` | 明暗两套调色板与 QSS、spin 箭头素材选择、系统明暗探测 `system_is_dark()`（Qt `styleHints().colorScheme()` 优先，回退注册表 `AppsUseLightTheme`，失败按深色） | `spin_up_src()` `:18`、`spin_down_src()` `:25`、`ThemeState.set_system_dark()` `:219`、`system_is_dark()` `:235` |
| `src/backdrop.py` | 亚克力背景（壁纸模糊 → 叠主题色，缓存键含壁纸路径 + mtime） | `render()` |
| `src/make_assets.py` / `src/build.bat` / `src/requirements.txt` | 素材生成（含 4 个 spin 箭头）/ 一键 onedir 打包并复制 exe + `_internal\` 到上级目录 / 依赖清单 | — |

## 4. 关键不变量（改代码前必须看）

| 不变量（一句话） | 代码位置 |
| --- | --- |
| `preview_project()` 与 `dry=True` 严格只读：不 commit、不改文件；有 tag 时把「待提交改动合并的 1 个提交」计入，无 tag 首次发版按 0 个提交计算。页面上填了令牌时 `on_release()` 先 `validate_token()`：ok=False 直接中止（日志「已中止发版（未提交任何改动）」），ok=None 警告继续 | `src/maa_core.py:1098 release_project()` / `:2012 preview_project()`、`src/maa_gui.py on_release()` / `on_release_dry()` / `on_check_token()` |
| 发版顺序「预检 → auto_commit → 写 version → commit → tag → push」；预检含 detached HEAD、tag 冲突、版本倒退、无远端且失败时不动工作区 | `src/maa_core.py:1098` |
| 写版本号后 `add`/`commit` 失败必须把版本写回旧值并重新暂存；**绝不使用 `reset --hard`** | `src/maa_core.py:1098` |
| 发版基线 `release_tags()` 只取 `--merged HEAD` 且按版本号降序；`_version_sort_key` 忽略 `+metadata`，预发布按 semver 逐段比较 | `src/maa_core.py:720` / `:743` |
| 版本号只改数字主体（`末位 + 提交数`，满 9 进位，可选 `≥1.0.0`），后缀原样拼接；`VERSION_LINE_RE` + `_comment_spans()` 排除块注释内伪 version，按最小缩进/根对象深度定位顶层 version | `src/maa_core.py:686 calc_version()` / `:531 _version_match()` / `:582 _top_level_version_span()` |
| 补推扫描当前分支历史上全部「本地有、远端缺失」的 `v*` tag；`remote_tags()` 返回 `[]`（无远端）/`None`（检查失败未知）/`list` 三态，未知时保守跳过 | `src/maa_core.py:771 remote_tags()` / `:1098` |
| 网络模式三态（auto/direct/proxy）统一透传 git / gh / urllib / 社区节点 / 测速 / `remote_tags`；`use_proxy=False` 时清空环境代理并 `-c <配置代理键>=` 覆盖 `git config` | `src/maa_core.py:99 make_env()` / `:141` / `:160` / `:1791 _http_opener()` |
| git/gh 网络命令超时必须走 `_run_tree()`（`communicate(timeout)` + `taskkill /T /F` 终止进程树），不可「先 wait 再读管道」（大输出死锁） | `src/maa_core.py:108 _run_tree()` |
| 流水线改写保留 BOM、缩进（空格/Tab）、CRLF/LF、结尾换行与单行紧凑格式；含注释文件跳过并告警；`dry=True` 只读 | `src/maa_core.py:1339 pipeline_meta()` / `:1374 dump_pipeline()` / `:1420` / `:1511` |
| JumpBack 引用收集覆盖 `REF_KEYS` 六个跳转字段，单值与数组归一，并同时识别 `"[JumpBack]名字"` 与 `{"name":"...","jump_back":true}` | `src/maa_core.py:60 REF_KEYS` / `:1452 collect_jumpback_refs()` |
| `loads_relaxed()` 支持 `//`、`/* */` 注释与尾随逗号；尾随逗号清理只作用于字符串外（`_strip_trailing_commas()`），未闭合块注释直接报错 | `src/maa_core.py:418` / `:458` |
| `resource_dirs()` 解析 `resource[].path` 并拒绝指向项目外的路径；先替换 `${PROJECT_DIR}` 再替换 `{PROJECT_DIR}` | `src/maa_core.py:1255` |
| 未使用图片比对文件名（忽略大小写）带边界兜底，避免 `icon.png` / `new_icon.png` 子串误判 | `src/maa_core.py:1573 find_unused_images()` |
| Release 三通道级联 `gh → API → 网页`，gh 传输层错误跳过 API；仅非空字符串 tag 算成功；网页通道 tag 正则收紧为 `[^"'<>\s?#]+` | `src/maa_core.py:1887 check_release()` / `:1805 check_release_web()` |
| Token 只以 `dpapi:v1:<base64>` 存 `token_enc`；加密不可用只在内存使用、绝不退回明文；旧明文 `token` 启动时迁移并抹除 | `src/secure_store.py`、`src/maa_gui.py:634 _apply_config()` / `:710 _save_config()` |
| 后台线程只 emit 信号，主线程 `_on_log` 统一写文件；`_closing` 抑制关闭期信号；单实例互斥体名绑定 `APP_DIR` 哈希且 `CreateMutexW` 前 `set_last_error(0)` | `src/maa_gui.py:118` / `:1112` / `:1137` |

## 5. 常见坑（现象 → 原因 → 怎么避免）

| 现象 | 原因 | 怎么避免 |
| --- | --- | --- |
| 「预览说要发版，实际报无远端」 | 预检遗漏远端检查 | 无远端时预览告警，推送/发版直接报错且不提交、不打 tag |
| 版本号虚高 | 侧分支手工补打的高版本 tag 成为基线 | `release_tags()` 只取 `--merged HEAD` 并按版本号降序 |
| 发版后本地 tag 一直没推上去 | 只看最高 tag、或 `ls-remote` 走代理与推送策略不一致 | 补推全量扫描 HEAD 可达缺失 tag，`remote_tags(mode=)` 与 `git_push(mode=)` 同策略 |
| 选「直连」但仍走代理 | 环境变量只影响继承 env，git config 代理仍生效 | `_configured_proxy_keys()` 逐个 `-c <键>=` 空值覆盖 |
| 设了超时仍等 20 多秒 | Windows 上 `subprocess.run(timeout=)` 只杀直接子进程，孙进程持有管道 | `_run_tree()` + `taskkill /T /F`，边读管道边等待 |
| 紧凑 JSON 被展开成多行 / BOM 丢失 | 未按原文件元数据写回 | `pipeline_meta()` + `dump_pipeline()` 保真；紧凑文件按紧凑写回 |
| 块注释里的伪 version 行被改 | 行首正则命中注释内容 | `_comment_spans()` / `_skip_ws_comments()` 注释感知 |
| 含注释的 pipeline 改完丢注释 | 重写会丢注释 | 含注释文件跳过重写并给 `⚠️` 告警 |
| `icon.png` 被 `new_icon.png` 引用却没报未使用 | 子串误判 | 带边界匹配 + 忽略大小写 |
| 网页通道解析出 `v1.2.3">v1.2.3</a>` | 服务器 200 返回 HTML 正文，旧正则含 `>` | tag 正则收紧为 `[^"'<>\s?#]+` |
| 「最新 Release：None」 | gh/API 返回 `{}`/`[]`/`null` 或空 tagName 被当成功 | 仅非空字符串 tag 算成功，否则回退下一通道 |
| 预览完成后标签又跳回「运行日志」 | `on_preview()` 先 emit preview 后 emit 完成日志 | 先 `log("✅ 预览完成")` 再 emit preview |
| 换壁纸后背景不刷新 | 背景缓存未失效 | 缓存键并入壁纸路径 + mtime |
| 上次全屏退出，重启后记忆被冲掉 | 启动期 Token 迁移重写配置时窗口未 show，`isMaximized()` 恒 False | `_save_config()` 不可见时沿用 `_start_maximized` |
| 只复制了 `MaaReleaseTool.exe` 后双击起不来 / 图标缺失 | onedir 依赖同级 `_internal\`（DLL、PySide6、图标与 7 个素材都在其中） | 部署/迁移时 `MaaReleaseTool.exe` 与 `_internal\` 一起复制 |

## 6. 配置与状态文件

`APP_DIR`（`src/maa_gui.py:51`）：exe 同目录（源码运行时为项目根目录）。

| 文件 | 写方 / 读方 | 损坏或回落行为 |
| --- | --- | --- |
| `config.json` | `MainWindow._save_config()` 写、`_load_config()` 读 | 内容含 `root`、`depth`、`exclude`、`net`、`min_one`、`preview_release`、`theme_mode`、`geometry`、`maximized`、`token_enc`；500 ms 防抖（窗口几何 700 ms），`.json.tmp` + `os.replace` 原子替换，内容不变不写；损坏/非对象/无权限回默认字典，不阻塞启动 |
| `logs/YYYY-MM-DD.log` | `_on_log()` 主线程统一追加 `[HH:MM:SS]` 前缀 | 写失败静默忽略；`cleanup_old_logs()` 删除 mtime 超过 `LOG_RETENTION_DAYS=7` 天的 `*.log`，启动与每天首次写日志各执行一次 |
| `token_enc` 密文 | `secure_store.protect()` 写、`unprotect()` 读 | 损坏/换用户/换机器无法解密时提示重新填写；旧明文 `token` 启动时迁移并抹除；DPAPI 不可用仅内存有效 |

## 7. 怎么扩展

| 扩展点 | 固定接点 |
| --- | --- |
| 新增跳转字段 / JumpBack 写法 | `src/maa_core.py:60 REF_KEYS` + `:1452 collect_jumpback_refs()`；`validate_interface()` 与 `add_max_hit_jumpback()` 共用 |
| 新增流水线批量规则 | `add_post_delay()` / `add_max_hit_jumpback()` 同构函数（`dry` 参数、原排版保真、幂等），GUI 在 `src/maa_gui.py:_build_ui()` 加按钮与 `on_xxx` |
| 新增校验项 | `src/maa_core.py:1663 validate_interface()`，只读、逐项收集错误 |
| 新增网络通道或模式 | `check_release()` 级联与 `mode` 三态（auto/direct/proxy），所有通道统一用 `_http_opener(use_proxy)` / `make_env(use_proxy)` |
| 新增配置项 | `src/maa_gui.py:_apply_config()` 读 + `_save_config()` 写；缺省值须保证残缺配置仍可启动 |
| 新增随包素材 | `src/build.bat` 与 `README.md` 手动命令的 `--add-data` 清单同步；配色 `accent_on` 变化时重跑 `src/make_assets.py` |

## 8. 怎么验证

```bat
python verify_smoke.py
python check_docs.py
python -m py_compile src/*.py
cd src
build.bat
```

- 常驻回归脚本：仓库根 `verify_smoke.py`（ruff F/B/E9 + 文档一致性 + 版本推算 / JSONC / 诊断包纯逻辑）与 `check_docs.py`（README / PROJECT / update 交叉引用、最新条目日期、本地链接）。

- 关键冒烟清单（原 §10）：14 个项目能列出且默认全选；单击/双击勾选只切换一次；**生成结果预览前后逐文件哈希一致（只读）**；设置 0.5 s 内写 `config.json`、重启恢复；最大化→关闭→重启仍最大化；Token 落盘仅 `token_enc`；单实例再启动唤起旧窗口。
- 回归手法：临时 git 仓库（含裸仓库远端）覆盖发版事务/补推/预检/失败回滚；14 个真实项目只读预览对比哈希；`check_release` 三通道用 mock 注入异常；GUI 用离屏 `QT_QPA_PLATFORM=offscreen` 验证信号/配置/生命周期。
- 部署：`build.bat` 打包（onedir）后自动把 `dist\MaaReleaseTool\MaaReleaseTool.exe` 与 `_internal\` 复制到上级目录；旧 exe 先中断并移入回收站，再覆盖（用户部署约定）；`MaaReleaseTool.exe` 与 `_internal\` 必须同级整体复制。

## 9. 已知边界与未验证项

**已知边界**：
- 版本号支持 `x.y.z` 及 `-pre` / `+meta` 后缀；纯文本版本（如 `latest`）报错。
- 加速站只读，不支持 `git push`；网络连 GitHub 写入本身不通时无法绕过。
- 单实例互斥体按 `APP_DIR` 哈希区分：不同目录副本可同时运行，各写各的配置。
- Token DPAPI 密文绑定当前 Windows 用户 + 机器；换用户/机器需重新填写。
- 未使用图片只比对文件名文本（带边界、忽略大小写），不解析运行时拼接路径；同名图片在不同子目录按文件名去重。
- 云端版本只统计 `vX.Y.Z[-后缀]` tag，按版本号语义取最新；无网络/超时/权限不足显示「查询失败」，不阻断本地操作。
- 格式核对跳过 `[Anchor]` 等特殊引用，锚点本身不做存在性校验。
- 紧凑 JSON 顶层 version 定位依赖 `loads_relaxed()` 能正确解析（极端重复顶层 version 键以解析结果为准）。
- **onedir 分发**：`MaaReleaseTool.exe` 必须与同级 `_internal\` 一起部署/移动，单独拷走 exe 不能运行；`APP_DIR` 取 exe 所在目录（不是 `_internal\`），`sys._MEIPASS` 指向 `_internal\`；未做代码签名与多版本 Windows 矩阵实测。
- **主题模式**：`theme_mode` 支持 `auto`（跟随系统）/ `light` / `dark`；启动时 `set_system_dark(system_is_dark())`，「跟随系统」用 `MainWindow._init_theme_watch()`（Qt `colorSchemeChanged` 信号 + 4 秒 `_poll_system_theme()` 轮询兜底）响应系统明暗变化，标题栏明暗按钮弹出 `_build_theme_menu()` 互斥菜单并即时保存；离屏实测菜单勾选、三种模式切换与系统明暗翻转后重刷主题均正常。

**未验证 / 待验证（不要写成通过）**：
- 本轮 onedir 打包改造已完成 `build.bat` 构建、部署与启动冒烟（窗口存活 6 秒）；未重新运行真实 14 项目端到端预览与真实 git push/发版；历史轮次结论见附录 §12–§17，保留为当时实测记录。
- 「跟随系统」主题仅离屏验证，真实系统切换深色/浅色模式时的桌面观感（亚克力背景、素材切换）未人工验收。

---

# 附录：原《PROJECT.md》全文与逐轮核查记录（原文保留）

> 以下章节编号属于原始文档，与正文 §1–§9 无关。其中 §10「`--add-data` 三个素材文件」已被
> `src/build.bat` 的 7 个素材（含 4 个 spin 箭头）取代；§12.2 提到的 `tag_on_remote()` 已在
> 后续版本移除，改由 `remote_tags()` 全量扫描；早期轮次中的 `tag_on_remote` / `ok` 配色等
> 描述均为当时记录。判断当前实现请以正文 §1–§9 与代码为准。

---

# PROJECT.md — Maa 批量发布工具

> 面向维护者的设计说明。用户使用请看 [README.md](README.md)。

## 1. 它解决什么问题

`D:\Automate\Git-Maawork` 下同时维护十几个 MaaFramework 项目。日常重复动作包括：
提交并推送、按提交数递增版本并发版、给流水线节点补 `post_delay` / `max_hit`、
检查未使用图片、校验 `interface.json`。手工逐个仓库操作既慢又容易漏。

本工具把这些动作做成一个桌面面板：**扫描 → 勾选 → 预览 → 执行**。
除 `git push` / Release 查询 / 云端版本 tag 查询外，其余操作都在本地完成。

## 2. 设计原则

| 原则 | 落地方式 |
|---|---|
| 危险操作可预演 | 「结果预览」全程只读，`dry=True` 统计改写量，不落盘 |
| 不破坏原文件 | 版本号按行正则替换，保留注释、缩进、换行符与 BOM；流水线按 JSON 原样重写 |
| 失败可恢复 | 推送/tag 失败给出可复制的重试命令；本地 tag 未推远端时下次自动补推 |
| 界面不卡死 | 所有耗时操作在后台线程，主线程只收日志/结果信号 |
| 配置即状态 | 根目录、深度、排除、Token、网络、选项、主题、窗口几何全部持久化 |
| 视觉克制 | 自绘无边框窗口 + 模糊背景；配色避开纯白/纯黑 |

## 3. 目录与模块

```
maa发布器/
├─ MaaReleaseTool.exe      打包产物（双击运行）
├─ config.json             运行期生成的配置（首次启动或首次改动后出现）
├─ PROJECT.md              本文件（设计说明）
├─ README.md               用户手册
└─ src/                    源码
   ├─ main.py              入口（仅调用 maa_gui.run）
   ├─ maa_gui.py           PySide6 界面：窗口、列表（云端版本状态）、输出面板（预览/日志）、线程调度、配置
   ├─ maa_core.py          业务核心：git / 版本 / 流水线 / 校验 / Release
   ├─ netaccel.py          社区加速：节点拉取 + 镜像测速（只读用途）
   ├─ secure_store.py      Token 的 DPAPI 加密 / 解密（不落明文）
   ├─ theme.py             调色板与 QSS（含 refined 明暗两套）
   ├─ backdrop.py          亚克力背景（壁纸模糊 → 叠主题色）
   ├─ app.ico              程序图标（窗口 / 任务栏 / exe）
   ├─ tick_dark.png        复选框勾号（暗色）
   ├─ tick_light.png       复选框勾号（亮色）
   ├─ make_assets.py       图标与勾号生成脚本（Pillow，开发用）
   ├─ build.bat            一键打包（自动复制 exe 到上级目录）
   └─ requirements.txt     PySide6 / Pillow / PyInstaller
```

## 4. 分层与数据流

```
用户操作（勾选项目、点按钮）
        │
        ▼
MainWindow.on_xxx ──► _run(status, job) ──► 后台线程执行 job()
        │                                     │
        │  job 内只调用 maa_core 的纯函数        │ log()
        │                                     ▼
        │                              Bridge.log 信号（队列）
        ▼                                     │
   Bridge.refresh / preview 信号 ◄────────────┘
        │
        ▼
主线程更新列表 / 输出面板（预览 / 日志）/ 进度条
```

- **maa_core 不依赖 GUI**：只接收 `log` 回调与 `dry` 开关，便于单独测试。
- **Bridge** 是 `QObject` 信号桥；后台线程只 `emit`，不直接碰控件。
- `running` 标志保证同一时刻只有一个任务；扫描期间再点刷新会**排队**，任务结束后自动补跑。

## 5. 关键算法

### 5.1 版本号

```
新版本 = 旧版本末位 + 距上次 tag 的提交数
        末位满 9 → minor+1；minor 满 9 → major+1
        勾选「必须 ≥1」时，major<1 的结果改为 1.0.0
```

- 「距上次 tag 的提交数」= `git rev-list <最新tag>..HEAD --count`。
- 发版基线 `release_tags()` 只取 **HEAD 可达**（`git tag --merged HEAD`）的 tag：侧分支手工补打的高版本 tag 不再成为基线，不再把已发布的提交重复计入而推高版本号。
- 预发布后缀按 semver 语义逐段比较：纯数字段按数值（`beta.10 > beta.2`）、数字段小于非数字段、段数多者大；旧实现按字符串比较会排错。
- 无 tag（首次发版）也走同一函数（提交数按 0），保证「≥1」生效。
- 版本号允许预发布后缀（`1.0.0-beta.2`、`1.2.3+meta`）：`VERSION_RE` 分离「数字主体 + 后缀」，
  只对主体做加法、后缀原样拼接，因此 tag 保持 pre-release 语义。
- 非法格式（`1.0` / `v1.0.0` / 空后缀 `1.0.0-`）抛带可读原因的 `ValueError`，由 GUI 展示为该项目的失败项。
- 读/写版本用 `VERSION_LINE_RE`（兼容 2/4 空格缩进、可选后缀），并按「缩进最小」取顶层字段，避免命中嵌套 version；写入按精确位置替换，保留 BOM。
- **紧凑 / 单行 JSON**：行首正则匹配不到时，`_version_match()` 回退路径先用 `loads_relaxed()` 解析出顶层 version 的真实值，再用 `_top_level_version_span()` 以深度计数（根对象 depth==1）定位值区间。即使 `task` / `option` 中有同名同值的 version 也不会误命中；`_SpanMatch` 提供与 `re.Match` 一致的 `start/end/group` 接口，供 `write_version()` 复用同一套替换逻辑。

**发版事务性**：`release_project()` 的关键写入按顺序为「自动提交 → 算版本 → 写 version → commit → tag → push」。

- `dry=True` 与 `preview_project()` 全程不写仓库；首次发版（无 tag）两者都按 0 个提交计算，有 tag 时都把待提交的 1 个改动计入，保证「预览 = 实际」。
- 写版本号后若 `add` / `commit` 失败，捕获 `GitError` 并把该文件版本写回旧值、重新暂存，消除「版本已升、未打 tag」的中间态；**绝不使用 `reset --hard`**，避免误删用户原有提交。
- tag 已存在时 dry 与正式发版都提前检出并报错；tag 创建后 push 失败则给出可复制的重试命令，下次发版遇「本地有 tag、远端缺失」自动补推。
- tag 冲突检查放在写版本号之前，冲突时不会污染 `interface.json`；第十轮进一步把检查提前到「提交待提交改动之前」，预检失败时工作区保持原样。
- 无新提交、只补推本地 tag 时不读版本 / 不判新 tag 冲突：版本格式异常也不阻断补推。
- **补推的网络模式一致性**：补推前用 `remote_tags(mode=)` 一次拉取全量远端 tag（带 `mode` 参数：auto/direct/proxy），与 `git_push()` 同一套直连/代理策略——界面选「直连」时 `ls-remote` 同样强制直连，不会出现「推送走直连、检查却走代理」的割裂。返回**两态 + 失败**：列表=查到远端 tag、`[]`=无远端、`None`=检查失败（未知）。未知时保守跳过，避免在不确定的网络状态下盲目推送。
- **补推升级为全量扫描**：无新提交时一次 `ls-remote` 拉取全量远端 tag，把**当前分支历史上**（HEAD 可达）「本地有、远端没有」的 v* tag **全部**补推（旧实现只看最高 tag，更早的缺失 tag 会永远滞留本地；原单 tag 查询函数 `tag_on_remote()` 随之移除）；正常发版的推送步骤也会顺带补推这类历史缺失 tag，失败时的重试命令包含全部 tag。侧分支上尚未合并的本地 tag 可能是有意不推的，不在补推范围内。
- **版本倒退预检**：`interface.json` 的 version 落后于已发布 tag 时（如已发 v1.0.2、version 仍 1.0.0），算出的新版本会低于已有 tag——预检直接报错且不提交，预览同步告警，不再无提示地发出降版。
- **detached HEAD 预检**：推送 / 发版在动仓库之前检测游离 HEAD 并报错（预览告警），避免「提交成功、打 tag 成功、推送必然失败」的中间态。
- **预览的 tag 冲突不误报**：`preview_project()` 只在 `commits_since_tag > 0`（确实要打新 tag）时检查 `v<new>` 冲突。无新提交时发版走的是「补推已有 tag」分支，根本不打新 tag，即使本地已有同名 tag 也不是冲突；预览改用「无需升版 + 可能补推」的中性措辞，与补推行为对齐（曾误报「实际发版会失败」）。

### 5.2 提交信息

`build_commit_message()` 解析 `git status --porcelain -uall`：

1. 按路径归类：pipeline JSON / interface / 图片 / 文档 / workflow / 其他；
2. 区分新增、删除、修改（`??`、`A`、`D`、重命名取新路径）；
3. 生成一句话标题（`feat` / `docs` / `chore` 前缀；名称超过 3 个收敛为「等 N 个」）；
4. 文件数 > 3 时追加正文清单（最多列 20 个），便于回溯。

`project_status()` 同样使用 `-uall`：项目列表里的「改动 N」与提交信息的文件数一致。
早期列表只显示 `?? assets/resource/image/` 这 1 个目录，而提交正文列出 5 个文件，容易误判改动规模。

### 5.3 流水线批量改写

| 操作 | 命中条件 | 写入 |
|---|---|---|
| post_delay | 节点 `action.type` 非空且非 `DoNothing`，且**尚无** `post_delay` | `post_delay = 2000` |
| max_hit | 节点被任意 `next/interrupt/on_error/...` 以 JumpBack 引用，名字含「第二次」，且**尚无** `max_hit` | `max_hit = 25` |

- **JumpBack 引用收集覆盖官方全部写法**（第八、九轮）：`next` / `interrupt` / `on_error` / `timeout_next` / `exceeded_next` / `enabled_next`
  的类型按 MaaFramework 协议为 `string | NodeAttr | list<string | NodeAttr>`。因此跳转字段的值可能是单字符串、
  单个 `NodeAttr` 对象、数组或异质数组；JumpBack 有两种等价写法——前缀字符串 `"[JumpBack]名字"` 与
  节点属性对象 `{"name": "名字", "jump_back": true}`（v5.1 起推荐）。
  `collect_jumpback_refs()` 统一把单值归一为单元素列表，再同时处理字符串前缀与 `jump_back` 对象两种形式。
  旧实现只认「数组 + 前缀字符串」（第八轮修复），第九轮补齐 `interrupt` 这一常用跳转字段——
  这些字段中的 JumpBack 引用此前会被漏掉，导致对应「第二次」节点不被加 `max_hit`。

- `dry=True` 时只统计不写文件（结果预览用）。
- **发版 dry 也严格只读**：存在未提交改动时只记日志提示，不会先 commit（曾经会提交，属缺陷）。
  有 tag 时预览把「将被合并的这 1 个提交」计入版本；无 tag 首次发版按 0 个提交计算（与实际发版一致）。
- 解析支持 `//`、`/* */` 注释与尾随逗号；**未闭合块注释直接报错**，不静默吞内容。
- `loads_relaxed()` 的尾随逗号清理走字符串状态机 `_strip_trailing_commas()`，只在字符串外删除 `,]` / `,}`，
  不会把 `"a,}"` 之类的字符串内容改坏。
- `collect_jumpback_refs()` / `add_max_hit_jumpback()` 解析失败时都记录 `⚠️` 告警，预览会显示，不再静默跳过。
- 单个 JSON 解析失败只记录并跳过，不影响其它文件。
- **排版保真**：`pipeline_meta()` 读取原文件的 BOM、缩进（空格宽度或 Tab）、CRLF/LF、结尾换行，
  `dump_pipeline()` 按原样重写；第九轮补充**单行紧凑 JSON**识别：紧凑文件仍以紧凑格式写回，
  不再被展开成多行（此前会把 `{"A":{...}}` 重写成数十行，制造无意义 diff）。
  实测 3 个真实文件「加载→重写」字节完全一致，git diff 只显示新增的 `post_delay` / `max_hit` 行。
- **自定义资源目录**：`resource_dirs()` 解析 interface 中 `resource[].path`（支持 `{PROJECT_DIR}`），
  `pipeline_files()` 与图片检查共用同一套资源根，PI v2 的非标准目录也能维护；
  指向项目外的路径会被拒绝，避免误改其它目录。
- **含注释的文件不重写**（重写会丢注释）：跳过并在日志/预览中给出 `⚠️` 告警，绝不静默丢数据。

### 5.4 interface / pipeline 格式核对

按钮「核对代码格式」（原「验证 interface 有效性」）检查：

1. `assets/interface.json` 存在且可解析（允许 `//`、`/* */` 注释与尾随逗号）；
2. `version` 字段存在且符合 `x.y.z[-pre][+meta]` 格式；
3. 所有节点从 `resource_dirs()` 对应的 pipeline 目录收集（默认 `assets/resource/pipeline`，
   也支持 PI v2 `resource[].path` 的自定义目录）；
4. pipeline JSON 顶层必须为对象，节点配置必须为对象；
5. 跳转字段 `next` / `interrupt` / `on_error` / `timeout_next` / `exceeded_next` / `enabled_next`
   引用的普通节点必须存在；`[Anchor]` 等特殊引用跳过；
6. `task[].entry` 必须为字符串且节点存在；`task[].pipeline_override` 与
   `option.cases[].pipeline_override` 的键必须是已定义节点（第九轮补上任务级 override；
   第十一轮补上节点间引用与 JSON 结构 / 版本号格式）。

### 5.5 未使用图片

从 `resource_dirs()` 解析出的资源目录递归收集 `image/**` 下的图片（含子目录，早期版本只扫顶层会漏检）
→ 收集资源目录与 `assets/**/*.json` 全文 → 正则提取图片引用集 → 剩余文件名做**带边界**的子串兜底匹配。
边界判断避免「含空格的中文文件名」被正则漏提导致误报，同时修复 `icon.png` 被 `new_icon.png`
包含而被误判为「已引用」的漏报。覆盖 png/jpg/jpeg/webp/bmp。

### 5.6 镜像测速（只读用途）

内置 10 个加速前缀 + 社区节点列表（`hubporg/ghproxy-next`）→ 并发探测同一小文件 →
按耗时排序。**加速站不支持 `git push`**，因此推送/打 tag 仍走原始地址（直连，失败转代理）。

### 5.7 网络模式（统一透传）

界面上的「自动 / 直连 / 代理」对所有联网操作生效，不再只影响 git push：

- git：`make_env(False)` 清空 `http(s)_proxy` / `all_proxy`；
- `gh` CLI：传入同一份 env（有 Token 时再叠加 `GH_TOKEN`）；
- GitHub API：`ProxyHandler({})` 关闭 urllib 的默认环境代理；
- 网页通道：`_http_opener(use_proxy)` 统一构造 opener，`check_release_web()` 与 API 共用；
- 社区节点拉取 / 镜像测速：`fetch_community_nodes(use_proxy=)` 与 `probe_mirrors(use_proxy=)` 同步遵守；
- 补推前的远端 tag 检查：`remote_tags(mode=)` 与 `git_push(mode=)` 共用直连/代理策略（曾遗漏，界面选直连时 `ls-remote` 仍走代理）。

`use_proxy=None` 表示「自动」（跟随环境），False=直连，True=代理。
`mode` 的三态含义：auto=先直连、失败再代理；direct=仅直连；proxy=仅代理。

- **「直连」同时覆盖 git 自身配置**：环境变量只影响继承的 env，仓库 / 全局 `git config` 里的
  `http.proxy`、`remote.<name>.proxy`、`http.<url>.proxy` 不受其影响（曾出现界面选直连、`ls-remote`
  仍走配置代理）。`git()` 在 `use_proxy=False` 时先枚举配置里的全部代理键
  （`_configured_proxy_keys`），再逐个以 `-c <键>=` 空值覆盖，强制真正的直连。
- **子进程超时对整棵进程树生效**：`_run_tree()` 用 `communicate(timeout)` 边读管道边等待，
  超时后 `taskkill /T /F` 终止进程树——Windows 上 `subprocess.run(timeout=)` 只 kill 直接子进程，
  git 网络操作派生的 `git-remote-https` 等孙进程持有管道，要等 TCP 自然超时（实测 21s）才返回，
  设定的 timeout 形同虚设；gh 调用同样走该封装。注意不能用「先 `wait` 再读管道」的写法：
  git 输出超过管道缓冲区（约 4KB）时会互相等待而死锁。

### 5.8 云端版本状态

- `remote_tags(repo, timeout=12, mode=auto)`：`git ls-remote --tags --refs <远端>` 读取远端 tag，
  无远端返回 `[]`，网络 / 权限失败返回 `None`；遵守网络模式三态。
- `cloud_version_status(repo, local_version, mode)`：取合法 `v*` tag 中版本最高者，与本地 version 比较。
  排序键 `(major, minor, patch, 是否正式版, 后缀)`：同数字下正式版高于 `-pre`，`+meta` 不改变先后。
- 状态：`same` / `newer`（云端更高）/ `missing`（云端尚无当前版本）/ `no_tags` / `no_remote` /
  `error` / `invalid`，对应列表文案与颜色；完整说明进入条目 tooltip。
- 列表刷新时最多 8 路并发查询（不阻塞其它本地状态读取），不消耗 GitHub API 配额。

### 5.9 输出面板与日志策略

- 日志与结果预览合并为同一 `QGroupBox("输出")`，内部用 `QStackedWidget` + 两个切换按钮
  （`_show_output(0/1)`）；底部统一放进度条与状态标签。
- **自动切换**：`_on_log` 写入日志时切到「运行日志」，`_on_preview` 收到预览时切到「结果预览」；
  预览任务执行中日志实时可见，结束后自动回到预览。
- 批量推送只记录有改动 / 待推 / 失败 / 无远端的项目：`push_project()` 的 `uptodate` 分支不再输出
  「已是最新，无需推送」，GUI 预检 `project_status()` 无工作则跳过 `▶ 名称`，结尾汇总省略数量。
- **文件落盘**：每条日志除上屏外，还会以 `[HH:MM:SS]` 前缀追加写入 `logs/YYYY-MM-DD.log`
  （`LOG_DIR` 与 `config.json` 同级，跟随程序所在目录，便于携带排查）；写入统一在主线程
  `_on_log` 槽内完成，经信号队列串行化，后台线程只 emit 不写文件，避免多线程竞争。
- **7 天保留**：`cleanup_old_logs()` 删除修改时间早于 `LOG_RETENTION_DAYS=7` 天的 `*.log`；
  启动 `run()` 时执行一次，且每天首次写日志时再执行一次（`_log_cleaned_date` 防抖），
  文件写入失败一律静默忽略（不影响界面）。
- 布局：左侧项目列表最小 280px，输出面板最小 330px，右侧操作区固定 300px（窗口宽度 < 1140 时收窄为 270px）；
  项目列表行由 `ProjectItemDelegate` 自绘，窄栏按「状态 → 云端 → 版本 → 项目名」从右往左排版，
  空间不足先截断 / 隐藏云端状态，保证项目名与版本号完整；干净行云端状态自带 `✓` 时不再重复画独立 `✓`；
  去掉底部日志区后主区域占满剩余高度；默认窗口按屏幕可用区域自适应，上限 1440×960（不低于最小 980×620），
  最小 980×620；已有 `config.json` 的 `geometry` 优先恢复并夹到当前屏幕。

## 6. 并发与状态

- 单任务：`running` 互斥；`_run` 期间右侧操作按钮禁用。
- 排队刷新：`_refresh_pending`，`_on_done` 后补跑一次。
- 扫描容错：单个仓库读取失败只降级该行（版本 `?`、无状态标记），不中断整轮。
- 关闭窗口时若有任务在跑，弹窗确认后再退出（中断可能留下「已提交未推送」等中间态）。

## 7. 配置持久化

- 位置：与 exe 同级 `config.json`（源码运行时为项目根）。
- 触发：任一设置改动后 **500 ms 防抖**；窗口缩放/移动后 **700 ms**；最大化状态变化即时排队；关闭时立即写。
- 写入：先写 `config.json.tmp` 再 `os.replace` 原子替换；**内容与现有文件相同则跳过**。
- 读取：非对象、非法深度、空值等异常一律回落到默认值，不阻塞启动。
- **Token 加密**：`secure_store.py` 用 Windows DPAPI（`CryptProtectData`，用户态、`UI_FORBIDDEN`）
  加密为 `dpapi:v1:<base64>`，配置中只存 `token_enc`；密文绑定「当前用户 + 当前机器」，
  复制到别处无法解密。旧配置的明文 `token` 在启动时被读出并立即重写为密文（日志提示）。
  加密不可用时 Token 只在内存中保留、不落盘，绝不退回明文。

## 8. 单实例

- `acquire_single_instance()`：用命名互斥体 `Local\MaaReleaseTool_<APP_DIR 哈希>` 判定。
  名称与程序目录绑定 —— 同一份程序只允许一个实例，不同目录的副本互不影响。
- 已有实例时用 `FindWindowW(WINDOW_TITLE)` 找到窗口 → `ShowWindow(SW_RESTORE)` +
  `SetForegroundWindow` 切到前台，新进程静默退出；找不到窗口（例如最小化到其他桌面）则提示后退出。
- 互斥体句柄随进程结束释放，不会像 `QLocalServer` 那样留下需要清理的残留。

## 9. 失败处理矩阵

| 场景 | 行为 |
|---|---|
| 无 `gh` / 未登录 | 自动回退 GitHub API（有 Token 时带 Bearer） |
| `api.github.com` 被网络策略阻断（API 502 / 超时） | gh 同域名，报传输层错误时跳过 API，直接走 github.com 网页通道解析 `/releases/latest` 的 302 tag |
| 三通道都失败 | 日志分列 gh / api / 网页各自原因，给出「检查网络模式或填写有效 Token」的提示，不再只显示含糊的 api 错误 |
| 本地已存在 `v<新版本>` 的 tag（且有新提交要打该 tag） | 预览与发版前都检出并报错，不覆盖旧 tag；需手动处理后重试 |
| 无新提交、仅本地 tag 未推远端（补推场景） | 不打新 tag，不误报 tag 冲突；预览显示「无需升版 + 可能补推」，实际发版补推该 tag |
| 写版本号后 commit 失败 | 版本号写回旧值并撤销暂存；不 `reset --hard`，用户原有提交不受影响 |
| tag 创建后 push 失败 | 给出 `git push <远端> HEAD refs/tags/vX` 重试命令；下次发版遇「本地有 tag、远端缺失」自动补推 |
| JSON 含未闭合块注释 | 显式报错，不静默吞掉后续内容 |
| JSON 字符串里含 `,}` / `,]` | 尾随逗号清理只作用于字符串外，字符串内容原样保留 |
| 含注释的 pipeline 文件 | 跳过重写并给出 `⚠️` 告警（重写会丢注释），不静默改坏文件 |
| pipeline 解析失败 | post_delay / max_hit / JumpBack 引用收集三处都记录告警，预览中可见 |
| 仓库损坏导致 `git status` 失败 | 4 处 status 调用均 `check=True`，显式报错，不误判为「无改动」 |
| 扫描期间用户点了勾选 | 结果回填时以占位列表的当前勾选为准，不覆盖用户刚做的改动 |
| 启动期 Token 迁移重写配置 | 窗口未 show 时沿用启动记录的 `maximized`，不把「上次全屏退出」记忆冲成普通窗口 |
| 换壁纸后背景不刷新 | `backdrop.render()` 缓存键并入壁纸路径 + mtime 签名，换壁纸即失效重绘 |
| 勾选计数标签样式不生效 | `lbl_sel` 设置 `objectName="selCount"`，与 `QLabel#selCount` 的 QSS 规则对应 |
| 直连推送失败 | 「自动」模式下再试代理一次 |
| 本地已打 tag、远端缺失 | 发版识别并自动补推，而不是按「无新提交」跳过 |
| 补推前远端 tag 检查失败（网络不通 / 无远端） | `remote_tags()` 返回 `None`（未知），保守跳过补推，不盲目推送 |
| 补推/发版时的远端 tag 检查 | `remote_tags()` 与 `git_push()` 共用直连/代理策略，遵守界面所选网络模式 |
| 推送失败 | 日志给出 `git push <远端> HEAD refs/tags/vX` 重试命令（远端按实际 upstream 解析）；原因优先取 `! [rejected]` / `error:` / `fatal:` 关键行，不再被成片的 hint 行挤掉 |
| git 网络命令超时 | 子进程树终止（`communicate(timeout)` + `taskkill /T /F`），timeout 按设定值生效；不可达地址不再白等 TCP 自然超时 |
| 「直连」模式下 git config 有代理 | `http.proxy` / `remote.<name>.proxy` / `http.<url>.proxy` 逐个空值覆盖，配置代理不再穿透 |
| 新版本低于已发布 tag（version 落后） | 发版预检报错、不提交；预览同步告警，不发出降版 |
| detached HEAD | 推送 / 发版在动仓库前报错；预览告警 |
| upstream 不存在 / 无远端跟踪分支 | `unpushed_count()` 回退 `git log HEAD --not --remotes`；`project_status` 与 `push_project` 共用，不再把待推提交误判为 0 而跳过推送 |
| 远端名不是 `origin` | `push_remote()` 优先当前分支 upstream 所属远端，其次 `origin`，再其次第一个远端；push / ls-remote / release 查询都使用它 |
| 仓库没有配置任何远端 | `git remote` 为空时：不计「待推」；推送/发版直接报「未配置任何远端」且**不提交、不打 tag**，避免留下推不出去的中间态；预览同步给出告警，不出现「预览说要发版、实际报无远端」的落差 |
| 目录不存在 / 根目录为空 | 明确日志提示，不启动扫描；根目录为空时**同步清空列表与勾选**（含计数标签、`_scan_sig` 重置），避免用户点操作按钮时对上一轮残留的旧路径误操作 |
| 项目路径在扫描后被删除 / 移动 | `push_project` / `release_project` 返回 error，`preview_project` 在 error 字段记录原因，均不崩溃、不中断批量其余项 |
| 配置损坏 | 回默认值启动，不崩溃 |
| 配置同时有 `token_enc` 与旧明文 `token` | 以密文为准，并立即重写配置抹掉明文键 |
| 只有预发布版（`v1.0.0-beta`） | `/releases/latest` 与 `gh release view` 会跳过 pre-release；自动改查发布列表，避免误报「暂无 Release」 |
| 网络选择「直连」 | `git` 清空代理变量；`gh` 传清理后的 env；urllib 用 `ProxyHandler({})` 绕过系统代理；社区节点拉取与镜像测速同样遵守 |
| 关闭窗口时后台任务仍在跑 | `_closing` 标志阻止线程继续向已销毁控件发信号（用户取消关闭则标志不置位） |

## 10. 构建与验收

```bat
cd src
build.bat
```

打包参数：`--onefile --windowed --icon app.ico`，并 `--add-data` 三个素材文件。
产物约 67 MB，首次启动需解压 2–3 秒。

提交前的最小验收清单：

1. `python -m py_compile src/*.py` 全部通过；
2. 启动后 14 个项目都能列出，默认全选，计数正确；
3. 单击/双击勾选只切换一次；全选/反选/全不选计数正确；
4. 「生成结果预览」不改动任何文件（可用 mtime 或哈希对比）；
5. 改任一设置 0.5 s 内写入 `config.json`，重启后恢复；
6. 最大化 → 关闭 → 重启仍是最大化，按钮无重叠；
7. 填 Token 后 `config.json` 里只有 `token_enc`，无明文，重启能读回；
8. 已有窗口时再启动一次，旧窗口被切到前台且没有第二个实例。

## 11. 已知边界

- 版本号支持 `x.y.z` 与 `x.y.z-后缀`；纯文本无数字主体的版本（如 `latest`）仍会报错。
- 复选框勾号使用固定配色的 png；若改 `refined` 的 `accent_on`，需重跑 `make_assets.py`。
- 加速站只读；若你所在网络连 GitHub 写入本身不通，工具无法绕过。
- 单实例互斥体按程序目录区分：不同目录下的两份副本可以同时运行（各自写各自的配置）。
- Token 加密绑定当前 Windows 用户；换用户或换机器后旧密文无法解密，需重新填写。
- `release_tags()` 以 `creatordate` 倒序取最新 tag；轻量标签（lightweight）的时间来自所指向提交，极端情况下（手工在旧提交上补打 tag）排序可能与预期不同。
- 未使用图片只比对文件名文本（带边界），不解析运行时拼接的资源路径；同名图片放在不同子目录时按文件名去重计数。
- 紧凑 JSON 的 version 定位依赖顶层 version 的值可被 `loads_relaxed()` 正确解析；极端的重复键（同一对象内出现两个顶层 version）以 JSON 解析结果为准。
- 云端版本只统计形如 `vX.Y.Z[-后缀]` 的 tag，按版本号语义取最新（不是按创建时间）；无网络 / 超时 / 权限不足时显示「查询失败」，不阻断本地操作。
- 格式核对中的节点引用检查跳过 `[Anchor]` 等特殊引用；锚点本身由运行时解析，不做存在性校验。

## 12. 使用场景验证

第七轮以「不同使用场景」为主线做场景化核查（临时仓库 + 14 个真实项目只读预览），覆盖并确认：

| 场景 | 结论 |
|---|---|
| 补推：本地有 tag、远端缺失、无新提交 | 修复前预览误报「无需发版」且误报 tag 冲突；修复后显示「无需升版 + 可能补推」，冲突只在真要打新 tag 时告警 |
| 补推前远端检查：远端有 / 无 / 未知（网络失败） | 三态分别对应跳过 / 补推 / 保守跳过；未知时不再盲目推送 |
| 网络模式与补推检查 | `tag_on_remote()` 透传 auto/direct/proxy，界面选直连时 `ls-remote` 不再偷偷走代理 |
| 首次发版（无 tag）+ 有远端 + 版本 <1 | 预览与实际都按 0 提交、`≥1` 生效，版本一致 |
| 无 upstream / 新分支 / detached HEAD | `unpushed_count()` 回退统计均正确，预览无异常 |
| tag 真冲突（有新提交 + 同名新版本 tag 指向旧提交） | 预览告警 + 实际发版报错，两处一致 |
| 批处理部分失败 | 单个项目失败不影响同批其它项目 |
| 极简项目（无 pipeline / 空 JSON / 数组顶层） | post_delay / max_hit / 图片 / 校验 / 预览全部安全降级 |
| BOM + CRLF pipeline 写入 | BOM/CRLF/结尾换行保留，幂等（已有值不覆盖） |
| 扫描期勾选、重排、全选/反选/全不选 | 按路径保留勾选；计数标签与操作联动正确 |
| 配置修改即时保存 | 网络/深度/Token（DPAPI 密文，明文不入盘）/主题切换均即时落盘；清空 Token 后密文键移除 |

### 12.2 第八轮（继续使用场景核查）

| 场景 | 结论 |
|---|---|
| JumpBack 四种引用形态 | 数组+前缀字符串、单字符串 `next`/`on_error`、`jump_back:true` 对象、数组内带前缀对象——四类均能收集并加 `max_hit`；修复前后两类漏检 |
| 真实项目 JumpBack 引用形态普查 | 14 个项目的 157 个 pipeline json 中 `next` 全为数组（1922 处），无对象形式；新逻辑对既有项目完全兼容 |
| 无远端项目的预览 | 新增「未配置远端」告警，与实际发版报错误一致；有远端项目不误报 |
| 根目录清空后刷新 | 修复前只清 `self.projects`、UI 仍残留旧条目且保持勾选，点操作按钮会误对旧路径执行；修复后同步清空列表 / 勾选 / 计数 / `_scan_sig` |
| 根目录指向不存在的路径 | 列表与勾选即时清空，不误操作 |
| 项目路径在扫描后消失（删除 / 移动） | push / release 返回 error，preview 记录原因，均不崩溃 |
| 无提交仓库（unborn HEAD） | status / preview 不崩溃，提交并推送正常 |
| worktree（`.git` 为文件） | `find_projects` 正常识别为项目 |
| 根目录直接指向单个仓库 | 设计上只扫 root 的**子目录**（root 自身不作为项目）；这是工具「父目录批量管理」的既定语义，非缺陷 |
| 全部 14 项目 `validate_interface` | 0 问题；entry / pipeline_override 均为普通节点名，无 `文件/节点` 形式 |

说明：第八轮修复已打包并覆盖 `MaaReleaseTool.exe`（旧 exe 先移入回收站），`build.bat` 供本地重新构建使用。

### 12.3 第九轮（使用场景补强）

| 场景 | 结论 |
|---|---|
| `interrupt` 字段里的 JumpBack | 修复前 `REF_KEYS` 未包含 `interrupt`，`{"name":"第二次…","jump_back":true}` 不会被统计；修复后能正确加 `max_hit` |
| 未跟踪目录的状态计数 | `project_status()` 改用 `-uall`：5 个未跟踪图片不再只显示「改动 1」，与提交正文一致 |
| 单行紧凑 pipeline | `pipeline_meta()` 识别 `compact`，写回时不再从 1 行展开为多行；幂等 |
| Tab 缩进 pipeline | 缩进识别支持 Tab，`json.dumps(indent="\t")` 保留原风格；不再退化为 1 空格 |
| 图片名互为子串 | `icon.png` 只被 `new_icon.png` 引用时，修复前误判为已引用；带边界兜底后正确报未使用 |
| PI v2 自定义资源目录 | `resource_dirs()` 解析 `resource[].path` 与 `{PROJECT_DIR}`；pipeline / 图片 / 校验共用资源根，越界路径被拒绝 |
| 任务级 `pipeline_override` 校验 | 14 个真实项目中 4 处此前漏检；补上后能发现不存在的节点键，既有项目仍 0 问题 |
| 14 个真实项目只读预览回归 | 预览前后逐文件哈希一致；0 错误、0 告警、0 interface 问题、0 未使用图片 |
| DPAPI 不可用时的 Token 提示 | 即使配置内容未变化也提示「仅内存有效」，避免用户误以为已保存 |
| git push 失败诊断 | 保留最后 3 行错误，区分鉴权失败、非快进、tag 冲突等场景 |

说明：第九轮修复同步更新 `README.md` / `PROJECT.md`，并重新打包覆盖 `MaaReleaseTool.exe`。

### 12.4 第十轮（场景补强）

| 场景 | 结论 |
|---|---|
| 有未提交改动 + 目标 tag 已存在 | `release_project()` 在提交前预检并报错，工作区改动保持原样；旧实现会先 commit 再报冲突 |
| 有未提交改动 + version 格式非法 | 同样在提交前预检失败，不留预期外 commit |
| 无新提交、只补推本地 tag | 预检跳过版本读取与冲突判断；即使 version 非法也能正常补推，行为与旧版一致 |
| 首次发版 + version 非法 | 预检提前报错，不产生 commit |
| 正常发版 / 补推 / 首次发版 | 回归通过：版本递增、tag 推送、补推本地缺失 tag、≥1 规则均正确 |
| 关闭窗口时后台线程仍在投递信号 | `_on_log` / `_on_refresh` / `_on_preview` 统一检查 `_closing`，不再更新正在销毁的控件 |
| 排除规则输入全角分隔符 | `_excludes()` 与「添加排除」拆词同时支持 `; ； , ， 换行` |
| 远端 SSH / HTTPS 地址带尾部 `/` | `repo_slug()` 正则兼容，Release 检查不再误报无法解析 |
| 14 个真实项目只读预览 | 前后哈希一致，0 错误 / 0 告警 / 0 interface 问题 |

说明：第十轮修复同步更新 `README.md` / `PROJECT.md`，并重新打包覆盖 `MaaReleaseTool.exe`。

### 12.5 第十一轮（功能更新）

| 场景 | 结论 |
|---|---|
| 本地 version 与远端最新 tag 一致 | `cloud_version_status()` -> `same`，列表显示 `☁ vX.Y.Z ✓` |
| 云端 tag 版本更高 / 本地更高 | 分别显示 `☁ vX.Y.Z ↑` / `☁ 缺 vX.Y.Z`，颜色为 warning |
| 云端只有预发布版 | 排序时正式版 > `-pre`；本地正式版高于云端 beta 时归为 `missing` |
| 无 tag / 无远端 / tag 查询失败 / version 非法 | 无 tag 且本地有改动/待推 -> `待首发`（warning 色）；无 tag 且本地干净 -> `从未发布`（中性）；其余分别显示 `无远端` / `查询失败` / `版本异常`，不崩溃 |
| 单仓库真实远端查询 | 约 3.5 秒内返回并给出 `same`，遵守网络模式 |
| 真实 14 个项目云端版本批量查询 | 8 路并发约 4.4 秒完成，14/14 均为 `same` |
| 真实 14 个项目格式核对 | 新增 version 格式、JSON 结构、跳转引用校验后仍为 0 问题 |
| pipeline 引用 `[Anchor]` | 跳过锚点引用，不误报缺失节点 |
| 无改动项目推送日志 | `push_project()` 不再输出「已是最新」；GUI 预检后只列出有工作项目，结尾汇总省略数 |
| 输出面板标签 | 离屏实例化验证：两个标签、`QStackedWidget` 切换、对象名切换（soft/ghost）正常 |
| 自动切换 | `_on_log` 切运行日志，`_on_preview` 切结果预览；预览结束后停留在结果预览 |
| 离屏扫描流程 | 临时无远端仓库扫描完成，列表写入版本 / 云端状态 / tooltip，默认全选 |

说明：第十一轮功能已同步更新 `README.md` / `PROJECT.md`，并重新打包覆盖 `MaaReleaseTool.exe`。

## 13. 第十二轮：Release 检查网页回退通道

问题：当前部分网络环境只放行 `github.com` 网页、阻断 `api.github.com`（`api 出错：HTTP 502` 或超时），
且本机 gh CLI 的 keyring token 失效（两者都走 api.github.com），导致「检查 Release」始终失败。

修复（`maa_core.py`）：

1. **三通道级联**：`check_release()` 从 gh → API 两级扩展为 gh → API → `check_release_web()` 三级。
   - 网页通道访问 `https://github.com/<owner>/<repo>/releases/latest`，用不跟随重定向的 opener 读取 302
     `Location` 中的 `/releases/tag/<tag>` 并解析（含 URL 解码）；
   - 只有预发布时 latest 返回 404，回退 `/releases` 列表页取首个 tag；
   - 仓库改名（301 到新 owner/name 的 latest）最多跟随一次；
   - 公开仓库无需 Token，也不消耗 GitHub API 配额。
2. **传输层快跳过**：gh 报 502 / 超时 / 连接失败等传输错误时，判定 `transport_down`，跳过同样走 api.github.com 的
   API 通道，直接进入网页回退，省去确定性超时。
3. **统一 opener / 超时常量**：`_http_opener(use_proxy)` 供 API 与网页通道共用；`GH_TIMEOUT=15` /
   `API_TIMEOUT=10` / `WEB_TIMEOUT=15` 缩短失败等待。
4. **GUI 并行化**：`on_check_release` 与 `on_preview` 对多项目用 `ThreadPoolExecutor(max_workers=8)` 并行，
   `ex.map` 保序后按顺序输出日志 / 汇总，避免串行 6-7 分钟。
5. **可操作诊断**：三通道全失败时，错误文本分列 gh / api / 网页各自原因。

场景验证（第十二轮）：

| 场景 | 结果 |
|---|---|
| API 502 / 超时 + gh token 失效 | 全部经网页通道取到正确 tag，14/14 成功 |
| 单项目快速回退耗时 | 约 11 秒（gh ~9s + 网页 ~2s，API 已跳过） |
| 14 项目批量并行 | 约 32 秒完成（原预计 6-7 分钟） |
| 预发布 / 仓库改名 / 无 Release | latest 404 回退列表页；301 跟随一次；无 tag 返回 exists=False |
| 直连模式网页通道 | 显式关闭代理后 github.com 网页仍可达，302 解析正常 |
| 只读回归 | 14 项目 preview 前后哈希一致，0 错误 |

说明：第十二轮修复同步更新 `README.md` / `PROJECT.md`，并重新打包覆盖 `MaaReleaseTool.exe`。

## 14. 第十三轮：三轮核查（tag 解析边界 + 预览标签时序）

按「连续三次核查 → 打包覆盖」执行，覆盖核心逻辑 / GUI 线程 / 集成配置三条线。

三轮结论：

| 轮次 | 范围 | 结果 |
|---|---|---|
| 第一轮 | `maa_core.py` 纯函数与异常路径 | `calc_version` 进位（1.9.9+1→2.0.0、预发布后缀保留）、注释 JSON / 尾随逗号、顶层 version 定位、图片边界匹配在 14 个真实项目上均正确；确认 1 处 tag 解析边界缺陷 |
| 第二轮 | `maa_gui.py` 线程 / 配置 / 使用场景 | 配置往返、Token 迁移、关闭中信号抑制、8 路并行均正常；确认 1 处输出标签时序缺陷 |
| 第三轮 | 集成 / 只读验证 / 文档 | 3 项目只读预览前后哈希零变化、0 错误；主题配置、打包依赖、文档描述一致；auto 主题未接线但 UI 不提供该选项，不构成问题 |

修复 1（`maa_core.py` → `check_release_web()`）：

- `tag_from_location` 与列表页 `findall` 的正则由 `[^?#]+` 收紧为 `[^"'<>\s?#]+`。
- 根因：该函数既用于干净的 302 `Location` 头，也用于「服务器直接 200 返回页面」时的正文。
  旧正则会把 `<a href="/o/r/releases/tag/v1.2.3">v1.2.3</a>` 误解析为 `v1.2.3">v1.2.3</a>`，
  产出错误版本号；tag 名本身不含引号 / 尖括号 / 空白，收紧后不影响 Location 解析与 URL 编码 tag。
- 验证：干净 Location / HTML 正文 / 预发布编码 / 带 query / 带 fragment 五种输入全部解析正确。

修复 2（`maa_gui.py` → `on_preview()`）：

- 调整 emit 顺序：先 `self.log("✅ 预览完成")` 再 `self.bridge.preview.emit(...)`。
- 根因：`_on_log` 会切到「运行日志」、`_on_preview` 切回「结果预览」；原顺序 log 在 preview 之后，
  完成提示把标签抢回日志，与文档「预览生成完成后切回结果预览」的描述相悖。
- 验证：信号按 emit 顺序投递，最终停在结果预览，与 `README.md` / 本文前述章节一致。

说明：本轮修复同步更新 `README.md` / `PROJECT.md`，并重新打包覆盖 `MaaReleaseTool.exe`。

## 15. 第十四轮：三轮核查（Release 返回值语义 + 云端状态配色）

按「连续三次核查 → 打包覆盖」执行，覆盖网络通道边界 / GUI 绘制 / 集成配置三条线。

三轮结论：

| 轮次 | 范围 | 结果 |
|---|---|---|
| 第一轮 | `maa_core.py` 网络通道异常注入 | `repo_slug` 七种 URL 形态、级联顺序、全失败诊断均正确；确认 1 处返回值语义缺陷 |
| 第二轮 | `maa_gui.py` 自绘委托 / 交互 | 勾选委托双击抑制、单实例互斥、预览空状态、关闭流程均正常；确认 1 处配色缺陷 |
| 第三轮 | 打包 / 素材 / 文档 / 配置 | 图标文件头、打包参数、残缺配置默认值兼容均正常 |

修复 1（`maa_core.py` → `check_release()`）：

- gh 通道：`json.loads` 得到 `{}` / `[]` / `null` 时，旧代码直接 `d.get()` 会因非 dict 抛
  `AttributeError` 被误判为「gh 失败」；或 `tagName` 为空仍返回 `exists=True, tag=None`，
  GUI 显示「最新 Release：None」。改为仅当 tag 是非空字符串才算成功，否则落到回退通道。
- gh 列表 / API 通道：同样加 `isinstance` 防御与空 tag 校验；404 分支列表为空时不再武断返回
  「无 Release」，而是继续回退网页通道。
- 验证：`{}` / `[]` / `null` / 空 tagName 四种异常输入均不再误报 `exists=True`；
  正常 `v1.2.3` 路径不受影响；真实网络 3 项目仍经网页通道取到正确版本。

修复 2（`maa_gui.py` → `ProjectItemDelegate.paint()`）：

- 云端状态颜色判断的 `cloud_kind in ("ok",)` 改为 `("same", "ok")`。
- 根因：`cloud_version_status()` 返回的「云端一致」状态是 `same`（文本 `☁ vX.Y.Z ✓`），
  而绘制代码只认 `ok`（core 从不产出该值），导致一致状态始终显示灰色而非成功色。
  与 `newer`/`missing`（警告色）、`error`/`invalid`（危险色）的既有配色形成完整语义。

说明：本轮修复同步更新 `README.md` / `PROJECT.md`，并重新打包覆盖 `MaaReleaseTool.exe`。

## 16. 第十五轮：15 次连续核查（tag 口径 / metadata / 图片大小写 / 镜像校验 / 待推配色 / 单实例）

按「连续 15 次核查 → 打包覆盖」执行，每轮聚焦不同模块与场景：

| 轮次 | 范围 | 结论 |
|---|---|---|
| 01 | git 异常路径 | 无远端 / detached HEAD / 无 upstream / 损坏仓库均正确；发现 tag 排序口径缺陷 |
| 02 | 版本计算与 tag 规则 | calc_version 全边界正确；发现 metadata 参与比较的文档不一致 |
| 03 | pipeline JSON 保真 | BOM/CRLF/Tab/紧凑/注释跳过/dry 只读全部通过 |
| 04 | interface 格式校验 | 缺失字段 / 引用 / override / 特殊前缀全部正确 |
| 05 | 未使用图片检查 | 边界匹配正确；发现大小写敏感误报 |
| 06 | Release 三通道级联 | gh/API/web 回退、传输错误跳过、代理透传全部正确 |
| 07 | 镜像测速 | 并发/超时/去重正确；发现失效镜像「假快」问题 |
| 08 | 云端版本状态 | 12 场景全部正确；metadata 场景复现第 2 轮缺陷 |
| 09 | Token 安全存储 | DPAPI / 明文迁移 / 加密失败拒绝落盘全部正确 |
| 10 | 配置持久化 | 启动最大化 / 几何裁剪 / 原子写入 / 去重全部正确 |
| 11 | GUI 线程与生命周期 | 关闭确认 / 信号抑制 / 互斥 / 补跑全部正确 |
| 12 | GUI 渲染与主题 | 配色定义正确；发现「待推」状态误用成功色 |
| 13 | 交互流程 | 占位勾选保留 / 默认全选时机 / 队列补跑全部正确 |
| 14 | 打包部署与资源 | 路径 / 图标 / 单实例发现 last error 未清零 |
| 15 | 文档一致性与端到端回归 | 14 项目只读预览 0 问题、哈希零变化；文档与代码 metadata 描述不一致 |

修复 1（`release_tags`）：`--sort=-creatordate` 改用版本号降序，与 cloud_version_status 口径统一；补打历史 tag 场景 top 不再取到最旧版本。
修复 2（`_version_sort_key`）：比较键去掉 `+metadata`，仅保留 `-pre` 部分；`1.0.0` 与 `1.0.0+meta` 视为同级，与文档声明一致。
修复 3（`find_unused_images`）：引用名与文本统一转小写比较，Windows 大小写不敏感场景下不再误报。
修复 4（`probe_mirror`）：校验响应含 MaaFramework 特征内容，失效镜像返回的错误页/首页不再被判为可用。
修复 5（`ProjectItemDelegate.paint`）：「待推N」从成功色改为警告色，与「改动N」语义一致。
修复 6（`acquire_single_instance`）：CreateMutexW 前 `set_last_error(0)`，避免残留 183 导致误判已有实例。

验证：编译通过；tag 补打场景 top=v1.0.2、metadata 同级、图片大小写、镜像错误页拦截、云端状态 same 全部正确；
14 个真实项目 top tag 与改前一致，格式校验 0 问题、未用图片 0；端到端只读预览哈希零变化。

## 17. 第十六轮：连续 10 次核查（超时生效 / 直连代理 / 发版基线 / 补推扫描 / 注释隔离）

按「连续 10 次核查 → 修复 → 打包覆盖」执行，每轮以临时仓库 / mock 通道实际运行验证：

| 轮次 | 范围 | 结果 |
|---|---|---|
| 01 | 版本计算 / tag 基线 / 预览一致性 | calc_version 全边界正确；发现基线取到非 HEAD 祖先 tag、预发布号字符串比较、n=0 预览误显示升版 3 项 |
| 02 | 发版事务全流程（裸仓库远端） | 正常 / 首次 / 补推 / 回滚 / 预检全链路通过；发现旧未推 tag 永不补推、版本倒退无提示、detached HEAD 留中间态 3 项 |
| 03 | 推送与网络模式 | 远端选择 / 提交信息 / 无远端保护通过；发现 **git() 超时在 Windows 不生效**（实测 timeout=3 等 21s）、直连不覆盖 git config 代理、失败日志截掉原因行 3 项 |
| 04 | 版本号读写与 interface 定位 | BOM/CRLF/Tab/紧凑/嵌套/后缀字节级往返通过；发现块注释内伪 version 行被读出改写、紧凑 JSON 冒号与值间注释致读取失败、顶层非对象误读 3 项 |
| 05 | JSON 解析与流水线改写保真 | 注释 / 尾随逗号 / 排版往返 / post_delay / max_hit 七种引用形态 / 幂等 / dry 只读全部通过 |
| 06 | interface 校验 / 未使用图片 / 资源目录 | 结构 / 引用 / 边界匹配 / PI v2 自定义目录通过；发现 `${PROJECT_DIR}` 占位符因替换顺序永远失效 1 项 |
| 07 | Release 三通道级联 / 云端状态（mock） | 8 种 URL 形态、gh 异常响应、传输层跳过、网页 302 / 200 正文 / 404 回退、URL 编码 tag、全失败诊断、云端 9 态全部通过；顺带加固 ls-remote peeled 行过滤 |
| 08 | netaccel / secure_store | 镜像规范化 / 测速内容校验 / DPAPI 往返与篡改拒绝全部通过 |
| 09 | GUI 状态机与线程（offscreen） | 配置 / Token 迁移 / 扫描勾选保留 / 勾选委托 / 面板切换 / 关闭抑制 / 生命周期 / 排队补跑全部通过 |
| 10 | 15 个真实项目端到端只读回归 | preview 前后逐文件哈希零变化，0 错误；过程中拦下 `_run_tree` 的一处死锁回归（先 `wait` 再读管道，大输出时互等）并修复；Etheria 的 `interface.json`（1.0.0）落后于 tag（v1.0.7），作为「版本倒退预检」的真实样本命中告警 |

修复清单（`maa_core.py`，共 12 项）：

1. **`git()` 超时改为进程树终止**（新增 `_run_tree`）：`communicate(timeout)` + `taskkill /T /F`；gh 两处调用同步替换。云端版本查询 / 推送的超时从「形同虚设」恢复为按设定值生效。
2. **「直连」覆盖 git 配置代理**（新增 `_configured_proxy_keys`）：枚举配置里全部代理键，`use_proxy=False` 时逐个 `-c <键>=` 空值覆盖（`http.proxy` / `remote.<name>.proxy` / `http.<url>.proxy`）。
3. **推送失败原因提取**：优先 `! [rejected]` / `error:` / `fatal:` 行，取不到再退回最后 3 行。
4. **`release_tags()` 只取 `--merged HEAD` 的 tag**：侧分支遗留 tag 不再虚高版本。
5. **`_version_sort_key` 预发布段按 semver 比较**：`beta.10 > beta.2`。
6. **补推全量扫描**：无新提交时一次 `ls-remote` 扫描当前分支历史上全部缺失 tag 一起补推；发版推送时顺带补推这类历史缺失 tag。
7. **版本倒退预检**：新版本低于已发布 tag 时预检报错不提交，预览告警。
8. **detached HEAD 预检**：`is_detached()` 在推送 / 发版动仓库前拦截；预览告警。
9. **`_version_match` 注释感知**（新增 `_comment_spans`）：块注释内的伪 version 行被排除；顶层非对象（数组）不再误读。
10. **`_top_level_version_span` 注释感知**（新增 `_skip_ws_comments`）：紧凑 JSON 键与冒号、冒号与值之间夹注释不再导致读取失败。
11. **`resource_dirs()` 占位符替换顺序**：先替换 `${PROJECT_DIR}` 再替换 `{PROJECT_DIR}`（后者是前者的子串，原顺序使 `$` 形式永远失效）。
12. **`remote_tags()` 过滤 peeled 行**：防御 `refs/tags/x^{}`（正常 `--refs` 下不出现）。

验证：全部修复后第 1–9 轮回归 0 项未通过；15 个真实项目只读预览哈希零变化；`python -m py_compile src/*.py` 通过。

说明：本轮修复同步更新 `README.md` / `PROJECT.md`，并重新打包覆盖 `MaaReleaseTool.exe`。
