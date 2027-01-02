# -*- coding: utf-8 -*-
"""
Maa 批量发布工具 - PySide6 亚克力界面

特性：
  - 无边框 + 半透明 + 毛玻璃背景（复用 AutomateUpdater 的 backdrop/theme）
  - 暗色 / 亮色一键切换
  - 选择目标文件夹、排除子文件夹、可调扫描深度
  - 后台线程执行，日志实时回传

布局：
  自绘标题栏（拖动 / 最小化 / 最大化 / 关闭 / 明暗切换）
  配置区（根目录、深度、排除、Token、网络、镜像测速）
  左：项目列表（多选）  右：操作按钮
  底：日志 + 进度
"""

import datetime
import json
import os
import re
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction, QActionGroup, QBrush, QColor, QFont, QFontMetricsF, QGuiApplication, QIcon,
    QPainter, QPainterPath, QPen,
)
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox, QSplitter,
    QStackedWidget, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget,
)

import diag
import maa_core as C
import netaccel as N
import secure_store as SS
from backdrop import BACKDROP
from theme import THEME, build_qss, qc, rgba, system_is_dark

DEFAULT_ROOT = r"D:\Automate\Git-Maawork"
WINDOW_TITLE = "Maa 批量发布工具"
TITLE_H = 46

# 配置文件：跟随 exe / 源码上一级目录，便于携带与修改
APP_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
CONFIG_FILE = APP_DIR / "config.json"

# 运行日志：同级 logs/ 目录，按天一个文件，只保留最近 7 天
LOG_DIR = APP_DIR / "logs"
LOG_RETENTION_DAYS = 7
_log_cleaned_date = ""   # 已执行过清理的日期（每天只清一次，避免反复扫目录）


