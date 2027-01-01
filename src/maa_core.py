# -*- coding: utf-8 -*-
"""
Maa 批量发布工具 - 核心逻辑

职责：
  - 扫描项目、查看状态（未提交 / 未推送）
  - 推送云端（自动生成提交信息 + commit + push）
  - 同步发版（版本号 = 旧末位 + 距上次发布的 commit 数，满 9 进 minor）
  - 检查 Release（优先 gh CLI，回退 GitHub API，最后回退 github.com 网页通道）
  - 批量为「有实际 action」的节点加 post_delay
  - 为「JumpBack 且名字含"第二次"」的节点加 max_hit
  - 检查未使用的图片资源
  - 验证 interface.json 是否有效

设计原则：
  - 不破坏原文件格式：改 version 用正则替换，保留注释与排版
  - 网络推送支持「直连 / 代理 / 自动」三种模式
  - 所有函数都不弹窗，通过 log 回调输出，便于 GUI 复用
"""

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

# git 通用参数：中文路径不转义 + 关闭 schannel 撤销检查（Windows 常见证书问题）
GIT_BASE = [
    "-c", "core.quotePath=false",
    "-c", "http.sslBackend=schannel",
    "-c", "http.schannelCheckRevoke=false",
]

PROXY_KEYS = ["http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"]

# 顶层 version 行：行内任意空白缩进（兼容 2/4 空格）+ "version": "x.y.z[-suffix]"
# 用 [ \t]* 而非 \s*，避免跨行匹配；注释行以 // 开头，不会命中本正则
# 允许 1.0.0-beta.2 / 1.2.3+meta 这类后缀，避免带预发布标记的项目直接报错
VERSION_LINE_RE = re.compile(
    r'^([ \t]*"version"[ \t]*:[ \t]*")'
    r'(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.\-+]+)?)'
    r'(")',
    re.M,
)

# 版本号解析：数字主体 + 可选后缀（后缀原样保留，且不能是空后缀）
VERSION_RE = re.compile(r"^\s*(\d+)\.(\d+)\.(\d+)([-+][0-9A-Za-z.\-+]+)?\s*$")

# 视为「无实际动作」的 action 类型
NOOP_ACTIONS = {"", "None", "DoNothing"}

# 引用节点的字段名
REF_KEYS = ("next", "on_error", "interrupt", "timeout_next", "exceeded_next", "enabled_next")

# Release 检查各通道超时（秒）。缩短失败等待，避免网络阻断时按钮看似「卡死」。
GH_TIMEOUT = 15
API_TIMEOUT = 10
WEB_TIMEOUT = 15

# gh CLI 走的是 api.github.com；若它报的是传输层错误，API 通道大概率同样不可达，
# 此时跳过 API 直接回退网页通道，省去一次确定性超时等待。
_TRANSPORT_ERROR_KEYS = (
    "502", "503", "504", "bad gateway", "timed out", "timeout",
    "could not resolve", "connection refused", "network is unreachable",
    "failed to connect", "tunnel connection failed", "proxy",
)


def _is_transport_error(msg):
    low = (msg or "").lower()
    return any(k in low for k in _TRANSPORT_ERROR_KEYS)

DEFAULT_MAX_HIT = 25
DEFAULT_POST_DELAY = 2000

# 打包成 --windowed exe 后，隐藏子进程控制台窗口
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class GitError(Exception):
    pass


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _noop(_msg):
    pass


def make_env(use_proxy):
    """构造子进程环境。use_proxy=False 时清空所有代理变量。"""
    env = os.environ.copy()
    if not use_proxy:
        for k in PROXY_KEYS:
            env.pop(k, None)
    return env


def _run_tree(cmd, env=None, cwd=None, timeout=None):
    """运行子进程，超时后终止整棵进程树，返回 CompletedProcess（stdout/stderr 已解码）。

    Windows 上 subprocess.run(timeout=) 超时只 kill 直接子进程：git 的网络操作会派生
    git-remote-https 等孙进程，它们持有输出管道，communicate() 要等孙进程自己退出才返回。
    实测对不可达地址 `ls-remote timeout=3` 要等 21s（TCP 自然超时）才抛超时，
    云端版本查询 / 推送的超时形同虚设。这里改用 communicate(timeout) + taskkill /T /F 树杀。
    """
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW,
    )
    try:
        # 必须边读管道边等待：若先 wait() 再读，输出超过管道缓冲区（约 4KB）时
        # 子进程阻塞在写、父进程阻塞在等，互相等死锁直到超时（改动多的仓库
        # `git status -uall` 输出可达数十 KB）。
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, creationflags=CREATE_NO_WINDOW)
        else:
            proc.kill()
        proc.wait()
        raise
    return subprocess.CompletedProcess(
        cmd, proc.returncode,
        stdout=(out or b"").decode("utf-8", errors="replace"),
        stderr=(err or b"").decode("utf-8", errors="replace"),
    )


def _configured_proxy_keys(repo):
    """仓库 / 全局 / 系统配置里出现的代理键（http.<url>.proxy / remote.<name>.proxy）。

    这两类键的优先级高于 http.proxy，只覆盖后者时「直连」仍会走配置里的代理。
    """
    try:
        r = _run_tree(["git", "-C", str(repo), "config", "--name-only", "--list"], timeout=20)
    except Exception:
        return []
    keys = []
    for ln in (r.stdout or "").splitlines():
        k = ln.strip()
        low = k.lower()
        if (low.endswith(".proxy") and low != "http.proxy"
                and low.split(".", 1)[0] in ("http", "remote") and k not in keys):
            keys.append(k)
    return keys


