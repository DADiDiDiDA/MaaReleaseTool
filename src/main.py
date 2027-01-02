# -*- coding: utf-8 -*-
"""Maa 批量发布工具 - 入口（v2027-01-02：必须管理员运行 + 启动异常兜底）。"""
import maa_gui

if __name__ == "__main__":
    maa_gui.run_guarded()