def cleanup_old_logs():
    """删除修改时间超过 LOG_RETENTION_DAYS 天的日志文件，磁盘只保留最近 7 天。"""
    if not LOG_DIR.is_dir():
        return
    cutoff = time.time() - LOG_RETENTION_DAYS * 86400
    try:
        for f in LOG_DIR.glob("*.log"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass
    except OSError:
        pass


def append_log_file(msg: str):
    """把一条日志追加进今天的日志文件（logs/YYYY-MM-DD.log）。

    每天首次写入时顺带清理过期日志；任何磁盘异常都不影响界面（只忽略）。
    """
    global _log_cleaned_date
    try:
        today = datetime.date.today().isoformat()
        if _log_cleaned_date != today:
            cleanup_old_logs()
            _log_cleaned_date = today
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        path = LOG_DIR / f"{today}.log"
        with path.open("a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now():%H:%M:%S}] {msg}\n")
    except OSError:
        pass

# 图标：打包后由 PyInstaller 解压到 _MEIPASS；源码运行时与 maa_gui.py 同目录
_BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
ICON_FILE = _BUNDLE_DIR / "app.ico"


def app_icon():
    """返回程序图标；文件缺失时返回空图标（不阻塞启动）。"""
    return QIcon(str(ICON_FILE)) if ICON_FILE.exists() else QIcon()


# ---------------------------------------------------------------- 单实例
# 两个窗口同时运行会各自写 config.json（后写覆盖先写），还可能同时操作同一个
# 仓库造成 git 锁冲突。这里用 Windows 命名互斥体限制为单实例，并把已有窗口切回前台。
_single_instance_handle = None


def _instance_mutex_name():
    """按程序所在目录生成互斥体名：同一份程序只允许一个实例，
    不同目录下的两份副本互不影响（各自写自己的 config.json）。"""
    import hashlib
    h = hashlib.sha1(str(APP_DIR).lower().encode("utf-8")).hexdigest()[:10]
    return f"Local\\MaaReleaseTool_{h}"


def acquire_single_instance():
    """'primary'=本进程唯一实例；'activated'=已切回旧窗口；'blocked'=有实例但没找到窗口。"""
    global _single_instance_handle
    if os.name != "nt":
        return "primary"          # 非 Windows 不做限制
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        # Win32 成功调用不保证清除 last error：若此前某 API 恰好残留 183，
        # 首次启动会被误判成「已有实例」而错误退出。调用前先清零。
        ctypes.set_last_error(0)
        _single_instance_handle = k32.CreateMutexW(None, False, _instance_mutex_name())
        # 句柄一直持有到进程结束，互斥体随之释放（不会像 QLocalServer 那样留残留）
        if ctypes.get_last_error() != 183:      # ERROR_ALREADY_EXISTS
            return "primary"
    except Exception:
        return "primary"          # 检测失败时不要阻塞正常使用

    # 已有实例：把它的窗口切到前台。首个实例可能还在初始化，稍等重试。
    try:
        import ctypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        # 单文件 exe 首次启动要解压 2–3 秒，窗口出现得比较晚，这里等够 8 秒
        for _ in range(50):
            hwnd = u32.FindWindowW(None, WINDOW_TITLE)
            if hwnd:
                if u32.IsIconic(hwnd):
                    u32.ShowWindow(hwnd, 9)       # SW_RESTORE
                u32.BringWindowToTop(hwnd)
                u32.SetForegroundWindow(hwnd)
                return "activated"
            time.sleep(0.16)
    except Exception:
        pass
    return "blocked"


# ---------------------------------------------------------------- 信号桥
class Bridge(QObject):
    log = Signal(str)
    done = Signal()
    refresh = Signal(list)   # list[(display, path)]
    preview = Signal(str)    # 结果预览文本
    preflight = Signal(str)  # 预检清单 HTML（失败项红字）
    release_failed = Signal(list)   # 本轮发版失败的项目路径


# ---------------------------------------------------------------- 自定义部件
def _is_checked(v):
    """把 CheckState 枚举 / int 统一成 bool（PySide6 里 data() 可能返回 int）。"""
    val = v.value if hasattr(v, "value") else int(v or 0)
    return val == Qt.CheckState.Checked.value


def make_btn(text, obj="", width=None, tip=""):
    b = QPushButton(text)
    if obj:
        b.setObjectName(obj)
    if width:
        b.setMinimumWidth(width)
    if tip:
        b.setToolTip(tip)
    return b


class WinBtn(QPushButton):
    """自绘窗口按钮（最小化 / 最大化 / 还原 / 关闭 / 明暗）。

    复用 AutomateUpdater 的方案：不用文字/图标字体，直接 paintEvent 画线，
    避免不同系统上字形错位或显示成方块；固定尺寸，杜绝最大化时被拉伸。
    """

    def __init__(self, kind, tip, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.setToolTip(tip)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(40, 30)
        self.setFlat(True)
        self.setFocusPolicy(Qt.NoFocus)
        self._hover = False

    def set_kind(self, kind):
        if kind != self.kind:
            self.kind = kind
            self.update()

    def enterEvent(self, e):
        self._hover = True
        self.update()

    def leaveEvent(self, e):
        self._hover = False
        self.update()

    def paintEvent(self, e):
        p = THEME.p
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(r, 6, 6)
        if self._hover:
            if self.kind == "close":
                painter.fillPath(path, qc(p.danger, 0.92))
            else:
                painter.fillPath(path, qc("#FFFFFF" if p.dark else "#000000", 0.10))
        col = QColor("#FFFFFF") if (self._hover and self.kind == "close") else QColor(
            p.text if self._hover else p.text_dim)
        pen = QPen(col, 1.15)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        cx, cy = r.center().x(), r.center().y()
        s = 4.2
        if self.kind == "min":
            painter.drawLine(QPointF(cx - s, cy + 0.6), QPointF(cx + s, cy + 0.6))
        elif self.kind == "max":
            painter.drawRect(QRectF(cx - s, cy - s, s * 2, s * 2))
        elif self.kind == "restore":
            painter.drawRect(QRectF(cx - s + 1.8, cy - s - 0.8, s * 2 - 1.8, s * 2 - 1.8))
            painter.drawRect(QRectF(cx - s - 0.8, cy - s + 1.8, s * 2 - 1.8, s * 2 - 1.8))
        elif self.kind == "close":
            painter.drawLine(QPointF(cx - s, cy - s), QPointF(cx + s, cy + s))
            painter.drawLine(QPointF(cx + s, cy - s), QPointF(cx - s, cy + s))
        elif self.kind == "theme":
            # 半明半暗圆：左半填充、右半描边，表示明暗切换
            rr = QRectF(cx - s - 0.6, cy - s - 0.6, (s + 0.6) * 2, (s + 0.6) * 2)
            painter.drawEllipse(rr)
            painter.setBrush(QBrush(col))
            painter.drawPie(rr, 90 * 16, 180 * 16)
            painter.setBrush(Qt.NoBrush)
        painter.end()


class TitleBar(QWidget):
    """自绘标题栏。"""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setFixedHeight(TITLE_H)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 0, 8, 0)
        lay.setSpacing(4)

        self.ico = QLabel()
        self.ico.setObjectName("titleIcon")
        self.ico.setFixedSize(20, 20)
        self.ico.setPixmap(app_icon().pixmap(20, 20))
        self.ico.setScaledContents(True)
        lay.addWidget(self.ico)
        lay.addSpacing(2)

        title = QLabel(WINDOW_TITLE)
        title.setStyleSheet("font-size:15px;font-weight:600;")
        lay.addWidget(title)
        lay.addStretch(1)

        self.btn_theme = WinBtn("theme", "切换明暗（跟随系统 / 浅色 / 深色）", win)
        self.btn_theme.clicked.connect(self.win.toggle_theme)
        lay.addWidget(self.btn_theme)

        self.btn_min = WinBtn("min", "最小化", win)
        self.btn_min.clicked.connect(self.win.showMinimized)
        lay.addWidget(self.btn_min)

        self.btn_max = WinBtn("max", "最大化 / 还原", win)
        self.btn_max.clicked.connect(self.win.toggle_max)
        lay.addWidget(self.btn_max)

        self.btn_close = WinBtn("close", "关闭", win)
        self.btn_close.clicked.connect(self.win.close)
        lay.addWidget(self.btn_close)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.win.begin_drag(e.globalPosition().toPoint())

    def mouseMoveEvent(self, e):
        self.win.do_drag(e.globalPosition().toPoint())

    def mouseReleaseEvent(self, e):
        self.win.end_drag()

    def mouseDoubleClickEvent(self, e):
        self.win.toggle_max()


# ---------------------------------------------------------------- 项目行绘制
class ProjectItemDelegate(QStyledItemDelegate):
    """项目列表行：左侧圆角勾选框（选中打勾）+ 名称 + 版本 + 状态分色。"""

    ROW_H = 34

    def __init__(self, parent=None):
        super().__init__(parent)
        self._press_ts = 0.0          # 最近一次 press 的时间（用于区分真实双击与合成双击）
        self._press_key = None

    def sizeHint(self, option, index):
        s = super().sizeHint(option, index)
        s.setHeight(self.ROW_H)
        return s

    def paint(self, painter, option, index):
        p = THEME.p
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(option.rect).adjusted(3, 2, -3, -2)

        # hover 底色（选中用勾选框表达，不再整行铺蓝）
        if option.state & QStyle.State_MouseOver:
            painter.setPen(Qt.NoPen)
            painter.setBrush(qc(p.text, 0.06))
            painter.drawRoundedRect(rect, 7, 7)

        # 勾选框
        bs = 17.0
        box = QRectF(rect.left() + 9, rect.center().y() - bs / 2, bs, bs)
        checked = _is_checked(index.data(Qt.CheckStateRole))
        if checked:
            painter.setPen(Qt.NoPen)
            painter.setBrush(qc(p.accent))
            painter.drawRoundedRect(box, 4.5, 4.5)
            pen = QPen(QColor(p.accent_on), 2.0)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            x, y = box.left(), box.top()
            painter.drawPolyline([
                QPointF(x + 3.7, y + 8.6),
                QPointF(x + 6.9, y + 11.7),
                QPointF(x + 13.4, y + 4.9),
            ])
        else:
            painter.setPen(QPen(qc(p.border, 0.42 if p.dark else 0.28), 1.3))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(box, 4.5, 4.5)

        # 文字：名称 | 本地版本 | 云端状态 | 改动/待推状态
        tx = box.right() + 10
        tr = QRectF(tx, rect.top(), rect.right() - tx - 6, rect.height())
        name = index.data(Qt.UserRole + 1) or ""
        ver = index.data(Qt.UserRole + 2) or ""
        flags = index.data(Qt.UserRole + 3) or ""
        cloud_txt = index.data(Qt.UserRole + 4) or ""
        cloud_kind = index.data(Qt.UserRole + 5) or ""

        f = QFont()
        f.setFamilies(["Segoe UI Variable Text", "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"])
        f.setPixelSize(13)
        f.setWeight(QFont.Weight.Medium)
        painter.setFont(f)
        fm = QFontMetricsF(f)
        fc = QFont(f)
        fc.setPixelSize(12)
        fcm = QFontMetricsF(fc)

        ver_txt = f"v{ver}" if ver else ""
        ver_w = fm.horizontalAdvance(ver_txt) if ver_txt else 0.0
        # 状态列：有改动/待推显示文字；干净项目显示淡色 ✓（云端状态自带 ✓ 时可省略）
        status_txt = flags if flags else "✓"
        status_nat_w = fm.horizontalAdvance(status_txt)
        gap = 7.0
        name_nat = fm.horizontalAdvance(name) if name else 0.0

        def _layout(show_status):
            """从右往左排：状态 → 云端 → 版本 → 项目名；空间不够先压云端，再截项目名。

            窄窗口（最小 980）下项目列文字可用宽度约 210px：优先保证项目名与版本号
            完整，云端状态只在放得下（≥ 44px）时显示，实在不够就整段隐藏。
            """
            sw = status_nat_w if show_status else 0.0
            x = tr.right()
            if show_status:
                x -= sw + gap
            cloud_disp = ""
            cloud_w = 0.0
            cloud_left = x
            if cloud_txt:
                name_need = min(name_nat, max(56.0, tr.width() * 0.42))
                avail = (x - tr.left()) - (gap if name else 0.0) - name_need
                cap = min(max(48.0, tr.width() * 0.42), avail)
                if cap >= 44.0:
                    cloud_disp = fcm.elidedText(cloud_txt, Qt.ElideRight, cap)
                    cloud_w = fcm.horizontalAdvance(cloud_disp) if cloud_disp else 0.0
                    if cloud_w <= 0.0:
                        cloud_disp = ""
                if cloud_disp:
                    cloud_left = x - cloud_w
                    x = cloud_left - gap
            ver_left = x - ver_w
            if ver_txt:
                x = ver_left - gap
            name_w = max(24.0, min(x - tr.left(), tr.width()))
            return {
                "show_status": show_status,
                "status_w": sw,
                "cloud_disp": cloud_disp,
                "cloud_w": cloud_w,
                "cloud_left": cloud_left,
                "ver_left": ver_left,
                "name_w": name_w,
                "name_disp": fm.elidedText(name, Qt.ElideRight, name_w),
            }

        # 干净项目的云端状态本身以 ✓ 结尾，右侧再画一个 ✓ 属于重复占位：
        # 优先按「不画独立 ✓」排版，云端状态放不下时再回退为画 ✓。
        if cloud_txt and not flags:
            lay = _layout(False)
            if not lay["cloud_disp"]:
                lay = _layout(True)
        else:
            lay = _layout(True)
        show_status = lay["show_status"]
        status_w = lay["status_w"]
        cloud_disp = lay["cloud_disp"]
        cloud_w = lay["cloud_w"]
        cloud_left = lay["cloud_left"]
        ver_left = lay["ver_left"]
        name_w = lay["name_w"]
        name_disp = lay["name_disp"]

        painter.save()
        painter.setClipRect(QRectF(tr.left(), tr.top(), name_w, tr.height()))
        painter.setPen(QColor(p.text))
        painter.drawText(QRectF(tr.left(), tr.top(), name_w, tr.height()),
                         int(Qt.AlignVCenter | Qt.AlignLeft), name_disp)
        painter.restore()
        if ver_txt:
            painter.setPen(QColor(p.text_muted))
            painter.drawText(QRectF(ver_left, tr.top(), ver_w + 2, tr.height()),
                             int(Qt.AlignVCenter | Qt.AlignLeft), ver_txt)
        if cloud_disp:
            # 状态值必须与 maa_core.cloud_version_status() 的 state 一致：
            # same=云端一致（带 ✓，成功色）；newer/missing=需关注；error/invalid=异常。
            # 旧代码写成 ("ok",)，core 从不返回 ok，导致「一致」永远显示灰色。
            if cloud_kind in ("same", "ok"):
                c_color = p.success
            elif cloud_kind in ("newer", "missing", "pending"):
                c_color = p.warning
            elif cloud_kind in ("error", "invalid"):
                c_color = p.danger
            else:
                c_color = p.text_muted
            painter.setFont(fc)
            painter.setPen(QColor(c_color))
            painter.drawText(QRectF(cloud_left, tr.top(), cloud_w + 2, tr.height()),
                             int(Qt.AlignVCenter | Qt.AlignLeft), cloud_disp)
            painter.setFont(f)
        if show_status:
            if flags:
                # 改动 / 待推都是「仍需处理」的状态，统一用警告色；
                # 旧实现只认「改动」，纯「待推N」落进 else 显示成功色，语义相反。
                color = p.warning if ("改动" in flags or "待推" in flags) else p.success
            else:
                color = p.text_muted
            painter.setPen(QColor(color))
            painter.drawText(QRectF(tr.right() - status_w, tr.top(), status_w + 2, tr.height()),
                             int(Qt.AlignVCenter | Qt.AlignRight), status_txt)
        painter.restore()

    @staticmethod
    def _toggle(model, index):
        cur = index.data(Qt.CheckStateRole)
        model.setData(index,
                      Qt.CheckState.Unchecked.value if _is_checked(cur) else Qt.CheckState.Checked.value,
                      Qt.CheckStateRole)

    def editorEvent(self, event, model, option, index):
        key = (index.row(), index.column())
        # 按下即切换（Windows 上双击的第二次按下是 DblClick，不会再发 Press，因此不会双切换）
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self._toggle(model, index)
            self._press_ts = time.monotonic()
            self._press_key = key
            return True
        if event.type() == QEvent.MouseButtonDblClick:
            # 真实双击：首个 Press 已经切换过 -> 吞掉；合成双击（无 Press）则按一次点击处理
            if self._press_key == key and (time.monotonic() - self._press_ts) < 0.8:
                return True
            self._toggle(model, index)
            return True
        if event.type() == QEvent.MouseButtonRelease:
            return True
        return super().editorEvent(event, model, option, index)


# ---------------------------------------------------------------- 预览框
class PreviewEdit(QPlainTextEdit):
    """只读预览框：内容为空时显示居中的富文本空状态。

    不用 Qt 自带的 placeholderText —— 它只能用控件自身字体，等宽正体在小字号下偏细。
    这里用 QLabel 覆盖层，可独立控制字号/字重/行距，观感更清晰。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("preview")
        self.setReadOnly(True)
        self._hint = QLabel(self.viewport())
        self._hint.setObjectName("previewHint")
        self._hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._hint.setAlignment(Qt.AlignCenter)
        self._hint.setWordWrap(True)
        self._hint.setTextFormat(Qt.RichText)
        self._hint.hide()
        self.textChanged.connect(self._sync_hint)
        self.set_hint_theme()

    def set_hint_theme(self):
        p = THEME.p
        self._hint.setStyleSheet(
            f"QLabel#previewHint {{ background: transparent; color: {p.text_dim}; }}")
        self._hint.setText(
            '<div style="text-align:center;">'
            f'<div style="font-size:15px;font-weight:600;color:{p.text};margin-bottom:7px;">结果预览</div>'
            f'<div style="font-size:13px;font-weight:500;line-height:1.75;color:{p.text_dim};">'
            '点击右侧「生成结果预览」<br/>'
            '这里会列出将要提交 / 发版 / 改动的全部内容<br/>'
            f'<span style="color:{p.text_muted};">只读，不会修改任何文件</span>'
            '</div></div>'
        )
        self._sync_hint()

    def _sync_hint(self):
        if self.document().isEmpty():
            self._place_hint()
            self._hint.show()
            self._hint.raise_()
        else:
            self._hint.hide()

    def _place_hint(self):
        vp = self.viewport()
        # 宽度跟随视口，极窄（拖动分隔条）时也不会溢出
        w = max(60, vp.width() - 32)
        self._hint.setFixedWidth(min(w, max(60, vp.width() - 8)))
        self._hint.adjustSize()
        self._hint.move(max(0, (vp.width() - self._hint.width()) // 2),
                        max(0, (vp.height() - self._hint.height()) // 2))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_hint()


# ---------------------------------------------------------------- 主窗口
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        ic = app_icon()
        if not ic.isNull():
            self.setWindowIcon(ic)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window | Qt.WindowMinMaxButtonsHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        # 默认尺寸按屏幕可用区域自适应（上限 1440×960，且不低于最小尺寸；
        # 小屏/缩放下夹到可用区域，避免初始就超出屏幕）
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            av = screen.availableGeometry()
            w = min(1440, max(980, av.width() - 100))
            h = min(960, max(620, av.height() - 60))
            self.resize(w, h)
        else:
            self.resize(1440, 960)
        self.setMinimumSize(980, 620)

        self.config = self._load_config()
        THEME.set_system_dark(system_is_dark())
        THEME.set_mode(self.config.get("theme_mode", "dark"))
        THEME.set_blur(True)

        self.bridge = Bridge()
        self.bridge.log.connect(self._on_log)
        self.bridge.done.connect(self._on_done)
        self.bridge.refresh.connect(self._on_refresh)
        self.bridge.preview.connect(self._on_preview)
        self.bridge.preflight.connect(self._on_preflight)
        self.bridge.release_failed.connect(self._on_release_failed)

        self.projects = []
        self.running = False
        self._release_failed = []   # 上次批量发版失败的项目路径（供「重试失败项」）
        self._bg = None
        self._drag_pos = None
        self._bg_timer = QTimer(self)
        self._bg_timer.setSingleShot(True)
        self._bg_timer.timeout.connect(self._rebuild_backdrop)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._save_config)
        self._geo_timer = QTimer(self)      # 窗口移动/缩放后延迟保存几何
        self._geo_timer.setSingleShot(True)
        self._geo_timer.timeout.connect(self._schedule_save)
        self.action_buttons = []
        self._preserve_selection = set()
        self._select_all_pending = True   # 首次扫描 / 换目录后默认全选
        self._scan_sig = None
        self._refresh_pending = False     # 扫描期间点了刷新 -> 完成后补跑
        self._start_maximized = False
        self._right_panel_w = 300      # 右侧操作区宽度：宽窗口 300，窄窗口收窄把空间让给列表/输出

        self._build_ui()
        self._loading = True          # 载入配置期间不回写，避免启动就重写一遍文件
        self._apply_config()
        self._loading = False
        self.apply_theme()
        if getattr(self, "_token_migrate", False):
            # 旧配置是明文 Token：立即重写为密文，把明文从磁盘清掉
            self._save_config()
            self._token_migrate = False
            self.log("🔐 已将 Token 从明文迁移为系统加密存储")
        self._init_theme_watch()
        QTimer.singleShot(60, self.refresh_projects)

    # ------------------------------------------------------------ 标题栏拖动
    def begin_drag(self, gp):
        if not self.isMaximized():
            self._drag_pos = gp - self.frameGeometry().topLeft()

    def do_drag(self, gp):
        if self._drag_pos is not None and not self.isMaximized():
            self.move(gp - self._drag_pos)

    def end_drag(self):
        self._drag_pos = None

    def toggle_max(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        self.titlebar.btn_max.set_kind("restore" if self.isMaximized() else "max")
        QTimer.singleShot(50, self._rebuild_backdrop)

    def changeEvent(self, e):
        # 双击标题栏 / 系统菜单触发的最大化，也要同步按钮图标
        super().changeEvent(e)
        if e.type() == QEvent.WindowStateChange and hasattr(self, "titlebar"):
            self.titlebar.btn_max.set_kind("restore" if self.isMaximized() else "max")
            # 最大化/还原状态本身也是配置，及时落盘（无需等关闭）
            self._schedule_save()

    def set_theme_mode(self, mode: str):
        """设置明暗模式：auto（跟随系统）/ light / dark。"""
        THEME.set_system_dark(system_is_dark())
        THEME.set_mode(mode)
        self.apply_theme()
        self._schedule_save()

    def _init_theme_watch(self):
        """「跟随系统」时监听系统明暗变化：优先 Qt 信号，另加 4 秒轮询兜底。"""
        self._theme_timer = QTimer(self)
        self._theme_timer.setInterval(4000)
        self._theme_timer.timeout.connect(self._poll_system_theme)
        self._theme_timer.start()
        try:
            sh = QGuiApplication.styleHints()
            sig = getattr(sh, "colorSchemeChanged", None)
            if sig is not None:
                sig.connect(lambda *_: self._poll_system_theme())
        except Exception:
            pass

    def _poll_system_theme(self):
        if THEME.mode != "auto":
            return
        dark = system_is_dark()
        if dark != THEME.system_dark:
            THEME.set_system_dark(dark)
            self.apply_theme()

    def _build_theme_menu(self) -> QMenu:
        """明暗模式菜单：跟随系统 / 浅色 / 深色（勾选当前项）。"""
        menu = QMenu(self)
        group = QActionGroup(menu)
        group.setExclusive(True)
        for mode, label in (("auto", "跟随系统"), ("light", "浅色"), ("dark", "深色")):
            act = QAction(label, menu)
            act.setCheckable(True)
            act.setChecked(THEME.mode == mode)
            act.triggered.connect(lambda _checked=False, md=mode: self.set_theme_mode(md))
            group.addAction(act)
            menu.addAction(act)
        return menu

    def toggle_theme(self):
        """点标题栏明暗按钮：弹出模式菜单（跟随系统 / 浅色 / 深色）。"""
        tb = getattr(self, "titlebar", None)
        btn = getattr(tb, "btn_theme", None) if tb is not None else None
        if btn is None:
            self.set_theme_mode("light" if THEME.is_dark else "dark")
            return
        self._build_theme_menu().exec(btn.mapToGlobal(QPoint(0, btn.height() + 4)))

    # ------------------------------------------------------------ 配置持久化
    @staticmethod
    def _load_config():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            # 首次运行 / 文件损坏 / 无权限：都退回默认值，不影响启动
            return {}

    def _apply_config(self):
        c = self.config
        self.ed_root.setText(str(c.get("root") or DEFAULT_ROOT))
        try:
            depth = int(c.get("depth", 3))
        except (TypeError, ValueError):
            depth = 3
        self.sp_depth.setValue(min(6, max(1, depth)))
        self.ed_exclude.setText(str(c.get("exclude") or ""))

        # Token 只以 DPAPI 密文（token_enc）落盘；兼容旧配置的明文 token，
        # 读到后立即标记迁移，启动完成后马上重写成密文，把明文从磁盘抹掉。
        tok, migrated, undecryptable = "", False, False
        enc = c.get("token_enc")
        if isinstance(enc, str) and enc:
            tok = SS.unprotect(enc) or ""
            undecryptable = not tok
            # 同时残留明文键时也要迁移，否则明文会一直留在磁盘上
            migrated = bool(c.get("token"))
        elif c.get("token"):
            tok = str(c["token"])
            migrated = True
        self.ed_token.setText(tok)
        self._token_migrate = migrated
        if undecryptable:
            self.log("⚠ 保存的 Token 无法解密（可能换了用户或电脑），请重新填写。")

        idx = self.cb_net.findText(str(c.get("net") or "自动"))
        self.cb_net.setCurrentIndex(max(0, idx))
        self.ck_min_one.setChecked(bool(c.get("min_one", True)))
        self.ck_preview_release.setChecked(bool(c.get("preview_release", False)))
        self._start_maximized = bool(c.get("maximized", False))
        geo = c.get("geometry")
        if geo and len(geo) == 4:
            self._apply_geometry(geo)
        else:
            self._center_on_screen()

    def _center_on_screen(self):
        """首次启动（还没保存过窗口位置）时居中，避免贴在屏幕左上角。"""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        av = screen.availableGeometry()
        self.move(av.left() + max(0, (av.width() - self.width()) // 2),
                  av.top() + max(0, (av.height() - self.height()) // 2))

    def _apply_geometry(self, geo):
        """恢复窗口几何，并夹到当前屏幕可用区域（换分辨率/拔外接屏也不会跑到屏幕外）。"""
        try:
            x, y, w, h = (int(v) for v in geo)
        except Exception:
            return
        screen = QGuiApplication.screenAt(QPoint(x + w // 2, y + h // 2)) or QGuiApplication.primaryScreen()
        if screen is None:
            self.setGeometry(x, y, w, h)
            return
        av = screen.availableGeometry()
        # 尺寸接近/达到可用区域 -> 视为上次是全屏，按最大化恢复，避免「满屏但不是最大化」的假最大化
        if w >= av.width() - 8 and h >= av.height() - 8:
            self._start_maximized = True
        w = max(640, min(w, av.width()))
        h = max(420, min(h, av.height()))
        # 窗口完全在屏幕外 -> 居中
        if not (x + w > av.left() and x < av.right() and y + h > av.top() and y < av.bottom()):
            x = av.left() + (av.width() - w) // 2
            y = av.top() + (av.height() - h) // 2
        x = max(av.left(), min(x, av.right() - w))
        y = max(av.top(), min(y, av.bottom() - h))
        self.setGeometry(x, y, w, h)

    def _schedule_save(self):
        if getattr(self, "_loading", False):
            return
        self._save_timer.start(500)

    def _save_config(self):
        try:
            # 最大化时保存「还原后的正常几何」，并单独记录最大化状态，
            # 否则下次启动会变成一个尺寸巨大但不是最大化的窗口（圆角/背景/布局都会错位）。
            # 窗口尚未 show（启动期迁移重写）时 isMaximized() 恒为 False，
            # 不能据此写 False，否则会把「上次全屏退出」的记忆覆盖掉。
            if self.isVisible():
                if self.isMaximized():
                    g, maximized = self.normalGeometry(), True
                else:
                    g, maximized = self.geometry(), False
            else:
                # 几何已在 _apply_config 中恢复为上次值；最大化标志沿用启动时的记录
                g = self.geometry()
                maximized = bool(getattr(self, "_start_maximized", False))
            data = {
                "root": self.ed_root.text(),
                "depth": self.sp_depth.value(),
                "exclude": self.ed_exclude.text(),
                "net": self.cb_net.currentText(),
                "min_one": self.ck_min_one.isChecked(),
                "preview_release": self.ck_preview_release.isChecked(),
                "theme_mode": THEME.mode,
                "geometry": [g.x(), g.y(), g.width(), g.height()],
                "maximized": maximized,
            }
            # Token 一律加密后再保存；加密不可用时宁可不存，也不写明文
            tok = self.ed_token.text()
            enc = SS.protect(tok) if tok else None
            if enc:
                data["token_enc"] = enc
            prev_unstored = getattr(self, "_token_unstored", False)
            self._token_unstored = bool(tok) and not enc
            # 即使配置内容没变，也要提示「Token 仅内存有效」：否则 DPAPI 不可用时
            # 用户填了 Token 却看不到任何反馈，误以为已经保存成功。
            if self._token_unstored and not prev_unstored:
                self.log("⚠ 当前环境无法加密 Token，已仅在内存中使用（不写入配置文件）")
            text = json.dumps(data, ensure_ascii=False, indent=2)
            # 内容没变就不写：避免启动/重复操作白白刷新文件时间戳
            try:
                if CONFIG_FILE.exists() and CONFIG_FILE.read_text(encoding="utf-8") == text:
                    return
            except Exception:
                pass
            # 原子写入：先写临时文件再替换，避免写入过程中崩溃/断电把配置写坏
            tmp = CONFIG_FILE.with_suffix(".json.tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, CONFIG_FILE)
        except Exception as e:
            self.log(f"⚠ 配置保存失败：{e}")

    def closeEvent(self, e):
        # 有任务在执行时先确认：中断可能留下「已提交未推送 / 已改文件未提交」的中间态
        if self.running:
            ret = QMessageBox.question(
                self, "任务正在执行",
                "当前有任务正在执行，关闭窗口会中断它。\n"
                "已产生的 commit / 已写入的文件不会自动回滚。\n\n仍要关闭吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ret != QMessageBox.Yes:
                e.ignore()
                return
        # 关闭时立即落盘（不等防抖计时器），保证最后一次改动不丢
        self._save_timer.stop()
        self._geo_timer.stop()
        self._save_config()
        self._closing = True
        super().closeEvent(e)

    # ---------------------------------------------------------------- UI
    def _build_ui(self):
        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.titlebar = TitleBar(self)
        outer.addWidget(self.titlebar)

        body = QWidget()
        body.setObjectName("central")
        outer.addWidget(body, 1)
        root = QVBoxLayout(body)
        root.setContentsMargins(14, 6, 14, 12)
        root.setSpacing(10)

        # ---------- 配置区 ----------
        cfg = QGroupBox("配置")
        root.addWidget(cfg)
        cf = QVBoxLayout(cfg)
        cf.setContentsMargins(12, 6, 12, 10)
        cf.setSpacing(8)

        # 行1：根目录 + 深度 + 刷新
        r1 = QHBoxLayout()
        r1.addWidget(QLabel("仓库根目录"))
        self.ed_root = QLineEdit(DEFAULT_ROOT)
        r1.addWidget(self.ed_root, 1)
        b_browse = make_btn("选择…", "soft", 72)
        b_browse.clicked.connect(self._choose_root)
        r1.addWidget(b_browse)
        r1.addSpacing(6)
        r1.addWidget(QLabel("扫描深度"))
        self.sp_depth = QSpinBox()
        self.sp_depth.setRange(1, 6)
        self.sp_depth.setValue(3)   # 默认扫到 3 层，覆盖分组目录下的全部项目
        self.sp_depth.setFixedWidth(64)
        self.sp_depth.setToolTip("1=只扫直接子目录；2=再深入一层…")
        r1.addWidget(self.sp_depth)
        b_refresh = make_btn("刷新项目", "ghost", 84)
        b_refresh.clicked.connect(self.refresh_projects)
        r1.addWidget(b_refresh)
        cf.addLayout(r1)

        # 行2：排除文件夹
        r2 = QHBoxLayout()
        r2.addWidget(QLabel("排除文件夹"))
        self.ed_exclude = QLineEdit()
        self.ed_exclude.setPlaceholderText("不扫描的子文件夹，多个用 ; 分隔（可写目录名或相对路径）")
        r2.addWidget(self.ed_exclude, 1)
        b_ex_add = make_btn("添加…", "ghost", 72)
        b_ex_add.clicked.connect(self._add_exclude)
        r2.addWidget(b_ex_add)
        b_ex_clear = make_btn("清空", "ghost", 56)
        b_ex_clear.clicked.connect(lambda: self.ed_exclude.clear())
        r2.addWidget(b_ex_clear)
        cf.addLayout(r2)

        # 行3：Token + 网络 + 测速
        r3 = QHBoxLayout()
        r3.addWidget(QLabel("GitHub Token"))
        self.ed_token = QLineEdit()
        self.ed_token.setEchoMode(QLineEdit.Password)
        self.ed_token.setPlaceholderText("可选，检查 Release / 发版前预检用；留空则用 gh CLI（本机加密保存）")
        r3.addWidget(self.ed_token, 1)
        r3.addSpacing(6)
        r3.addWidget(QLabel("网络"))
        self.cb_net = QComboBox()
        self.cb_net.addItems(["自动", "直连", "代理"])
        self.cb_net.setFixedWidth(80)
        r3.addWidget(self.cb_net)
        b_probe = make_btn("镜像测速", "soft", 84, "拉取社区加速节点并测速，选出最快镜像（仅用于读取）")
        b_probe.clicked.connect(self.on_probe_mirrors)
        r3.addWidget(b_probe)
        cf.addLayout(r3)

        # 控件变化即保存配置（防抖）
        for wd in (self.ed_root, self.ed_exclude, self.ed_token):
            wd.textChanged.connect(self._schedule_save)
        self.sp_depth.valueChanged.connect(self._schedule_save)
        self.cb_net.currentTextChanged.connect(self._schedule_save)

        # ---------- 中部：项目 | 输出（结果预览 / 运行日志） | 操作 ----------
        mid = QHBoxLayout()
        mid.setSpacing(10)
        root.addLayout(mid, 1)

        left = QGroupBox("项目（勾选要操作的）")
        left.setMinimumWidth(280)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(12, 6, 12, 10)
        self.list = QListWidget()
        self.list.setSelectionMode(QListWidget.NoSelection)   # 用勾选框代替选中态
        self.list.setItemDelegate(ProjectItemDelegate(self.list))
        self.list.setMouseTracking(True)
        self.list.viewport().setAttribute(Qt.WA_Hover, True)
        self.list.setUniformItemSizes(True)
        self.list.setMinimumHeight(240)
        lv.addWidget(self.list, 1)
        lbtns = QHBoxLayout()
        for text, slot in [("全选", self._select_all), ("反选", self._invert), ("全不选", self._select_none)]:
            b = make_btn(text, "ghost", 64)
            b.clicked.connect(slot)
            lbtns.addWidget(b)
        lbtns.addStretch(1)
        self.lbl_sel = QLabel("")
        # 与 extra_qss 中的 QLabel#selCount 规则对应；缺这个 objectName 时
        # 计数标签会退回全局 QLabel 样式，字号/字重与旁边按钮不一致。
        self.lbl_sel.setObjectName("selCount")
        self.lbl_sel.setToolTip("当前勾选数 / 项目总数")
        lbtns.addWidget(self.lbl_sel)
        lv.addLayout(lbtns)
        self.list.itemChanged.connect(self._on_item_changed)

        # 输出面板：结果预览 / 运行日志合并为单面板双标签，省出垂直空间
        outbox = QGroupBox("输出")
        outbox.setMinimumWidth(330)
        outv = QVBoxLayout(outbox)
        outv.setContentsMargins(12, 6, 12, 10)
        outv.setSpacing(8)
        tabrow = QHBoxLayout()
        tabrow.setSpacing(4)
        self.btn_tab_preview = make_btn("结果预览", "soft", 92, "只读汇总：提交 / 发版 / 改写 / 检查结果")
        self.btn_tab_log = make_btn("运行日志", "ghost", 92, "各操作的实时执行日志")
        self.btn_tab_preview.clicked.connect(lambda: self._show_output(0))
        self.btn_tab_log.clicked.connect(lambda: self._show_output(1))
        tabrow.addWidget(self.btn_tab_preview)
        tabrow.addWidget(self.btn_tab_log)
        tabrow.addStretch(1)
        outv.addLayout(tabrow)

        self.out_stack = QStackedWidget()
        self.preview = PreviewEdit()
        self.preview.setMinimumHeight(220)
        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setMinimumHeight(160)
        self.log_edit.setMaximumBlockCount(5000)   # 长时间运行限制内存占用
        self.out_stack.addWidget(self.preview)
        self.out_stack.addWidget(self.log_edit)
        outv.addWidget(self.out_stack, 1)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        bar.addWidget(self.progress, 1)
        self.lbl_status = QLabel("就绪")
        bar.addWidget(self.lbl_status)
        outv.addLayout(bar)

        hsplit = QSplitter(Qt.Horizontal)
        hsplit.setChildrenCollapsible(False)
        hsplit.addWidget(left)
        hsplit.addWidget(outbox)
        hsplit.setStretchFactor(0, 4)
        hsplit.setStretchFactor(1, 5)
        hsplit.setSizes([420, 520])
        mid.addWidget(hsplit, 1)

        # 右侧操作区：滚动容器包裹，窗口变矮时滚动，而不是把按钮压叠
        right = QGroupBox("操作")
        self.right_panel = right
        right.setFixedWidth(self._right_panel_w)
        mid.addWidget(right)
        rlay = QVBoxLayout(right)
        rlay.setContentsMargins(6, 6, 6, 6)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("central")
        rv = QVBoxLayout(inner)
        rv.setContentsMargins(6, 0, 6, 0)
        rv.setSpacing(6)

        def add_action(text, slot, obj="ghost", tip=""):
            b = make_btn(text, obj, None, tip)
            b.setMinimumHeight(32)
            b.clicked.connect(slot)
            rv.addWidget(b)
            self.action_buttons.append(b)
            return b

        rv.addWidget(self._section("⓪ 结果预览（只读）"))
        add_action("生成结果预览", self.on_preview, "soft", "先看看将要提交/发版/改哪些内容，不写任何文件")
        self.ck_preview_release = QCheckBox("预览时检查 Release（联网较慢）")
        self.ck_preview_release.setChecked(False)
        self.ck_preview_release.toggled.connect(self._schedule_save)
        rv.addWidget(self.ck_preview_release)

        rv.addWidget(self._section("① 同步 / 发版"))
        add_action("发布前预检清单", self.on_preflight, "soft",
                   "只读检查：远端 / 分支 / 工作区 / 版本号递增 / tag 冲突 / interface，失败项红字标出")
        add_action("初始化首次发版", self.on_init_first_release, "ghost",
                   "处理历史遗留：远端无 tag 时清理本地遗留 v* tag；版本落后于远端最新 tag 时对齐 interface 版本（会改文件，需确认）")
        add_action("推送云端（提交 + push）", self.on_push, "primary")
        add_action("同步发版（仅发有新提交的）", self.on_release, "primary")
        self.btn_retry_release = add_action(
            "重试上次发版失败项", self.on_retry_release_failed, "soft",
            "只重试上一次批量发版中失败的项目，已成功的不会重复处理")
        self.btn_retry_release.setEnabled(False)
        add_action("预演发版（只演不写）", self.on_release_dry, "soft",
                   "完整走一遍发版检查（提交/版本号/tag/推送计划），但不改任何文件、不推送")
        add_action("生成发布说明草稿", self.on_gen_changelog, "soft",
                   "从上次发布 tag 之后的提交生成 Release 说明草稿（只读），复制到剪贴板并保存为草稿文件")
        add_action("查看发版历史", self.on_release_history, "ghost",
                   "回查每次发版的时间 / 项目 / tag / 结果（成功与失败都留痕）")
        self.ck_min_one = QCheckBox("版本号必须 ≥ 1（小于则改为 1.0.0）")
        self.ck_min_one.setChecked(True)
        self.ck_min_one.toggled.connect(self._schedule_save)
        rv.addWidget(self.ck_min_one)
        add_action("检查 Release", self.on_check_release)

        rv.addWidget(self._section("② 流水线批量处理"))
        add_action("有实际动作的节点加 post_delay", self.on_post_delay)
        add_action("JumpBack+第二次 加 max_hit", self.on_max_hit)

        rv.addWidget(self._section("③ 检查 / 校验（只读）"))
        add_action("检查令牌", self.on_check_token, "ghost",
                   "只读校验已填写的 GitHub Token 是否有效（发版前也会自动预检）")
        add_action("检查未使用图片", self.on_unused_images)
        add_action("核对代码格式", self.on_validate, "ghost", "核对 interface.json 与 pipeline JSON 的语法、结构、版本号格式和节点引用")

        rv.addWidget(self._section("④ 诊断"))
        add_action("打开日志目录", self.on_open_log_dir, "ghost",
                   "打开运行日志 / 崩溃日志所在目录（logs/）")
        add_action("导出诊断包", self.on_export_diag, "ghost",
                   "最近 7 天日志 + 脱敏后的配置摘要打成 zip，便于反馈问题")
        rv.addStretch(1)
        sc.setWidget(inner)
        rlay.addWidget(sc)

    def _section(self, text):
        lbl = QLabel(text)
        # 不写死颜色，随主题继承；字号小一号 + 半粗，作为分区标题
        lbl.setStyleSheet("font-weight:600;font-size:12px;margin-top:8px;margin-bottom:2px;")
        return lbl

    def _show_output(self, idx):
        """切换输出面板：0=结果预览，1=运行日志。"""
        if not hasattr(self, "out_stack"):
            return
        idx = 0 if idx == 0 else 1
        if getattr(self, "_out_idx", None) == idx:
            return
        self._out_idx = idx
        self.out_stack.setCurrentIndex(idx)
        for i, b in enumerate((self.btn_tab_preview, self.btn_tab_log)):
            b.setObjectName("soft" if i == idx else "ghost")
            b.style().unpolish(b)
            b.style().polish(b)
            b.update()

    # ------------------------------------------------------------ 主题
    def extra_qss(self, p):
        # 复选框勾号：indicator 只能靠图片画勾，按明暗取对应颜色的 png
        tick = _BUNDLE_DIR / ("tick_dark.png" if p.dark else "tick_light.png")
        tick_rule = f'image: url("{tick.as_posix()}");' if tick.exists() else ""
        return f"""
        QWidget#central {{ background: transparent; }}
        QGroupBox {{ background: transparent; }}
        QCheckBox::indicator:checked {{
            background: {p.accent}; border: 1px solid {p.accent}; {tick_rule}
        }}
        QListWidget {{
            background: {rgba(p.text, 0.045) if p.dark else rgba(p.text, 0.032)};
            border: 1px solid {rgba(p.border, 0.12) if p.dark else rgba(p.border, 0.07)};
            border-radius: 10px; padding: 4px;
            outline: none;
        }}
        QPlainTextEdit {{
            background: {rgba(p.bg, 0.45) if p.dark else rgba(p.text, 0.022)};
            border: 1px solid {rgba(p.border, 0.12)};
            border-radius: 10px; padding: 8px;
            font-family: "Cascadia Mono", Consolas, "Courier New", monospace; font-size: 13px;
        }}
        QProgressBar {{ border: none; background: {rgba(p.text, 0.10)}; border-radius: 3px; }}
        QProgressBar::chunk {{ background: {p.accent}; border-radius: 3px; }}
        QSpinBox {{ min-width: 48px; }}
        QLabel#selCount {{ color: {p.text_dim}; font-size: 12px; font-weight: 500; }}
        QLabel#titleIcon {{ background: transparent; border: none; }}
        """

    def apply_theme(self):
        p = THEME.p
        self.setStyleSheet(build_qss(p) + self.extra_qss(p))
        self._rebuild_backdrop()
        self.update()
        # 标题栏按钮是自绘的（不读 QSS），必须主动重绘，否则切主题后颜色不变
        tb = getattr(self, "titlebar", None)
        if tb is not None:
            for b in (tb.btn_theme, tb.btn_min, tb.btn_max, tb.btn_close):
                b.update()
        # 列表行也是自绘，切主题后要重绘；预览空状态的富文本提示同样重建
        lv = getattr(self, "list", None)
        if lv is not None:
            lv.viewport().update()
        pv = getattr(self, "preview", None)
        if pv is not None:
            pv.set_hint_theme()

    # ------------------------------------------------------------ 背景
    def paintEvent(self, e):
        p = THEME.p
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        radius = 0 if self.isMaximized() else 16
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        painter.setClipPath(path)
        if self._bg is not None:
            painter.drawPixmap(0, 0, self._bg)
        else:
            painter.fillPath(path, qc(p.bg))
        painter.setClipping(False)
        painter.setPen(QPen(qc(p.border, 0.12 if p.dark else 0.09), 1))
        painter.drawPath(path)
        painter.end()

    def _rebuild_backdrop(self):
        try:
            pos = self.mapToGlobal(QPoint(0, 0))
            self._bg = BACKDROP.render(THEME.p, (self.width(), self.height()),
                                       pos, THEME.blur_active)
        except Exception:
            self._bg = None
        self.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._sync_right_panel_width()
        self._bg_timer.start(80)
        if hasattr(self, "_geo_timer"):
            self._geo_timer.start(700)

    def _sync_right_panel_width(self):
        """窄窗口（< 1140）把右侧操作区从 300 收到 270，把宽度让给项目列表与输出区。

        最小宽度 980 下旧布局项目列内文字可用宽度只有约 199px，长项目名会被压成
        「Co…」；收紧后列表/输出各多出十几像素，长项目名与云端状态可同时完整显示。
        270 宽仍能完整容纳最长的按钮 / 复选框文案。
        """
        rp = getattr(self, "right_panel", None)
        if rp is None:
            return
        target = 300 if self.width() >= 1140 else 270
        if target != getattr(self, "_right_panel_w", None):
            self._right_panel_w = target
            rp.setFixedWidth(target)

    def moveEvent(self, e):
        super().moveEvent(e)
        self._bg_timer.start(140)
        if hasattr(self, "_geo_timer"):
            self._geo_timer.start(700)

    # ------------------------------------------------------------ 日志 / 线程
    def log(self, msg):
        # 关闭后后台线程可能还在跑；不再向已销毁的控件发信号
        if getattr(self, "_closing", False):
            return
        self.bridge.log.emit(msg)

    def _on_log(self, msg):
        # 先落盘：文件写入与 UI 无关，即使窗口进入关闭流程也保留最后几条日志
        append_log_file(msg)
        # 关闭确认后，工作线程仍可能向事件队列投递信号；控件即将销毁，不再触碰 UI。
        if getattr(self, "_closing", False) or not hasattr(self, "log_edit"):
            return
        self.log_edit.appendPlainText(msg)
        sb = self.log_edit.verticalScrollBar()
        sb.setValue(sb.maximum())
        # 日志是最新输出 -> 自动切到「运行日志」；预览生成完会再切回「结果预览」
        self._show_output(1)

    def _on_done(self):
        if getattr(self, "_closing", False):
            return
        self.running = False
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.lbl_status.setText("就绪")
        for b in self.action_buttons:
            b.setEnabled(True)
        self._sync_retry_release_btn()
        if self._refresh_pending:
            self._refresh_pending = False
            QTimer.singleShot(0, self.refresh_projects)

    def _run(self, status, func):
        if self.running:
            QMessageBox.information(self, "提示", "当前有任务正在执行，请稍候。")
            return
        self.running = True
        self.lbl_status.setText(status)
        self.progress.setRange(0, 0)
        for b in self.action_buttons:
            b.setEnabled(False)

        def worker():
            try:
                func()
            except Exception as e:
                self.log(f"❌ 异常：{e}")
                self.log(traceback.format_exc())
            finally:
                self.bridge.done.emit()

        threading.Thread(target=worker, daemon=True).start()

    def _net_mode(self):
        return {"自动": "auto", "直连": "direct", "代理": "proxy"}.get(self.cb_net.currentText(), "auto")

    def _use_proxy(self):
        """把界面的网络模式换算成 urllib / gh 可用的 use_proxy 三态。"""
        return {"auto": None, "direct": False, "proxy": True}[self._net_mode()]

    # ------------------------------------------------------------ 项目扫描
    def _excludes(self):
        # 兼容中文输入法下常见的全角分号 / 逗号
        return [x.strip() for x in re.split(r"[;；,，\n]", self.ed_exclude.text()) if x.strip()]

    def refresh_projects(self):
        if self.running:
            # 不直接丢弃：排队，当前任务结束后自动再扫一次（勾选与参数都以最新为准）
            self._refresh_pending = True
            self.log("… 当前有任务在执行，扫描已排队，结束后自动刷新。")
            return
        root_text = self.ed_root.text().strip()
        if not root_text:
            # 必须同步清空列表与勾选：只清 self.projects 会留下上一轮的条目，
            # 用户此时点「推送 / 发版」仍会对已不属于当前根目录的旧路径操作。
            self.projects = []
            self._scan_sig = None
            self._select_all_pending = True
            self._preserve_selection = set()
            self.list.blockSignals(True)
            self.list.clear()
            self.list.blockSignals(False)
            self._update_sel_count()
            self.log("❌ 请先填写「仓库根目录」（留空会误扫到程序自身目录）")
            return
        root = Path(root_text)
        depth = self.sp_depth.value()
        excludes = self._excludes()

        # 目录 / 深度 / 排除变化视为新一轮扫描：默认重新全选；同参数刷新则保留原勾选
        sig = f"{root}|{depth}|{';'.join(excludes)}"
        if sig != self._scan_sig:
            self._scan_sig = sig
            self._select_all_pending = True
            self._preserve_selection = set()
        else:
            self._preserve_selection = {
                self.list.item(i).data(Qt.UserRole)
                for i in range(self.list.count())
                if _is_checked(self.list.item(i).checkState())
            }

        if not root.is_dir():
            self.projects = []
            self.log(f"❌ 仓库根目录不存在：{root}")
        else:
            self.projects = C.find_projects(root, depth=depth, exclude=excludes)
            self.log(f"扫描 {root}（深度 {depth}，排除 {len(excludes)} 项），找到 {len(self.projects)} 个项目")
            if not self.projects:
                self.log("   提示：该目录下未发现 git 仓库，可调大扫描深度或检查排除规则。")

        # 先填充占位（带项目名，避免空白）；默认全选的场景下占位也直接显示为勾选
        net_mode = self._net_mode()
        projects = list(self.projects)
        self.list.blockSignals(True)
        self.list.clear()
        for p in projects:
            it = QListWidgetItem()
            it.setData(Qt.UserRole, str(p))
            it.setData(Qt.UserRole + 1, p.name)
            it.setData(Qt.UserRole + 2, "…")
            it.setData(Qt.UserRole + 3, "")
            it.setData(Qt.UserRole + 4, "☁ …")
            it.setData(Qt.UserRole + 5, "pending")
            it.setData(Qt.UserRole + 6, "正在查询云端版本…")
            it.setToolTip(f"{p.name}\n本地版本与改动读取中；云端版本查询中…")
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            pre_checked = self._select_all_pending or str(p) in self._preserve_selection
            it.setCheckState(Qt.Checked if pre_checked else Qt.Unchecked)
            self.list.addItem(it)
        self.list.blockSignals(False)
        self._update_sel_count()

        def job():
            records = []
            for p in projects:
                try:
                    v = C.read_version(p)
                except Exception:
                    v = "?"
                try:
                    st = C.project_status(p)
                except Exception as e:
                    # 单个仓库异常（权限 / 损坏 / 非 git）不应中断整轮扫描
                    self.log(f"   ⚠ {p.name} 状态读取失败：{e}")
                    st = {"dirty": False, "dirty_files": [], "unpushed": 0}
                flags = []
                if st["dirty"]:
                    flags.append(f"改动{len(st['dirty_files'])}")
                if st["unpushed"]:
                    flags.append(f"待推{st['unpushed']}")
                records.append((p, v, " ".join(flags)))

            # 云端版本：并行查远端 tag，避免逐个串行等待；网络模式与推送保持一致
            def cloud_one(rec):
                p, v, _flags = rec
                try:
                    return C.cloud_version_status(p, v, mode=net_mode)
                except Exception as e:
                    return {"state": "error", "cloud": None, "text": "☁ 查询失败",
                            "detail": f"云端版本查询异常：{e}"}

            if records:
                with ThreadPoolExecutor(max_workers=min(8, len(records))) as ex:
                    clouds = list(ex.map(cloud_one, records))
            else:
                clouds = []

            changed, clean = [], []
            counts = {"same": 0, "newer": 0, "missing": 0, "pending": 0, "other": 0}
            for (p, v, flags), cl in zip(records, clouds, strict=False):
                state = cl.get("state", "error")
                if state in counts:
                    counts[state] += 1
                else:
                    counts["other"] += 1
                # 逐项目云端核对明细落盘：项目名 + 状态 + 本地/云端版本 + 失败原因。
                # 旧版只输出汇总数字，某项目处于 error/no_remote 等异常态时无法定位
                # 是哪个项目、什么原因（如某次日志「失败 1」查不到对象）。
                detail = cl.get("detail", "")
                if state in ("same", "newer", "missing"):
                    self.log(f"   ☁ {p.name}: {state}（本地 v{v}，云端 {cl.get('cloud') or '无'}）")
                else:
                    # no_tags / pending / no_remote / error / invalid：附上原因
                    self.log(f"   ☁ {p.name}: {state}（本地 v{v}{'，' + detail if detail else ''}）")
                row = {
                    "path": str(p), "name": p.name, "version": v,
                    "flags": flags, "changed": bool(flags),
                    "cloud_text": cl.get("text", "☁ …"),
                    "cloud_kind": state,
                    "cloud_detail": cl.get("detail", ""),
                }
                # 有改动 / 未推送的项目置顶；其余保持 find_projects 的字母序
                (changed if flags else clean).append(row)
            if records:
                self.log(
                    "☁ 云端版本核对："
                    f"一致 {counts['same']}，云端较新 {counts['newer']}，"
                    f"云端缺当前版本 {counts['missing']}，待首次发布 {counts['pending']}，"
                    f"无 tag/无远端/失败 {counts['other']}"
                )
            self.bridge.refresh.emit(changed + clean)

        self._run("扫描项目与云端版本…", job)

    def _on_refresh(self, result):
        if getattr(self, "_closing", False):
            return
        prev = self._preserve_selection
        select_all = self._select_all_pending
        # 占位列表展示期间（扫描耗时几秒）用户可能已点过勾选：以占位列表的
        # 当前勾选为准，只对占位里没有的路径套用「默认全选 / 保留勾选」规则，
        # 否则扫描完成的一瞬会把用户刚做的勾选改动悄悄重置掉。
        phase_checks = {}
        for i in range(self.list.count()):
            it = self.list.item(i)
            phase_checks[it.data(Qt.UserRole)] = _is_checked(it.checkState())
        # 只有真的拿到项目列表才消耗「默认全选」，空结果（目录暂时不存在等）保留，
        # 否则一次失败扫描会把默认全选悄悄吃掉。
        if result:
            self._select_all_pending = False

        self.list.blockSignals(True)
        self.list.clear()
        for row in result:
            item = QListWidgetItem()
            item.setData(Qt.UserRole, row["path"])
            item.setData(Qt.UserRole + 1, row["name"])
            item.setData(Qt.UserRole + 2, row["version"])
            item.setData(Qt.UserRole + 3, row["flags"])
            item.setData(Qt.UserRole + 4, row.get("cloud_text", ""))
            item.setData(Qt.UserRole + 5, row.get("cloud_kind", ""))
            item.setData(Qt.UserRole + 6, row.get("cloud_detail", ""))
            detail = row.get("cloud_detail") or "云端版本状态未知"
            item.setToolTip(
                f"{row['name']}\n本地版本：v{row['version']}\n云端状态：{detail}"
                + (f"\n本地改动/推送：{row['flags']}" if row.get("flags") else "")
            )
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            checked = phase_checks.get(row["path"], select_all or row["path"] in prev)
            item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            self.list.addItem(item)
        self.list.blockSignals(False)
        self._preserve_selection = set()
        self._update_sel_count()
        if result and select_all:
            self.log(f"✅ 已默认全选 {len(result)} 个项目（可点击条目取消）")

    def _on_item_changed(self, _item):
        self._update_sel_count()

    def _update_sel_count(self):
        lbl = getattr(self, "lbl_sel", None)
        if lbl is None:
            return
        total = self.list.count()
        if total == 0:
            lbl.setText("")
            return
        n = sum(1 for i in range(total) if _is_checked(self.list.item(i).checkState()))
        lbl.setText(f"已选 {n} / {total}")

    def _on_preview(self, text):
        if getattr(self, "_closing", False):
            return
        self.preview.setPlainText(text)
        self._show_output(0)

    def _on_preflight(self, html_text):
        if getattr(self, "_closing", False):
            return
        self.preview.clear()
        self.preview.appendHtml(html_text)
        self._show_output(0)

    def _on_release_failed(self, paths):
        if getattr(self, "_closing", False):
            return
        self._release_failed = [str(p) for p in (paths or [])]
        self._sync_retry_release_btn()

    def _sync_retry_release_btn(self):
        btn = getattr(self, "btn_retry_release", None)
        if btn is None:
            return
        n = len(getattr(self, "_release_failed", None) or [])
        btn.setText(f"重试上次发版失败项 ({n})" if n else "重试上次发版失败项")
        btn.setEnabled(n > 0 and not getattr(self, "running", False))

    def _selected_repos(self):
        repos = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            if _is_checked(it.checkState()):
                repos.append(Path(it.data(Qt.UserRole)))
        return repos

    def _select_all(self):
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.Checked)

    def _select_none(self):
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.Unchecked)

    def _invert(self):
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setCheckState(Qt.CheckState.Unchecked if _is_checked(it.checkState()) else Qt.CheckState.Checked)

    def _choose_root(self):
        d = QFileDialog.getExistingDirectory(self, "选择仓库根目录", self.ed_root.text() or DEFAULT_ROOT)
        if d:
            self.ed_root.setText(d)
            self.refresh_projects()

    def _add_exclude(self):
        d = QFileDialog.getExistingDirectory(self, "选择要排除的文件夹", self.ed_root.text() or DEFAULT_ROOT)
        if not d:
            return
        root = Path(self.ed_root.text().strip())
        try:
            rel = str(Path(d).relative_to(root)).replace("\\", "/")
        except Exception:
            rel = d
        cur = self.ed_exclude.text().strip()
        parts = [x.strip() for x in re.split(r"[;；,，\n]", cur) if x.strip()]
        if rel not in parts:
            parts.append(rel)
        self.ed_exclude.setText("; ".join(parts))

    def _require(self):
        if self.list.count() == 0:
            QMessageBox.warning(self, "列表为空",
                                "还没有扫描到项目，请先确认「仓库根目录」后点「刷新项目」。")
            return None
        repos = self._selected_repos()
        if not repos:
            QMessageBox.warning(self, "未勾选项目", "请先在左侧勾选至少一个项目（点条目即可打勾）。")
            return None
        return repos

    # ------------------------------------------------------------ 各操作
    def on_push(self):
        repos = self._require()
        if not repos:
            return
        mode = self._net_mode()
        net_text = self.cb_net.currentText()   # 主线程先取值，后台线程不读控件
        self._show_output(1)

        def job():
            self.log(f"\n===== 推送云端：{len(repos)} 个项目（网络={net_text}）=====")
            ok = skip = err = 0
            for p in repos:
                try:
                    st = C.project_status(p)
                    has_work = (bool(st.get("dirty"))
                                or int(st.get("unpushed") or 0) > 0
                                or not C.remote_names(p))
                except Exception:
                    has_work = True
                if has_work:
                    self.log(f"▶ {p.name}")
                    try:
                        status, detail = C.push_project(p, log=self.log, push_mode=mode)
                    except Exception as e:
                        self.log(f"   ❌ {e}")
                        status, detail = "error", str(e)
                    if status == "error":
                        self.log(f"   ❌ {detail}")
                else:
                    status, detail = "uptodate", "无改动"
                ok += status == "ok"
                skip += status == "uptodate"
                err += status == "error"
            if skip:
                self.log(f"\n完成：成功 {ok}，失败 {err}（{skip} 个无改动项目已省略）")
            else:
                self.log(f"\n完成：成功 {ok}，失败 {err}")
            if ok or err:
                self.log("提示：可点「刷新项目」更新列表状态。")

        self._run("推送云端…", job)

    def on_release(self):
        repos = self._require()
        if not repos:
            return
        self._start_release(repos, heading="同步发版")

    def on_retry_release_failed(self):
        """只重试上一次批量发版中失败的项目（已成功的项目不会重复处理）。"""
        if self.running:
            return
        last = list(getattr(self, "_release_failed", None) or [])
        if not last:
            QMessageBox.information(self, "没有失败项", "上一次发版没有失败项目。")
            return
        exist = [p for p in last if Path(p).is_dir()]
        missing = [p for p in last if not Path(p).is_dir()]
        if missing:
            self.log("⚠ 以下上次失败项目目录已不存在，已忽略："
                     + "、".join(Path(m).name for m in missing))
        if not exist:
            self._release_failed = []
            self._sync_retry_release_btn()
            self.log("❌ 上次失败的项目目录都不存在了，无法重试。")
            return
        self._start_release([Path(p) for p in exist], heading="重试上次发版失败项")

    def _start_release(self, repos, heading="同步发版"):
        """批量发版主流程（on_release 与「重试失败项」共用）。

        每个项目先跑只读预检清单：有 fail 项时直接记为失败并跳过发版（不进入
        release_project，避免改到一半才失败）；通过后再执行同步发版。
        本轮失败的项目列表通过 bridge.release_failed 回传，供单独重试。
        """
        mode = self._net_mode()
        min_one = self.ck_min_one.isChecked()
        token = self.ed_token.text().strip() or None
        use_proxy = self._use_proxy()
        self._show_output(1)

        def job():
            self.log(f"\n===== {heading}：{len(repos)} 个项目（版本≥1={min_one}）=====")
            # 发布前预检令牌：填了令牌但无效/过期时立刻中止，避免改完仓库才发现推不上去
            if token:
                v = C.validate_token(token, use_proxy=use_proxy)
                if v.get("ok") is False:
                    self.log(f"❌ 令牌预检失败：{v.get('message')}；已中止发版（未提交任何改动）")
                    return
                if v.get("ok") is None:
                    self.log(f"⚠ 令牌预检：{v.get('message')}（继续发版，若推送失败请检查令牌与网络）")
                else:
                    self.log(f"✅ 令牌预检：{v.get('message')}")
            ok = skip = err = 0
            failed_paths = []
            for p in repos:
                self.log(f"▶ {p.name}")
                status, detail = None, ""
                # 发布前预检清单（只读）：有 fail 项就跳过发版，不改动仓库
                try:
                    pf = C.preflight_project(p, min_one=min_one)
                except Exception as e:
                    pf = None
                    self.log(f"   ⚠ 预检清单生成失败（跳过预检，继续发版）：{e}")
                if pf is not None and not pf.get("ok"):
                    for c in pf.get("checks") or []:
                        icon = C.PREFLIGHT_ICONS.get(c.get("status"), "•")
                        self.log(f"   {icon} {c.get('label', '')}：{c.get('detail', '')}")
                    fails = [f"{c.get('label')}：{c.get('detail')}"
                             for c in pf.get("checks") or [] if c.get("status") == "fail"]
                    status, detail = "error", "发布前预检未通过：" + "；".join(fails)
                    self.log(f"   ❌ {detail}")
                else:
                    if pf is not None:
                        for c in pf.get("checks") or []:
                            if c.get("status") == "warn":
                                self.log(f"   ⚠ {c.get('label', '')}：{c.get('detail', '')}")
                    try:
                        status, detail = C.release_project(
                            p, min_one=min_one, log=self.log, push_mode=mode)
                    except Exception as e:
                        self.log(f"   ❌ {e}")
                        status, detail = "error", str(e)
                # 发版历史（成功 / 失败都留痕，skip 不记）——出问题时可回查
                if status in ("released", "error"):
                    try:
                        C.record_release_history(
                            p.name, status, detail,
                            tag=(detail if status == "released" else ""))
                    except Exception:
                        pass
                if status == "error":
                    failed_paths.append(str(p))
                ok += status == "released"
                skip += status == "skip"
                err += status == "error"
            self.log(f"\n完成：发版 {ok}，跳过 {skip}，失败 {err}")
            if failed_paths:
                self.log(f"失败 {len(failed_paths)} 项，可点右侧「重试上次发版失败项」只重试这些项目。")
            if ok or err:
                self.log("提示：可点「刷新项目」更新版本与列表状态。")
            self.bridge.release_failed.emit(failed_paths)

        self._run("重试发版…" if heading.startswith("重试") else "同步发版…", job)

    def on_preflight(self):
        """发布前预检清单：工作区 / 远端 / 分支 / 版本号递增 / tag 冲突 / interface（只读）。"""
        repos = self._require()
        if not repos:
            return
        min_one = self.ck_min_one.isChecked()
        self._show_output(0)

        def job():
            self.log(f"\n===== 发布前预检清单：{len(repos)} 个项目（只读）=====")

            def one(p):
                try:
                    return C.preflight_project(p, min_one=min_one)
                except Exception as e:
                    return {"name": p.name, "path": str(p), "ok": False,
                            "fail_count": 1, "warn_count": 0, "cur_version": "?",
                            "new_version": "?",
                            "checks": [{"id": "error", "label": "预检异常",
                                        "status": "fail", "detail": str(e)}]}

            workers = min(8, len(repos))
            with ThreadPoolExecutor(max_workers=workers) as ex:
                infos = list(ex.map(one, repos))
            bad = sum(1 for i in infos if not i.get("ok"))
            for i in infos:
                mark = "✅" if i.get("ok") else "❌"
                fails = [c.get("label") for c in i.get("checks") or []
                         if c.get("status") == "fail"]
                self.log(f"   {mark} {i.get('name')}"
                         + (f"（未通过：{'、'.join(fails)}）" if fails else ""))
            self.log(f"\n预检完成：通过 {len(infos) - bad}，未通过 {bad}（失败项红字已标出，见「结果预览」）")
            self.bridge.preflight.emit(self._render_preflight_html(infos, min_one))

        self._run("发布前预检…", job)

    def on_init_first_release(self):
        """初始化首次发版：清理远端不存在的本地遗留 tag / 对齐 interface 版本号。"""
        repos = self._require()
        if not repos:
            return
        mode = self._net_mode()
        if not self._confirm(
                "将对勾选的项目执行「初始化发版基线」：\n"
                "· 远端没有任何 tag（首次发版）时，删除本地遗留的 v* tag（远端不存在）；\n"
                "· 远端已有 tag 而 interface.json 版本落后时，把 version 对齐到远端最新 tag。\n\n"
                "不会提交、不会推送、不动其它文件。继续？"):
            return
        self._show_output(1)

        def job():
            self.log(f"\n===== 初始化首次发版：{len(repos)} 个项目 =====")
            done = skip = err = 0
            for p in repos:
                self.log(f"▶ {p.name}")
                try:
                    info = C.init_first_release(p, mode=mode, log=self.log)
                except Exception as e:
                    self.log(f"   ❌ 初始化失败：{e}")
                    err += 1
                    continue
                if not info.get("ok"):
                    self.log(f"   ❌ {info.get('message')}")
                    err += 1
                elif info.get("changed"):
                    self.log(f"   ✅ {info.get('message')}")
                    done += 1
                else:
                    self.log(f"   ⏭ {info.get('message')}")
                    skip += 1
            self.log(f"\n初始化完成：已处理 {done}，无需处理 {skip}，失败 {err}")

        self._run("初始化首次发版…", job)

    def _render_preflight_html(self, infos, min_one=True):
        """把预检清单渲染成带颜色的富文本：失败红字加粗，提示橙色，通过正常色。"""
        import html as _html
        p = THEME.p
        esc = _html.escape
        out = ['<div style="font-family:Consolas,\'Microsoft YaHei\';font-size:13px;">']
        out.append(f'<div style="color:{p.text_dim};">发布前预检清单（只读） · '
                   f'版本≥1：{"是" if min_one else "否"} · {len(infos)} 个项目</div><br/>')
        for info in infos:
            ok = info.get("ok")
            head_color = p.success if ok else p.danger
            tag = ("✅ 预检通过" if ok
                   else f"❌ 预检未通过（{info.get('fail_count', 0)} 项失败）")
            out.append(f'<div style="color:{head_color};font-weight:600;">'
                       f'■ {esc(str(info.get("name", "")))}　{tag}</div>')
            for c in info.get("checks") or []:
                st = c.get("status")
                color = {"pass": p.text, "warn": p.warning, "fail": p.danger}.get(st, p.text_dim)
                icon = C.PREFLIGHT_ICONS.get(st, "•")
                label = esc(str(c.get("label", "")))
                detail = esc(str(c.get("detail", "")))
                weight = "600" if st == "fail" else "400"
                out.append(f'<div style="color:{color};font-weight:{weight};">'
                           f'&nbsp;&nbsp;{icon} {label}：{detail}</div>')
            out.append("<br/>")
        out.append("</div>")
        return "".join(out)

    def on_release_dry(self):
        """预演发版：完整走一遍只读检查，不写文件 / 不提交 / 不打 tag / 不推送。"""
        repos = self._require()
        if not repos:
            return
        mode = self._net_mode()
        min_one = self.ck_min_one.isChecked()
        self._show_output(1)

        def job():
            self.log(f"\n===== 预演发版（只演不写）：{len(repos)} 个项目（版本≥1={min_one}）=====")
            can = skip = err = 0
            for p in repos:
                self.log(f"▶ {p.name}")
                try:
                    status, detail = C.release_project(
                        p, min_one=min_one, log=self.log, push_mode=mode, dry=True)
                except Exception as e:
                    self.log(f"   ❌ {e}")
                    status, detail = "error", str(e)
                if status == "dry":
                    can += 1
                    self.log(f"   ✅ 预演通过，实际发版将得到：{detail}")
                elif status == "skip":
                    skip += 1
                else:
                    err += 1
                    if detail:
                        self.log(f"   ❌ {detail}")
            self.log(f"\n预演完成：可发版 {can}，跳过 {skip}，预检失败 {err}，"
                     f"共 {len(repos)} 个项目（未修改任何文件、未提交、未打 tag、未推送）")

        self._run("预演发版…", job)

    def on_gen_changelog(self):
        """发布说明草稿：从上次发布 tag 之后的提交汇总（只读），复制到剪贴板并保存为草稿文件。"""
        repos = self._require()
        if not repos:
            return
        self._show_output(1)

        def job():
            self.log("\n===== 发布说明草稿（只读，不改仓库）=====")
            texts = []
            for p in repos:
                self.log(f"▶ {p.name}")
                try:
                    txt = C.generate_changelog(p, limit=30)
                except Exception as e:
                    self.log(f"   ❌ {e}")
                    continue
                if not txt:
                    self.log("   ⏭ 没有可写内容（距上次发布无新提交）")
                    continue
                self.log(txt)
                texts.append((p.name, txt))
            if texts:
                QApplication.clipboard().setText(
                    "\n\n".join(f"### {n}\n\n{t}" for n, t in texts))
                try:
                    path = C.save_changelog_draft(texts)
                except Exception as e:
                    path = ""
                    self.log(f"   ⚠ 草稿保存到文件失败：{e}")
                if path:
                    self.log(f"\n💾 草稿已保存到文件：{path}")
                self.log("📋 全部草稿已复制到剪贴板，可直接粘贴到 Release 说明里润色。")

        self._run("生成发布说明草稿…", job)

    def on_release_history(self):
        """回查发版历史（最近 50 条，成功与失败都留痕）。"""
        self._show_output(1)

        def job():
            self.log("\n===== 发版历史（最近 50 条，跳过不记）=====")
            self.log(C.release_history_text())

        self._run("读取发版历史…", job)

    def on_check_token(self):
        """只读校验已填写的 GitHub Token。"""
        token = self.ed_token.text().strip()
        use_proxy = self._use_proxy()
        self._show_output(1)

        def job():
            self.log("\n===== 检查令牌（只读）=====")
            if not token:
                self.log("未填写令牌：留空时「检查 Release」走 gh CLI / 网页通道，发版不受影响")
                return
            v = C.validate_token(token, use_proxy=use_proxy)
            icon = {True: "✅", False: "❌"}.get(v.get("ok"), "⚠")
            self.log(f"{icon} {v.get('message')}")

        self._run("检查令牌…", job)

    def on_check_release(self):
        repos = self._require()
        if not repos:
            return
        token = self.ed_token.text().strip() or None
        use_proxy = self._use_proxy()
        self._show_output(1)

        def job():
            self.log(f"\n===== 检查 Release：{len(repos)} 个项目 =====")

            def one(p):
                try:
                    return C.check_release(p, token=token, use_proxy=use_proxy), None
                except Exception as e:
                    return None, e

            # 每个项目最多走三条网络通道，串行会很慢；并行查询、按项目顺序输出日志
            workers = min(8, len(repos))
            with ThreadPoolExecutor(max_workers=workers) as ex:
                pairs = list(ex.map(one, repos))
            for p, (r, err) in zip(repos, pairs, strict=False):
                if err:
                    self.log(f"▶ {p.name}  ❌ {err}")
                elif r.get("error"):
                    self.log(f"▶ {p.name}  ⚠ {r.get('source')} 出错：{r['error']}")
                elif r.get("exists"):
                    self.log(f"▶ {p.name}  ✅ 最新 Release：{r['tag']}（{r.get('source')}）")
                else:
                    self.log(f"▶ {p.name}  ⭕ 暂无 Release（{r.get('source')}）")

        self._run("检查 Release…", job)

    def on_preview(self):
        repos = self._require()
        if not repos:
            return
        min_one = self.ck_min_one.isChecked()
        token = self.ed_token.text().strip() or None
        with_release = self.ck_preview_release.isChecked()
        use_proxy = self._use_proxy()
        self._show_output(0)

        def job():
            self.log(f"\n===== 结果预览：{len(repos)} 个项目（只读，不改文件）=====")

            def one(p):
                try:
                    return C.preview_project(p, min_one=min_one, token=token,
                                             check_release_flag=with_release,
                                             use_proxy=use_proxy), None
                except Exception as e:
                    return {"name": p.name, "error": str(e)}, None

            workers = min(8, len(repos))
            with ThreadPoolExecutor(max_workers=workers) as ex:
                infos = [pair[0] for pair in ex.map(one, repos)]
            head = (f"生成时间：{datetime.datetime.now():%Y-%m-%d %H:%M:%S}\n"
                    f"项目数：{len(repos)}　版本≥1：{min_one}　检查 Release：{with_release}\n"
                    + "=" * 64 + "\n\n")
            # 顺序要紧：log 会触发 _on_log 切到「运行日志」，preview 会切回「结果预览」。
            # 信号按 emit 顺序投递，把完成提示放在 preview 之前，最终停在结果预览，
            # 与文档「预览生成完成后切回结果预览」一致（反过来会被日志抢走标签）。
            self.log("✅ 预览完成（见中间「结果预览」区）")
            self.bridge.preview.emit(head + C.format_preview(infos))

        self._run("生成结果预览…", job)

    def _confirm(self, text):
        return QMessageBox.question(self, "确认", text) == QMessageBox.Yes

    def on_post_delay(self):
        repos = self._require()
        if not repos:
            return
        if not self._confirm(f"将直接修改 {len(repos)} 个项目的流水线文件，为有实际动作且无 post_delay 的节点加 2000ms 延迟。\n\n继续？"):
            return
        self._show_output(1)

        def job():
            self.log(f"\n===== 加 post_delay=2000：{len(repos)} 个项目 =====")
            for p in repos:
                self.log(f"▶ {p.name}")
                try:
                    if not C.add_post_delay(p, C.DEFAULT_POST_DELAY, log=self.log):
                        self.log("   （无需修改）")
                except Exception as e:
                    self.log(f"   ❌ {e}")
            self.log("提示：改动已写入，推送前可先「生成结果预览」核对；推送后可点「刷新项目」更新状态。")

        self._run("处理 post_delay…", job)

    def on_max_hit(self):
        repos = self._require()
        if not repos:
            return
        if not self._confirm(f"将直接修改 {len(repos)} 个项目的流水线文件，为「JumpBack 引用且含第二次」的节点加 max_hit=25。\n\n继续？"):
            return
        self._show_output(1)

        def job():
            self.log(f"\n===== JumpBack+第二次 加 max_hit=25：{len(repos)} 个项目 =====")
            for p in repos:
                self.log(f"▶ {p.name}")
                try:
                    if not C.add_max_hit_jumpback(p, C.DEFAULT_MAX_HIT, log=self.log):
                        self.log("   （无需修改）")
                except Exception as e:
                    self.log(f"   ❌ {e}")
            self.log("提示：改动已写入，推送前可先「生成结果预览」核对；推送后可点「刷新项目」更新状态。")

        self._run("处理 max_hit…", job)

    def on_unused_images(self):
        repos = self._require()
        if not repos:
            return
        self._show_output(1)

        def job():
            self.log(f"\n===== 检查未使用图片：{len(repos)} 个项目 =====")
            total = 0
            for p in repos:
                try:
                    unused = C.find_unused_images(p)
                except Exception as e:
                    self.log(f"▶ {p.name}  ❌ {e}")
                    continue
                total += len(unused)
                if unused:
                    self.log(f"▶ {p.name}  ⚠ {len(unused)} 张未引用：")
                    for u in unused:
                        self.log(f"     - {u}")
                else:
                    self.log(f"▶ {p.name}  ✓ 无未引用图片")
            self.log(f"\n合计未引用图片：{total} 张")

        self._run("检查未使用图片…", job)

    def on_validate(self):
        repos = self._require()
        if not repos:
            return
        self._show_output(1)

        def job():
            self.log(f"\n===== 核对代码格式（interface / pipeline）：{len(repos)} 个项目 =====")
            bad = 0
            for p in repos:
                try:
                    problems = C.validate_interface(p)
                except Exception as e:
                    self.log(f"▶ {p.name}  ❌ {e}")
                    bad += 1
                    continue
                if problems:
                    bad += 1
                    self.log(f"▶ {p.name}  ⚠ {len(problems)} 个问题：")
                    for x in problems:
                        self.log(f"     - {x}")
                else:
                    self.log(f"▶ {p.name}  ✅ 格式校验通过")
            self.log(f"\n格式核对完成：{len(repos) - bad} 通过，{bad} 有问题")

        self._run("核对代码格式…", job)

    # ------------------------------------------------------------ 日志与诊断
    def on_open_log_dir(self):
        if not diag.open_log_dir():
            self.log(f"❌ 打不开日志目录：{diag.log_dir()}")

    def on_export_diag(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "导出诊断包", diag.default_export_path(), "ZIP 压缩包 (*.zip)")
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            out = diag.collect(path)
        except Exception as e:
            self.log(f"❌ 导出诊断包失败：{e}")
            return
        self.log(f"💾 诊断包已导出（最近 7 天日志 + 脱敏配置）：{out}")

    def on_probe_mirrors(self):
        use_proxy = self._net_mode() != "direct"   # 直连模式下拉节点也绕开代理
        self._show_output(1)

        def job():
            self.log("\n===== 镜像测速（复用社区加速节点）=====")
            self.log("提示：加速仅用于读取，git push 仍走原始地址。")
            nodes, err = N.fetch_community_nodes(use_proxy=use_proxy)
            if err:
                self.log(f"⚠ 拉取社区节点失败：{err}（仅用内置镜像）")
            else:
                self.log(f"✅ 拉取到社区节点 {len(nodes)} 个")
            cands = N.all_candidates(nodes)
            if len(cands) > 60:
                # 社区节点可能上百个；串行测速会拖很久，只测前 60 个足够选出最快
                self.log(f"共 {len(cands)} 个候选，先测前 60 个…")
                cands = cands[:60]
            else:
                self.log(f"共 {len(cands)} 个候选，开始测速…")
            ranked = N.probe_mirrors(cands, log=self.log, use_proxy=use_proxy)
            if ranked:
                self.log(f"\n最快镜像：{ranked[0][1]}（{ranked[0][0]} ms）")
                for ms, m in ranked[:5]:
                    self.log(f"   TOP {ms:>5} ms  {m}")
            else:
                self.log("❌ 所有镜像均无响应")

        self._run("镜像测速…", job)


ELEVATE_RETRY_ARG = "--elevated-retry"   # 提权重启后带回的防循环标记（不对外公开）


def _show_error_box(text: str, title: str = "") -> None:
    """无主窗口时的系统错误弹框（测试可替换为 no-op）。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, str(text), title or WINDOW_TITLE, 0x10)
    except Exception:
        pass


