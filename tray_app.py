"""Native Windows system tray application for ATMOS V2-LCD audio visualizer."""

from __future__ import annotations

import argparse
import ctypes
import signal
import sys
import threading
import traceback
from typing import Callable, Optional

import win32api
import win32con
import win32event
import win32gui
import winerror

from config import APP_DIR, get_autostart, load_config, set_autostart
from controller import VisualizerController
from settings_dialog import SettingsDialogManager
from tray_icons import ensure_tray_icons

WM_TRAYICON = win32con.WM_USER + 20
WM_APP_REFRESH = win32con.WM_USER + 21
TRAY_ICON_UID = 1
MUTEX_NAME = "Local\\AtmosVisualizerTrayMutex"
ERROR_LOG_PATH = APP_DIR / "tray_error.log"


def _log_error(context: str, exc: BaseException) -> None:
    try:
        with open(ERROR_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"[{context}] {exc!r}\n")
            f.write("".join(traceback.format_exception(exc)))
            f.write("\n")
    except Exception:
        pass

BRIGHTNESS_PRESETS = [
    (0, "关闭 (0%)"),
    (20, "20%"),
    (40, "40%"),
    (60, "60%"),
    (80, "80%"),
    (100, "100%"),
]

STYLE_PRESETS = [
    ("bars", "对称频谱条 (bars)"),
    ("line", "纯白横线波 (line)"),
]

ROTATE_PRESETS = [0, 90, 180, 270]

GAIN_PRESETS = [
    (0.5, "柔和 (0.5x)"),
    (1.0, "标准 (1.0x)"),
    (2.0, "增强 (2.0x)"),
    (4.0, "高敏 (4.0x)"),
    (6.0, "超高敏 (6.0x)"),
]

DECAY_PRESETS = [
    (3.0, "极慢拖尾 (3)"),
    (8.0, "柔和回落 (8)"),
    (14.0, "标准 (14)"),
    (24.0, "干脆利落 (24)"),
    (36.0, "极速回弹 (36)"),
]

SILENCE_OFF_PRESETS = [
    (0.0, "关闭 (常亮)"),
    (3.0, "3 秒后熄屏"),
    (5.0, "5 秒后熄屏"),
    (10.0, "10 秒后熄屏"),
    (30.0, "30 秒后熄屏"),
    (60.0, "60 秒后熄屏"),
]