def git(repo, *args, use_proxy=None, check=False, timeout=300):
    """执行 git 命令。use_proxy: None=继承环境, False=清空代理, True=保留代理。"""
    env = os.environ.copy() if use_proxy is None else make_env(use_proxy)
    base = list(GIT_BASE)
    if use_proxy is False:
        # 「直连」只清环境变量还不够：仓库 / 全局 git config 里的 http.proxy、
        # remote.<name>.proxy、http.<url>.proxy 不受环境变量影响（曾出现界面选
        # 直连、ls-remote 仍走配置代理）。空值覆盖即可强制直连（git 将空代理
        # 视为不使用代理）。
        base += ["-c", "http.proxy="]
        for key in _configured_proxy_keys(repo):
            base += ["-c", f"{key}="]
    cmd = ["git", "-C", str(repo), *base, *args]
    try:
        r = _run_tree(cmd, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise GitError(f"git {' '.join(args)} 超时（{timeout}s）") from None
    if check and r.returncode != 0:
        msg = (r.stderr or r.stdout or "").strip()
        raise GitError(f"git {' '.join(args)} 失败：{msg}")
    return r


def remote_names(repo):
    r = git(repo, "remote")
    return [x.strip() for x in r.stdout.splitlines() if x.strip()] if r.returncode == 0 else []


def push_remote(repo):
    """推送该用哪个远端：优先当前分支 upstream 所属远端，其次 origin，再其次第一个远端。

    不能写死 origin —— 有些仓库的主远端叫 upstream / fork，写死会推错或直接失败。
    返回空串表示该仓库没有任何远端。
    """
    try:
        r = git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
        if r.returncode == 0:
            up = r.stdout.strip()
            if "/" in up:
                return up.split("/", 1)[0]
    except Exception:
        pass
    names = remote_names(repo)
    if "origin" in names:
        return "origin"
    return names[0] if names else ""


def is_detached(repo):
    """HEAD 是否处于游离状态（不指向任何分支）。"""
    return git(repo, "symbolic-ref", "-q", "HEAD").returncode != 0


def git_push(repo, refs, log=_noop, mode="auto"):
    """推送。refs 例：["HEAD"] 或 ["HEAD", "refs/tags/v1.0.0"]。返回是否成功。"""
    remote = push_remote(repo)
    if not remote:
        log("   ❌ 该仓库未配置任何远端（git remote 为空），无法推送")
        return False

    if mode == "direct":
        attempts = [False]
    elif mode == "proxy":
        attempts = [True]
    else:  # auto：先直连，失败再走代理
        attempts = [False, True]

    for use_proxy in attempts:
        label = "代理" if use_proxy else "直连"
        r = git(repo, "push", remote, *refs, use_proxy=use_proxy)
        if r.returncode == 0:
            log(f"   ✅ 推送成功（{remote}，{label}）")
            return True
        detail = (r.stderr or r.stdout or "").strip()
        # 只取最后一行会丢掉真正的原因；但 hint 行常占满最后 3 行，把
        # `! [rejected]` / error: / fatal: 这些关键行挤出去。优先取关键行，
        # 取不到再退回最后 3 行，便于区分鉴权失败、非快进、tag 冲突等场景。
        lines = [ln.strip() for ln in detail.splitlines() if ln.strip()]
        key = [ln for ln in lines
               if ln.startswith("!") or ln.lower().startswith(("error:", "fatal:"))]
        reason = " | ".join((key or lines)[-3:]) if lines else "未知错误"
        log(f"   ⚠️ 推送失败（{label}）：{reason}")
    return False


# ---------------------------------------------------------------------------
# 项目扫描与状态
# ---------------------------------------------------------------------------

def _is_excluded(p, root, excludes):
    """判断目录 p 是否命中排除项。排除项可为绝对路径、相对 root 路径、或仅目录名。"""
    if not excludes:
        return False
    try:
        p_res = p.resolve()
        root_res = root.resolve()
    except Exception:
        p_res = root_res = None
    rel_s = ""
    if p_res and root_res:
        try:
            rel_s = str(p_res.relative_to(root_res)).replace("\\", "/").lower()
        except Exception:
            rel_s = ""
    for ex in excludes:
        ex = str(ex).strip().replace("\\", "/")
        if not ex:
            continue
        ep = Path(ex)
        if ep.is_absolute():
            try:
                if p_res == ep.resolve():
                    return True
                p_res.relative_to(ep.resolve())
                return True
            except Exception:
                pass
            continue
        ex_norm = ex.strip("/").lower()
        if not ex_norm:
            continue
        if rel_s == ex_norm or rel_s.startswith(ex_norm + "/"):
            return True
        if p.name.lower() == ex_norm:
            return True
    return False


def find_projects(root, depth=1, exclude=None):
    """
    扫描 root 下含 .git 的项目目录。
      depth=1 只扫直接子目录；depth=2 再深入一层，以此类推。
      exclude 支持绝对路径 / 相对 root 路径 / 目录名，命中即跳过（含其后代）。
    """
    root = Path(root)
    if not root.is_dir():
        return []
    excludes = list(exclude or [])
    depth = max(1, int(depth))
    results = []

    def walk(cur, level):
        if level > depth:
            return
        try:
            entries = sorted([p for p in cur.iterdir() if p.is_dir()], key=lambda x: x.name.lower())
        except Exception:
            return
        for p in entries:
            if p.name == ".git":
                continue
            if _is_excluded(p, root, excludes):
                continue
            try:
                is_repo = (p / ".git").exists()
            except OSError:
                is_repo = False
            if is_repo:
                results.append(p)
                continue  # 已是项目，不再深入
            walk(p, level + 1)

    walk(root, 1)
    return results


def upstream_ref(repo):
    """取当前分支的 upstream（如 origin/main），找不到则回退 origin/HEAD / origin/main。"""
    r = git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip()
    r2 = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if r2.returncode == 0 and r2.stdout.strip():
        return r2.stdout.strip()
    return "origin/main"


def unpushed_count(repo, up=None):
    """统计未推送提交数，返回 (数量, upstream)。

    本地没有远端跟踪分支（新建仓库 / 从未 fetch / 默认分支名不是 main）时
    `up..HEAD` 会失败，必须回退到「不在任何远端分支上的提交」，
    否则会把待推提交误判为 0，进而错误地显示「已是最新」、跳过推送。
    """
    if up is None:
        up = upstream_ref(repo)
    # 完全没有远端时，所有提交都「不在远端分支上」，但那不叫待推送（也推不出去）
    if not remote_names(repo):
        return 0, up
    lg = git(repo, "log", "--oneline", f"{up}..HEAD")
    if lg.returncode != 0:
        lg = git(repo, "log", "--oneline", "HEAD", "--not", "--remotes")
    if lg.returncode != 0:
        return 0, up
    return len([l for l in lg.stdout.splitlines() if l.strip()]), up


def project_status(repo, up=None):
    """返回 {dirty, dirty_files, unpushed, upstream}。"""
    # check=True：仓库损坏时显式报错，而不是静默当成「无改动」
    # -uall：未跟踪目录要展开到文件级，否则「改动 N」与实际提交清单（build_commit_message
    # 已用 -uall）不一致，批量提交前看不到真实规模。
    st = git(repo, "status", "--porcelain", "-uall", check=True)
    dirty_lines = [l for l in st.stdout.splitlines() if l.strip()]
    ahead, up = unpushed_count(repo, up)
    return {
        "upstream": up,
        "dirty": bool(dirty_lines),
        "dirty_files": dirty_lines,
        "unpushed": ahead,
    }


# ---------------------------------------------------------------------------
# 带注释的 JSON 解析（Maa interface.json 允许 // 注释）
# ---------------------------------------------------------------------------

def strip_json_comments(text):
    """去掉字符串外的 // 行注释与 /* */ 块注释，保留原字符串内容。"""
    out = []
    i, n = 0, len(text)
    in_str = False
    escape = False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            if i + 1 >= n:
                # 未闭合的块注释：明确报错，不再静默吞掉后续内容（避免丢数据）
                raise ValueError("JSON 含未闭合的块注释 /*")
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _strip_trailing_commas(text):
    """只删除「字符串外」的尾随逗号（,] / ,}）。

    不能用裸正则 re.sub(r",(\\s*[}\\]])"): 它会连字符串字面量里的
    "a,}" / "x,]" 一起改掉，导致数据被静默破坏。这里沿字符串状态机扫描，
    只在字符串外判断逗号后是否紧跟 } 或 ]。
    """
    out = []
    i, n = 0, len(text)
    in_str = False
    escape = False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
            continue
        if c == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1          # 丢弃该逗号，空白照常由后续循环保留
                continue
        out.append(c)
        i += 1
    return "".join(out)


def loads_relaxed(text):
    """解析可能带注释 / 尾随逗号的 JSON。"""
    cleaned = strip_json_comments(text)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        return json.loads(_strip_trailing_commas(cleaned))


# ---------------------------------------------------------------------------
# 版本号
# ---------------------------------------------------------------------------

def _comment_spans(text):
    """收集字符串外 // 行注释与 /* */ 块注释的 [start, end) 区间。"""
    spans = []
    i, n = 0, len(text)
    in_str = False
    escape = False
    while i < n:
        c = text[i]
        if in_str:
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            s = i
            while i < n and text[i] != "\n":
                i += 1
            spans.append((s, i))
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            s = i
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(i + 2, n)
            spans.append((s, i))
            continue
        i += 1
    return spans


def _skip_ws_comments(text, j, n):
    """跳过空白与注释（紧凑 JSON 里键与冒号、冒号与值之间可能夹注释）。"""
    while j < n:
        c = text[j]
        if c in " \t\r\n":
            j += 1
            continue
        if c == "/" and j + 1 < n and text[j + 1] == "/":
            while j < n and text[j] != "\n":
                j += 1
            continue
        if c == "/" and j + 1 < n and text[j + 1] == "*":
            j += 2
            while j + 1 < n and not (text[j] == "*" and text[j + 1] == "/"):
                j += 1
            j = min(j + 2, n)
            continue
        break
    return j


def _version_match(text):
    """取「顶层」version：缩进最小的那个。

    某些 interface.json 会在 task / option 里也出现 "version" 字段，
    直接 search 可能命中嵌套节点，导致读到错误的版本号。
    块注释里顶格出现的 version 行（注释掉的历史值）同样要排除——
    旧实现会读到注释里的值，写入时还会改写注释内容。
    """
    # 顶层不是对象（如数组）时没有「顶层 version」可言；
    # 解析失败（如未闭合注释）则保留旧行为，交给行正则尽力匹配。
    try:
        if not isinstance(loads_relaxed(text), dict):
            return None
    except Exception:
        pass

    spans = _comment_spans(text)

    def in_comment(pos):
        return any(s <= pos < e for s, e in spans)

    best, best_indent = None, None
    for m in VERSION_LINE_RE.finditer(text):
        if in_comment(m.start()):
            continue
        indent = len(m.group(1)) - len(m.group(1).lstrip(" \t"))
        if best is None or indent < best_indent:
            best, best_indent = m, indent
    if best is not None:
        return best

    # 回退：单行 / 紧凑 JSON（version 不在行首，正则匹配不到）。
    # 关键：先解析出顶层 version 的真实值，再在原文里按该值精确定位，
    # 避免误命中 task / option 里同名的嵌套 version。
    try:
        data = loads_relaxed(text)
        top = data.get("version") if isinstance(data, dict) else None
    except Exception:
        return None
    if not isinstance(top, str):
        return None
    if not VERSION_RE.match(top):
        return None
    # 用深度计数定位顶层 version 的值区间：depth==1 表示在根对象内，
    # 即便嵌套节点有同名同值的 version 也不会误命中。
    span = _top_level_version_span(text, top)
    if span is None:
        return None
    return _SpanMatch(text, span[0], top)


def _top_level_version_span(text, value):
    """在紧凑 JSON 文本里找到根对象内 "version": "<value>" 的值起止位置。

    注释感知：注释里的 "version" 不是键，注释也不改变嵌套深度；
    键与冒号、冒号与值之间允许夹注释（旧实现会因此找不到值区间，
    导致整个版本读取失败）。
    """
    i, n = 0, len(text)
    depth = 0
    in_str = False
    escape = False
    str_start = -1
    while i < n:
        c = text[i]
        if in_str:
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                in_str = False
                if depth == 1 and str_start >= 0 and text[str_start:i + 1] == '"version"':
                    j = _skip_ws_comments(text, i + 1, n)
                    if j < n and text[j] == ":":
                        j = _skip_ws_comments(text, j + 1, n)
                        if j < n and text[j] == '"':
                            vs = j + 1
                            ve = text.find('"', vs)
                            if ve > vs and text[vs:ve] == value:
                                return vs, ve
                str_start = -1
            i += 1
            continue
        if c == '"':
            in_str = True
            str_start = i
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(i + 2, n)
            continue
        if c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
        i += 1
    return None


class _SpanMatch:
    """轻量匹配对象：为紧凑 JSON 提供与 re.Match 相同的 start/end/group 接口。"""

    def __init__(self, text, val_start, value):
        self._text = text
        self._val_start = val_start
        self._value = value

    def start(self, group=0):
        return self._val_start

    def end(self, group=0):
        return self._val_start + len(self._value)

    def group(self, group=0):
        return self._value


def read_version(repo):
    f = Path(repo) / "assets" / "interface.json"
    text = f.read_text(encoding="utf-8-sig")
    m = _version_match(text)
    if not m:
        raise ValueError(f"{Path(repo).name}: 未找到顶层 version 字段")
    return m.group(2)


def write_version(repo, new):
    """只替换顶层 version，保留注释、排版与 BOM。"""
    f = Path(repo) / "assets" / "interface.json"
    raw = f.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    m = _version_match(text)
    if not m:
        raise ValueError(f"{Path(repo).name}: 无法写入 version")
    # 只替换数字部分，前后缀原样保留
    new_text = text[:m.start(2)] + new + text[m.end(2):]
    data = new_text.encode("utf-8")
    if has_bom:
        data = b"\xef\xbb\xbf" + data
    f.write_bytes(data)
    # 校验
    if read_version(repo) != new:
        raise ValueError(f"{Path(repo).name}: version 写入校验失败")
    return new


def calc_version(old, added, min_one=True):
    """
    版本号计算：末位 + added，满 9 进 minor，minor 满 9 进 major。
      1.0.0 + 5  -> 1.0.5
      1.0.8 + 5  -> 1.1.3
      1.0.9 + 1  -> 1.1.0
      1.9.9 + 1  -> 2.0.0
    支持预发布后缀（-beta.2 / +build5 等）：只对数字主体做加法，后缀原样保留，
    这样 tag 仍是 v1.0.1-beta，GitHub 上会正确标记为 pre-release。
    min_one=True 时，若算出 major < 1，直接返回 1.0.0（并保留后缀）。
    非法版本号 / 提交数抛 ValueError（带可读提示，供 GUI 展示）。
    """
    if not isinstance(old, str):
        raise ValueError(f"版本号格式非法：{old!r}（应为 x.y.z 或 x.y.z-后缀，如 1.0.0）")
    m = VERSION_RE.match(old)
    if not m:
        raise ValueError(f"版本号格式非法：{old!r}（应为 x.y.z 或 x.y.z-后缀，如 1.0.0）")
    major, minor, patch = (int(x) for x in m.group(1, 2, 3))
    suffix = m.group(4) or ""
    try:
        added = int(added)
    except (TypeError, ValueError):
        raise ValueError(f"提交数非法：{added!r}") from None
    total = patch + max(0, added)
    minor += total // 10
    patch = total % 10
    if minor >= 10:
        major += minor // 10
        minor %= 10
    if min_one and major < 1:
        return "1.0.0" + suffix
    return f"{major}.{minor}.{patch}{suffix}"


def release_tags(repo):
    """按版本号倒序返回 v* tag（最新发布的在前）。

    早期用 `--sort=-creatordate`：lightweight tag 的 creatordate 取自所指向
    commit 的日期，人工补打历史 tag 或短时间连续打 tag 时日期相同，git 退化为
    refname 升序，tags[0] 会取到最旧版本（v1.0.0 排在 v1.0.2 前），导致发版基于
    错误基线。改为与 cloud_version_status() 相同的「版本号最高即最新」口径，
    两类判断不再互相矛盾；无法解析的 tag 排在最后。
    """
    # 只取 HEAD 可达（--merged）的 tag：发版基线必须位于当前分支历史上，
    # 否则侧分支手工补打的高版本 tag 会成为基线，commits_since 把已发布的
    # 提交重复计入，版本号被推高。unborn HEAD 时 --merged 失败 -> 视为无 tag。
    r = git(repo, "tag", "--list", "v*", "--merged", "HEAD")
    tags = [t.strip() for t in r.stdout.splitlines() if t.strip()]

    def key(t):
        s = t[1:] if t.lower().startswith("v") else t
        k = _version_sort_key(s)
        return k if k is not None else (-1, -1, -1, -1, ())

    return sorted(tags, key=key, reverse=True)


def _version_sort_key(ver):
    """把 x.y.z[-pre][+meta] 转成可比较的键；无法解析返回 None。

    - 数字主体比较优先；
    - 同数字时正式版（无 `-pre`）高于预发布版（`-` 后缀）；
    - `+metadata` 不参与发布先后判断；
    - 预发布标识按 semver 语义逐段比较：纯数字段按数值大小（beta.10 > beta.2），
      数字段小于非数字段，段数多者大（alpha < alpha.1）。
      旧实现把整个 `-pre` 当字符串比较，`-beta.10` 会排到 `-beta.2` 之前。
    """
    if not isinstance(ver, str):
        return None
    m = VERSION_RE.match(ver.strip())
    if not m:
        return None
    major, minor, patch = (int(x) for x in m.group(1, 2, 3))
    suffix = m.group(4) or ""
    is_pre = 0 if suffix.startswith("-") else 1
    pre = suffix.split("+", 1)[0] if suffix.startswith("-") else ""
    segs = []
    for seg in (pre[1:].split(".") if pre else []):
        if seg.isdigit():
            segs.append((0, int(seg), ""))
        else:
            segs.append((1, 0, seg))
    return (major, minor, patch, is_pre, tuple(segs))


def remote_tags(repo, timeout=12, mode="auto"):
    """查询远端 v* tag 列表（ls-remote，只读）。无远端返回 []；查询失败返回 None。

    mode 与 git_push 一致：auto 先直连再代理，direct 只直连，
    proxy 只代理。这样界面网络选择对云端版本状态检查同样生效。
    """
    remote = push_remote(repo)
    if not remote:
        return []
    if mode == "direct":
        attempts = [False]
    elif mode == "proxy":
        attempts = [True]
    else:
        attempts = [False, True]
    for use_proxy in attempts:
        try:
            r = git(repo, "ls-remote", "--tags", "--refs", remote,
                    timeout=timeout, use_proxy=use_proxy)
        except Exception:
            continue
        if r.returncode != 0:
            continue
        tags = []
        for line in (r.stdout or "").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].startswith("refs/tags/"):
                name = parts[1][len("refs/tags/"):]
                if name.endswith("^{}"):
                    # peeled 行正常不会出现（--refs 已过滤），防御一下避免重复计数
                    continue
                tags.append(name)
        return tags
    return None


