import ctypes
import os
import logging
from pathlib import Path
from typing import List, Optional

from PyQt6.QtWidgets import (QSystemTrayIcon, QMenu,
                             QMessageBox, QApplication)
from PyQt6.QtCore import (QObject, pyqtSignal, pyqtSlot, QTimer,
                          QPoint, QPropertyAnimation, QEasingCurve,
                          QStandardPaths)
from PyQt6.QtGui import QAction, QIcon
from PyQt6 import sip

from core.autostart import AutoStartManager
from core.hotkey import MOD_ALT, MOD_NOREPEAT, VK_M, HOTKEY_ID
from core.screen import work_area
from ui.edge_sensor import EdgeSensor
from ui.memo_window import QuickMemo

logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')

# 项目版本号：与 git 发布标签、README 版本徽章保持一致
APP_VERSION = "1.2.1"

class GlobalTrayManager(QObject):
    """QuickMemo 全局托盘与窗口管理器 (单例模式)"""
    
    # ================= 常量配置 =================
    ANIMATION_BASE_DURATION = 300  # 基础动画时长(ms)
    ANIMATION_DURATION_STEP = 50   # 每个后续窗口增加的时长
    SLIDE_OFFSET_STEP = 20         # 滑出时沿感应条方向的错峰偏移
    NEW_WINDOW_OFFSET_STEP = 40    # 新建窗口时的XY轴偏移
    SCREEN_EDGE_MARGIN = 50        # 距离屏幕边缘的安全边距
    
    # ================= 信号与单例模式 =================
    _instance: Optional['GlobalTrayManager'] = None
    request_new_window = pyqtSignal()

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self, app: QApplication, icon_path: str = None):
        if self._initialized:
            return
            
        super().__init__()
        self.app = app
        self.windows: List[QObject] = []  # 使用类型提示明确列表内容
        self._initialized = True
        self._running = True
        self.server_socket = None

        # 初始化各子模块
        self._setup_tray_icon(icon_path)
        self._setup_menu()
        self._register_global_hotkey()
        
        self.edge_sensor = EdgeSensor(self)
        self.edge_sensor.show()
        self.edge_sensor.raise_()
        
        self._sensor_timer = QTimer(self)
        self._sensor_timer.setSingleShot(True)
        self._sensor_timer.timeout.connect(self.update_sensor_visibility)
        
        self.request_new_window.connect(self.create_new_window_slot)

    # ================= 初始化子模块 =================
    
    def _setup_tray_icon(self, icon_path: str):
        """初始化系统托盘图标"""
        self.tray_icon = QSystemTrayIcon(self)
        final_path = self._resolve_icon_path(icon_path)
        
        if final_path:
            icon = QIcon(final_path)
            if not icon.isNull():
                # 强制缩放到 32x32 保证清晰度
                self.tray_icon.setIcon(QIcon(icon.pixmap(32, 32)))
            else:
                logging.warning(f"图标文件存在但无法解析: {final_path}")
        else:
            logging.error("未找到有效的托盘图标文件")

        self.tray_icon.setToolTip("QuickMemo")
        self.tray_icon.activated.connect(self.on_activated)
        self.tray_icon.show()

    def _resolve_icon_path(self, custom_path: str) -> Optional[str]:
        """解析图标路径，支持自定义路径和默认 assets 路径"""
        if custom_path and os.path.exists(custom_path):
            return custom_path
            
        project_root = Path(__file__).resolve().parent.parent
        default_path = project_root / "assets" / "icon.ico"
        return str(default_path) if default_path.exists() else None

    def _setup_menu(self):
        """构建托盘右键菜单"""
        self.menu = QMenu()
        self.menu.addAction("显示所有便签", self.show_all_windows)
        self.menu.addAction("新建便签", self.create_new_memo)
        
        self.action_auto_start = QAction("开机自动启动", self, checkable=True)
        self.action_auto_start.setChecked(AutoStartManager.is_enabled())
        self.action_auto_start.triggered.connect(self.toggle_auto_start)
        self.menu.addAction(self.action_auto_start)
        
        self.menu.addSeparator()
        self.menu.addAction("退出程序", self.quit_app)
        self.tray_icon.setContextMenu(self.menu)

    def _register_global_hotkey(self):
        """注册全局热键；结果同步到托盘 tooltip，避免失败后静默无感知"""
        try:
            # 0 表示 None (NULL)
            ok = bool(ctypes.windll.user32.RegisterHotKey(
                None, HOTKEY_ID, MOD_ALT | MOD_NOREPEAT, VK_M))
        except Exception as e:
            logging.error(f"全局热键注册失败 (可能被其他程序占用): {e}")
            ok = False
        if not ok:
            logging.error("全局热键注册失败 (可能被其他程序占用)")
        tip = "QuickMemo\nAlt+M 显示/隐藏便签" if ok else \
            "QuickMemo\n(Alt+M 热键注册失败，可能被其他程序占用)"
        self.tray_icon.setToolTip(tip)
        return ok

    # ================= 窗口管理核心逻辑 =================
    
    def get_next_window_id(self) -> int:
        existing_ids = {getattr(win, 'window_id', 0) for win in self.windows}
        next_id = 1
        while next_id in existing_ids:
            next_id += 1
        return next_id

    def add_window(self, window):
        if window not in self.windows:
            self.windows.append(window)

    def remove_window(self, window):
        if window in self.windows:
            self.windows.remove(window)
            self.update_sensor_visibility()

    def show_all_windows(self):
        for win in self.windows:
            if hasattr(win, 'bring_to_front'):
                win.bring_to_front()
        self.update_sensor_visibility()

    def prepare_new_session(self, show: bool = False):
        """用完即走：清掉上次会话残留的配置，预建一张空白便签（默认隐藏待召唤）"""
        self._wipe_session_data()
        self._create_blank_window(show=show)

    def _create_blank_window(self, show: bool):
        """新建一张空白便签；show=False 时保持隐藏（开机预载）"""
        offset_step = self.NEW_WINDOW_OFFSET_STEP
        if self.windows:
            last_window = self.windows[-1]
            base_x, base_y = last_window.x() + offset_step, last_window.y() + offset_step
        else:
            screen = work_area()
            base_x = screen.right() + 1 - QuickMemo.WINDOW_WIDTH - self.SCREEN_EDGE_MARGIN
            base_y = screen.top() + self.SCREEN_EDGE_MARGIN

        new_window = QuickMemo(tray_manager=self)
        new_window.move(base_x, base_y)
        if hasattr(new_window, '_keep_on_screen'):
            new_window._keep_on_screen()
        if show:
            new_window.show()
            new_window.raise_()
            new_window.activateWindow()
        self.update_sensor_visibility()
        return new_window

    # ================= 动画与可见性控制 =================
    
    def slide_out_all_windows(self):
        """滑出所有隐藏的窗口"""
        if not self.windows:
            self.create_new_window_slot()
            return
            
        screen = work_area()
        offset, duration = 0, self.ANIMATION_BASE_DURATION

        for win in self.windows:
            if win.isHidden() and not getattr(win, "_is_sliding_in", False):
                self._animate_window_slide(win, screen, offset, duration)
                offset += self.SLIDE_OFFSET_STEP
                duration += self.ANIMATION_DURATION_STEP
                
        self.update_sensor_visibility()

    def _slide_start_pos(self, win, screen, offset):
        """计算滑入起点：把感应条当作收纳盒，便签从感应条所在位置滑出——
        起点在感应条所贴边缘的外侧、沿感应条居中（多窗错峰沿条偏移），
        再飞向便签自身上次的位置"""
        size = win.size()

        sensor = self.edge_sensor
        if sensor is None:
            # 兜底：没有感应条时按原行为从右缘滑入
            return QPoint(screen.right() + 50, win.pos().y() + offset)

        sc = sensor.geometry().center()
        # 感应条贴哪条边（拖动中未吸附时取最近边）
        dists = {
            'left': sc.x() - screen.left(),
            'right': screen.right() + 1 - sc.x(),
            'top': sc.y() - screen.top(),
            'bottom': screen.bottom() + 1 - sc.y(),
        }
        edge = min(dists, key=dists.get)
        if edge == 'right':
            return QPoint(screen.right() + 50, sc.y() - size.height() // 2 + offset)
        if edge == 'left':
            return QPoint(screen.left() - size.width() - 50, sc.y() - size.height() // 2 + offset)
        if edge == 'top':
            return QPoint(sc.x() - size.width() // 2 + offset, screen.top() - size.height() - 50)
        return QPoint(sc.x() - size.width() // 2 + offset, screen.bottom() + 50)

    def _animate_window_slide(self, win, screen, offset, duration):
        """执行单个窗口的滑入动画"""
        # 目标位置优先用记录的"回家点"：动画被打断时窗口可能停在半途，
        # win.pos() 已不可信
        target_pos = getattr(win, "_slide_home", None)
        if target_pos is None:
            target_pos = win.pos()
        win._slide_home = target_pos
        start_pos = self._slide_start_pos(win, screen, offset)
        
        win.move(start_pos)
        win.show()
        win.raise_()
        win._is_sliding_in = True

        # 使用属性动画
        animation = QPropertyAnimation(win, b"pos")
        animation.setDuration(duration)
        animation.setStartValue(start_pos)
        animation.setEndValue(target_pos)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        
        # 动画结束后清理状态
        def on_slide_finished():
            if sip.isdeleted(win):
                return  # 动画期间便签被销毁：包装对象已失效，直接退出
            win._is_sliding_in = False
            self.update_sensor_visibility()
            # 延迟释放动画对象引用，避免每次召唤累积一个 QPropertyAnimation
            QTimer.singleShot(0, lambda: setattr(win, "_slide_animation", None)
                              if not sip.isdeleted(win) else None)
        animation.finished.connect(on_slide_finished)
        animation.start()
        
        # 保持引用防止被垃圾回收
        win._slide_animation = animation

    def update_sensor_visibility(self):
        """更新边缘传感器的显示状态"""
        if self.edge_sensor:
            self.edge_sensor.show()
            self.edge_sensor.raise_()
            self.edge_sensor.update() 

    # ================= 事件槽函数 =================
    
    @pyqtSlot()
    def create_new_window_slot(self):
        """唤醒便签（单例唤醒路径）：有隐藏的先召回，全部可见时才新建"""
        hidden_windows = [win for win in self.windows if win.isHidden()]
        if hidden_windows:
            # 与感应条点击一致的"收纳盒"滑出动画
            self.slide_out_all_windows()
            return

        self._create_blank_window(show=True)

    def create_new_memo(self):
        """真正新建一张空白便签（托盘菜单 / 标题栏 + 按钮）"""
        self._create_blank_window(show=True)

    def on_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_all_windows()

    def toggle_all_windows_visibility(self):
        if not self.windows:
            self.create_new_window_slot()
            return
            
        if any(win.isHidden() for win in self.windows):
            self.slide_out_all_windows()
        else:
            for win in self.windows:
                if hasattr(win, 'hide_memo'):
                    win.hide_memo()
        self.update_sensor_visibility()

    # ================= 系统级操作与清理 =================
    
    def toggle_auto_start(self, checked):
        if not AutoStartManager.set_enabled(checked):
            self.action_auto_start.setChecked(not checked)
            QMessageBox.warning(None, "QuickMemo 提示", 
                                "设置开机自启失败！\n可能被杀毒软件或系统权限拦截。")

    def _unregister_global_hotkey(self):
        """注销全局热键"""
        try:
            ctypes.windll.user32.UnregisterHotKey(None, HOTKEY_ID)
        except Exception as e:
            logging.error(f"全局热键注销失败: {e}")

    def discard_session_data(self, *args):
        """系统关机/注销时丢弃便签数据 (commitDataRequest 钩子)"""
        self._wipe_session_data()

    def _wipe_session_data(self):
        """清理便签配置文件（历史版本会写入 Documents/QuickMemo，现版本已不再产生）"""
        doc_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        config_dir = Path(doc_dir) / QuickMemo.APP_NAME

        if config_dir.exists():
            for file in config_dir.glob("settings_*"):
                try:
                    file.unlink()
                except Exception as e:
                    logging.warning(f"无法删除文件 {file}: {e}")

            try:
                if not any(config_dir.iterdir()):
                    config_dir.rmdir()
            except Exception:
                pass

    def quit_app(self):
        """安全退出应用程序（用完即走：不保存，直接清空）"""
        self._running = False

        if self.server_socket:
            try: self.server_socket.close()
            except Exception: pass

        self._unregister_global_hotkey()
        self._wipe_session_data()

        # Qt6 的 quit() 会先逐个关闭顶层窗口，而便签的 closeEvent 拦截关闭
        # （用于 Alt+F4 隐藏到托盘），会导致"几张便签就要点几次退出"。
        # exit() 直接结束事件循环，一次退出。
        self.app.exit(0)