def _ensure_admin():
    """程序必须管理员运行——未提权时自动请求以管理员身份重启自己。

    打包版由 exe 清单（spec 的 uac_admin=True）强制 UAC 提权，这里直接返回 None；
    源码方式用 ShellExecuteW("runas") 拉起管理员实例并让当前进程退出（返回 0）；
    用户拒绝 UAC 或提权失败返回 5。返回 None 表示已是管理员、继续启动。"""
    if os.name != "nt":
        return None
    argv = list(sys.argv[1:])
    if ELEVATE_RETRY_ARG in argv:
        sys.argv = [sys.argv[0]] + [a for a in argv if a != ELEVATE_RETRY_ARG]
    try:
        if diag.is_admin():
            return None
    except Exception:
        return None
    if ELEVATE_RETRY_ARG in argv:
        msg = ("本程序必须以管理员身份运行，但当前仍未取得管理员权限（UAC 被拒绝，"
               "或当前账户不是管理员）。请右键程序选择「以管理员身份运行」。")
        print(msg, file=sys.stderr)
        _show_error_box(msg)
        return 5
    try:
        ok, err = diag.relaunch_as_admin(argv + [ELEVATE_RETRY_ARG])
    except Exception as e:
        ok, err = False, str(e)
    if ok:
        return 0
    msg = ("本程序必须以管理员身份运行，自动请求管理员权限失败：%s。"
           "请右键程序选择「以管理员身份运行」。" % (err or "未知原因"))
    print(msg, file=sys.stderr)
    _show_error_box(msg)
    return 5


