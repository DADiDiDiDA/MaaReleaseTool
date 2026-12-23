# -*- coding: utf-8 -*-
"""
网络加速：复用「AutomateUpdater」的社区加速机制。

机制说明（来自更新器 core.py）：
  - 内置一组 GitHub 加速站前缀（gh-proxy.com / ghfast.top / ghproxy.net …）
  - 每日从 hubporg/ghproxy-next 同步社区维护的节点列表
  - 用法：加速地址 = 镜像前缀 + 原始 GitHub 地址
        例：https://gh-proxy.com/https://github.com/xxx/yyy/releases/download/...

⚠ 重要限制：
  这类加速站只代理「读取」（clone / fetch / 下载 release 产物 / raw 文件），
  **不支持 git push（写操作）**。所以本工具里：
    - 推送 commit、打 tag、push 仍走原始 GitHub 地址（直连/代理）
    - 加速仅用于读取类需求（拉节点列表、测速、将来下载产物）

本模块只做「测速 + 选最快镜像 + 拉社区节点」，不改动 git 配置。
"""

import json
import re
import socket
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

DEFAULT_MIRRORS = [
    "https://gh-proxy.com/",
    "https://ghfast.top/",
    "https://ghproxy.net/",
    "https://github.moeyy.xyz/",
    "https://ghproxy.cc/",
    "https://gh.llkk.cc/",
    "https://gh-proxy.net/",
    "https://hub.whtrys.space/",
    "https://gitproxy.click/",
    "https://gh.api.99988866.xyz/",
]

# 社区维护的 GitHub 加速节点列表（hubporg/ghproxy-next），与更新器一致
NODES_URL = ("https://raw.githubusercontent.com/hubporg/ghproxy-next/"
             "main/components/nodes.ts")

# 测速用的稳定小文件（MaaFramework 的 README）
PROBE_TARGET = "https://raw.githubusercontent.com/MaaXYZ/MaaFramework/main/README.md"


def normalize_mirror(url):
    """整理成 https://主机/路径/ 形式；非法返回空串。"""
    u = str(url or "").strip().replace(" ", "")
    if not u:
        return ""
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    m = re.match(r"^(https?)://([^/]+)(/.*)?$", u, re.I)
    if not m:
        return ""
    scheme, host, path = m.group(1).lower(), m.group(2), m.group(3) or "/"
    if not path.endswith("/"):
        path += "/"
    return f"{scheme}://{host}{path}"


def accelerate(mirror, url):
    """把原始 GitHub 地址套上镜像前缀。"""
    m = normalize_mirror(mirror)
    if not m:
        return url
    return m.rstrip("/") + "/" + str(url).lstrip("/")


def parse_nodes_ts(text):
    """从 nodes.ts 里提取所有 http(s) 地址。"""
    urls = re.findall(r'https?://[^\s"\'`,;)\]}]+', text or "")
    out = []
    seen = set()
    for u in urls:
        n = normalize_mirror(u)
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def _http_get(url, timeout=8, use_proxy=True):
    req = urllib.request.Request(url)
    req.add_header("User-Agent", "Mozilla/5.0 MaaReleaseTool")
    if not use_proxy:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    else:
        opener = urllib.request.build_opener()
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()


def fetch_community_nodes(url=NODES_URL, timeout=15, use_proxy=True):
    """拉取社区加速节点列表。返回 (节点列表, 错误信息)。"""
    try:
        raw = _http_get(url, timeout=timeout, use_proxy=use_proxy)
        text = raw.decode("utf-8", errors="ignore")
        nodes = parse_nodes_ts(text)
        return nodes, None
    except Exception as e:
        return [], str(e)


def probe_mirror(mirror, timeout=6, use_proxy=True):
    """测单个镜像：返回毫秒数，失败返回 None。

    仅 HTTP 200 不足以判定镜像可用：部分失效镜像会 302 回源站、或对任意路径
    返回站点的 HTML 首页 / 错误页（同样是 200）。这类「假快」节点若被排到第一，
    会给用户错误的速度结论。这里校验响应确实包含探测文件的特征内容。
    """
    import time
    target = accelerate(mirror, PROBE_TARGET)
    t0 = time.time()
    try:
        body = _http_get(target, timeout=timeout, use_proxy=use_proxy)
        # MaaFramework 的 README 必然包含其项目名；首页/404 页不含。
        if b"maaframework" not in body.lower():
            return None
        return int((time.time() - t0) * 1000)
    except Exception:
        return None


def probe_mirrors(mirrors, workers=10, timeout=6, use_proxy=True, log=None):
    """
    并发测速。返回按耗时升序的 [(毫秒, 镜像)]，只含有响应的。
    """
    uniq = []
    seen = set()
    for m in mirrors:
        n = normalize_mirror(m)
        if n and n not in seen:
            seen.add(n)
            uniq.append(n)

    def job(m):
        return (probe_mirror(m, timeout=timeout, use_proxy=use_proxy), m)

    ranked = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for ms, m in ex.map(job, uniq):
            if ms is not None:
                ranked.append((ms, m))
                if log:
                    log(f"   ✅ {ms:>5} ms  {m}")
            elif log:
                log(f"   ✖  无响应   {m}")
    ranked.sort(key=lambda x: x[0])
    return ranked


def all_candidates(extra=None):
    """内置镜像 + 额外节点，去重。"""
    base = list(DEFAULT_MIRRORS)
    for x in (extra or []):
        base.append(x)
    out, seen = [], set()
    for m in base:
        n = normalize_mirror(m)
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out
