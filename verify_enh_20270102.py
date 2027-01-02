# -*- coding: utf-8 -*-
"""2027-01-02 专项回归（增强轮二）：crash.log 启动提示。

- `diag.crash_recent()`：无文件 / 过期 / 空文件 → 空串；新鲜异常 → 摘要含标题行与路径；
  超长行截断；
- `run()` 启动后延迟检测异常记录并写入运行日志（源断言）。

运行：python verify_enh_20270102.py（仓库根目录）
"""
import atexit
import inspect
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

TMP = tempfile.mkdtemp(prefix="maa_enh_")
atexit.register(lambda: shutil.rmtree(TMP, ignore_errors=True))

import diag
diag.log_dir = lambda: TMP

PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL: %s %s" % (name, detail))


# ============================================================
print("== 一、diag.crash_recent ==")
cpath = os.path.join(TMP, "crash.log")
check("无 crash.log → 空串", diag.crash_recent() == "")


def write_crash(body):
    with open(cpath, "w", encoding="utf-8") as f:
        f.write(body)


# 过期（25h 前）→ 空串
write_crash("\n===== 2026-12-31 00:00:00 · ui =====\nValueError: old\n")
old = time.time() - 25 * 3600
os.utime(cpath, (old, old))
check("过期异常 → 空串", diag.crash_recent() == "")

# 新鲜空文件 → 空串
write_crash("")
check("空 crash.log → 空串", diag.crash_recent() == "")

# 新鲜异常 → 摘要（含脱敏后的标题行）
now = time.time()
write_crash("\n===== 2027-01-02 09:00 · ui · 启动或运行失败 =====\nRuntimeError: maa-boom-ZZ\n")
os.utime(cpath, (now, now))
s = diag.crash_recent()
check("新鲜异常 → 非空且含最后错误", bool(s) and "maa-boom-ZZ" in s, s)
check("摘要含路径", "crash.log" in s, s)

# 超长行截断
write_crash("\n===== t =====\n" + "M" * 500 + "\n")
os.utime(cpath, (now, now))
s2 = diag.crash_recent()
check("超长行截断", len(s2) < 400 and "…" in s2, str(len(s2)))

# ============================================================
print("== 二、启动提示接线 ==")
runsrc = inspect.getsource(__import__("maa_gui").run)
check("run() 启动后检测异常记录", "_startup_crash_hint" in runsrc
      and "crash_recent" in runsrc)
check("提示写进运行日志（w.log）", "w.log(" in runsrc)
check("延迟 2.5 秒触发", "QTimer.singleShot(2500" in runsrc)

# ============================================================
print("")
print("PASS=%d FAIL=%d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
