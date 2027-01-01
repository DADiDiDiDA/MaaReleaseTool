# -*- coding: utf-8 -*-
"""一键回归冒烟：ruff + 文档一致性 + 关键纯逻辑 / 诊断包断言。

用法：``py -3.15 verify_smoke.py [--no-lint] [--no-docs]``
不启动界面、不写任何仓库（诊断包导出到临时目录）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "src")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if SRC not in sys.path:
    sys.path.insert(0, SRC)

ERRORS: list[str] = []


def check(name, fn):
    try:
        fn()
    except Exception as e:
        msg = "%s: %s: %s" % (name, type(e).__name__, e)
        ERRORS.append(msg)
        print("[FAIL] %s — %s" % (name, e))
    else:
        print("[ok] %s" % name)


def run_lint():
    r = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "src", "verify_smoke.py", "check_docs.py",
         "--select", "F,B,E9", "--output-format", "concise"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if "No module named ruff" in (r.stderr or ""):
        print("[skip] ruff 未安装，跳过静态检查")
        return
    if r.returncode != 0:
        raise AssertionError((r.stdout or r.stderr).strip()[:2000])


def run_docs():
    import check_docs
    issues = check_docs.collect_issues()
    if issues:
        raise AssertionError("; ".join(issues))


def smoke_no_version():
    import diag
    if diag.app_version() != "":
        raise AssertionError("本项目无版本号体系，diag.app_version() 应为空串")
    if not diag.default_export_path().endswith(".zip"):
        raise AssertionError("default_export_path 应以 .zip 结尾")


def smoke_calc_version():
    import maa_core as C
    if C.calc_version("1.2.3", 1) != "1.2.4":
        raise AssertionError("calc_version('1.2.3', 1) 异常")
    if C.calc_version("1.2.3", 2) != "1.2.5":
        raise AssertionError("calc_version('1.2.3', 2) 异常")
    if C.calc_version("0.9.0", 1) != "1.0.0":
        raise AssertionError("calc_version 默认 min_one=True 应夹到 1.0.0")
    if C.calc_version("0.9.0", 1, min_one=False) != "0.9.1":
        raise AssertionError("calc_version(min_one=False) 应递增为 0.9.1")
    if not (C._version_sort_key("1.2.10") > C._version_sort_key("1.2.9")):
        raise AssertionError("_version_sort_key 数值比较异常")


def smoke_json_relaxed():
    import maa_core as C
    if C.loads_relaxed('{"a": 1, // hi\n "b": [1,2,],}') != {"a": 1, "b": [1, 2]}:
        raise AssertionError("loads_relaxed 容忍注释 / 尾逗号失败")
    if "/*" in C.strip_json_comments('{"a":1 /* x */}'):
        raise AssertionError("strip_json_comments 未移除块注释")


def smoke_diag_redact():
    import diag
    if "secret" in diag.redact("https://api.github.com/?access_token=secret"):
        raise AssertionError("redact 未遮蔽 access_token")
    if "github_pat_" in diag.redact("github_pat_" + "A" * 25):
        raise AssertionError("redact 未遮蔽 github_pat_")
    masked = diag._mask_obj({"token": "t", "keep": 1})
    if masked["token"] != "***" or masked["keep"] != 1:
        raise AssertionError("_mask_obj 脱敏异常")


def smoke_diag_collect():
    import diag
    tmp = tempfile.mkdtemp(prefix="maa_diag_")
    try:
        out = diag.collect(os.path.join(tmp, "diag.zip"))
        with zipfile.ZipFile(out) as z:
            names = z.namelist()
            if "info.txt" not in names or "config_summary.json" not in names:
                raise AssertionError("诊断包缺少 info.txt / config_summary.json")
            info = z.read("info.txt").decode("utf-8")
            if diag.APP_NAME not in info:
                raise AssertionError("info.txt 缺少应用名")
            summary = z.read("config_summary.json").decode("utf-8")
            if "ghp_" in summary or "github_pat_" in summary:
                raise AssertionError("config_summary 出现明文令牌")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def smoke_init_first_release():
    import maa_core as C
    tmp = tempfile.mkdtemp(prefix="maa_init_")
    orig_remote_tags = C.remote_tags
    try:
        repo = os.path.join(tmp, "proj")
        os.makedirs(os.path.join(repo, "assets"))
        with open(os.path.join(repo, "assets", "interface.json"), "w", encoding="utf-8") as f:
            f.write('{\n    "name": "Etheria",\n    "version": "1.0.0"\n}\n')
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", repo, "config", "user.name", "t"], check=True)
        subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
        subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "init"], check=True)
        for t in ("v0.0.5", "v1.0.7"):
            subprocess.run(["git", "-C", repo, "tag", t], check=True)

        # 1) 远端无 tag → 清理本地遗留 tag，不改版本号
        C.remote_tags = lambda r, timeout=12, mode="auto": []
        info = C.init_first_release(repo)
        if not (info["ok"] and info["changed"] and len(info["cleaned_tags"]) == 2):
            raise AssertionError("远端无 tag 应清理本地遗留 tag：%s" % info)
        left = subprocess.run(["git", "-C", repo, "tag", "--list", "v*"],
                              capture_output=True, text=True).stdout.strip()
        if left:
            raise AssertionError("遗留 tag 未清干净：%r" % left)
        if C.read_version(repo) != "1.0.0":
            raise AssertionError("首次发版清理 tag 不应改版本号")

        # 2) 远端已有 v1.0.7，本地 1.0.0 落后 → 对齐版本号
        C.remote_tags = lambda r, timeout=12, mode="auto": ["v1.0.7"]
        info = C.init_first_release(repo)
        if not (info["ok"] and info["version_to"] == "1.0.7"
                and C.read_version(repo) == "1.0.7"):
            raise AssertionError("落后版本应对齐到 1.0.7：%s" % info)
        # 3) 已对齐 → 不重复改动
        info = C.init_first_release(repo)
        if not (info["ok"] and not info["changed"]):
            raise AssertionError("版本已对齐应无需处理：%s" % info)
        # 4) 远端查询失败 → 不改动
        C.remote_tags = lambda r, timeout=12, mode="auto": None
        info = C.init_first_release(repo)
        if info["ok"] or info["changed"]:
            raise AssertionError("远端查询失败不应改动：%s" % info)
        # 5) dry 预演：只报告不删 tag
        C.remote_tags = lambda r, timeout=12, mode="auto": []
        subprocess.run(["git", "-C", repo, "tag", "v2.0.0"], check=True)
        info = C.init_first_release(repo, dry=True)
        if not (info["changed"] and info["cleaned_tags"] == ["v2.0.0"]):
            raise AssertionError("dry 预演应报告待清理 tag：%s" % info)
        if not subprocess.run(["git", "-C", repo, "tag", "--list", "v2.0.0"],
                              capture_output=True, text=True).stdout.strip():
            raise AssertionError("dry 模式不应真正删 tag")
    finally:
        C.remote_tags = orig_remote_tags
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    args = set(sys.argv[1:])
    print("== maa 发布器 一键回归冒烟 ==")
    if "--no-docs" not in args:
        check("文档一致性", run_docs)
    if "--no-lint" not in args:
        check("ruff (F,B,E9)", run_lint)
    check("无版本号体系约定", smoke_no_version)
    check("版本号推算", smoke_calc_version)
    check("JSONC 宽松解析", smoke_json_relaxed)
    check("诊断脱敏", smoke_diag_redact)
    check("诊断包导出", smoke_diag_collect)
    check("初始化首次发版", smoke_init_first_release)
    if ERRORS:
        print("\n结果：%d 项失败" % len(ERRORS))
        return 1
    print("\n结果：全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
