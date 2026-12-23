# -*- coding: utf-8 -*-
"""生成程序图标与控件素材（开发用，产出已随仓库提交）。

产物：
  app.ico           程序 / exe 图标（渐变圆角方块 + 白色上传箭头）
  tick_dark.png     QCheckBox 勾号（暗色主题，深蓝勾）
  tick_light.png    QCheckBox 勾号（亮色主题，近白勾）

用法：python make_assets.py
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent


# ---------------------------------------------------------------- 图标
def make_icon():
    ss, size = 4, 1024
    c = size * ss
    top, bottom = (110, 150, 255), (48, 88, 196)
    white = (255, 255, 255)

    # 竖向渐变
    bg = Image.new("RGB", (c, c))
    d = ImageDraw.Draw(bg)
    for y in range(c):
        t = (y / (c - 1)) ** 0.92
        d.line([(0, y), (c, y)],
               fill=tuple(int(round(top[i] + (bottom[i] - top[i]) * t)) for i in range(3)))

    mask = Image.new("L", (c, c), 0)
    r = int(c * 0.225)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, c - 1, c - 1], radius=r, fill=255)

    icon = Image.new("RGBA", (c, c), (0, 0, 0, 0))
    icon.paste(bg, (0, 0), mask)
    d = ImageDraw.Draw(icon)

    inset = int(c * 0.012)
    d.rounded_rectangle([inset, inset, c - 1 - inset, c - 1 - inset],
                        radius=int(r * 0.96), outline=(255, 255, 255, 46),
                        width=max(2, int(c * 0.006)))

    k = c / size

    def P(x, y):
        return (x * k, y * k)

    lw = int(104 * k)
    cap = int(lw * 0.5)
    # 箭杆（两端补圆点收口，避免画线端点为方角）
    d.line([P(512, 655), P(512, 430)], fill=white, width=lw, joint="curve")
    for x, y in ((512, 655), (512, 430)):
        cx, cy = P(x, y)
        d.ellipse([cx - cap, cy - cap, cx + cap, cy + cap], fill=white)
    # 箭头（折线 + joint=curve，自带圆角）
    d.line([P(322, 470), P(512, 272), P(702, 470)], fill=white, width=lw, joint="curve")

    tw = int(92 * k)
    tcap = int(tw * 0.5)
    d.line([P(262, 700), P(262, 800), P(762, 800), P(762, 700)],
           fill=white, width=tw, joint="curve")
    for x, y in ((262, 700), (762, 700)):
        cx, cy = P(x, y)
        d.ellipse([cx - tcap, cy - tcap, cx + tcap, cy + tcap], fill=white)

    icon.resize((size, size), Image.LANCZOS).save(
        OUT / "app.ico", format="ICO",
        sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)])
    print("生成 app.ico")


# ---------------------------------------------------------------- 勾号
def make_tick(color, name):
    ss, base = 4, 36
    c = base * ss
    img = Image.new("RGBA", (c, c), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    w = int(c * 0.15)
    pts = [(c * 0.24, c * 0.52), (c * 0.42, c * 0.70), (c * 0.77, c * 0.30)]
    d.line(pts, fill=color + (255,), width=w, joint="curve")
    r = w / 2
    for x, y in (pts[0], pts[-1]):
        d.ellipse([x - r, y - r, x + r, y + r], fill=color + (255,))
    img.resize((base, base), Image.LANCZOS).save(OUT / name)
    print("生成", name)


# ---------------------------------------------------------------- 箭头
def make_arrow(color, name, up=True):
    """QSpinBox 上下箭头（随主题色变化，与勾号同样式思路）。
    实心三角形，4 倍超采样后 LANCZOS 缩放，保证高清屏边缘圆润。"""
    ss = 4
    w, h = 12 * ss, 8 * ss
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if up:
        pts = [(w * 0.5, h * 0.14), (w * 0.86, h * 0.74), (w * 0.14, h * 0.74)]
    else:
        pts = [(w * 0.14, h * 0.26), (w * 0.86, h * 0.26), (w * 0.5, h * 0.86)]
    d.polygon(pts, fill=color + (255,))
    img.resize((12, 8), Image.LANCZOS).save(OUT / name)
    print("生成", name)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    make_icon()
    make_tick((0x0C, 0x12, 0x20), "tick_dark.png")    # 暗色 accent_on
    make_tick((0xF8, 0xFA, 0xFF), "tick_light.png")   # 亮色 accent_on
    make_arrow((0xB0, 0xB8, 0xC6), "spin_up_dark.png", up=True)     # 暗色 text_muted 上箭头
    make_arrow((0xB0, 0xB8, 0xC6), "spin_down_dark.png", up=False)  # 暗色 text_muted 下箭头
    make_arrow((0x4A, 0x52, 0x60), "spin_up_light.png", up=True)    # 亮色 text_muted 上箭头
    make_arrow((0x4A, 0x52, 0x60), "spin_down_light.png", up=False) # 亮色 text_muted 下箭头
