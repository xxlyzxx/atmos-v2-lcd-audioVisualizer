"""Configuration persistence and Windows autostart helpers for ATMOS Visualizer."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import sys
from typing import Optional
import winreg

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "AtmosVisualizer"

VALID_STYLES = ("bars", "line")
VALID_ROTATIONS = (0, 90, 180, 270)


@dataclass
class AppConfig:
    brightness: int = 80
    style: str = "bars"
    bars: int = 32
    fps: int = 60
    rotate: int = 0
    gain: float = 1.0
    decay: float = 14.0
    sharpness: float = 1.3
    silence_off_sec: float = 5.0
    auto_switch: bool = True
    device_name: Optional[str] = None
    enabled: bool = True

    def clamp(self) -> "AppConfig":
        self.brightness = max(0, min(100, int(self.brightness)))
        if self.style not in VALID_STYLES:
            self.style = "bars"
        self.bars = max(8, min(64, int(self.bars)))
        self.fps = max(10, min(60, int(self.fps)))
        self.rotate = int(self.rotate) % 360
        self.gain = round(max(0.1, min(10.0, float(self.gain))), 2)
        self.decay = round(max(1.0, min(40.0, float(self.decay))), 1)
        self.sharpness = round(max(0.5, min(4.0, float(self.sharpness))), 2)
        self.silence_off_sec = round(max(0.0, min(600.0, float(self.silence_off_sec))), 1)
        self.auto_switch = bool(self.auto_switch)
        self.enabled = bool(self.enabled)
        return self


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    if not path.exists():
        return AppConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        cfg = AppConfig(
            brightness=raw.get("brightness", 80),
            style=raw.get("style", "bars"),
            bars=raw.get("bars", 32),
            fps=raw.get("fps", 60),
            rotate=raw.get("rotate", 0),
            gain=raw.get("gain", 1.0),
            decay=raw.get("decay", 14.0),
            sharpness=raw.get("sharpness", 1.3),
            silence_off_sec=raw.get("silence_off_sec", 5.0),
            auto_switch=raw.get("auto_switch", True),
            device_name=raw.get("device_name", None),
            enabled=raw.get("enabled", True),
        )
        return cfg.clamp()
    except Exception:
        return AppConfig()


def save_config(cfg: AppConfig, path: Path = CONFIG_PATH) -> None:
    cfg.clamp()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(asdict(cfg), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tmp.replace(path)


def _pythonw_executable() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe":
        pyw = exe.with_name("pythonw.exe")
        if pyw.exists():
            return str(pyw)
    return str(exe)


def get_autostart() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_VALUE_NAME)
            return bool(val)
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            script = APP_DIR / "tray_app.py"
            cmd = f'"{_pythonw_executable()}" "{script}"'
            winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, RUN_VALUE_NAME)
            except FileNotFoundError:
                pass
