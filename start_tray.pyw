"""Double-click silent launcher (runs via pythonw.exe without a console window)."""

from tray_app import main

if __name__ == "__main__":
    raise SystemExit(main())
