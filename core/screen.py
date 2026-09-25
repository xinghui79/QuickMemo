# -*- coding: utf-8 -*-
"""屏幕工作区工具：统一供感应条、便签窗口使用，避免各处重复 Qt 的错误计算"""
import sys
import ctypes
import ctypes.wintypes as wt

from PyQt6.QtCore import QRect
from PyQt6.QtWidgets import QApplication

_SPI_GETWORKAREA = 0x0030  # SystemParametersInfoW: 主显示器工作区（物理像素）


def work_area():
    """主显示器工作区（排除任务栏），逻辑坐标。

    Windows 下不直接信任 Qt 的 availableGeometry：顶部任务栏 + 分数缩放
    （如任务栏在顶部、125% DPI）时 Qt 算出的工作区会整体偏移，实测底边
    超出真实屏幕 8 逻辑像素，吸附/夹紧会被放到屏幕外。这里改为读系统
    工作区再按 DPR 换算，并与屏幕几何求交集兜底。

    注意：返回矩形的 right()/bottom() 是含端点的最后一个像素，
    排他边界应使用 right()+1 / bottom()+1。"""
    scr = QApplication.primaryScreen()
    area = scr.availableGeometry()
    if sys.platform == 'win32':
        rect = wt.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(
            _SPI_GETWORKAREA, 0, ctypes.byref(rect), 0
        ):
            dpr = scr.devicePixelRatio()
            area = QRect(
                round(rect.left / dpr),
                round(rect.top / dpr),
                round((rect.right - rect.left) / dpr),
                round((rect.bottom - rect.top) / dpr),
            )
    return area.intersected(scr.geometry())
