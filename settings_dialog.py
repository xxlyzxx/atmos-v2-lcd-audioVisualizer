"""Compact dark-themed popup dialog for brightness, rotation angle, gain, and decay rate."""

from __future__ import annotations

import gc
import queue
import threading
import time
import tkinter as tk
from typing import Callable, Optional


def _fmt_num(val: float, decimals: int = 2) -> str:
    s = f"{val:.{decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


class SettingsDialogManager:
    """Hosts Tkinter popups on one dedicated thread to avoid Tcl cross-thread issues."""

    def __init__(
        self,
        get_values: Callable[[], tuple[int, int, float, float]],
        apply_brightness: Callable[[int], None],
        apply_rotate: Callable[[int], None],
        apply_gain: Callable[[float], None],
        apply_decay: Callable[[float], None],
    ) -> None:
        self._get_values = get_values
        self._apply_brightness = apply_brightness
        self._apply_rotate = apply_rotate
        self._apply_gain = apply_gain
        self._apply_decay = apply_decay

        self._requests: queue.Queue[Optional[str]] = queue.Queue()
        self._active_root_lock = threading.Lock()
        self._active_root: Optional[tk.Tk] = None
        self._active_focus_cb: Optional[Callable[[str], None]] = None

        self._thread = threading.Thread(
            target=self._worker_loop, name="atmos-settings-ui", daemon=True
        )
        self._thread.start()

    def open(self, focus_field: str = "brightness") -> None:
        """Open the dialog (or focus it if already visible) without blocking Win32 tray."""
        with self._active_root_lock:
            root = self._active_root
            focus_cb = self._active_focus_cb
        if root is not None and focus_cb is not None:
            try:
                root.after(0, lambda: focus_cb(focus_field))
                return
            except Exception:
                pass
        self._requests.put(focus_field)

    def close(self) -> None:
        with self._active_root_lock:
            root = self._active_root
        if root is not None:
            try:
                root.after(0, root.destroy)
            except Exception:
                pass
        self._requests.put(None)

    def _worker_loop(self) -> None:
        while True:
            focus_field = self._requests.get()
            if focus_field is None:
                return
            while True:
                try:
                    nxt = self._requests.get_nowait()
                    if nxt is None:
                        return
                    focus_field = nxt
                except queue.Empty:
                    break
            try:
                self._show_modal(focus_field)
            except Exception:
                pass
            finally:
                with self._active_root_lock:
                    self._active_root = None
                    self._active_focus_cb = None
                gc.collect()

    def _show_modal(self, focus_field: str) -> None:
        orig_b, orig_r, orig_g, orig_d = self._get_values()
        orig_g = round(max(0.1, min(10.0, float(orig_g))), 2)
        orig_d = round(max(1.0, min(40.0, float(orig_d))), 1)

        committed = False
        syncing = False
        last_b_send = 0.0
        last_r_send = 0.0
        last_g_send = 0.0
        last_d_send = 0.0

        root = tk.Tk()
        root.title("ATMOS V2-LCD 参数调整")
        root.resizable(False, False)
        root.attributes("-topmost", True)

        bg = "#18181C"
        card_bg = "#222228"
        fg = "#F4F4F6"
        muted = "#A0A0AC"
        accent = "#FFFFFF"
        entry_bg = "#121216"
        border_col = "#3A3A44"

        root.configure(bg=bg)

        font_title = ("Microsoft YaHei UI", 10, "bold")
        font_body = ("Microsoft YaHei UI", 9)
        font_entry = ("Consolas", 11, "bold")

        b_text = tk.StringVar(value=str(orig_b))
        r_text = tk.StringVar(value=str(orig_r))
        g_text = tk.StringVar(value=_fmt_num(orig_g, 2))
        d_text = tk.StringVar(value=_fmt_num(orig_d, 1))
        b_scale_val = tk.IntVar(value=orig_b)
        r_scale_val = tk.IntVar(value=orig_r)
        g_scale_val = tk.DoubleVar(value=orig_g)
        d_scale_val = tk.DoubleVar(value=orig_d)
        err_text = tk.StringVar(value="")

        def parse_int(raw: str) -> Optional[int]:
            s = raw.strip()
            if not s or s in ("+", "-"):
                return None
            try:
                return int(s)
            except ValueError:
                return None

        def parse_float(raw: str) -> Optional[float]:
            s = raw.strip().rstrip("xX")
            if not s or s in ("+", "-", "."):
                return None
            try:
                return float(s)
            except ValueError:
                return None

        def send_brightness_live(val: int, force: bool = False) -> None:
            nonlocal last_b_send
            now = time.monotonic()
            if force or (now - last_b_send) >= 0.05:
                last_b_send = now
                self._apply_brightness(max(0, min(100, val)))

        def send_rotate_live(val: int, force: bool = False) -> None:
            nonlocal last_r_send
            now = time.monotonic()
            if force or (now - last_r_send) >= 0.03:
                last_r_send = now
                self._apply_rotate(val % 360)

        def send_gain_live(val: float, force: bool = False) -> None:
            nonlocal last_g_send
            now = time.monotonic()
            if force or (now - last_g_send) >= 0.03:
                last_g_send = now
                self._apply_gain(round(max(0.1, min(10.0, val)), 2))

        def send_decay_live(val: float, force: bool = False) -> None:
            nonlocal last_d_send
            now = time.monotonic()
            if force or (now - last_d_send) >= 0.03:
                last_d_send = now
                self._apply_decay(round(max(1.0, min(40.0, val)), 1))

        def on_b_scale(val_str: str) -> None:
            nonlocal syncing
            if syncing:
                return
            syncing = True
            try:
                v = int(float(val_str))
                b_text.set(str(v))
                err_text.set("")
                send_brightness_live(v)
            finally:
                syncing = False

        def on_r_scale(val_str: str) -> None:
            nonlocal syncing
            if syncing:
                return
            syncing = True
            try:
                v = int(float(val_str)) % 360
                r_text.set(str(v))
                err_text.set("")
                send_rotate_live(v)
            finally:
                syncing = False

        def on_g_scale(val_str: str) -> None:
            nonlocal syncing
            if syncing:
                return
            syncing = True
            try:
                v = round(max(0.1, min(10.0, float(val_str))), 2)
                g_text.set(_fmt_num(v, 2))
                err_text.set("")
                send_gain_live(v)
            finally:
                syncing = False

        def on_d_scale(val_str: str) -> None:
            nonlocal syncing
            if syncing:
                return
            syncing = True
            try:
                v = round(max(1.0, min(40.0, float(val_str))), 1)
                d_text.set(_fmt_num(v, 1))
                err_text.set("")
                send_decay_live(v)
            finally:
                syncing = False

        def on_b_entry(*_args) -> None:
            nonlocal syncing
            if syncing:
                return
            v = parse_int(b_text.get())
            if v is not None and 0 <= v <= 100:
                syncing = True
                try:
                    b_scale_val.set(v)
                    err_text.set("")
                    send_brightness_live(v)
                finally:
                    syncing = False

        def on_r_entry(*_args) -> None:
            nonlocal syncing
            if syncing:
                return
            v = parse_int(r_text.get())
            if v is not None:
                norm = v % 360
                syncing = True
                try:
                    r_scale_val.set(norm)
                    err_text.set("")
                    send_rotate_live(norm)
                finally:
                    syncing = False

        def on_g_entry(*_args) -> None:
            nonlocal syncing
            if syncing:
                return
            v = parse_float(g_text.get())
            if v is not None and 0.1 <= v <= 10.0:
                syncing = True
                try:
                    g_scale_val.set(round(v, 2))
                    err_text.set("")
                    send_gain_live(v)
                finally:
                    syncing = False

        def on_d_entry(*_args) -> None:
            nonlocal syncing
            if syncing:
                return
            v = parse_float(d_text.get())
            if v is not None and 1.0 <= v <= 40.0:
                syncing = True
                try:
                    d_scale_val.set(round(v, 1))
                    err_text.set("")
                    send_decay_live(v)
                finally:
                    syncing = False

        b_text.trace_add("write", on_b_entry)
        r_text.trace_add("write", on_r_entry)
        g_text.trace_add("write", on_g_entry)
        d_text.trace_add("write", on_d_entry)

        container = tk.Frame(root, bg=bg, padx=18, pady=14)
        container.pack(fill="both", expand=True)

        def build_card(title: str, var: tk.StringVar, scale_var, from_, to, res, cmd) -> tk.Entry:
            card = tk.Frame(
                container,
                bg=card_bg,
                padx=12,
                pady=9,
                highlightbackground=border_col,
                highlightthickness=1,
            )
            card.pack(fill="x", pady=(0, 9))

            top = tk.Frame(card, bg=card_bg)
            top.pack(fill="x")
            tk.Label(top, text=title, bg=card_bg, fg=fg, font=font_title).pack(side="left")
            entry = tk.Entry(
                top,
                textvariable=var,
                width=7,
                justify="center",
                bg=entry_bg,
                fg=accent,
                insertbackground=accent,
                relief="flat",
                highlightbackground=border_col,
                highlightcolor=accent,
                highlightthickness=1,
                font=font_entry,
            )
            entry.pack(side="right")

            slider = tk.Scale(
                card,
                from_=from_,
                to=to,
                resolution=res,
                orient="horizontal",
                variable=scale_var,
                command=cmd,
                showvalue=False,
                bg=card_bg,
                fg=fg,
                troughcolor=entry_bg,
                activebackground=accent,
                highlightthickness=0,
                bd=0,
                sliderlength=16,
                length=290,
            )
            slider.pack(fill="x", pady=(7, 0))
            return entry

        b_entry = build_card("亮度 (0–100%)", b_text, b_scale_val, 0, 100, 1, on_b_scale)
        r_entry = build_card("旋转角度 (0–359°)", r_text, r_scale_val, 0, 359, 1, on_r_scale)
        g_entry = build_card("灵敏度 (0.1–10.0x)", g_text, g_scale_val, 0.1, 10.0, 0.05, on_g_scale)
        d_entry = build_card("衰减速率 (1–40，越大越快)", d_text, d_scale_val, 1.0, 40.0, 0.5, on_d_scale)

        tk.Label(container, textvariable=err_text, bg=bg, fg="#FF7A7A", font=font_body).pack(anchor="w")

        def on_confirm(_event=None) -> None:
            nonlocal committed
            bv = parse_int(b_text.get())
            rv = parse_int(r_text.get())
            gv = parse_float(g_text.get())
            dv = parse_float(d_text.get())
            if bv is None or not (0 <= bv <= 100):
                err_text.set("亮度请输入 0 到 100 之间的整数")
                b_entry.focus_set()
                b_entry.select_range(0, "end")
                return
            if rv is None:
                err_text.set("旋转角度请输入整数（如 0、30、90、-45）")
                r_entry.focus_set()
                r_entry.select_range(0, "end")
                return
            if gv is None or not (0.1 <= gv <= 10.0):
                err_text.set("灵敏度请输入 0.1 到 10.0 之间的数值")
                g_entry.focus_set()
                g_entry.select_range(0, "end")
                return
            if dv is None or not (1.0 <= dv <= 40.0):
                err_text.set("衰减速率请输入 1 到 40 之间的数值")
                d_entry.focus_set()
                d_entry.select_range(0, "end")
                return

            send_brightness_live(bv, force=True)
            send_rotate_live(rv % 360, force=True)
            send_gain_live(gv, force=True)
            send_decay_live(dv, force=True)
            committed = True
            root.destroy()

        def on_cancel(_event=None) -> None:
            if not committed:
                self._apply_brightness(orig_b)
                self._apply_rotate(orig_r)
                self._apply_gain(orig_g)
                self._apply_decay(orig_d)
            root.destroy()

        btn_row = tk.Frame(container, bg=bg)
        btn_row.pack(fill="x", pady=(6, 0))

        tk.Label(btn_row, text="Enter 确定 · Esc 取消", bg=bg, fg=muted, font=font_body).pack(side="left")

        tk.Button(
            btn_row,
            text="取消",
            command=on_cancel,
            bg=card_bg,
            fg=fg,
            activebackground="#32323B",
            activeforeground=fg,
            relief="flat",
            padx=12,
            pady=4,
            font=font_body,
            cursor="hand2",
        ).pack(side="right", padx=(8, 0))

        tk.Button(
            btn_row,
            text="确定",
            command=on_confirm,
            bg="#FFFFFF",
            fg="#111114",
            activebackground="#DCDCE4",
            activeforeground="#111114",
            relief="flat",
            padx=14,
            pady=4,
            font=font_title,
            cursor="hand2",
        ).pack(side="right")

        root.bind("<Return>", on_confirm)
        root.bind("<Escape>", on_cancel)
        root.protocol("WM_DELETE_WINDOW", on_cancel)

        entry_map = {
            "brightness": b_entry,
            "rotate": r_entry,
            "gain": g_entry,
            "decay": d_entry,
        }

        def focus_target(field: str) -> None:
            root.deiconify()
            root.lift()
            root.focus_force()
            target = entry_map.get(field, b_entry)
            target.focus_set()
            target.select_range(0, "end")
            target.icursor("end")

        root.update_idletasks()
        w = root.winfo_reqwidth()
        h = root.winfo_reqheight()
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        root.geometry(f"{w}x{h}+{x}+{y}")

        with self._active_root_lock:
            self._active_root = root
            self._active_focus_cb = focus_target

        root.after(20, lambda: focus_target(focus_field))
        root.mainloop()

        del (
            b_text,
            r_text,
            g_text,
            d_text,
            b_scale_val,
            r_scale_val,
            g_scale_val,
            d_scale_val,
            err_text,
        )
