"""Minimalist white horizontal audio spectrum visualizer for ATMOS V2-LCD (480x480)."""

from __future__ import annotations

import argparse
import io
import signal
import sys
import time
from typing import Optional

import numpy as np
from PIL import Image, ImageDraw

from atmos_hid import AtmosLCD, KEEPALIVE_INTERVAL
from audio_spectrum import AudioSpectrumCapture, list_loopback_devices

SCREEN_SIZE = 480
CENTER_Y = SCREEN_SIZE // 2
_BLACK_JPEG_CACHE: Optional[bytes] = None


def render_black_frame(jpeg_quality: int = 80) -> bytes:
    """Return a cached 480x480 pure-black baseline JPEG frame."""
    global _BLACK_JPEG_CACHE
    if _BLACK_JPEG_CACHE is None:
        img = Image.new("RGB", (SCREEN_SIZE, SCREEN_SIZE), (0, 0, 0))
        buf = io.BytesIO()
        img.save(
            buf,
            format="JPEG",
            quality=jpeg_quality,
            subsampling=2,
            progressive=False,
            optimize=False,
        )
        _BLACK_JPEG_CACHE = buf.getvalue()
    return _BLACK_JPEG_CACHE


def render_frame(
    levels: np.ndarray,
    style: str = "bars",
    rotate: float = 0.0,
    jpeg_quality: int = 85,
) -> bytes:
    """Render a 480x480 pure-white horizontal spectrum visualizer as baseline JPEG."""
    img = Image.new("RGB", (SCREEN_SIZE, SCREEN_SIZE), (0, 0, 0))
    draw = ImageDraw.Draw(img)

    margin_x = 44
    span_w = SCREEN_SIZE - margin_x * 2
    max_half_h = 155

    n = len(levels)
    if style == "line":
        xs = np.linspace(margin_x, SCREEN_SIZE - margin_x, n)
        pts = [
            (float(x), CENTER_Y - float(lvl) * max_half_h)
            for x, lvl in zip(xs, levels)
        ]
        if len(pts) >= 2:
            draw.line(pts, fill=(255, 255, 255), width=3)
    else:
        # Crisp white horizontal baseline across the center
        draw.line(
            [(margin_x, CENTER_Y), (SCREEN_SIZE - margin_x, CENTER_Y)],
            fill=(255, 255, 255),
            width=2,
        )
        # Symmetric vertical white bars expanding from the center white line
        step = span_w / n
        bar_w = max(1, round(step * 0.14))
        for i, lvl in enumerate(levels):
            h = int(round(float(lvl) * max_half_h))
            if h < 1:
                continue
            cx = margin_x + (i + 0.5) * step
            x0 = int(round(cx - bar_w / 2))
            x1 = x0 + bar_w - 1
            y0 = CENTER_Y - h
            y1 = CENTER_Y + h
            draw.rectangle([x0, y0, x1, y1], fill=(255, 255, 255))

    if rotate % 360 != 0:
        img = img.rotate(-rotate, resample=Image.Resampling.BILINEAR, fillcolor=(0, 0, 0))

    buf = io.BytesIO()
    img.save(
        buf,
        format="JPEG",
        quality=jpeg_quality,
        subsampling=2,
        progressive=False,
        optimize=False,
    )
    return buf.getvalue()


