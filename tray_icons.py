"""Generate crisp multi-resolution Windows .ico files for the system tray."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from config import APP_DIR

ASSETS_DIR = APP_DIR / "assets"
ACTIVE_ICON_PATH = ASSETS_DIR / "atmos_active.ico"
PAUSED_ICON_PATH = ASSETS_DIR / "atmos_paused.ico"
ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64)]


def _draw_icon(active: bool) -> Image.Image:
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Dark rounded square badge
    bg = (18, 18, 22, 255) if active else (36, 36, 40, 235)
    border = (220, 220, 230, 255) if active else (120, 120, 128, 255)
    draw.rounded_rectangle([12, 12, size - 13, size - 13], radius=56, fill=bg, outline=border, width=10)

    fg = (255, 255, 255, 255) if active else (145, 145, 152, 255)
    cy = size // 2

    # Horizontal baseline
    draw.line([(42, cy), (size - 42, cy)], fill=fg, width=10)

    if active:
        # 5 crisp symmetric audio spectrum bars
        heights = [28, 66, 86, 54, 34]
        xs = [64, 96, 128, 160, 192]
        half_w = 9
        for x, h in zip(xs, heights):
            draw.rounded_rectangle(
                [x - half_w, cy - h, x + half_w, cy + h],
                radius=6,
                fill=fg,
            )

    return img


def ensure_tray_icons() -> tuple[Path, Path]:
    """Create tray .ico files if missing and return (active_path, paused_path)."""
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    if not ACTIVE_ICON_PATH.exists():
        _draw_icon(active=True).save(ACTIVE_ICON_PATH, format="ICO", sizes=ICO_SIZES)
    if not PAUSED_ICON_PATH.exists():
        _draw_icon(active=False).save(PAUSED_ICON_PATH, format="ICO", sizes=ICO_SIZES)
    return ACTIVE_ICON_PATH, PAUSED_ICON_PATH