def cloud_version_status(repo, local_version=None, mode="auto", timeout=12):
    """比较本地 version 与远端最新 v* tag，返回项目列表展示所需状态。

    state ∈ {same, newer, missing, no_tags, no_remote, error, invalid}
    newer = 云端版本更高；missing = 本地版本在云端尚无（云端最新更低）
    """
    info = {"state": "unknown", "cloud": None, "text": "☁ …", "detail": ""}
    if not remote_names(repo):
        info.update(state="no_remote", text="☁ 无远端", detail="未配置远端，无法查询云端版本")
        return info

    local = local_version
    if local is None:
        try:
            local = read_version(repo)
        except Exception as e:
            info.update(state="invalid", text="☁ 版本异常", detail=f"本地 version 读取失败：{e}")
            return info
    local = str(local).strip()
    lk = _version_sort_key(local)
    if lk is None:
        info.update(state="invalid", text="☁ 版本异常", detail=f"本地 version 格式非法：{local!r}")
        return info

    tags = remote_tags(repo, timeout=timeout, mode=mode)
    if tags is None:
        info.update(state="error", text="☁ 查询失败", detail="远端 tag 查询失败（网络/权限/超时）")
        return info

    candidates = []
    for t in tags:
        s = t[1:] if t.lower().startswith("v") else t
        k = _version_sort_key(s)
        if k is not None:
            candidates.append((k, s, t))
    if not candidates:
        # 云端没有任何符合语义的 v* tag（从未发布过）。无 tag 时无法用
        # 「云端最新版」做比较，但用户仍需知道本地资源是否待发布：顺带检查
        # 本地改动 / 未推送提交，给出「待首次发布」的明确提示，而不是只显示
        # 干巴巴的「无 tag」，让「有没有资源/提交要发」一眼可判。
        detail = "云端从未发布（无 v* tag）"
        state, text = "no_tags", "☁ 从未发布"
        try:
            st = git(repo, "status", "--porcelain", "-uall", check=True)
            dirty = [l for l in st.stdout.splitlines() if l.strip()]
            unp = unpushed_count(repo)[0]
            hints = []
            if dirty:
                hints.append(f"有 {len(dirty)} 项改动")
            if unp:
                hints.append(f"{unp} 个待推提交")
            if hints:
                state, text = "pending", "☁ 待首发"
                detail += "，本地" + "、".join(hints) + "（可先「生成结果预览」核对后首次发版）"
        except Exception:
            pass
        info.update(state=state, text=text, detail=detail)
        return info

    ck, cs, _ct = max(candidates, key=lambda x: x[0])
    info["cloud"] = cs
    if ck == lk:
        info.update(state="same", text=f"☁ v{cs} ✓",
                    detail=f"本地与云端版本一致：v{cs}")
    elif ck > lk:
        info.update(state="newer", text=f"☁ v{cs} ↑",
                    detail=f"云端较新：云端 v{cs}，本地 v{local}")
    else:
        info.update(state="missing", text=f"☁ 缺 v{local}",
                    detail=f"云端尚无当前版本：本地 v{local}，云端最新 v{cs}")
    return info


def commits_since(repo, tag):
    r = git(repo, "rev-list", f"{tag}..HEAD", "--count")
    if r.returncode != 0:
        return 0
    try:
        return int(r.stdout.strip())
    except ValueError:
        return 0