def run():
    # 必须管理员运行——未提权自动以管理员身份重启，当前进程退出
    admin_rc = _ensure_admin()
    if admin_rc is not None:
        raise SystemExit(admin_rc)
    diag.install_crash_hook()
    try:
        diag.install_thread_hooks("ui")
    except Exception:
        pass
    app = QApplication.instance() or QApplication([])
    app.setApplicationName(WINDOW_TITLE)
    ic = app_icon()
    if not ic.isNull():
        app.setWindowIcon(ic)   # 任务栏 / 弹窗 / alt-tab 统一使用

    state = acquire_single_instance()
    if state == "activated":
        return                  # 已把旧窗口切到前台，本进程静默退出
    if state == "blocked":
        QMessageBox.information(
            None, "已在运行",
            "Maa 批量发布器已经在运行。\n"
            "没有找到它的窗口，可能被最小化到了其他桌面，请从任务栏切回。")
        return

    cleanup_old_logs()          # 启动即清理过期日志（只保留最近 7 天）
    w = MainWindow()
    w.show()
    if w._start_maximized:
        QTimer.singleShot(0, w.showMaximized)

    # 2027-01-02（增强轮）：启动后延迟检测 crash.log 近期异常，写进运行日志
    def _startup_crash_hint():
        try:
            hint = diag.crash_recent()
            if hint:
                w.log("⚠ 检测到异常记录 · " + hint)
        except Exception:
            pass
    QTimer.singleShot(2500, _startup_crash_hint)

    app.exec()


def run_guarded() -> None:
    """入口兜底：启动/运行异常写 crash.log 并弹窗提示，退出码 1。"""
    try:
        run()
    except SystemExit:
        raise
    except Exception as e:
        try:
            diag.write_crash_text("启动或运行失败", traceback.format_exc(), "ui")
        except Exception:
            pass
        try:
            _show_error_box("Maa 发布器启动或运行失败：%s\n\n详细信息见 logs\\crash.log" % e)
        except Exception:
            pass
        raise SystemExit(1) from None


if __name__ == "__main__":
    run_guarded()
