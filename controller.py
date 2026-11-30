"""Thread-safe background controller connecting ATMOS V2-LCD, WASAPI audio, and tray UI."""

from __future__ import annotations

from dataclasses import replace
import threading
import time
from typing import Callable, Optional

import numpy as np

from atmos_hid import AtmosLCD, KEEPALIVE_INTERVAL
from audio_spectrum import AudioSpectrumCapture, list_loopback_devices
from config import AppConfig, load_config, save_config
from visualizer import render_black_frame, render_frame


class VisualizerController:
    """Runs the 60 fps LCD streaming loop on a worker thread with safe live control."""

    def __init__(
        self,
        config: Optional[AppConfig] = None,
        on_status_change: Optional[Callable[[], None]] = None,
    ) -> None:
        self._cfg = (config or load_config()).clamp()
        self._on_status_change = on_status_change

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._worker: Optional[threading.Thread] = None

        # Pending commands processed exclusively on the worker thread
        self._pending_brightness: Optional[int] = self._cfg.brightness
        self._pending_audio_reconfig: bool = False
        self._user_wake_ts: float = time.monotonic()

        # Live runtime telemetry for tray menu & tooltip
        self._connected: bool = False
        self._screen_asleep: bool = False
        self._audio_device_label: str = "初始化中..."
        self._actual_fps: float = 0.0
        self._last_error: Optional[str] = None
        self._cached_loopbacks: list[str] = []

    def _notify(self) -> None:
        if self._on_status_change is not None:
            try:
                self._on_status_change()
            except Exception:
                pass

    def get_config(self) -> AppConfig:
        with self._lock:
            return replace(self._cfg)

    def get_status(self) -> dict:
        with self._lock:
            return {
                "connected": self._connected,
                "enabled": self._cfg.enabled,
                "asleep": self._screen_asleep,
                "brightness": self._cfg.brightness,
                "style": self._cfg.style,
                "rotate": self._cfg.rotate,
                "gain": self._cfg.gain,
                "decay": self._cfg.decay,
                "sharpness": self._cfg.sharpness,
                "silence_off_sec": self._cfg.silence_off_sec,
                "auto_switch": self._cfg.auto_switch,
                "device_name": self._cfg.device_name,
                "audio_device": self._audio_device_label,
                "fps": self._actual_fps,
                "error": self._last_error,
                "loopback_devices": list(self._cached_loopbacks),
            }

    def refresh_loopback_list(self) -> list[str]:
        try:
            names = [dev["name"] for dev in list_loopback_devices()]
        except Exception:
            names = []
        with self._lock:
            self._cached_loopbacks = names
        return names

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._cfg.enabled = bool(enabled)
            self._user_wake_ts = time.monotonic()
            save_config(self._cfg)
        self._wake_event.set()
        self._notify()

    def set_brightness(self, percent: int) -> None:
        val = max(0, min(100, int(percent)))
        with self._lock:
            self._cfg.brightness = val
            self._pending_brightness = val
            self._user_wake_ts = time.monotonic()
            save_config(self._cfg)
        self._wake_event.set()
        self._notify()

    def set_style(self, style: str) -> None:
        if style not in ("bars", "line"):
            return
        with self._lock:
            self._cfg.style = style
            self._user_wake_ts = time.monotonic()
            save_config(self._cfg)
        self._wake_event.set()
        self._notify()

    def set_rotate(self, degree: int) -> None:
        deg = int(degree) % 360
        with self._lock:
            self._cfg.rotate = deg
            self._user_wake_ts = time.monotonic()
            save_config(self._cfg)
        self._wake_event.set()
        self._notify()

    def set_gain(self, gain: float) -> None:
        g = round(max(0.1, min(10.0, float(gain))), 2)
        with self._lock:
            self._cfg.gain = g
            self._user_wake_ts = time.monotonic()
            save_config(self._cfg)
        self._wake_event.set()
        self._notify()

    def set_decay(self, decay: float) -> None:
        d = round(max(1.0, min(40.0, float(decay))), 1)
        with self._lock:
            self._cfg.decay = d
            self._user_wake_ts = time.monotonic()
            save_config(self._cfg)
        self._wake_event.set()
        self._notify()

    def set_silence_off(self, seconds: float) -> None:
        sec = round(max(0.0, min(600.0, float(seconds))), 1)
        with self._lock:
            self._cfg.silence_off_sec = sec
            self._user_wake_ts = time.monotonic()
            save_config(self._cfg)
        self._wake_event.set()
        self._notify()

    def set_audio_source(self, auto_switch: bool, device_name: Optional[str] = None) -> None:
        with self._lock:
            self._cfg.auto_switch = bool(auto_switch)
            self._cfg.device_name = None if auto_switch else device_name
            self._pending_audio_reconfig = True
            save_config(self._cfg)
        self._wake_event.set()
        self._notify()

    def start(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop_event.clear()
        self._worker = threading.Thread(
            target=self._run_loop, name="atmos-visualizer-worker", daemon=True
        )
        self._worker.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self._worker is not None:
            self._worker.join(timeout=4.0)
            self._worker = None

    def _short_device_name(self, dev: Optional[dict]) -> str:
        if not dev:
            return "等待音频输出设备..."
        name = str(dev.get("name", "未知设备"))
        return name.replace(" [Loopback]", "").strip()

    def _open_audio(self) -> AudioSpectrumCapture:
        cfg = self.get_config()
        selector = None if cfg.auto_switch else cfg.device_name

        def _on_audio_change(dev: Optional[dict]) -> None:
            label = self._short_device_name(dev)
            with self._lock:
                self._audio_device_label = label
            self.refresh_loopback_list()
            self._notify()

        cap = AudioSpectrumCapture(
            num_bands=cfg.bars,
            device_selector=selector,
            gain=cfg.gain,
            decay=cfg.decay,
            sharpness=cfg.sharpness,
            auto_switch=cfg.auto_switch,
            on_device_change=_on_audio_change,
        )
        cap.start()
        with self._lock:
            self._audio_device_label = self._short_device_name(cap.device_info)
        self.refresh_loopback_list()
        self._notify()
        return cap

    def _run_loop(self) -> None:
        audio: Optional[AudioSpectrumCapture] = None
        lcd: Optional[AtmosLCD] = None
        realtime_active = False
        screen_asleep = False

        try:
            audio = self._open_audio()
        except Exception as exc:
            with self._lock:
                self._audio_device_label = f"音频初始化失败: {exc}"
            self._notify()

        try:
            while not self._stop_event.is_set():
                # Handle pending audio source reconfiguration
                with self._lock:
                    need_audio_reconfig = self._pending_audio_reconfig
                    self._pending_audio_reconfig = False
                    current_gain = self._cfg.gain
                    current_decay = self._cfg.decay
                    current_sharpness = self._cfg.sharpness

                if need_audio_reconfig:
                    if audio is not None:
                        audio.close()
                        audio = None
                    try:
                        audio = self._open_audio()
                    except Exception as exc:
                        with self._lock:
                            self._audio_device_label = f"音频切换失败: {exc}"
                        self._notify()
                elif audio is not None:
                    audio.gain = current_gain
                    audio.decay = current_decay
                    audio.sharpness = current_sharpness

                # Ensure HID connection
                if lcd is None:
                    try:
                        lcd = AtmosLCD()
                        lcd.get_params()
                        screen_asleep = False
                        with self._lock:
                            self._connected = True
                            self._screen_asleep = False
                            self._last_error = None
                            self._pending_brightness = self._cfg.brightness
                        self._notify()
                    except Exception as exc:
                        with self._lock:
                            self._connected = False
                            self._screen_asleep = False
                            self._actual_fps = 0.0
                            self._last_error = str(exc)
                        self._notify()
                        self._stop_event.wait(2.0)
                        continue

                # Apply pending brightness even while paused
                with self._lock:
                    req_brightness = self._pending_brightness
                    self._pending_brightness = None
                    cfg = replace(self._cfg)

                try:
                    if req_brightness is not None:
                        lcd.set_brightness(req_brightness)

                    if not cfg.enabled:
                        if screen_asleep:
                            lcd.set_brightness(cfg.brightness)
                            screen_asleep = False
                            with self._lock:
                                self._screen_asleep = False
                        if realtime_active:
                            lcd.set_realtime(False)
                            realtime_active = False
                            with self._lock:
                                self._actual_fps = 0.0
                            self._notify()
                        self._wake_event.wait(0.25)
                        self._wake_event.clear()
                        continue

                    # Active streaming session
                    frame_interval = 1.0 / max(10, cfg.fps)
                    next_keepalive = 0.0
                    last_frame_ts = time.monotonic()
                    next_frame_ts = last_frame_ts
                    last_activity_ts = last_frame_ts
                    sleep_enter_ts = 0.0
                    fps_window_start = last_frame_ts
                    fps_window_frames = 0

                    while not self._stop_event.is_set():
                        with self._lock:
                            cfg = replace(self._cfg)
                            req_b = self._pending_brightness
                            self._pending_brightness = None
                            audio_reconfig = self._pending_audio_reconfig
                            user_wake_ts = self._user_wake_ts

                        if not cfg.enabled or audio_reconfig:
                            break

                        if audio is not None:
                            audio.gain = cfg.gain
                            audio.decay = cfg.decay
                            audio.sharpness = cfg.sharpness

                        now = time.monotonic()
                        if now >= next_keepalive:
                            lcd.keep_realtime_alive()
                            realtime_active = True
                            next_keepalive = time.monotonic() + KEEPALIVE_INTERVAL

                        has_sound = (audio is not None) and audio.has_recent_sound(0.2)

                        # Silence auto-off sleep state
                        if screen_asleep:
                            should_wake = (
                                cfg.silence_off_sec <= 0.0
                                or has_sound
                                or user_wake_ts > sleep_enter_ts
                            )
                            if not should_wake:
                                self._wake_event.wait(0.03)
                                self._wake_event.clear()
                                continue

                            # Wake immediately: push fresh frame first, then restore backlight
                            screen_asleep = False
                            last_activity_ts = now
                            last_frame_ts = now
                            next_frame_ts = now
                            fps_window_start = now
                            fps_window_frames = 0

                            levels = (
                                audio.get_bands(dt=frame_interval)
                                if audio is not None
                                else np.zeros(cfg.bars, dtype=np.float32)
                            )
                            jpg = render_frame(levels, style=cfg.style, rotate=cfg.rotate)
                            lcd.send_jpeg_frame(jpg)
                            lcd.set_brightness(cfg.brightness)
                            with self._lock:
                                self._screen_asleep = False
                            self._notify()
                            continue

                        if req_b is not None:
                            lcd.set_brightness(req_b)

                        dt = max(1e-3, min(0.1, now - last_frame_ts))
                        last_frame_ts = now

                        if audio is not None:
                            levels = audio.get_bands(dt=dt)
                        else:
                            levels = np.zeros(cfg.bars, dtype=np.float32)

                        if has_sound or float(np.max(levels)) > 0.0 or user_wake_ts > last_activity_ts:
                            last_activity_ts = now
                        elif (
                            cfg.silence_off_sec > 0.0
                            and (now - last_activity_ts) >= cfg.silence_off_sec
                        ):
                            # Smoothly go dark: black frame + backlight off (0%)
                            lcd.send_jpeg_frame(render_black_frame())
                            lcd.set_brightness(0)
                            screen_asleep = True
                            sleep_enter_ts = now
                            with self._lock:
                                self._screen_asleep = True
                                self._actual_fps = 0.0
                            self._notify()
                            continue

                        jpg = render_frame(
                            levels,
                            style=cfg.style,
                            rotate=cfg.rotate,
                        )
                        lcd.send_jpeg_frame(jpg)
                        fps_window_frames += 1

                        if now - fps_window_start >= 2.0:
                            fps_val = fps_window_frames / (now - fps_window_start)
                            with self._lock:
                                self._actual_fps = fps_val
                            fps_window_start = now
                            fps_window_frames = 0

                        next_frame_ts += frame_interval
                        sleep_s = next_frame_ts - time.monotonic()
                        if sleep_s > 0:
                            time.sleep(sleep_s)
                        elif sleep_s < -frame_interval * 2:
                            next_frame_ts = time.monotonic()

                except Exception as exc:
                    realtime_active = False
                    screen_asleep = False
                    if lcd is not None:
                        try:
                            lcd.close()
                        except Exception:
                            pass
                        lcd = None
                    with self._lock:
                        self._connected = False
                        self._screen_asleep = False
                        self._actual_fps = 0.0
                        self._last_error = str(exc)
                    self._notify()
                    self._stop_event.wait(2.0)
        finally:
            if lcd is not None:
                try:
                    if screen_asleep:
                        lcd.set_brightness(self.get_config().brightness)
                except Exception:
                    pass
                try:
                    if realtime_active:
                        lcd.set_realtime(False)
                except Exception:
                    pass
                try:
                    lcd.close()
                except Exception:
                    pass
            if audio is not None:
                try:
                    audio.close()
                except Exception:
                    pass