def run_visualizer(args: argparse.Namespace) -> int:
    if args.list_devices:
        print("Available WASAPI Loopback audio devices:")
        for dev in list_loopback_devices():
            print(
                f"  [{dev['index']}] {dev['name']} "
                f"(ch={dev['maxInputChannels']}, sr={int(dev['defaultSampleRate'])})"
            )
        return 0

    if args.preview:
        # Generate a sample preview frame without touching the LCD
        x = np.linspace(0.0, 1.0, args.bars, dtype=np.float32)
        demo = np.clip(
            0.75 * np.exp(-((x - 0.25) / 0.16) ** 2)
            + 0.55 * np.exp(-((x - 0.62) / 0.14) ** 2)
            + 0.25 * np.sin(x * 16.0) ** 2,
            0.0,
            1.0,
        )
        jpg = render_frame(demo, style=args.style, rotate=args.rotate)
        with open(args.preview, "wb") as f:
            f.write(jpg)
        print(f"Saved preview JPEG ({len(jpg)} bytes) to {args.preview}")
        return 0

    stop_event = False

    def _on_signal(signum, frame):
        nonlocal stop_event
        stop_event = True

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    with AtmosLCD() as lcd:
        params = lcd.get_params()
        print(f"Connected to ATMOS V2-LCD ({lcd.path})")
        print(f"Device params: {params}")

        if args.test_device:
            print("Handshake and parameter query succeeded.")
            return 0

        if args.brightness is not None:
            lcd.set_brightness(args.brightness)
            print(f"Brightness set to {args.brightness}%")
        elif params.get("brightness", 100) == 0:
            print(
                "Note: device brightness is currently 0%. "
                "Pass --brightness 80 if the LCD appears off."
            )

        def _on_audio_switch(dev: Optional[dict]) -> None:
            if dev is None:
                print("[Audio] Output device disconnected, waiting for default device...")
            else:
                print(
                    f"[Audio] Switched to: [{dev['index']}] {dev['name']} "
                    f"({int(dev['defaultSampleRate'])} Hz, {int(dev['maxInputChannels'])} ch)"
                )

        auto_switch = (args.device is None) and (not args.no_auto_switch)
        with AudioSpectrumCapture(
            num_bands=args.bars,
            device_selector=args.device,
            gain=args.gain,
            decay=args.decay,
            sharpness=args.sharpness,
            auto_switch=auto_switch,
            on_device_change=_on_audio_switch,
        ) as audio:
            if audio.device_info is not None:
                print(
                    f"Listening audio: [{audio.device_info['index']}] "
                    f"{audio.device_info['name']} ({audio.sample_rate} Hz, {audio.channels} ch)"
                    + (" [auto-switch ON]" if auto_switch else " [locked]")
                )
            else:
                print("Listening audio: waiting for an active Windows default playback device...")
            print(
                f"Streaming {args.style} ({args.bars} bands, target {args.fps} fps, "
                f"rotate={args.rotate} deg). Press Ctrl+C to stop."
            )

            frame_interval = 1.0 / max(1, args.fps)
            start_ts = time.monotonic()
            last_frame_ts = start_ts
            next_frame_ts = start_ts
            next_keepalive = 0.0
            frames_sent = 0
            total_bytes = 0
            fps_window_start = start_ts
            fps_window_frames = 0

            try:
                while not stop_event:
                    now = time.monotonic()
                    if args.duration and (now - start_ts) >= args.duration:
                        break

                    if now >= next_keepalive:
                        lcd.keep_realtime_alive()
                        next_keepalive = time.monotonic() + KEEPALIVE_INTERVAL

                    dt = max(1e-3, min(0.1, now - last_frame_ts))
                    last_frame_ts = now

                    levels = audio.get_bands(dt=dt)
                    jpg = render_frame(
                        levels,
                        style=args.style,
                        rotate=args.rotate,
                    )
                    lcd.send_jpeg_frame(jpg)

                    frames_sent += 1
                    fps_window_frames += 1
                    total_bytes += len(jpg)

                    if now - fps_window_start >= 5.0:
                        actual_fps = fps_window_frames / (now - fps_window_start)
                        avg_kb = (total_bytes / max(1, frames_sent)) / 1024.0
                        print(
                            f"  streaming: {actual_fps:.1f} fps | avg frame {avg_kb:.1f} KB"
                        )
                        fps_window_start = now
                        fps_window_frames = 0

                    next_frame_ts += frame_interval
                    sleep_s = next_frame_ts - time.monotonic()
                    if sleep_s > 0:
                        time.sleep(sleep_s)
                    elif sleep_s < -frame_interval * 2:
                        next_frame_ts = time.monotonic()
            finally:
                try:
                    lcd.set_realtime(False)
                except Exception:
                    pass
                total_t = max(1e-3, time.monotonic() - start_ts)
                print(
                    f"Stopped. Sent {frames_sent} frames in {total_t:.1f}s "
                    f"({frames_sent / total_t:.1f} fps, avg {(total_bytes / max(1, frames_sent)) / 1024.0:.1f} KB)."
                )
    return 0


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Minimalist white horizontal audio spectrum visualizer for ATMOS V2-LCD."
    )
    p.add_argument(
        "--style",
        choices=["bars", "line"],
        default="bars",
        help="Visual style: symmetric vertical white bars on a white line ('bars') or continuous white curve ('line').",
    )
    p.add_argument("--bars", type=int, default=32, help="Number of frequency bands (default: 32).")
    p.add_argument("--fps", type=int, default=60, help="Target FPS (default: 60).")
    p.add_argument("--rotate", type=float, default=0.0, help="Clockwise rotation angle in degrees.")
    p.add_argument("--gain", type=float, default=1.0, help="Audio sensitivity multiplier (default: 1.0).")
    p.add_argument("--decay", type=float, default=14.0, help="Bar falloff/decay rate 1..40 (default: 14.0).")
    p.add_argument("--sharpness", type=float, default=1.3, help="Loudness expansion exponent (default: 1.3).")
    p.add_argument("--brightness", type=int, default=None, help="Optional screen brightness (0-100).")
    p.add_argument("--device", type=str, default=None, help="Pin to a specific WASAPI loopback device index or name substring.")
    p.add_argument(
        "--no-auto-switch",
        action="store_true",
        help="Disable automatic switching when the Windows default audio output device changes.",
    )
    p.add_argument("--duration", type=float, default=0.0, help="Auto-stop after N seconds (0 = run until Ctrl+C).")
    p.add_argument("--list-devices", action="store_true", help="List WASAPI loopback audio devices and exit.")
    p.add_argument("--test-device", action="store_true", help="Test HID handshake and query device params, then exit.")
    p.add_argument("--preview", type=str, default=None, help="Render a sample frame to a JPEG file and exit.")
    return p.parse_args(argv)


if __name__ == "__main__":
    sys.exit(run_visualizer(parse_args()))
