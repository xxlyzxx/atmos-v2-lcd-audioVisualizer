# ATMOS V2-LCD Audio Visualizer

A lightweight, native Windows real-time audio spectrum visualizer for the **Cooler Master MasterLiquid ATMOS V2-LCD** (`VID 0x2516`, `PID 0x0222`).

It captures system playback audio via Windows WASAPI Loopback, applies **ISO 226 (70 phon)** equal-loudness weighting, and streams minimalist 480×480 pure-white spectrum frames directly to the cooler LCD over user-space Windows HID at up to 60 fps.

## Features

- **Direct Windows HID Streaming**: Communicates directly with the ATMOS V2-LCD vendor HID interface (`MI_00`) via Win32 `ctypes` overlapped I/O — no custom driver installation required.
- **WASAPI Loopback + Auto Device Switching**: Captures any system audio output and automatically follows Windows default playback device changes (e.g., switching between speakers and headphones).
- **Perceptually Balanced DSP**:
  - `20 Hz – 20 kHz` logarithmic 32-band layout with 4096-point FFT
  - Hann-window Parseval band RMS energy
  - ISO 226:2003 (70 phon) equal-loudness contour weighting
  - Adaptive AGC, configurable loudness expansion exponent (`sharpness`), and stepless decay rate (`1–40`)
- **Native System Tray App**:
  - Double-click tray icon to pause/resume
  - Right-click menu for brightness, style (`bars` / `line`), rotation (`0–359°`), sensitivity, decay rate, audio source selection, and Windows autostart
  - Dark-themed live-preview settings dialog (`Enter` to save, `Esc` to revert)
- **Standalone CLI Mode**: Supports device diagnostics, offline JPEG preview rendering, and scripted launches via `visualizer.py`.

## Requirements

- **OS**: Windows 10 / 11
- **Hardware**: Cooler Master MasterLiquid ATMOS V2-LCD (`USB\VID_2516&PID_0222`)
- **Python**: 3.10 or later

> **Important**: Close Cooler Master's official **MasterCTRL / `CMTrayApp.exe`** before launching. Only one application should drive the LCD HID interface at a time.

## Installation & Quick Start

1. Clone this repository:
   ```powershell
   git clone https://github.com/xxlyzxx/atmos-v2-lcd-audiovisualizer.git
   cd atmos-v2-lcd-audiovisualizer
   ```

2. Install Python dependencies:
   ```powershell
   pip install -r requirements.txt
   ```

3. Launch the system tray application:
   - Double-click `start_tray.bat` (or `start_tray.pyw`) to run silently without a console window, or
   - Run from terminal:
     ```powershell
     python tray_app.py
     ```

## CLI Usage

You can also run the visualizer directly from the command line without the tray icon:

```powershell
# Verify HID connection and print device parameters
python visualizer.py --test-device

# List available WASAPI Loopback audio devices
python visualizer.py --list-devices

# Render a sample preview frame without touching the LCD
python visualizer.py --preview preview.jpg --style bars --rotate 0

# Stream with custom parameters
python visualizer.py --style bars --brightness 60 --rotate 0 --gain 1.0 --decay 14 --sharpness 1.3
```

## Configuration

Running the tray app automatically creates and updates `config.json` in the project directory (ignored by Git). Default values:

```json
{
  "brightness": 80,
  "style": "bars",
  "bars": 32,
  "fps": 60,
  "rotate": 0,
  "gain": 1.0,
  "decay": 14.0,
  "sharpness": 1.3,
  "auto_switch": true,
  "device_name": null,
  "enabled": true
}
```

## Project Structure

| File | Description |
| --- | --- |
| `tray_app.py` | Native Win32 system tray UI, context menu, and single-instance mutex |
| `settings_dialog.py` | Dark-themed Tkinter popup for live brightness, rotation, gain, and decay tuning |
| `controller.py` | Thread-safe background worker managing HID reconnects and 60 fps streaming |
| `atmos_hid.py` | Windows HID transport and ATMOS V2-LCD protocol client |
| `audio_spectrum.py` | WASAPI Loopback capture, default-device watcher, and ISO 226 FFT spectrum DSP |
| `visualizer.py` | 480×480 frame renderer (`bars` / `line`) and standalone CLI entry point |
| `config.py` | `config.json` persistence and Windows `HKCU\...\Run` autostart helpers |
| `tray_icons.py` | Procedural multi-resolution `.ico` generator for tray status icons |
| `start_tray.bat` / `start_tray.pyw` | Console-free launchers for the tray app |

## Disclaimer & License

This is an unofficial community project and is not affiliated with or endorsed by Cooler Master. Use at your own risk.

Licensed under the [MIT License](LICENSE).
