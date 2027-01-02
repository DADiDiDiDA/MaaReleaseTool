# -*- coding: utf-8 -*-
"""2027-01-02 专项回归：必须管理员运行 + 错误处理完善。

运行：python verify_admin_20270102.py（仓库根目录）
"""
import atexit
import ctypes
import inspect
import os
import shutil
import sys
import tempfile
import threading
import types

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

TMP = tempfile.mkdtemp(prefix="maa_admin_")
atexit.register(lambda: shutil.rmtree(TMP, ignore_errors=True))

import diag
diag.log_dir = lambda: TMP
import maa_gui

PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL: %s %s" % (name, detail))


print("== 一、必须管理员运行 ==")
spec_src = open(os.path.join(SRC, "MaaReleaseTool.spec"), encoding="utf-8").read()
check("spec 启用 uac_admin=True", "uac_admin=True" in spec_src)
check("diag.is_admin 当前为管理员", diag.is_admin() is True)

orig_argv, orig_exe = list(sys.argv), sys.executable
has_frozen = hasattr(sys, "frozen")
orig_frozen = getattr(sys, "frozen", None)
try:
    sys.argv = ["main.py", "--selftest"]
    exe, params = diag.elevation_command()
    check("源码提权命令：python + main.py + 原参数",
          os.path.normcase(exe) == os.path.normcase(os.path.abspath(orig_exe))
          and "main.py" in params and "--selftest" in params, (exe, params))
    exe2, params2 = diag.elevation_command(["--x", "a b"])
    check("参数带空格正确加引号", '"a b"' in params2 and "--x" in params2, params2)
    sys.frozen = True
    sys.executable = r"C:\fake\MaaReleaseTool.exe"
    exe3, params3 = diag.elevation_command(["a"])
    check("打包版提权命令：exe + 原参数",
          exe3 == r"C:\fake\MaaReleaseTool.exe" and params3 == "a", (exe3, params3))
finally:
    sys.argv, sys.executable = orig_argv, orig_exe
    if has_frozen:
        sys.frozen = orig_frozen
    elif hasattr(sys, "frozen"):
        del sys.frozen

shell32 = ctypes.windll.shell32
orig_sew = shell32.ShellExecuteW
try:
    shell32.ShellExecuteW = lambda *a: 5
    ok, err = diag.relaunch_as_admin([])
    check("ShellExecuteW 返回 5 → 用户取消 UAC", ok is False and "取消" in err, (ok, err))
    shell32.ShellExecuteW = lambda *a: 42
    ok, err = diag.relaunch_as_admin([])
    check("ShellExecuteW 返回 >32 → 提权成功", ok is True and err == "", (ok, err))
finally:
    shell32.ShellExecuteW = orig_sew

orig_admin, orig_relaunch, orig_box = diag.is_admin, diag.relaunch_as_admin, maa_gui._show_error_box
boxes, relaunches = [], []
try:
    maa_gui._show_error_box = lambda text, title="": boxes.append(str(text))
    sys.argv = ["main.py"]
    check("已是管理员 → _ensure_admin 返回 None", maa_gui._ensure_admin() is None)

    diag.is_admin = lambda: False
    diag.relaunch_as_admin = lambda args=None: (relaunches.append(list(args or [])),
                                                (True, ""))[1]
    rc = maa_gui._ensure_admin()
    check("未提权 → 拉起管理员实例并退出（0）", rc == 0
          and relaunches and relaunches[-1] == [maa_gui.ELEVATE_RETRY_ARG],
          (rc, relaunches))

    sys.argv = ["main.py", maa_gui.ELEVATE_RETRY_ARG]
    relaunches.clear()
    rc = maa_gui._ensure_admin()
    check("二次仍未提权 → 退出码 5 且不再重启",
          rc == 5 and not relaunches and boxes and "管理员" in boxes[-1], (rc, boxes))
    check("防循环标记已从 argv 移除", maa_gui.ELEVATE_RETRY_ARG not in sys.argv, sys.argv)

    sys.argv = ["main.py"]
    diag.relaunch_as_admin = lambda args=None: (False, "用户取消了 UAC 提权")
    rc = maa_gui._ensure_admin()
    check("提权失败 → 退出码 5、弹窗含原因",
          rc == 5 and boxes and "自动请求管理员权限失败" in boxes[-1]
          and "用户取消了 UAC 提权" in boxes[-1], (rc, boxes[-1:]))
finally:
    diag.is_admin, diag.relaunch_as_admin = orig_admin, orig_relaunch
    maa_gui._show_error_box = orig_box
    sys.argv = orig_argv

rsrc = inspect.getsource(maa_gui.run)
check("run() 最前强制管理员提权",
      "_ensure_admin()" in rsrc
      and rsrc.find("_ensure_admin()") < rsrc.find("diag.install_crash_hook()"), rsrc[:260])
check("run() 安装线程 / unraisable 钩子", 'diag.install_thread_hooks("ui")' in rsrc)
gsrc = inspect.getsource(maa_gui.run_guarded)
check("run_guarded 兜底：写 crash.log + 弹窗 + 退出码 1",
      "write_crash_text" in gsrc and "_show_error_box" in gsrc and "SystemExit(1)" in gsrc)
main_src = open(os.path.join(SRC, "main.py"), encoding="utf-8").read()
check("入口 main.py 走 run_guarded", "maa_gui.run_guarded()" in main_src)

print("== 二、crash.log 与线程钩子 ==")
crash_p = os.path.join(TMP, "crash.log")


def crash_text():
    try:
        with open(crash_p, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


try:
    os.remove(crash_p)
except OSError:
    pass
diag.write_crash_text("MAA-HELLO", "boom-text", "ui")
check("write_crash_text 写 crash.log（含标签/组件）",
      "MAA-HELLO" in crash_text() and "boom-text" in crash_text() and "ui" in crash_text())

orig_te, orig_uh = threading.excepthook, sys.unraisablehook
try:
    if hasattr(sys, "_diag_thread_hooks"):
        del sys._diag_thread_hooks
    diag.install_thread_hooks("ui")
    check("install_thread_hooks 挂线程与 unraisable 钩子",
          threading.excepthook is not orig_te and sys.unraisablehook is not orig_uh)
    before = len(crash_text())
    try:
        threading.excepthook(types.SimpleNamespace(
            exc_type=ValueError, exc_value=ValueError("maa-thread-boom"),
            exc_traceback=None, thread=types.SimpleNamespace(name="MAA-T1")))
    except Exception:
        pass
    txt = crash_text()[before:]
    check("线程异常写 crash.log（含线程名）",
          "后台线程 MAA-T1 未捕获异常" in txt and "maa-thread-boom" in txt, txt[-200:])

    before = len(crash_text())
    try:
        sys.unraisablehook(types.SimpleNamespace(
            exc_type=RuntimeError, exc_value=RuntimeError("maa-del-boom"),
            exc_traceback=None, object=object()))
    except Exception:
        pass
    txt = crash_text()[before:]
    check("unraisable 异常写 crash.log",
          "unraisable 异常" in txt and "maa-del-boom" in txt, txt[-200:])
finally:
    threading.excepthook, sys.unraisablehook = orig_te, orig_uh

print("结果：%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