def _parse_status_items(repo):
    """解析 git status --porcelain，返回 [(状态XY, 路径)]，重命名取新路径。"""
    st = git(repo, "status", "--porcelain", "-uall", check=True).stdout
    items = []
    for line in st.splitlines():
        if not line.strip() or len(line) < 4:
            continue
        xy = line[:2]
        path = line[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip()
        path = path.strip('"')
        items.append((xy, path.replace("\\", "/")))
    return items


def _fmt_names(names, limit=3):
    """把名称列表格式化为「A、B、C 等 N 个」。"""
    uniq = []
    for n in names:
        if n and n not in uniq:
            uniq.append(n)
    if not uniq:
        return ""
    shown = "、".join(uniq[:limit])
    if len(uniq) > limit:
        shown += f" 等 {len(uniq)} 个"
    return shown


def _is_new(xy):
    # ?? 未跟踪；A 新增；AM 新增后修改
    return xy.strip() == "??" or xy.startswith("A")


def _is_del(xy):
    # D 删除；AD 新增又删除；RD 重命名后删除
    return "D" in xy


def build_commit_message(repo):
    """
    根据改动生成 (标题, 正文)。
    标题体现「改了什么类型的哪些东西」，正文在文件较多时列出清单。
    """
    items = _parse_status_items(repo)
    if not items:
        return "chore: 同步项目改动", ""

    pipes_new, pipes_mod, pipes_del = [], [], []
    images, docs, wf, others = [], [], [], []
    has_iface = False

    for xy, path in items:
        low = path.lower()
        stem = Path(path).stem
        if "/pipeline/" in low and low.endswith(".json"):
            if _is_new(xy):
                pipes_new.append(stem)
            elif _is_del(xy):
                pipes_del.append(stem)
            else:
                pipes_mod.append(stem)
        elif low.endswith("interface.json"):
            has_iface = True
        elif low.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")):
            images.append(stem)
        elif low.endswith((".md", ".markdown")):
            docs.append(stem)
        elif ".github/workflows/" in low:
            wf.append(stem)
        else:
            others.append(Path(path).name)

    total = len(items)
    n_pipe = len(pipes_new) + len(pipes_mod) + len(pipes_del)

    # ---- 单一类型特判 ----
    if total == 1:
        if docs:
            return "docs: 更新项目说明", ""
        if has_iface:
            return "chore: 更新 interface 配置", ""
        if wf:
            return f"chore: 更新 CI 工作流（{wf[0]}）", ""
        if images:
            verb = "新增" if _is_new(items[0][0]) else "更新"
            return f"chore: {verb}图标 {images[0]}", ""
        if n_pipe == 1:
            if pipes_new:
                return f"feat: 新增流水线 {pipes_new[0]}", ""
            if pipes_del:
                return f"chore: 删除流水线 {pipes_del[0]}", ""
            return f"chore: 调整流水线 {pipes_mod[0]}", ""

    # ---- 纯流水线 ----
    if n_pipe == total:
        if pipes_new and not pipes_mod and not pipes_del:
            return f"feat: 新增流水线 {_fmt_names(pipes_new)}", ""
        if pipes_del and not pipes_mod and not pipes_new:
            return f"chore: 删除流水线 {_fmt_names(pipes_del)}", ""
        verbs = []
        if pipes_new:
            verbs.append("新增")
        if pipes_del:
            verbs.append("删除")
        if pipes_mod:
            verbs.append("调整")
        allnames = pipes_new + pipes_mod + pipes_del
        return f"chore: {'/'.join(verbs)}流水线 {_fmt_names(allnames)}", ""

    # ---- 纯图片 ----
    if len(images) == total:
        return f"chore: 更新图标资源（{len(images)} 个）", ""

    # ---- 混合 ----
    parts = []
    prefix = "chore"
    if pipes_new:
        parts.append(f"新增流水线 {_fmt_names(pipes_new, 2)}")
        prefix = "feat"
    if pipes_mod or pipes_del:
        names = pipes_mod + pipes_del
        parts.append(f"调整流水线 {_fmt_names(names, 2)}" if names else "调整流水线")
    if has_iface:
        parts.append("interface 配置")
    if images:
        parts.append(f"图标 {len(images)} 个")
    if docs:
        parts.append("项目说明")
        if not parts[:-1]:
            prefix = "docs"
    if wf:
        parts.append("CI 工作流")
    if others:
        parts.append(f"其他 {len(others)} 个文件")

    subject = f"{prefix}: " + "，".join(parts)
    if len(subject) > 72:
        subject = subject[:71] + "…"

    # ---- 正文：文件多时列清单，便于回溯 ----
    body = ""
    if total > 3:
        lines = [f"共 {total} 个文件："]
        for xy, path in items[:20]:
            flag = "新增" if _is_new(xy) else ("删除" if _is_del(xy) else "修改")
            lines.append(f"- [{flag}] {path}")
        if total > 20:
            lines.append(f"- … 等 {total} 个文件")
        body = "\n".join(lines)

    return subject, body


def auto_commit_message(repo):
    """兼容旧接口：只返回标题。"""
    subject, _ = build_commit_message(repo)
    return subject


# ---------------------------------------------------------------------------
# 推送云端
# ---------------------------------------------------------------------------

def push_project(repo, log=_noop, push_mode="auto"):
    """
    同步推送单个项目：
      1. 有未提交改动 -> add -A + commit（自动信息）
      2. push HEAD
    返回 (状态字符串, 说明)。状态 ∈ {"ok", "uptodate", "error"}
    """
    if not remote_names(repo):
        # 没有远端时先别提交，否则会留下「已提交但推不出去」的中间态
        return "error", "未配置任何远端（git remote 为空），无法推送"
    if is_detached(repo):
        # 游离 HEAD 上提交能成功，push 却必然被远端拒绝，会留下
        # 「已提交未推送」的中间态，必须在动仓库之前拦下。
        return "error", "HEAD 处于游离状态（detached HEAD），请先 checkout 分支再推送"

    st = git(repo, "status", "--porcelain", check=True).stdout.strip()
    committed_msg = None
    if st:
        git(repo, "add", "-A", check=True)
        subject, body = build_commit_message(repo)
        commit_args = ["commit", "-m", subject]
        if body:
            commit_args += ["-m", body]
        git(repo, *commit_args, check=True)
        committed_msg = subject
        log(f"   📝 已提交：{subject}")

    ahead, _up = unpushed_count(repo)
    if st == "" and ahead == 0:
        # 无改动项目不刷日志：批量推送时只展示真正发生提交/推送或失败的项目
        return "uptodate", "无改动"

    ok = git_push(repo, ["HEAD"], log=log, mode=push_mode)
    if not ok:
        return "error", (f"推送失败（已提交：{committed_msg}）" if committed_msg else "推送失败")
    return "ok", (committed_msg or "仅推送已有提交")


# ---------------------------------------------------------------------------
# 发版
# ---------------------------------------------------------------------------

def release_project(repo, min_one=True, log=_noop, push_mode="auto", dry=False):
    """
    同步发版单个项目：
      1. 有未提交改动先自动提交
      2. 自上次发布以来没有新 commit -> 跳过
      3. 版本号 = 旧末位 + commit 数（满9进位），可选强制 >=1
      4. 改 version -> commit -> tag -> push(main + tag)
    返回 (状态, 说明)。状态 ∈ {"released", "skip", "error", "dry"}
    """
    if not dry and not remote_names(repo):
        # 没远端就别改版本/打 tag，避免留下无法推送的本地 tag
        return "error", "未配置任何远端（git remote 为空），无法发版"
    if not dry and is_detached(repo):
        # 游离 HEAD 上提交 / 打 tag 都能成功，push 却必然失败，
        # 会留下「已提交未推送 + 本地 tag」的中间态，必须在动仓库前拦下。
        return "error", "HEAD 处于游离状态（detached HEAD），无法发版（请先 checkout 分支）"

    # 1. 先提交未提交改动（dry 模式绝不写仓库）
    st = git(repo, "status", "--porcelain", check=True).stdout.strip()

    # 预检：版本非法或目标 tag 已存在时，直接返回，绝不先提交未提交改动。
    # 旧实现走到第 4 步才发现 tag 冲突，此时待提交改动已经被 commit，用户看到
    # 失败却留下一个预期外的提交。预览里的冲突判断与这里使用同一套计数口径。
    pre_tags = release_tags(repo)
    if pre_tags:
        pre_n = commits_since(repo, pre_tags[0]) + (1 if st else 0)
    else:
        pre_n = 0
    # 有 tag 且无新提交时走「补推已有 tag」分支：不读版本、不打新 tag。
    # 此时即使 version 非法也不该阻断补推（旧实现同样不会读版本）。
    if pre_n > 0 or not pre_tags:
        try:
            pre_cur = read_version(repo)
            pre_new = calc_version(pre_cur, pre_n, min_one)
        except Exception as e:
            return "error", f"发版前预检失败：{e}"
        # interface.json 的 version 落后于已有 tag 时会算出「版本倒退」
        #（如已发 v1.0.2、version 仍 1.0.0 → 算出 v1.0.1），发出去就是降版发布。
        if pre_n > 0 and pre_tags:
            nk, tk = _version_sort_key(pre_new), _version_sort_key(pre_tags[0][1:])
            if nk is not None and tk is not None and nk < tk:
                log(f"   ❌ 新版本 v{pre_new} 低于已发布的 {pre_tags[0]}（预检），未提交任何改动")
                return ("error", f"新版本 v{pre_new} 低于已发布的 {pre_tags[0]}"
                                 f"（interface.json 的 version 落后于 tag，请先核对版本）")
        # 只有确实要打新 tag 时才是冲突；补推分支里本地同名 tag 正是要补推的对象。
        if pre_n > 0 and git(repo, "tag", "-l", f"v{pre_new}").stdout.strip():
            log(f"   ❌ tag v{pre_new} 已存在（预检），未提交任何改动")
            return "error", f"tag v{pre_new} 已存在（未提交改动）"

    if st and dry:
        log("   ℹ 预览：存在未提交改动，实际发版会先合并为 1 个提交")
    elif st:
        git(repo, "add", "-A", check=True)
        subject, body = build_commit_message(repo)
        commit_args = ["commit", "-m", subject]
        if body:
            commit_args += ["-m", body]
        git(repo, *commit_args, check=True)
        log(f"   📝 发版前已提交：{subject}")

    # 2. 判断是否有新 commit
    tags = release_tags(repo)
    if tags:
        n = commits_since(repo, tags[0])
        if dry and st:
            n += 1          # 预览时把「将被提交的改动」计入，和实际发版一致
        if n <= 0:
            # 上次发版可能在「推送」阶段失败：本地已有 tag、远端没有。
            # 这种状态若不补推，会因「无新提交」被永久跳过。
            # 一次 ls-remote 拉全量远端 tag，把「当前分支历史上有、远端没有」的 v* tag
            # 全部补推（旧实现只看最高 tag，更早的缺失 tag 会永远滞留本地）。
            # 只补推 HEAD 可达的 tag：侧分支上尚未合并的本地 tag 可能是有意不推的。
            # 查询失败（网络异常）返回 None，此时保守跳过，避免盲目重复推送。
            missing = None
            if not dry:
                rt = remote_tags(repo, mode=push_mode)
                if rt is not None:
                    have = set(rt)
                    missing = [t for t in release_tags(repo) if t not in have]
            if missing:
                log(f"   ⚠ 本地 tag 未推远端：{'、'.join(missing)}，补推…")
                refs = ["HEAD"] + [f"refs/tags/{t}" for t in missing]
                ok = git_push(repo, refs, log=log, mode=push_mode)
                if ok:
                    log(f"   🚀 已补推 {'、'.join(missing)}")
                    return "released", "、".join(missing)
                return "error", (f"补推失败；可重试："
                                 f"git push {push_remote(repo) or 'origin'} "
                                 f"HEAD {' '.join(f'refs/tags/{t}' for t in missing)}")
            log(f"   ⏭ 距上次发布（{tags[0]}）无新提交，跳过")
            return "skip", "无新提交"
        base_desc = f"距 {tags[0]} 有 {n} 个提交"
    else:
        n = 0
        base_desc = "首次发版"

    # 3. 算版本（首次发版 n=0 也走 calc_version，保证「≥1」选项生效）
    cur = read_version(repo)
    new = calc_version(cur, n, min_one)
    _m = VERSION_RE.match(cur)
    if _m and _m.group(4):
        log(f"   ℹ 版本含预发布后缀 {_m.group(4)}，发版后保留（tag 仍为 pre-release）")
    log(f"   📌 {base_desc}，版本 {cur} -> {new}")

    if dry:
        # 预览也做 tag 冲突检查，让「实际发版会失败」提前在预览里暴露
        if git(repo, "tag", "-l", f"v{new}").stdout.strip():
            return "dry", f"{cur} -> {new}（⚠ tag v{new} 已存在，实际发版将失败）"
        return "dry", f"{cur} -> {new}"

    # 4. tag 冲突检查
    if git(repo, "tag", "-l", f"v{new}").stdout.strip():
        log(f"   ❌ tag v{new} 已存在，跳过")
        return "error", f"tag v{new} 已存在"

    # 5. 写版本号
    if new != cur:
        write_version(repo, new)
        try:
            git(repo, "add", "assets/interface.json", check=True)
            git(repo, "commit", "-m", f"chore: 版本号 {cur} -> {new}", check=True)
        except GitError:
            # 已写盘但 add/commit 失败会留下脏中间态（版本号变了却没 tag / 没推送），
            # 下次发版会基于错误版本继续累加。仅回滚本函数刚改的那一个文件，
            # 绝不做 reset --hard（那会误删用户原有的工作提交）。
            try:
                write_version(repo, cur)
                git(repo, "add", "assets/interface.json", check=True)
            except Exception:
                pass
            raise

    # 6. 打 tag（tag 创建失败直接报错；不用 reset --hard 回滚提交，那会破坏用户原有提交）
    git(repo, "tag", f"v{new}", check=True)

    # 7. 推送 main + tag；顺带补推「当前分支历史上有、远端没有」的历史 tag（上次
    #    推送失败留下的旧 tag 不该永久滞留本地）。远端查询失败则只推 HEAD + 新 tag。
    tag_refs = [f"refs/tags/v{new}"]
    rt = remote_tags(repo, mode=push_mode)
    if rt is not None:
        stale = [t for t in release_tags(repo) if t not in set(rt) and t != f"v{new}"]
        if stale:
            log(f"   ℹ 顺带补推远端缺失的历史 tag：{'、'.join(stale)}")
            tag_refs += [f"refs/tags/{t}" for t in stale]
    ok = git_push(repo, ["HEAD", *tag_refs], log=log, mode=push_mode)
    if not ok:
        return "error", (f"推送失败（本地已打 tag v{new}）；恢复后可执行："
                         f"git push {push_remote(repo) or 'origin'} HEAD {' '.join(tag_refs)}")
    log(f"   🚀 已发版 v{new}")
    return "released", f"v{new}"


# ---------------------------------------------------------------------------
# 发版历史 + 发布说明草稿（只读辅助，不改仓库）
# ---------------------------------------------------------------------------

RELEASE_HISTORY_MAX = 200
_HISTORY_FILE = Path(__file__).resolve().parent.parent / "release_history.json"


def set_history_path(p) -> None:
    """测试 / GUI 可覆盖历史文件位置（接收 str 或 Path）。"""
    global _HISTORY_FILE
    _HISTORY_FILE = Path(p)


def history_file() -> Path:
    return Path(_HISTORY_FILE)


def load_release_history(path=None):
    """读发版历史（时间倒序的 dict 列表）；文件缺失 / 损坏返回空表。"""
    p = Path(path) if path else history_file()
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [e for e in data if isinstance(e, dict)]
    except FileNotFoundError:
        pass
    except Exception:
        # 坏文件留副本便于排查，当空表继续（历史只是参考记录，不能挡发版）
        try:
            if p.exists():
                p.replace(Path(str(p) + ".corrupt"))
        except Exception:
            pass
    return []


def record_release_history(project, status, detail="", tag="", version="",
                           path=None) -> dict:
    """追加一条发版记录（released / error 都记，skip 不记），原子写、上限 200。

    记录失败只静默跳过：历史是辅助回查，绝不能影响发版主流程。
    """
    entries = load_release_history(path)
    entry = {"time": time.strftime("%Y-%m-%d %H:%M:%S"),
             "project": str(project or ""), "status": str(status or ""),
             "tag": str(tag or ""), "version": str(version or ""),
             "detail": str(detail or "")[:200]}
    entries.insert(0, entry)
    entries = entries[:RELEASE_HISTORY_MAX]
    p = Path(path) if path else history_file()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(str(p) + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(entries, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except Exception:
        pass
    return entry


def release_history_text(path=None, limit=50) -> str:
    """发版历史的可读文本（给 GUI 弹窗 / 日志直接展示）。"""
    entries = load_release_history(path)[:max(1, int(limit))]
    if not entries:
        return "还没有发版记录（发版成功 / 失败都会在这里留痕，跳过不记）。"
    lines = []
    for e in entries:
        icon = {"released": "✅", "error": "❌"}.get(e.get("status"), "ℹ")
        tagv = e.get("tag") or (f"v{e['version']}" if e.get("version") else "")
        lines.append("%s %s · %s · %s\n    %s" % (
            icon, e.get("time", ""), e.get("project", ""), tagv,
            e.get("detail", "")))
    return "\n".join(lines)


def generate_changelog(repo, limit=30) -> str:
    """从上一次发布 tag 之后的提交生成发布说明草稿（只读，不改仓库）。

    无 v* tag 时取最近 limit 条提交；没有可写内容返回空串。
    """
    limit = max(1, int(limit))
    tags = release_tags(repo)
    if tags:
        base = tags[0]
        r = git(repo, "log", f"{base}..HEAD", "--pretty=%h %s", "-n", str(limit))
    else:
        base = None
        r = git(repo, "log", "--pretty=%h %s", "-n", str(limit))
    lines = ([x.strip() for x in (r.stdout or "").splitlines() if x.strip()]
             if r.returncode == 0 else [])
    if not lines:
        return ""
    head = "## 更新说明"
    head += (f"（基于 {base}，{len(lines)} 个提交）" if base
             else f"（最近 {len(lines)} 个提交，仓库还没有 v* tag）")
    return head + "\n" + "\n".join(f"- {ln}" for ln in lines)


# ---------------------------------------------------------------------------
# pipeline 分析 / 改写
# ---------------------------------------------------------------------------

def resource_dirs(repo):
    """解析项目实际使用的 resource 目录（PI v2 允许自定义资源路径）。

    默认目录 `assets/resource` 永远保留；interface.json 里 `resource[].path`
    指向的目录（支持 `{PROJECT_DIR}` 占位符）若存在且仍位于项目内，也一并返回。
    只返回目录，不校验内容：后续 pipeline / image / 引用检查共用同一套根。
    """
    repo = Path(repo).resolve()
    out = []
    seen = set()

    def add(d):
        try:
            d = d.resolve()
            d.relative_to(repo)      # 拒绝指向项目外的路径，避免误改其它目录
        except Exception:
            return
        if d.is_dir() and d not in seen:
            seen.add(d)
            out.append(d)

    add(repo / "assets" / "resource")
    iface = repo / "assets" / "interface.json"
    if not iface.is_file():
        return out
    try:
        data = loads_relaxed(iface.read_text(encoding="utf-8-sig"))
    except Exception:
        return out
    if not isinstance(data, dict):
        return out
    base = iface.parent.resolve()
    for res in data.get("resource") or []:
        if not isinstance(res, dict):
            continue
        paths = res.get("path") or []
        if isinstance(paths, (str, Path)):
            paths = [paths]
        if not isinstance(paths, list):
            continue
        for raw in paths:
            # 先替换 ${PROJECT_DIR} 再替换 {PROJECT_DIR}：前者包含后者作为子串，
            # 反过来会把它破坏成「$<绝对路径>」，导致 $ 形式的路径永远失效。
            p = str(raw).strip().replace("${PROJECT_DIR}", str(base)).replace("{PROJECT_DIR}", str(base))
            if not p:
                continue
            candidate = Path(p)
            add(candidate if candidate.is_absolute() else base / candidate)
    return out


def _pipeline_dirs(repo):
    """resource 目录里的 pipeline 子目录；也兼容资源路径本身直接指向 pipeline。"""
    out, seen = [], set()
    for rd in resource_dirs(repo):
        cand = rd / "pipeline"
        if not cand.is_dir() and rd.name.lower() == "pipeline":
            cand = rd
        if cand.is_dir() and cand not in seen:
            seen.add(cand)
            out.append(cand)
    return out


def pipeline_files(repo):
    files, seen = [], set()
    for d in _pipeline_dirs(repo):
        for f in sorted(d.glob("*.json")):
            if f.name.lower() == "interface.json" or f in seen:
                continue
            seen.add(f)
            files.append(f)
    return sorted(files, key=lambda x: str(x).lower())


def load_pipeline(path):
    return loads_relaxed(Path(path).read_text(encoding="utf-8-sig"))


def _strip_json_strings(text):
    """把字符串字面量替换成空串，便于在「非字符串内容」里找注释/结构。"""
    return re.sub(r'"(?:\\.|[^"\\])*"', '""', text)


def pipeline_meta(path):
    """读取原文件的排版特征，重写时尽量保持字节级一致（减少无意义 diff）。

    返回 {bom, indent, crlf, trailing_nl, comments, compact}：
      - bom        原文件是否带 UTF-8 BOM
      - indent     嵌套层级使用的缩进（整数空格数或 "\\t"）
      - crlf       是否使用 CRLF 换行
      - trailing_nl 文件末尾是否有换行
      - comments   字符串外是否存在 // 或 /* 注释（重写会丢注释，需跳过）
      - compact    原文件是否为单行紧凑 JSON（重写时不再展开）
    """
    raw = Path(path).read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig", errors="replace")
    compact = "\n" not in text.strip()
    indent = "\t" if compact else 4
    if not compact:
        for line in text.splitlines():
            if not line.strip():
                continue
            lead = line[:len(line) - len(line.lstrip(" \t"))]
            if lead:
                indent = lead if "\t" in lead else len(lead)
                break
    stripped = _strip_json_strings(text)
    return {
        "bom": bom,
        "indent": indent,
        "crlf": "\r\n" in text,
        "trailing_nl": text.endswith("\n"),
        "comments": ("//" in stripped) or ("/*" in stripped),
        "compact": compact,
    }


def dump_pipeline(path, data, meta=None):
    """按原始排版重写 JSON：保留 BOM / 缩进 / 换行风格 / 结尾换行 / 紧凑格式。"""
    meta = meta or {}
    if meta.get("compact"):
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    else:
        indent = meta.get("indent") or 4
        if not isinstance(indent, str):
            try:
                indent = int(indent)
            except (TypeError, ValueError):
                indent = 4
        text = json.dumps(data, ensure_ascii=False, indent=indent)
    if meta.get("crlf"):
        text = text.replace("\n", "\r\n")
        nl = "\r\n"
    else:
        nl = "\n"
    if meta.get("trailing_nl", False):
        text += nl
    payload = text.encode("utf-8")
    if meta.get("bom"):
        payload = b"\xef\xbb\xbf" + payload
    Path(path).write_bytes(payload)


def _iter_nodes(data):
    """遍历 (node_name, cfg)，跳过 $__ 元数据键。"""
    for name, cfg in data.items():
        if name.startswith("$__"):
            continue
        yield name, cfg


def _has_real_action(cfg):
    """节点是否有「实际动作」。"""
    if not isinstance(cfg, dict):
        return False
    action = cfg.get("action")
    if isinstance(action, dict):
        return action.get("type", "") not in NOOP_ACTIONS
    if isinstance(action, str):
        return action not in NOOP_ACTIONS
    return False


def add_post_delay(repo, delay=DEFAULT_POST_DELAY, log=_noop, dry=False):
    """为所有有实际动作且没有 post_delay 的节点添加 post_delay。返回 [(文件名, 数量)]。dry=True 只统计不写文件。"""
    result = []
    for f in pipeline_files(repo):
        try:
            data = load_pipeline(f)
        except Exception as e:
            log(f"   ⚠️ {f.name} 解析失败：{e}")
            continue
        if not isinstance(data, dict):
            continue
        meta = pipeline_meta(f)
        if meta["comments"]:
            # 重写会丢掉 JSON 注释，宁可跳过也不破坏用户文件
            log(f"   ⚠️ {f.name} 含注释，已跳过（避免丢失注释，请手动处理）")
            continue
        cnt = 0
        for _name, cfg in _iter_nodes(data):
            if not _has_real_action(cfg):
                continue
            if "post_delay" in cfg:
                continue
            cfg["post_delay"] = delay
            cnt += 1
        if cnt:
            if not dry:
                dump_pipeline(f, data, meta)
            result.append((f.name, cnt))
            log(f"   {'🔍 预览' if dry else '✏️'} {f.name}：为 {cnt} 个节点添加 post_delay={delay}")
    return result


def collect_jumpback_refs(repo, log=_noop):
    """收集所有被 [JumpBack] 引用的节点名。

    官方 Pipeline 协议中 next / interrupt / on_error / timeout_next 等跳转字段的
    类型是 ``string | NodeAttr | list<string | NodeAttr>``，JumpBack 有两种等价写法：

      1. 字符串前缀：``"[JumpBack]节点名"``
      2. 节点属性对象：``{"name": "节点名", "jump_back": true}``（v5.1 起推荐）

    旧实现只处理「值是数组」且「元素是带前缀字符串」这一种组合，
    单字符串形式、jump_back 对象形式以及 interrupt 中的引用都会被漏掉，
    导致这些节点不会被加上 max_hit。这里统一覆盖「单值 / 数组 / 异质数组」、
    两种写法与全部跳转字段。
    """
    refs = set()
    for f in pipeline_files(repo):
        try:
            data = load_pipeline(f)
        except Exception as e:
            log(f"   ⚠️ {f.name} 解析失败：{e}")
            continue
        if not isinstance(data, dict):
            continue
        for _name, cfg in _iter_nodes(data):
            if not isinstance(cfg, dict):
                continue
            for key in REF_KEYS:
                val = cfg.get(key)
                # string / NodeAttr 单值视为单元素列表；数组原样遍历
                if isinstance(val, (str, dict)):
                    items = [val]
                elif isinstance(val, list):
                    items = val
                else:
                    continue
                for item in items:
                    if isinstance(item, str):
                        if item.startswith("[JumpBack]"):
                            # 与 _ref_target 的匹配口径一致：截取前缀后 strip 空白，
                            # 否则 "[JumpBack]  节点名"（前缀后带空格）会收集到带空格
                            # 的名字，add_max_hit_jumpback 按该名匹配不到真实节点，
                            # max_hit 被静默漏加。
                            refs.add(item[len("[JumpBack]"):].strip())
                    elif isinstance(item, dict):
                        node = item.get("name")
                        if not isinstance(node, str) or not node:
                            continue
                        # 对象形式 jump_back=true 等价于 [JumpBack] 前缀；
                        # 同时兼容 name 自身带前缀的写法
                        if item.get("jump_back") is True:
                            if node.startswith("[JumpBack]"):
                                refs.add(node[len("[JumpBack]"):].strip())
                            else:
                                refs.add(node.strip())
                        elif node.startswith("[JumpBack]"):
                            refs.add(node[len("[JumpBack]"):].strip())
    return refs


def add_max_hit_jumpback(repo, hit=DEFAULT_MAX_HIT, log=_noop, dry=False):
    """为「被 JumpBack 引用且名字含"第二次"」的节点添加 max_hit。返回 [(文件名, 数量)]。dry=True 只统计不写文件。"""
    refs = collect_jumpback_refs(repo, log=log)
    targets = {n for n in refs if "第二次" in n}
    if not targets:
        log("   （未发现 JumpBack + 第二次 的节点）")
        return []

    result = []
    for f in pipeline_files(repo):
        try:
            data = load_pipeline(f)
        except Exception as e:
            log(f"   ⚠️ {f.name} 解析失败：{e}")
            continue
        if not isinstance(data, dict):
            continue
        meta = pipeline_meta(f)
        if meta["comments"]:
            log(f"   ⚠️ {f.name} 含注释，已跳过（避免丢失注释，请手动处理）")
            continue
        cnt = 0
        for name, cfg in _iter_nodes(data):
            if name not in targets or not isinstance(cfg, dict):
                continue
            if "max_hit" in cfg:
                continue
            cfg["max_hit"] = hit
            cnt += 1
        if cnt:
            if not dry:
                dump_pipeline(f, data, meta)
            result.append((f.name, cnt))
            log(f"   {'🔍 预览' if dry else '✏️'} {f.name}：为 {cnt} 个 JumpBack+第二次 节点添加 max_hit={hit}")
    return result


# ---------------------------------------------------------------------------
# 未使用图片
# ---------------------------------------------------------------------------

def _is_whole_name_at(text, start, name):
    """name 在 text[start:] 处是否为完整文件名（不是更长文件名的子串）。

    子串兜底必须做边界判断：`icon.png` 出现在 `new_icon.png` 里时应视为未引用，
    否则会把真正未使用的图片误判为已引用。中英文/数字/下划线/连字符/点都算
    「名字字符」，其余（引号、斜杠、空白、冒号等）视为边界。
    """
    end = start + len(name)
    if end > len(text) or text[start:end] != name:
        return False

    def name_char(ch):
        return ch.isalnum() or ch in "_-."

    if start > 0 and name_char(text[start - 1]):
        return False
    if end < len(text) and name_char(text[end]):
        return False
    return True


def find_unused_images(repo):
    """返回未被任何资源 json 引用的图片文件名列表（png/jpg/jpeg/webp/bmp）。"""
    repo = Path(repo).resolve()
    suffixes = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
    dirs = resource_dirs(repo)
    image_dirs, json_files = [], []
    seen_img, seen_json = set(), set()
    for rd in dirs:
        for d in (rd / "image", rd):
            if not d.is_dir():
                continue
            if d == rd and rd.name.lower() != "image":
                continue
            if d not in seen_img:
                seen_img.add(d)
                image_dirs.append(d)
        for p in rd.rglob("*.json"):
            if p not in seen_json:
                seen_json.add(p)
                json_files.append(p)
    assets = repo / "assets"
    if assets.is_dir():
        for p in assets.rglob("*.json"):
            if p not in seen_json:
                seen_json.add(p)
                json_files.append(p)

    images = []
    for d in image_dirs:
        try:
            images.extend(p for p in d.rglob("*") if p.is_file() and p.suffix.lower() in suffixes)
        except Exception:
            continue
    images = sorted({p.resolve(): p for p in images}.values(), key=lambda p: str(p).lower())

    # 先用正则提取完整引用名（O(文本量)）；含空格/中文等正则漏提的再用带边界的
    # 子串匹配兜底，既避免误报也避免 `icon.png` ⊂ `new_icon.png` 式的漏报。
    # 全程按小写比较：Windows 文件系统大小写不敏感，pipeline 写 ICON.PNG 而文件是
    # icon.png 时运行时仍能加载，旧实现按原样比较会误报「未使用」。
    ref_re = re.compile(r"[^\"\\\s,{}\[\]:]+\.(?:png|jpg|jpeg|webp|bmp)", re.I)
    referenced, chunks = set(), []
    for p in json_files:
        try:
            text = p.read_text(encoding="utf-8-sig", errors="ignore")
        except Exception:
            continue
        chunks.append(text)
        for m in ref_re.finditer(text):
            referenced.add(Path(m.group(0)).name.lower())
    all_text = "\n".join(chunks).lower()

    unused = []
    for img in images:
        low = img.name.lower()
        if low in referenced:
            continue
        pos = all_text.find(low)
        while pos >= 0:
            if _is_whole_name_at(all_text, pos, low):
                break
            pos = all_text.find(low, pos + 1)
        else:
            unused.append(img.name)
    return unused


# ---------------------------------------------------------------------------
# interface 校验
# ---------------------------------------------------------------------------

def _ref_target(item):
    """从一个跳转引用项提取目标节点名；[Anchor] 等特殊前缀返回 None。"""
    if isinstance(item, str):
        name = item.strip()
    elif isinstance(item, dict):
        name = item.get("name")
        if not isinstance(name, str):
            return None
        name = name.strip()
    else:
        return None
    if not name:
        return None
    if name.startswith("[JumpBack]"):
        name = name[len("[JumpBack]"):].strip()
    if not name or name.startswith("["):
        return None      # [Anchor] 等不是普通节点引用
    return name


def validate_interface(repo):
    """核对 interface.json 与 pipeline JSON：语法、结构、版本号格式、节点引用。"""
    repo = Path(repo)
    problems = []
    f = repo / "assets" / "interface.json"
    if not f.is_file():
        return ["缺少 assets/interface.json"]
    try:
        data = loads_relaxed(f.read_text(encoding="utf-8-sig"))
    except Exception as e:
        return [f"interface.json 解析失败：{e}"]
    if not isinstance(data, dict):
        return ["interface.json 顶层不是对象"]

    # version 字段：存在且为 x.y.z（允许 -pre / +meta 后缀）
    ver = data.get("version")
    if not isinstance(ver, str) or not ver.strip():
        problems.append("interface.json 缺少 version 字段")
    elif not VERSION_RE.match(ver.strip()):
        problems.append(f"interface.json 的 version 格式非法：{ver!r}（应为 x.y.z，可带 -后缀）")

    # 收集 pipeline 节点（含 PI v2 自定义 resource 目录），同时核对 JSON 结构
    nodes = {}
    for pf in pipeline_files(repo):
        try:
            pd = load_pipeline(pf)
        except Exception as e:
            problems.append(f"{pf.name} 解析失败：{e}")
            continue
        if not isinstance(pd, dict):
            problems.append(f"{pf.name} 顶层不是对象")
            continue
        for k, cfg in _iter_nodes(pd):
            if not isinstance(cfg, dict):
                problems.append(f"{pf.name} 节点「{k}」不是对象")
                continue
            nodes[k] = cfg

    # 跳转字段引用的普通节点必须存在（[Anchor] 等特殊引用跳过）
    missing_refs = set()
    for name, cfg in nodes.items():
        for key in REF_KEYS:
            val = cfg.get(key)
            if isinstance(val, (str, dict)):
                items = [val]
            elif isinstance(val, list):
                items = val
            else:
                continue
            for item in items:
                target = _ref_target(item)
                if target and target not in nodes:
                    missing_refs.add((name, key, target))
    for name, key, target in sorted(missing_refs):
        problems.append(f"节点「{name}」的 {key} 引用了不存在的节点「{target}」")

    def check_override(po, where):
        """检查 pipeline_override 的节点键是否存在。

        None（字段未定义，task/option case 未带 override）合法，直接跳过；
        只有「字段存在但类型不是对象」才报错——字符串/列表/数字这类值在
        MaaFramework 加载时会直接失败，旧实现静默 return 让带病配置
        通过校验、运行期才暴露。
        """
        if po is None:
            return
        if not isinstance(po, dict):
            problems.append(f"{where} 不是对象（应为 节点名->配置 的映射）")
            return
        for node in po:
            if node not in nodes:
                problems.append(f"{where} 引用的节点「{node}」不存在")

    # task.entry 与 task.pipeline_override（PI v2 允许任务自带 override）
    tasks = data.get("task", [])
    if not isinstance(tasks, list):
        problems.append("task 不是数组")
        tasks = []
    for idx, t in enumerate(tasks):
        if not isinstance(t, dict):
            problems.append(f"task[{idx}] 不是对象")
            continue
        label = f"任务「{t.get('name', '?')}」"
        entry = t.get("entry")
        if entry is not None and not isinstance(entry, str):
            problems.append(f"{label} 的 entry 不是字符串")
        elif entry and entry not in nodes:
            problems.append(f"{label} 的 entry「{entry}」在流水线中不存在")
        check_override(t.get("pipeline_override"), f"{label} 的 pipeline_override")

    # option.cases[].pipeline_override 引用
    options = data.get("option", {}) or {}
    if not isinstance(options, dict):
        problems.append("option 不是对象")
        options = {}
    for oname, odef in options.items():
        if not isinstance(odef, dict):
            problems.append(f"选项「{oname}」不是对象")
            continue
        cases = odef.get("cases") or []
        if not isinstance(cases, list):
            problems.append(f"选项「{oname}」的 cases 不是数组")
            continue
        for case in cases:
            if not isinstance(case, dict):
                continue
            check_override(case.get("pipeline_override"),
                           f"选项「{oname}」/「{case.get('name', '?')}」")

    return problems


# ---------------------------------------------------------------------------
# Release 检查
# ---------------------------------------------------------------------------

def repo_slug(repo):
    """从远端 URL 解析 owner/name（优先 upstream 所属远端，其次 origin）。"""
    remote = push_remote(repo) or "origin"
    r = git(repo, "remote", "get-url", remote)
    url = r.stdout.strip()
    # 兼容 SSH（git@github.com:owner/repo.git）与 HTTPS，末尾可有 / 或 .git/
    m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    if not m:
        return None
    return m.group(1), m.group(2)


def _http_opener(use_proxy):
    """按网络模式构造 urllib opener：False=强制直连，其余跟随环境代理。"""
    if use_proxy is False:
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """保留 30x 响应本身，以便读取 Location 解析 release tag。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check_release_web(repo, use_proxy=None, timeout=WEB_TIMEOUT):
    """
    网页通道查最新 Release tag（不依赖 api.github.com）。
    某些网络环境只放行 github.com 网页、阻断 api.github.com（典型表现为 API 502），
    此时 github.com/<owner>/<repo>/releases/latest 会 302 到 /releases/tag/<tag>，
    从 Location 解析即可，无需 Token、无需 API。
    返回与 check_release 同结构的 dict，source="web"。
    """
    slug = repo_slug(repo)
    if not slug:
        return {"tag": None, "exists": False, "source": "web", "error": "无法解析仓库地址"}
    owner, name = slug
    opener = _http_opener(use_proxy)
    no_redirect = urllib.request.build_opener(
        _NoRedirect(),
        urllib.request.ProxyHandler({}) if use_proxy is False else urllib.request.ProxyHandler(),
    )
    ua = {"User-Agent": "Mozilla/5.0 (compatible; maa-release-tool)"}

    def tag_from_location(loc):
        """从 /releases/tag/<tag> 形式的 URL 解析 tag（兼容 URL 编码）。

        边界必须排除 HTML 属性/标签字符与空白：本函数既用于干净的 Location
        头，也用于「服务器直接 200 返回页面」时的正文。旧的 `[^?#]+` 会把
        `v1.2.3\">v1.2.3</a>` 这类尾部标记一起吞进 tag，产出错误版本。
        tag 名本身可含字母/数字/._-/ 及 URL 编码串，不含引号、尖括号或空白。
        """
        m = re.search(r"/releases/tag/([^\"'<>\s?#]+)", loc or "")
        return urllib.parse.unquote(m.group(1)) if m else None

    # 第一跳：/releases/latest
    cur = f"https://github.com/{owner}/{name}/releases/latest"
    try:
        req = urllib.request.Request(cur, headers=ua)
        try:
            with no_redirect.open(req, timeout=timeout) as resp:
                # 少数情况直接 200（未跟随重定向），从正文兜底解析
                html = resp.read().decode("utf-8", "ignore")
                tag = tag_from_location(html)
                if tag:
                    return {"tag": tag, "exists": True, "source": "web", "error": None}
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location", "")
            tag = tag_from_location(loc)
            if tag:
                return {"tag": tag, "exists": True, "source": "web", "error": None}
            # 仓库改名（301 到新 owner/name 的 /releases/latest）：最多跟随一次
            if e.code in (301, 302, 308) and "/releases/latest" in (loc or "") and loc != cur:
                try:
                    req2 = urllib.request.Request(loc, headers=ua)
                    with no_redirect.open(req2, timeout=timeout) as resp2:
                        html2 = resp2.read().decode("utf-8", "ignore")
                        tag2 = tag_from_location(html2)
                        if tag2:
                            return {"tag": tag2, "exists": True, "source": "web", "error": None}
                except urllib.error.HTTPError as e2:
                    tag2 = tag_from_location(e2.headers.get("Location", ""))
                    if tag2:
                        return {"tag": tag2, "exists": True, "source": "web", "error": None}
            elif e.code == 404:
                # 只有预发布版本时 latest 返回 404：回退列表页取第一个 tag
                pass
            else:
                return {"tag": None, "exists": False, "source": "web", "error": f"HTTP {e.code}"}
    except Exception as e:
        return {"tag": None, "exists": False, "source": "web", "error": str(e)}

    # 回退：列表页（含预发布）取第一个 tag
    try:
        req3 = urllib.request.Request(
            f"https://github.com/{owner}/{name}/releases", headers=ua)
        with opener.open(req3, timeout=timeout) as resp3:
            html3 = resp3.read().decode("utf-8", "ignore")
        tags = re.findall(r"/releases/tag/([^\"'<>\s?#]+)", html3)
        if tags:
            return {"tag": urllib.parse.unquote(tags[0]), "exists": True,
                    "source": "web", "error": None}
        return {"tag": None, "exists": False, "source": "web", "error": None}
    except Exception as e:
        return {"tag": None, "exists": False, "source": "web", "error": str(e)}


def check_release(repo, token=None, use_proxy=None, allow_web=True):
    """
    检查最新 Release。
    返回 dict: {tag, exists, source, error}
    依次尝试：gh CLI → GitHub API → github.com 网页通道。
    有 Token 时 gh 经 GH_TOKEN、API 经 Bearer 传入；网页通道公开仓库无需 Token。
    use_proxy: None=跟随环境（自动），False=强制直连，True=使用代理；
               三条通道都遵守该设置，避免「界面选了直连却仍走代理」。
    allow_web=False 时禁用网页回退（供回归测试隔离用）。
    """
    repo = Path(repo)
    gh_error = None
    transport_down = False   # gh 报传输层错误：API 同域名，也大概率不可达

    # 1) gh CLI（release view 无参数 = 最新 release，与 /releases/latest 一致）
    try:
        env = os.environ.copy() if use_proxy is None else make_env(use_proxy)
        if token:
            env["GH_TOKEN"] = token
        r = _run_tree(["gh", "release", "view", "--json", "tagName,publishedAt,name"],
                      cwd=str(repo), timeout=GH_TIMEOUT, env=env)
        if r.returncode == 0:
            # gh 正常返回 {"tagName": "v..."}。但异常环境下可能返回 {} / [] / null，
            # 旧代码直接 d.get() 会因非 dict 抛 AttributeError 被当成「gh 失败」，
            # 或 tagName 为空仍报 exists=True 导致 GUI 显示「最新 Release：None」。
            # 统一：仅当 tag 是非空字符串才算成功，否则落到下面的回退通道。
            d = json.loads(r.stdout or "{}")
            tag = d.get("tagName") if isinstance(d, dict) else None
            if isinstance(tag, str) and tag.strip():
                return {"tag": tag.strip(), "exists": True, "source": "gh", "error": None}
            gh_error = "gh 返回成功但 tagName 为空"
        if (r.stderr or "").strip():
            gh_error = r.stderr.strip().splitlines()[-1]
        # latest 会跳过 pre-release；带 -beta 等后缀的项目可能只有预发布版，
        # 这时退回列表查询，避免误报「暂无 Release」。
        # 但若 latest 已是传输层错误（502/超时），列表查询只会重复等待，直接跳过。
        if not _is_transport_error(gh_error):
            r2 = _run_tree(["gh", "release", "list", "--limit", "1", "--json", "tagName"],
                           cwd=str(repo), timeout=GH_TIMEOUT, env=env)
            if r2.returncode == 0:
                arr = json.loads(r2.stdout or "[]")
                first = arr[0] if isinstance(arr, list) and arr else None
                tag = first.get("tagName") if isinstance(first, dict) else None
                if isinstance(tag, str) and tag.strip():
                    return {"tag": tag.strip(), "exists": True,
                            "source": "gh", "error": None}
                # 列表为空或 tag 为空都不算「确定无 Release」，继续回退 API / 网页通道
                gh_error = "gh release list 未返回有效 tag"
            if (r2.stderr or "").strip():
                gh_error = r2.stderr.strip().splitlines()[-1]
        transport_down = _is_transport_error(gh_error)
    except Exception as e:
        gh_error = str(e)
        transport_down = _is_transport_error(gh_error)

    # 2) GitHub API（gh 已判定传输层不可达时跳过，避免确定性超时）
    api_error = "已跳过（gh 报告传输层不可达，API 同域名）" if transport_down else None
    if not transport_down:
        slug = repo_slug(repo)
        if not slug:
            api_error = "无法解析仓库地址"
        else:
            owner, name = slug
            url = f"https://api.github.com/repos/{owner}/{name}/releases/latest"
            req = urllib.request.Request(url)
            req.add_header("User-Agent", "maa-release-tool")
            req.add_header("Accept", "application/vnd.github+json")
            if token:
                req.add_header("Authorization", f"Bearer {token}")
            try:
                with _http_opener(use_proxy).open(req, timeout=API_TIMEOUT) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                tag = data.get("tag_name") if isinstance(data, dict) else None
                if isinstance(tag, str) and tag.strip():
                    return {"tag": tag.strip(), "exists": True, "source": "api", "error": None}
                api_error = "API 返回成功但 tag_name 为空"
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    # 仓库只有 pre-release 时 /releases/latest 返回 404；改查列表（含预发布）
                    try:
                        all_url = f"https://api.github.com/repos/{owner}/{name}/releases?per_page=1"
                        req2 = urllib.request.Request(all_url)
                        req2.add_header("User-Agent", "maa-release-tool")
                        req2.add_header("Accept", "application/vnd.github+json")
                        if token:
                            req2.add_header("Authorization", f"Bearer {token}")
                        with _http_opener(use_proxy).open(req2, timeout=API_TIMEOUT) as resp2:
                            arr = json.loads(resp2.read().decode("utf-8"))
                        first = arr[0] if isinstance(arr, list) and arr else None
                        tag = first.get("tag_name") if isinstance(first, dict) else None
                        if isinstance(tag, str) and tag.strip():
                            return {"tag": tag.strip(), "exists": True,
                                    "source": "api", "error": None}
                    except Exception:
                        pass
                    # 空列表 / 空 tag 不确定，继续回退网页通道，不武断报「无 Release」
                api_error = f"HTTP {e.code}"
            except Exception as e:
                api_error = str(e)

    # 3) 网页回退：gh 与 API 均未给出结论时，用 github.com 网页通道兜底。
    #    典型场景是网络策略只阻断 api.github.com（API 502），网页仍可达。
    if allow_web:
        web = check_release_web(repo, use_proxy=use_proxy)
        if web.get("exists") or not web.get("error"):
            return web
        web_error = web.get("error")
    else:
        web_error = "网页通道已禁用（测试隔离）"

    detail = "; ".join(
        f"{label}: {msg}" for label, msg in (
            ("gh", gh_error or "不可用"),
            ("api", api_error or "不可用"),
            ("网页", web_error or "不可用"),
        )
    )
    return {"tag": None, "exists": False, "source": "all",
            "error": f"三条通道均失败（{detail}）。请检查网络模式或填写有效的 GitHub Token"}


# ---------------------------------------------------------------------------
# 令牌预检（只读 GET /user，确认 GitHub Token 可用）
# ---------------------------------------------------------------------------

def validate_token(token, use_proxy=None, timeout=API_TIMEOUT):
    """校验 GitHub Token 是否有效（只读请求 /user，不写任何东西）。

    返回 dict：{"ok": True / False / None, "message": str}
      ok=True  令牌有效（message 里带登录名）
      ok=False 令牌无效 / 过期 / 被拒（401 / 403）或未填写
      ok=None  网络等异常，无法下结论（调用方应提示但不必阻断）
    """
    tok = str(token or "").strip()
    if not tok:
        return {"ok": False, "message": "未填写令牌"}
    req = urllib.request.Request("https://api.github.com/user")
    req.add_header("User-Agent", "maa-release-tool")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("Authorization", f"Bearer {tok}")
    try:
        with _http_opener(use_proxy).open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
        login = data.get("login") if isinstance(data, dict) else None
        return {"ok": True, "message": ("有效（账号 %s）" % login) if login else "有效"}
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return {"ok": False,
                    "message": "令牌无效或已过期（HTTP 401），请重新生成并粘贴"}
        if e.code == 403:
            return {"ok": False, "message": "令牌被拒绝或权限不足（HTTP 403）"}
        return {"ok": None,
                "message": f"GitHub 返回 HTTP {e.code}，无法确认令牌有效性"}
    except Exception as e:
        return {"ok": None, "message": f"网络异常，无法校验令牌：{e}"}


# ---------------------------------------------------------------------------
# 结果预览（只读，不写任何文件）
# ---------------------------------------------------------------------------

def preview_project(repo, min_one=True, token=None, check_release_flag=False, use_proxy=None):
    """
    汇总单个项目「即将发生什么」，全部只读。返回 dict：
      name / path / error
      dirty_files, commit_subject, commit_body, unpushed
      cur_version, new_version, last_tag, commits_since_tag
      post_delay [(文件, 数量)], max_hit [(文件, 数量)]
      unused_images, interface_problems, release
    """
    repo = Path(repo)
    info = {
        "name": repo.name, "path": str(repo), "error": None,
        "dirty_files": [], "commit_subject": "", "commit_body": "",
        "unpushed": 0, "cur_version": "?", "new_version": "?",
        "last_tag": "", "commits_since_tag": 0, "release": None,
        "post_delay": [], "max_hit": [], "unused_images": [], "interface_problems": [],
        "warnings": [],
    }
    try:
        warnings = []   # 收集预览期就能预知的告警（tag 冲突、解析失败等）

        # 无远端时推送 / 发版都会被拒绝；预览提前说明，避免「预览说要发版、
        # 实际却报未配置远端」的落差（dry 发版本身允许无远端，故仍显示版本计算）
        if not remote_names(repo):
            warnings.append("⚠ 未配置远端：推送 / 发版会被拒绝（需先 git remote add）")
        if is_detached(repo):
            warnings.append("⚠ HEAD 游离（detached HEAD）：推送 / 发版会被拒绝（先 checkout 分支）")

        # 提交 / 推送
        items = _parse_status_items(repo)
        info["dirty_files"] = [f"{xy.strip()} {p}" for xy, p in items]
        if items:
            info["commit_subject"], info["commit_body"] = build_commit_message(repo)
        info["unpushed"] = project_status(repo)["unpushed"]

        # 版本
        try:
            cur = read_version(repo)
            info["cur_version"] = cur
        except Exception as e:
            cur = None
            info["error"] = f"读取版本失败：{e}"
        tags = release_tags(repo)
        # 有未提交改动时，实际发版会先把它们合并成 1 个提交，预览也要计入，
        # 否则会出现「预览说不发版、实际却发了」的偏差。
        extra_commit = 1 if items else 0
        if tags:
            n = commits_since(repo, tags[0]) + extra_commit
            info["last_tag"] = tags[0]
            info["commits_since_tag"] = n
            if cur:
                try:
                    info["new_version"] = calc_version(cur, n, min_one)
                except Exception as e:
                    info["new_version"] = "?"
                    info["error"] = (info["error"] + "；" if info["error"] else "") + str(e)
        else:
            # 与 release_project 对齐：无 tag 时实际发版的 n=0（版本号仅受 min_one 影响），
            # 不把「将提交的改动」计入，否则会出现「预览发 v1.0.1、实际打 v1.0.0」的偏差
            info["last_tag"] = "（无 tag，首次发版）"
            info["commits_since_tag"] = 0
            if cur:
                try:
                    info["new_version"] = calc_version(cur, 0, min_one)
                except Exception as e:
                    info["new_version"] = "?"
                    info["error"] = (info["error"] + "；" if info["error"] else "") + str(e)

        # 预知 tag 冲突：实际发版要走到打 tag 那一步才会失败，预览期提前暴露。
        # 关键：只有「有新提交、确实要打新 tag」时才检查。无新提交（n==0）时
        # 发版走的是「补推已有 tag」分支，根本不打新 tag，此时即使本地已有同名
        # tag 也不是冲突（那正是要补推的对象），误报会误导用户。
        new_v = info["new_version"]
        if (cur and new_v != "?" and info["commits_since_tag"] > 0
                and git(repo, "tag", "-l", f"v{new_v}").stdout.strip()):
            warnings.append(f"⚠ 本地已存在 tag v{new_v}，实际发版会失败（请先处理旧 tag）")
        # 版本倒退：interface.json 的 version 落后于已发布 tag 时，算出的新版本
        # 会低于该 tag（如已发 v1.0.2 却算出 v1.0.1），实际发版会在预检时报错。
        if tags and cur and info["commits_since_tag"] > 0:
            nk = _version_sort_key(str(new_v))
            tk = _version_sort_key(tags[0][1:])
            if nk is not None and tk is not None and nk < tk:
                warnings.append(f"⚠ 新版本 v{new_v} 低于已发布的 {tags[0]}，"
                                "实际发版会失败（interface.json 的 version 落后于 tag）")

        # 流水线改写量（dry 统计，不落盘）；收集「跳过」类告警，预览里明确显示
        def _wlog(msg):
            warnings.append(str(msg).strip())
        info["post_delay"] = add_post_delay(repo, dry=True, log=_wlog)
        info["max_hit"] = add_max_hit_jumpback(repo, dry=True, log=_wlog)
        info["warnings"] = [w for w in warnings if "⚠" in w]

        # 只读检查
        info["unused_images"] = find_unused_images(repo)
        info["interface_problems"] = validate_interface(repo)

        # Release（可选，涉及网络）
        if check_release_flag:
            info["release"] = check_release(repo, token=token, use_proxy=use_proxy)
    except Exception as e:
        info["error"] = (info["error"] + "；" if info["error"] else "") + str(e)
    return info


def format_preview(infos):
    """把 preview_project 结果渲染为可读文本（GUI 预览区直接显示）。"""
    lines = []
    for info in infos:
        lines.append(f"■ {info['name']}")
        if info["error"]:
            lines.append(f"  ❌ {info['error']}")
        # 提交
        if info["dirty_files"]:
            lines.append(f"  📝 将提交 {len(info['dirty_files'])} 个文件：{info['commit_subject']}")
            for f in info["dirty_files"][:10]:
                lines.append(f"       {f}")
            if len(info["dirty_files"]) > 10:
                lines.append(f"       … 等 {len(info['dirty_files'])} 个")
        else:
            lines.append("  📝 无未提交改动")
        if info["unpushed"]:
            lines.append(f"  ⬆ 另有 {info['unpushed']} 个未推送提交")
        # 版本
        new = info["new_version"]
        if info["last_tag"] == "（无 tag，首次发版）":
            # 首次发版没有「距上次发布」的基线：即使版本号不变，实际也会打 tag 发版
            if new != info["cur_version"]:
                lines.append(f"  📌 首次发版：版本 {info['cur_version']} → {new}，将打 tag v{new}")
            else:
                lines.append(f"  📌 首次发版：版本不变，将打 tag v{new}")
        elif new != info["cur_version"] and info["commits_since_tag"] > 0:
            lines.append(f"  📌 版本：{info['cur_version']} → {new}（{info['last_tag']}，"
                         f"{info['commits_since_tag']} 个新提交）")
        else:
            # 有 tag 但没有新提交时，实际发版仍会检查「本地 tag 是否已推到远端」：
            # 上次推送失败留下的本地 tag 会被补推。预览默认不联网，无法确知远端状态，
            # 因此用中性措辞说明这一可能，避免「无需发版」与实际补推行为矛盾。
            lines.append(f"  📌 版本：{info['cur_version']}（无变化；{info['last_tag']}，"
                         f"{info['commits_since_tag']} 个新提交，无需升版）")
            lines.append("     ℹ 若无新提交但本地 tag 尚未推到远端，发版时会自动补推该 tag")
        # 流水线
        if info["post_delay"]:
            lines.append("  ⏱ post_delay：" + "，".join(f"{f}×{n}" for f, n in info["post_delay"]))
        if info["max_hit"]:
            lines.append("  🔁 max_hit：" + "，".join(f"{f}×{n}" for f, n in info["max_hit"]))
        for w in info.get("warnings") or []:
            lines.append(f"  {w}")
        # 检查
        if info["unused_images"]:
            lines.append(f"  🖼 未使用图片 {len(info['unused_images'])} 张：" +
                         "、".join(info["unused_images"][:8]))
        if info["interface_problems"]:
            lines.append(f"  ⚠ interface 问题 {len(info['interface_problems'])} 个：")
            for x in info["interface_problems"][:8]:
                lines.append(f"       - {x}")
        if info["release"] is not None:
            r = info["release"]
            if r.get("error"):
                lines.append(f"  🌐 Release 检查失败：{r['error']}")
            elif r.get("exists"):
                lines.append(f"  🌐 最新 Release：{r['tag']}（{r.get('source')}）")
            else:
                lines.append("  🌐 暂无 Release")
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 发布前预检清单（只读）
# ---------------------------------------------------------------------------

PREFLIGHT_ICONS = {"pass": "✅", "warn": "⚠", "fail": "❌"}


def preflight_project(repo, min_one=True):
    """发布前预检清单：全部只读，不改仓库、不联网。

    逐项检查：远端配置 / 分支状态 / 工作区是否干净 / 版本号递增 / tag 冲突 /
    interface 校验。返回 dict：
      name, path, ok（无 fail 项）, fail_count, warn_count,
      cur_version, new_version, checks=[{id, label, status, detail}]
    status ∈ {"pass", "warn", "fail"}；warn 不阻断发版，fail 会阻断。
    """
    repo = Path(repo)
    checks = []

    def add(cid, label, status, detail=""):
        checks.append({"id": cid, "label": label, "status": status, "detail": detail})

    # 1. 远端配置
    try:
        remotes = remote_names(repo)
    except Exception as e:
        add("remote", "远端配置", "fail", f"读取远端失败：{e}")
    else:
        if remotes:
            add("remote", "远端配置", "pass", f"已配置远端：{'、'.join(remotes)}")
        else:
            add("remote", "远端配置", "fail", "未配置任何远端（git remote 为空），无法发版")

    # 2. 分支状态（游离 HEAD 上 push 必然失败）
    try:
        if is_detached(repo):
            add("branch", "分支状态", "fail", "HEAD 处于游离状态（detached HEAD），请先 checkout 分支")
        else:
            add("branch", "分支状态", "pass", "当前在正常分支上")
    except Exception as e:
        add("branch", "分支状态", "fail", f"读取分支状态失败：{e}")

    # 3. 工作区：有改动不阻断（发版会自动合并为 1 个提交），仅提示
    dirty = []
    try:
        dirty = [f"{xy.strip()} {p}" for xy, p in _parse_status_items(repo)]
        if dirty:
            names = "、".join(dirty[:5]) + (" …" if len(dirty) > 5 else "")
            add("worktree", "工作区", "warn",
                f"有 {len(dirty)} 个未提交改动（发版前会自动合并为 1 个提交）：{names}")
        else:
            add("worktree", "工作区", "pass", "工作区干净（无未提交改动）")
    except Exception as e:
        add("worktree", "工作区", "warn", f"读取 git status 失败：{e}")

    # 4. 版本号递增 + tag 冲突（口径与 release_project 预检一致）
    try:
        tags = release_tags(repo)
    except Exception as e:
        tags = None
        add("version", "版本号递增", "fail", f"读取既有 tag 失败：{e}")
    cur = None
    try:
        cur = read_version(repo)
    except Exception as e:
        add("version", "版本号递增", "fail", f"读取版本号失败：{e}")

    new = None
    if cur is not None and tags is not None:
        n = 0
        try:
            n = (commits_since(repo, tags[0]) + (1 if dirty else 0)) if tags else 0
            new = calc_version(cur, n, min_one)
        except Exception as e:
            new = None
            add("version", "版本号递增", "fail", f"计算新版本失败：{e}")
        if new is not None:
            backward = False
            if tags and n > 0:
                nk, tk = _version_sort_key(str(new)), _version_sort_key(tags[0][1:])
                if nk is not None and tk is not None and nk < tk:
                    backward = True
                    add("version", "版本号递增", "fail",
                        f"新版本 v{new} 低于已发布的 {tags[0]}（interface.json 的 version 落后于 tag）")
            if not backward:
                if tags and n <= 0:
                    add("version", "版本号递增", "warn",
                        f"当前 {cur}；距上次发布 {tags[0]} 无新提交"
                        "（发版会跳过，或补推未推送到远端的本地 tag）")
                elif tags:
                    add("version", "版本号递增", "pass",
                        f"v{cur} → v{new}（距 {tags[0]} 有 {n} 个提交）")
                else:
                    add("version", "版本号递增", "pass",
                        f"首次发版：v{cur} → v{new}（无历史 tag，仅受版本≥1 规则影响）")

            # 5. tag 冲突：只有确实要打新 tag 时才检查（补推分支里同名 tag 正是要补推的对象）
            if tags and n <= 0:
                add("tag", "tag 冲突", "pass", f"不打新 tag（沿用 {tags[0]}）")
            else:
                try:
                    exists = bool(git(repo, "tag", "-l", f"v{new}").stdout.strip())
                except Exception as e:
                    add("tag", "tag 冲突", "fail", f"检查 tag 失败：{e}")
                else:
                    if exists:
                        add("tag", "tag 冲突", "fail",
                            f"本地已存在 tag v{new}（发版会被拦下，请先处理旧 tag）")
                    else:
                        add("tag", "tag 冲突", "pass", f"tag v{new} 未被占用")
    if cur is None or new is None:
        add("tag", "tag 冲突", "warn", "版本号不可用，未检查 tag 冲突")

    # 6. interface / pipeline 校验（只读，问题不阻断发版但提前提示）
    try:
        problems = validate_interface(repo)
    except Exception as e:
        problems = [f"校验异常：{e}"]
    if problems:
        shown = "；".join(str(x) for x in problems[:3])
        add("interface", "interface 校验", "warn",
            f"{len(problems)} 个问题：{shown}" + (" …" if len(problems) > 3 else ""))
    else:
        add("interface", "interface 校验", "pass", "interface.json 与 pipeline 校验通过")

    fail_count = sum(1 for c in checks if c["status"] == "fail")
    warn_count = sum(1 for c in checks if c["status"] == "warn")
    return {
        "name": repo.name, "path": str(repo),
        "ok": fail_count == 0,
        "fail_count": fail_count, "warn_count": warn_count,
        "cur_version": cur if cur is not None else "?",
        "new_version": new if new is not None else "?",
        "checks": checks,
    }


def format_preflight(infos):
    """把 preflight_project 结果渲染为可读文本（日志 / 剪贴板）。"""
    lines = []
    for info in infos or []:
        if info.get("ok"):
            lines.append(f"■ {info.get('name', '')}  ✅ 预检通过"
                         + (f"（{info.get('warn_count', 0)} 项提示）" if info.get("warn_count") else ""))
        else:
            lines.append(f"■ {info.get('name', '')}  ❌ 预检未通过"
                         f"（{info.get('fail_count', 0)} 项失败）")
        for c in info.get("checks") or []:
            icon = PREFLIGHT_ICONS.get(c.get("status"), "•")
            detail = c.get("detail") or ""
            lines.append(f"  {icon} {c.get('label', '')}：{detail}" if detail
                         else f"  {icon} {c.get('label', '')}")
        lines.append("")
    return "\n".join(lines)


def init_first_release(repo, mode="auto", dry=False, log=_noop):
    """初始化发版基线：清理远端不存在的本地遗留 tag / 对齐 interface 版本号。

    只解决两类会让发版预检失败的历史遗留问题，不提交、不推送、不动其它文件：
      1. 远端没有任何 v* tag（首次发版），本地却带着从别处克隆来的 v* tag：
         删除这些本地 tag——否则「新版本低于已发布」与「tag 冲突」两条预检
         同时失败（典型如从旧仓库克隆出的新项目，interface.json 被重置为 1.0.0
         而本地仍保留旧仓库的 v0.0.5–v1.0.7）；
      2. 远端已有 tag，而本地 interface.json 的 version 低于远端最新 tag
         （常见于手工打 tag 后未升版本、或迁移时版本被重置）：把 version
         对齐为远端最新 tag 的版本号（保留后缀，写回原排版）。

    返回 dict：ok / changed / dry / cleaned_tags / version_from / version_to /
    remote_tags / message。远端查询失败（None）时 ok=False 且不改动任何东西。
    """
    repo = Path(repo)
    out = {"ok": False, "changed": False, "dry": bool(dry), "cleaned_tags": [],
           "version_from": None, "version_to": None, "remote_tags": None,
           "message": ""}
    rtags = remote_tags(repo, mode=mode)
    if rtags is None:
        out["message"] = "查询远端 tag 失败（网络或鉴权问题），未做任何改动"
        return out
    out["remote_tags"] = sorted(rtags)
    try:
        cur = read_version(repo)
    except Exception as e:
        out["message"] = f"读取 interface 版本失败：{e}"
        return out
    out["version_from"] = cur
    cleaned = []
    version_to = None

    if not rtags:
        # 1) 首次发版：远端没有 v* tag → 本地遗留的 v* tag 全部清掉
        try:
            r = git(repo, "tag", "--list", "v*")
            local = [t.strip() for t in (r.stdout or "").splitlines() if t.strip()]
        except Exception as e:
            out["message"] = f"读取本地 tag 失败：{e}"
            return out
        for t in local:
            if dry:
                cleaned.append(t)
                continue
            try:
                rr = git(repo, "tag", "-d", t)
            except Exception as e:
                log(f"   ⚠ 删除本地 tag {t} 异常：{e}")
                continue
            still = ""
            try:
                still = (git(repo, "tag", "--list", t).stdout or "").strip()
            except Exception:
                still = ""
            if rr.returncode == 0 and not still:
                cleaned.append(t)
            else:
                log(f"   ⚠ 删除本地 tag {t} 未成功（{still or rr.returncode}）")
    else:
        # 2) 远端已有 tag：本地版本低于远端最新 → 对齐
        newest = None
        for t in rtags:
            ver = t[1:] if t.lower().startswith("v") else t
            k = _version_sort_key(ver)
            if k is None:
                continue
            if newest is None or k > newest[0]:
                newest = (k, t, ver)
        if newest is not None:
            ck = _version_sort_key(cur)
            if ck is not None and ck < newest[0]:
                if not dry:
                    try:
                        write_version(repo, newest[2])
                    except Exception as e:
                        out["message"] = f"对齐 interface 版本失败：{e}"
                        out["cleaned_tags"] = []
                        return out
                version_to = newest[2]
        else:
            log(f"   ⚠ {repo.name}：远端 tag 均无法解析为 x.y.z，跳过版本对齐")

    out["cleaned_tags"] = cleaned
    out["version_to"] = version_to
    out["changed"] = bool(cleaned or version_to)
    out["ok"] = True
    parts = []
    if cleaned:
        shown = "、".join(cleaned[:8]) + (" …" if len(cleaned) > 8 else "")
        parts.append(f"{'将清理' if dry else '已清理'}本地遗留 tag {len(cleaned)} 个（{shown}，远端不存在）")
    if version_to:
        parts.append(f"{'将把' if dry else '已把'} interface 版本 {cur} → {version_to}（对齐远端最新 tag）")
    if parts:
        out["message"] = "；".join(parts)
    elif not rtags:
        out["message"] = f"无需初始化：远端无 tag，本地也没有遗留 v* tag（当前版本 {cur}）"
    else:
        out["message"] = f"无需初始化：版本 {cur} 不低于远端最新 {newest[1] if newest else '（无有效 tag）'}"
    return out


# ---------------------------------------------------------------------------
# 发布说明草稿保存
# ---------------------------------------------------------------------------

_DRAFT_DIR = None


def set_draft_dir(p) -> None:
    """测试 / GUI 可覆盖草稿目录；传 None 恢复默认（历史文件同级的 drafts/）。"""
    global _DRAFT_DIR
    _DRAFT_DIR = Path(p) if p else None


def draft_dir() -> Path:
    """草稿保存目录：默认与发版历史文件同级（程序目录）下的 drafts/。"""
    if _DRAFT_DIR is not None:
        return Path(_DRAFT_DIR)
    return history_file().parent / "drafts"


def save_changelog_draft(project_texts, out_dir=None, filename=None) -> str:
    """把发布说明草稿保存为 Markdown 文件，返回保存路径（无内容返回 ""）。

    project_texts 可以是已拼好的整段字符串，也可以是 [(项目名, 草稿正文), ...]
    或若干草稿字符串；不覆盖旧草稿（同名时自动追加 _2、_3 …）。
    """
    if isinstance(project_texts, str):
        body = project_texts
    else:
        parts = []
        for item in project_texts or []:
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                name, txt = item[0], item[1]
                parts.append(f"### {name}\n\n{txt}")
            elif item:
                parts.append(str(item))
        body = "\n\n".join(parts)
    if not body.strip():
        return ""
    d = Path(out_dir) if out_dir else draft_dir()
    d.mkdir(parents=True, exist_ok=True)
    if not filename:
        filename = f"release_notes_{time.strftime('%Y%m%d_%H%M%S')}.md"
    path = d / filename
    if path.exists():
        stem, suf = path.stem, path.suffix
        i = 2
        while (d / f"{stem}_{i}{suf}").exists():
            i += 1
        path = d / f"{stem}_{i}{suf}"
    header = (f"# 发布说明草稿\n\n"
              f"生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n\n")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(header + body.rstrip() + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return str(path)
