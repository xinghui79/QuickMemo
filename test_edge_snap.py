# -*- coding: utf-8 -*-
"""边缘吸附回归测试：启动独立 EdgeSensor，模拟拖拽到四边并验证落点。

用法: python test_edge_snap.py
结束时会自动关闭测试实例；正在运行的正式 QuickMemo 不受影响。
"""
import os
import subprocess
import sys
import time
import ctypes
from ctypes import windll
import ctypes.wintypes as wt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
windll.shcore.SetProcessDpiAwareness(2)
u = windll.user32

import pyautogui

pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0.02

HERE = os.path.dirname(os.path.abspath(__file__))

CHILD = (
    "import sys; sys.path.insert(0, r'%s');"
    "from PyQt6.QtWidgets import QApplication;"
    "from ui.edge_sensor import EdgeSensor;"
    "app = QApplication([]); s = EdgeSensor(None); s.show(); app.exec()"
    % HERE
)

SW, SH = u.GetSystemMetrics(0), u.GetSystemMetrics(1)  # 物理像素
DPR = 1.25  # 本机 125% 缩放；换算也可用 LOGPIXELSX/96


def phys_to_log(v):
    return round(v / DPR)


def work_area_phys():
    r = wt.RECT()
    u.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
    return r


def find_sensor(pid):
    res = []
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(h, l):
        p = wt.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and u.IsWindowVisible(h):
            cls = ctypes.create_unicode_buffer(64)
            u.GetClassNameW(h, cls, 64)
            if 'Qt' in cls.value:
                r = wt.RECT()
                u.GetWindowRect(h, ctypes.byref(r))
                w, hh = r.right - r.left, r.bottom - r.top
                if (w <= 14 and 80 <= hh <= 140) or (hh <= 14 and 80 <= w <= 140):
                    res.append((h, r.left, r.top, w, hh))
        return True
    u.EnumWindows(cb, 0)
    return res[0] if res else None


def rect(h):
    r = wt.RECT()
    u.GetWindowRect(h, ctypes.byref(r))
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def drag(h, tx, ty):
    x, y, w, hh = rect(h)
    cx, cy = x + w // 2, y + hh // 2
    pyautogui.moveTo(cx, cy)
    time.sleep(0.2)
    pyautogui.mouseDown()
    time.sleep(0.2)
    steps = 24
    for i in range(1, steps + 1):
        pyautogui.moveTo(cx + (tx - cx) * i // steps, cy + (ty - cy) * i // steps)
        time.sleep(0.012)
    time.sleep(0.25)
    pyautogui.mouseUp()
    time.sleep(0.8)
    return rect(h)


def main():
    wa = work_area_phys()
    print(f'screen={SW}x{SH} workarea=({wa.left},{wa.top})-({wa.right},{wa.bottom})')

    proc = subprocess.Popen([sys.executable, '-B', '-c', CHILD])
    time.sleep(2.5)
    row = find_sensor(proc.pid)
    assert row, 'test sensor window not found'
    h = row[0]
    print('test sensor initial:', rect(h))

    # 期望落点（物理像素，±2px 容差）：排他边界吸附 + 100/8 物理尺寸
    expect = {
        'top':    (None, wa.top, 100, 8),
        'bottom': (None, SH - 8, 100, 8),
        'left':   (0, None, 8, 100),
        'right':  (SW - 8, None, 8, 100),
    }
    results = []

    def check(name, r, exp):
        ok = True
        for i, e in enumerate(exp):
            if e is None:
                continue
            if abs(r[i] - e) > 2:
                ok = False
        results.append((name, ok, r, exp))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}: rect={r} expect~{exp}")

    try:
        # 预热：新建窗口的第一次点击会被窗口激活流程吞掉（实测），先点一次再测
        x, y, w, hh = rect(h)
        pyautogui.click(x + w // 2, y + hh // 2)
        time.sleep(0.5)
        print('warm-up click done')
        print('--- 拖到顶部中央 ---')
        check('top', drag(h, 900, 60), expect['top'])
        print('--- 拖到底部中央 ---')
        check('bottom', drag(h, 900, SH - 40), expect['bottom'])
        print('--- 拖到左缘中央 ---')
        check('left', drag(h, 60, 500), expect['left'])
        print('--- 拖到右缘中央 ---')
        check('right', drag(h, SW - 60, 500), expect['right'])
        print('--- 拖到左上角(60,60) 验证角点判定 ---')
        corner = drag(h, 60, 60)
        print(f'  corner release -> rect={corner} (信息性, 不判定)')
    finally:
        proc.kill()

    fails = [x for x in results if not x[1]]
    print(f"\n===== snap test: {len(results) - len(fails)} PASS, {len(fails)} FAIL =====")
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