class AtmosTrayApp:
    """Win32 system tray icon with dynamic right-click menu for ATMOS V2-LCD."""

    def __init__(self) -> None:
        self.hwnd: Optional[int] = None
        self.wm_taskbar_created = win32gui.RegisterWindowMessage("TaskbarCreated")
        self._icon_added = False
        self._closing = False

        active_ico, paused_ico = ensure_tray_icons()
        cx = win32api.GetSystemMetrics(win32con.SM_CXSMICON)
        cy = win32api.GetSystemMetrics(win32con.SM_CYSMICON)
        self._hicon_active = win32gui.LoadImage(
            0, str(active_ico), win32con.IMAGE_ICON, cx, cy, win32con.LR_LOADFROMFILE
        )
        self._hicon_paused = win32gui.LoadImage(
            0, str(paused_ico), win32con.IMAGE_ICON, cx, cy, win32con.LR_LOADFROMFILE
        )

        self.controller = VisualizerController(
            config=load_config(),
            on_status_change=self._request_tray_refresh,
        )
        self.dialog = SettingsDialogManager(
            get_values=lambda: (
                self.controller.get_config().brightness,
                self.controller.get_config().rotate,
                self.controller.get_config().gain,
                self.controller.get_config().decay,
            ),
            apply_brightness=self.controller.set_brightness,
            apply_rotate=self.controller.set_rotate,
            apply_gain=self.controller.set_gain,
            apply_decay=self.controller.set_decay,
        )

    def _request_tray_refresh(self) -> None:
        hwnd = self.hwnd
        if hwnd and not self._closing:
            try:
                win32gui.PostMessage(hwnd, WM_APP_REFRESH, 0, 0)
            except Exception:
                pass

    def _current_icon_and_tip(self) -> tuple[int, str]:
        st = self.controller.get_status()
        is_running = st["connected"] and st["enabled"] and not st["asleep"]
        hicon = self._hicon_active if is_running else self._hicon_paused

        if not st["connected"]:
            state_txt = "未连接"
        elif not st["enabled"]:
            state_txt = "已暂停"
        elif st["asleep"]:
            state_txt = "静音熄屏"
        else:
            state_txt = f"亮度 {st['brightness']}%"

        tip = f"ATMOS V2-LCD · {state_txt}\n{st['audio_device']}"
        return hicon, tip[:120]

    def _add_tray_icon(self) -> None:
        if not self.hwnd:
            return
        hicon, tip = self._current_icon_and_tip()
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        nid = (self.hwnd, TRAY_ICON_UID, flags, WM_TRAYICON, hicon, tip)
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
            self._icon_added = True
        except Exception as exc:
            self._icon_added = False
            _log_error("NIM_ADD", exc)

    def _update_tray_icon(self) -> None:
        if not self.hwnd or not self._icon_added:
            return
        hicon, tip = self._current_icon_and_tip()
        flags = win32gui.NIF_ICON | win32gui.NIF_TIP
        nid = (self.hwnd, TRAY_ICON_UID, flags, WM_TRAYICON, hicon, tip)
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
        except Exception:
            self._add_tray_icon()

    def _remove_tray_icon(self) -> None:
        if self.hwnd and self._icon_added:
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self.hwnd, TRAY_ICON_UID))
            except Exception:
                pass
            self._icon_added = False

    def _build_menu(self) -> tuple[int, dict[int, Callable[[], None]]]:
        st = self.controller.get_status()
        menu = win32gui.CreatePopupMenu()
        actions: dict[int, Callable[[], None]] = {}
        next_id = 1000

        def add_item(
            parent: int,
            label: str,
            action: Optional[Callable[[], None]] = None,
            checked: bool = False,
            disabled: bool = False,
        ) -> None:
            nonlocal next_id
            cmd_id = next_id
            next_id += 1
            flags = win32con.MF_STRING
            if checked:
                flags |= win32con.MF_CHECKED
            if disabled:
                flags |= win32con.MF_GRAYED
            win32gui.AppendMenu(parent, flags, cmd_id, label)
            if action is not None:
                actions[cmd_id] = action

        # 1. Read-only live status header
        if not st["connected"]:
            hdr = "ATMOS V2-LCD · 未连接 (重连中)"
        elif not st["enabled"]:
            hdr = "ATMOS V2-LCD · 已暂停"
        elif st["asleep"]:
            hdr = "ATMOS V2-LCD · 静音熄屏中"
        elif st["fps"] >= 1.0:
            hdr = f"ATMOS V2-LCD · 运行中 ({st['fps']:.0f} fps)"
        else:
            hdr = "ATMOS V2-LCD · 运行中"
        add_item(menu, hdr, disabled=True)

        mode_tag = "自动" if st["auto_switch"] else "已锁定"
        add_item(menu, f"音频: {st['audio_device']} ({mode_tag})", disabled=True)
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")

        # 2. Quick enable/pause toggle
        add_item(
            menu,
            "启用律动显示",
            action=lambda cur=st["enabled"]: self.controller.set_enabled(not cur),
            checked=st["enabled"],
        )

        # 3. Brightness submenu
        b_menu = win32gui.CreatePopupMenu()
        cur_b = st["brightness"]
        add_item(
            b_menu,
            "输入自定义亮度...",
            action=lambda: self.dialog.open("brightness"),
        )
        win32gui.AppendMenu(b_menu, win32con.MF_SEPARATOR, 0, "")
        for val, label in BRIGHTNESS_PRESETS:
            add_item(
                b_menu,
                label,
                action=lambda v=val: self.controller.set_brightness(v),
                checked=(cur_b == val),
            )
        win32gui.AppendMenu(b_menu, win32con.MF_SEPARATOR, 0, "")
        add_item(
            b_menu,
            "调亮 +10%",
            action=lambda v=min(100, cur_b + 10): self.controller.set_brightness(v),
            disabled=(cur_b >= 100),
        )
        add_item(
            b_menu,
            "调暗 -10%",
            action=lambda v=max(0, cur_b - 10): self.controller.set_brightness(v),
            disabled=(cur_b <= 0),
        )
        win32gui.AppendMenu(menu, win32con.MF_POPUP, b_menu, f"亮度 ({cur_b}%)")

        # 4. Visual style submenu
        s_menu = win32gui.CreatePopupMenu()
        for key, label in STYLE_PRESETS:
            add_item(
                s_menu,
                label,
                action=lambda k=key: self.controller.set_style(k),
                checked=(st["style"] == key),
            )
        win32gui.AppendMenu(menu, win32con.MF_POPUP, s_menu, "样式")

        # 5. Rotation submenu
        r_menu = win32gui.CreatePopupMenu()
        add_item(
            r_menu,
            "输入自定义角度...",
            action=lambda: self.dialog.open("rotate"),
        )
        win32gui.AppendMenu(r_menu, win32con.MF_SEPARATOR, 0, "")
        for deg in ROTATE_PRESETS:
            add_item(
                r_menu,
                f"{deg}°",
                action=lambda d=deg: self.controller.set_rotate(d),
                checked=(st["rotate"] == deg),
            )
        win32gui.AppendMenu(menu, win32con.MF_POPUP, r_menu, f"旋转角度 ({st['rotate']}°)")

        # 6. Sensitivity / gain submenu
        g_menu = win32gui.CreatePopupMenu()
        cur_g = st["gain"]
        add_item(
            g_menu,
            "无极调节 / 自定义灵敏度...",
            action=lambda: self.dialog.open("gain"),
        )
        win32gui.AppendMenu(g_menu, win32con.MF_SEPARATOR, 0, "")
        for gval, label in GAIN_PRESETS:
            add_item(
                g_menu,
                label,
                action=lambda g=gval: self.controller.set_gain(g),
                checked=(abs(cur_g - gval) < 0.03),
            )
        g_disp = f"{cur_g:.2f}".rstrip("0").rstrip(".") if cur_g % 1 else f"{cur_g:.1f}"
        win32gui.AppendMenu(menu, win32con.MF_POPUP, g_menu, f"灵敏度 ({g_disp}x)")

        # 6b. Decay rate submenu
        d_menu = win32gui.CreatePopupMenu()
        cur_d = st["decay"]
        add_item(
            d_menu,
            "无极调节 / 自定义衰减...",
            action=lambda: self.dialog.open("decay"),
        )
        win32gui.AppendMenu(d_menu, win32con.MF_SEPARATOR, 0, "")
        for dval, label in DECAY_PRESETS:
            add_item(
                d_menu,
                label,
                action=lambda d=dval: self.controller.set_decay(d),
                checked=(abs(cur_d - dval) < 0.25),
            )
        d_disp = f"{cur_d:.1f}".rstrip("0").rstrip(".")
        win32gui.AppendMenu(menu, win32con.MF_POPUP, d_menu, f"衰减速率 ({d_disp})")

        # 6c. Auto screen-off on silence submenu
        so_menu = win32gui.CreatePopupMenu()
        cur_so = st["silence_off_sec"]
        for sval, label in SILENCE_OFF_PRESETS:
            add_item(
                so_menu,
                label,
                action=lambda s=sval: self.controller.set_silence_off(s),
                checked=(abs(cur_so - sval) < 0.25),
            )
        so_disp = "关" if cur_so <= 0 else f"{int(round(cur_so))}秒"
        win32gui.AppendMenu(menu, win32con.MF_POPUP, so_menu, f"无音乐熄屏 ({so_disp})")

        # 7. Audio source submenu
        a_menu = win32gui.CreatePopupMenu()
        add_item(
            a_menu,
            "自动跟随系统默认输出",
            action=lambda: self.controller.set_audio_source(True, None),
            checked=st["auto_switch"],
        )
        loopbacks = st["loopback_devices"]
        if loopbacks:
            win32gui.AppendMenu(a_menu, win32con.MF_SEPARATOR, 0, "")
            for dev_name in loopbacks:
                short = dev_name.replace(" [Loopback]", "").strip()
                is_selected = (not st["auto_switch"]) and (st["device_name"] == dev_name)
                add_item(
                    a_menu,
                    short,
                    action=lambda n=dev_name: self.controller.set_audio_source(False, n),
                    checked=is_selected,
                )
        win32gui.AppendMenu(menu, win32con.MF_POPUP, a_menu, "音频源")

        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")

        # 8. Autostart & Exit
        autostart_on = get_autostart()
        add_item(
            menu,
            "开机自动启动",
            action=lambda cur=autostart_on: set_autostart(not cur),
            checked=autostart_on,
        )
        add_item(menu, "退出", action=self.request_quit)

        return menu, actions

    def _show_context_menu(self) -> None:
        if not self.hwnd:
            return
        menu, actions = self._build_menu()
        try:
            win32gui.SetForegroundWindow(self.hwnd)
        except Exception:
            pass
        pos = win32gui.GetCursorPos()
        flags = (
            win32con.TPM_LEFTALIGN
            | win32con.TPM_BOTTOMALIGN
            | win32con.TPM_RIGHTBUTTON
            | win32con.TPM_RETURNCMD
        )
        try:
            cmd = win32gui.TrackPopupMenu(menu, flags, pos[0], pos[1], 0, self.hwnd, None)
            win32gui.PostMessage(self.hwnd, win32con.WM_NULL, 0, 0)
        finally:
            win32gui.DestroyMenu(menu)

        if cmd and cmd in actions:
            try:
                actions[cmd]()
            except Exception:
                pass
            self._update_tray_icon()

    def request_quit(self) -> None:
        if self.hwnd and not self._closing:
            win32gui.PostMessage(self.hwnd, win32con.WM_CLOSE, 0, 0)

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == self.wm_taskbar_created:
            self._add_tray_icon()
            return 0

        if msg == WM_APP_REFRESH:
            self._update_tray_icon()
            return 0

        if msg == WM_TRAYICON:
            if lparam == win32con.WM_RBUTTONUP:
                self._show_context_menu()
            elif lparam == win32con.WM_LBUTTONDBLCLK:
                cur = self.controller.get_config().enabled
                self.controller.set_enabled(not cur)
            return 0

        if msg in (win32con.WM_CLOSE, win32con.WM_ENDSESSION):
            self._closing = True
            self.dialog.close()
            self._remove_tray_icon()
            self.controller.stop()
            win32gui.DestroyWindow(hwnd)
            return 0

        if msg == win32con.WM_DESTROY:
            self._remove_tray_icon()
            win32gui.PostQuitMessage(0)
            return 0

        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def run(self, test_seconds: float = 0.0) -> int:
        hinst = win32api.GetModuleHandle(None)
        class_name = "AtmosVisualizerTrayWnd"

        wc = win32gui.WNDCLASS()
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        wc.lpfnWndProc = self._wndproc

        try:
            win32gui.RegisterClass(wc)
        except win32gui.error:
            pass

        self.hwnd = win32gui.CreateWindow(
            class_name,
            "ATMOS V2-LCD Visualizer",
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            hinst,
            None,
        )

        self._add_tray_icon()
        self.controller.start()

        if test_seconds > 0:
            threading.Timer(test_seconds, self.request_quit).start()

        try:
            win32gui.PumpMessages()
        finally:
            self._closing = True
            self._remove_tray_icon()
            self.controller.stop()
            for hicon in (self._hicon_active, self._hicon_paused):
                try:
                    win32gui.DestroyIcon(hicon)
                except Exception:
                    pass
        return 0


def main(argv: Optional[list[str]] = None) -> int:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="ATMOS V2-LCD System Tray Visualizer")
    parser.add_argument(
        "--test-seconds",
        type=float,
        default=0.0,
        help="Automatically exit after N seconds (for smoke testing).",
    )
    args = parser.parse_args(argv)

    mutex = win32event.CreateMutex(None, False, MUTEX_NAME)
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        return 0

    app = AtmosTrayApp()

    def _on_sig(signum, frame):
        app.request_quit()

    try:
        signal.signal(signal.SIGINT, _on_sig)
        signal.signal(signal.SIGTERM, _on_sig)
    except Exception:
        pass

    try:
        return app.run(test_seconds=args.test_seconds)
    except Exception as exc:
        _log_error("main", exc)
        return 1
    finally:
        win32api.CloseHandle(mutex)


if __name__ == "__main__":
    sys.exit(main())
