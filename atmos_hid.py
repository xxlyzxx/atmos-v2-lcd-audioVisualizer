"""Windows HID transport and protocol client for Cooler Master ATMOS V2-LCD (2516:0222)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import math
import queue
import threading
import time
from typing import Optional

# Protocol constants (Cooler Master MasterLiquid Atmos II LCD)
VID = 0x2516
PID = 0x0222
REPORT_LEN = 1024
CMD_REPORT = 0x1E
DATA_REPORT = 0x1F
RESP_REPORT = 0x20
FRAME_MARK = 0x5A
CHUNK_LEN = 1000
REALTIME_FLAG = 1
KEEPALIVE_INTERVAL = 4.0
QUEUE_DEPTH = 4

# Win32 constants
DIGCF_PRESENT = 0x00000002
DIGCF_DEVICEINTERFACE = 0x00000010
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
ERROR_IO_PENDING = 997
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("InterfaceClassGuid", GUID),
        ("Flags", wintypes.DWORD),
        ("Reserved", ctypes.c_void_p),
    ]


class OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


_hid = ctypes.WinDLL("hid", use_last_error=True)
_setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_hid.HidD_GetHidGuid.argtypes = [ctypes.POINTER(GUID)]
_hid.HidD_GetHidGuid.restype = None

_hid.HidD_SetOutputReport.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
_hid.HidD_SetOutputReport.restype = wintypes.BOOLEAN

_setupapi.SetupDiGetClassDevsW.argtypes = [
    ctypes.POINTER(GUID),
    wintypes.LPCWSTR,
    wintypes.HWND,
    wintypes.DWORD,
]
_setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p

_setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.POINTER(GUID),
    wintypes.DWORD,
    ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
]
_setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL

_setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.c_void_p,
]
_setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL

_setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
_setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

_kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
]
_kernel32.CreateFileW.restype = ctypes.c_void_p

_kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
_kernel32.CloseHandle.restype = wintypes.BOOL

_kernel32.ReadFile.argtypes = [
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.c_void_p,
]
_kernel32.ReadFile.restype = wintypes.BOOL

_kernel32.WriteFile.argtypes = [
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(OVERLAPPED),
]
_kernel32.WriteFile.restype = wintypes.BOOL

_kernel32.CreateEventW.argtypes = [
    ctypes.c_void_p,
    wintypes.BOOL,
    wintypes.BOOL,
    wintypes.LPCWSTR,
]
_kernel32.CreateEventW.restype = ctypes.c_void_p

_kernel32.GetOverlappedResult.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(OVERLAPPED),
    ctypes.POINTER(wintypes.DWORD),
    wintypes.BOOL,
]
_kernel32.GetOverlappedResult.restype = wintypes.BOOL

_kernel32.CancelIoEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_kernel32.CancelIoEx.restype = wintypes.BOOL


def enumerate_hid_paths() -> list[str]:
    """Return device interface paths for all present Windows HID interfaces."""
    guid = GUID()
    _hid.HidD_GetHidGuid(ctypes.byref(guid))
    dev_info = _setupapi.SetupDiGetClassDevsW(
        ctypes.byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    )
    if dev_info == INVALID_HANDLE_VALUE:
        return []

    paths: list[str] = []
    try:
        iface = SP_DEVICE_INTERFACE_DATA()
        iface.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
        idx = 0
        detail_cb_size = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6

        while _setupapi.SetupDiEnumDeviceInterfaces(
            dev_info, None, ctypes.byref(guid), idx, ctypes.byref(iface)
        ):
            idx += 1
            required = wintypes.DWORD(0)
            _setupapi.SetupDiGetDeviceInterfaceDetailW(
                dev_info, ctypes.byref(iface), None, 0, ctypes.byref(required), None
            )
            if required.value <= 4:
                continue
            buf = ctypes.create_string_buffer(required.value)
            ctypes.memmove(buf, ctypes.byref(wintypes.DWORD(detail_cb_size)), 4)
            if _setupapi.SetupDiGetDeviceInterfaceDetailW(
                dev_info,
                ctypes.byref(iface),
                buf,
                required.value,
                ctypes.byref(required),
                None,
            ):
                raw_wide = buf.raw[4 : required.value]
                text = raw_wide.decode("utf-16-le", errors="ignore").split("\x00", 1)[0]
                if text:
                    paths.append(text)
    finally:
        _setupapi.SetupDiDestroyDeviceInfoList(dev_info)
    return paths


def find_atmos_hid_path() -> str:
    """Locate the vendor HID interface (MI_00) for ATMOS V2-LCD."""
    target = f"vid_{VID:04x}&pid_{PID:04x}"
    for path in enumerate_hid_paths():
        low = path.lower()
        if target in low and "mi_00" in low:
            return path
    raise FileNotFoundError(
        f"ATMOS V2-LCD ({VID:04X}:{PID:04X} MI_00) not found among present HID devices."
    )


def encode_command(text: bytes) -> bytes:
    """Frame an HTTP-like text command into a 1024-byte 0x1E HID output report."""
    if len(text) > REPORT_LEN - 9:
        raise ValueError(f"Command too long ({len(text)} bytes)")
    buf = bytearray(REPORT_LEN)
    length_field = len(text) + 5
    buf[0] = CMD_REPORT
    buf[1] = FRAME_MARK
    buf[2] = (length_field >> 8) & 0xFF
    buf[3] = length_field & 0xFF
    buf[4 : 4 + len(text)] = text
    end = 4 + len(text)
    buf[end] = sum(buf[2:end]) & 0xFF
    buf[end + 1] = FRAME_MARK
    return bytes(buf)


def decode_response(report: bytes) -> Optional[str]:
    """Decode a 0x20 response report, skipping stray firmware control bytes."""
    if len(report) < 4 or report[0] != RESP_REPORT or report[1] != FRAME_MARK:
        return None
    length_field = (report[2] << 8) | report[3]
    if length_field < 5:
        return None
    want = length_field - 5
    out = bytearray()
    for b in report[4:]:
        if b >= 0x20 or b in (0x0D, 0x0A):
            out.append(b)
            if len(out) >= want:
                break
    return out.decode("utf-8", errors="replace")


class AtmosLCD:
    """Direct user-space HID controller for Cooler Master ATMOS V2-LCD."""

    def __init__(self, path: Optional[str] = None) -> None:
        self.path = path or find_atmos_hid_path()
        self._writer = self._open_handle(self.path, FILE_FLAG_OVERLAPPED)
        try:
            self._reader = self._open_handle(self.path, 0)
        except Exception:
            _kernel32.CloseHandle(self._writer)
            raise

        self._events = [self._create_event() for _ in range(QUEUE_DEPTH)]
        self._inbox: queue.Queue[bytes] = queue.Queue()
        self._closed = False
        self._session = 0

        self._reader_thread = threading.Thread(
            target=self._read_loop, name="atmos-hid-reader", daemon=True
        )
        self._reader_thread.start()

        try:
            self._handshake()
        except Exception:
            self.close()
            raise

    @staticmethod
    def _open_handle(path: str, flags: int) -> int:
        handle = _kernel32.CreateFileW(
            path,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            flags,
            None,
        )
        if handle == INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            raise OSError(
                err,
                f"Failed to open HID device {path} (WinError {err}). "
                "Make sure MasterCTRL / CMTrayApp is closed.",
            )
        return handle

    @staticmethod
    def _create_event() -> int:
        ev = _kernel32.CreateEventW(None, True, False, None)
        if not ev:
            err = ctypes.get_last_error()
            raise OSError(err, f"CreateEventW failed (WinError {err})")
        return ev

    def _handshake(self) -> None:
        payload = (ctypes.c_ubyte * 2)(0x02, 0x04)
        ok = _hid.HidD_SetOutputReport(self._writer, ctypes.byref(payload), 2)
        if not ok:
            err = ctypes.get_last_error()
            raise OSError(err, f"HidD_SetOutputReport handshake failed (WinError {err})")

    def _read_loop(self) -> None:
        buf = ctypes.create_string_buffer(REPORT_LEN)
        n_read = wintypes.DWORD(0)
        while not self._closed:
            ok = _kernel32.ReadFile(
                self._reader, buf, REPORT_LEN, ctypes.byref(n_read), None
            )
            if not ok or n_read.value == 0:
                break
            self._inbox.put(buf.raw[: n_read.value])

    def write_reports(self, reports: list[bytes]) -> None:
        """Write one or more 1024-byte reports with overlapped pipelining."""
        if not reports:
            return
        slots = [OVERLAPPED() for _ in range(QUEUE_DEPTH)]
        buffers: list[Optional[ctypes.Array]] = [None] * QUEUE_DEPTH
        in_flight: list[int] = []
        error: Optional[OSError] = None

        for i, report in enumerate(reports):
            slot = i % QUEUE_DEPTH
            if len(in_flight) == QUEUE_DEPTH:
                done_slot = in_flight.pop(0)
                try:
                    self._finish_overlapped(slots[done_slot])
                except OSError as exc:
                    error = exc
                    break

            cbuf = ctypes.create_string_buffer(report, REPORT_LEN)
            buffers[slot] = cbuf
            ov = OVERLAPPED()
            ov.hEvent = self._events[slot]
            slots[slot] = ov

            ok = _kernel32.WriteFile(
                self._writer, cbuf, REPORT_LEN, None, ctypes.byref(slots[slot])
            )
            if not ok:
                err = ctypes.get_last_error()
                if err != ERROR_IO_PENDING:
                    error = OSError(err, f"HID WriteFile failed (WinError {err})")
                    break
            in_flight.append(slot)

        for slot in in_flight:
            try:
                self._finish_overlapped(slots[slot])
            except OSError as exc:
                if error is None:
                    error = exc

        if error is not None:
            raise error

    def _finish_overlapped(self, ov: OVERLAPPED) -> None:
        transferred = wintypes.DWORD(0)
        ok = _kernel32.GetOverlappedResult(
            self._writer, ctypes.byref(ov), ctypes.byref(transferred), True
        )
        if not ok:
            err = ctypes.get_last_error()
            raise OSError(err, f"GetOverlappedResult failed (WinError {err})")

    def _drain_inbox(self) -> None:
        while True:
            try:
                self._inbox.get_nowait()
            except queue.Empty:
                return

    def exchange(self, text: str, timeout: float = 2.0) -> str:
        """Send an HTTP-like command and await the decoded device reply."""
        self._drain_inbox()
        self.write_reports([encode_command(text.encode("utf-8"))])
        try:
            raw = self._inbox.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError("Timed out waiting for response from ATMOS V2-LCD") from exc
        reply = decode_response(raw)
        if reply is None:
            raise RuntimeError(f"Malformed HID response: {raw[:16].hex(' ')}")
        return reply

    def request(
        self,
        method: str,
        name: str,
        payload: dict,
        seq: int = 42,
        timeout: float = 2.0,
    ) -> str:
        body = json.dumps(payload, separators=(",", ":"))
        body_bytes = body.encode("utf-8")
        now_s = int(time.time())
        text = (
            f"{method} {name} 1\r\n"
            f"SeqNumber={seq}\r\n"
            f"Date={now_s}\r\n"
            f"ContentType=json\r\n"
            f"ContentLength={len(body_bytes)}\r\n"
            f"\r\n"
            f"{body}"
        )
        return self.exchange(text, timeout=timeout)

    def get_params(self) -> dict:
        reply = self.exchange("POST param 1\r\n", timeout=2.0)
        body = reply.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in reply else reply
        return json.loads(body)

    def set_brightness(self, percent: int) -> str:
        val = max(0, min(100, int(percent)))
        return self.request("POST", "brightness", {"value": val}, seq=44)

    def keep_realtime_alive(self) -> None:
        now_ms = int(time.time() * 1000)
        self.request("STATE", "timestamp", {"timestamp": now_ms}, seq=42, timeout=1.0)
        self.request("POST", "realtimeDisplay", {"enable": True}, seq=42, timeout=1.0)

    def set_realtime(self, enable: bool) -> str:
        return self.request(
            "POST", "realtimeDisplay", {"enable": bool(enable)}, seq=42, timeout=1.0
        )

    def send_jpeg_frame(self, jpeg_bytes: bytes) -> None:
        """Stream one 480x480 baseline JPEG frame via 0x1F data chunks."""
        self._session = (self._session + 1) % 60
        total = max(1, math.ceil(len(jpeg_bytes) / CHUNK_LEN))
        reports: list[bytes] = []

        for idx in range(total):
            off = idx * CHUNK_LEN
            chunk = jpeg_bytes[off : off + CHUNK_LEN]
            field = len(chunk) + 20
            buf = bytearray(REPORT_LEN)
            buf[0] = DATA_REPORT
            buf[1] = 0x5C
            buf[2] = (field >> 8) & 0xFF
            buf[3] = field & 0xFF
            buf[4] = self._session
            buf[5] = (total >> 8) & 0xFF
            buf[6] = total & 0xFF
            buf[7] = (idx >> 8) & 0xFF
            buf[8] = idx & 0xFF
            buf[9] = REALTIME_FLAG
            buf[24 : 24 + len(chunk)] = chunk
            reports.append(bytes(buf))

        self.write_reports(reports)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            _kernel32.CancelIoEx(self._reader, None)
        except Exception:
            pass
        self._reader_thread.join(timeout=0.5)
        for ev in self._events:
            _kernel32.CloseHandle(ev)
        _kernel32.CloseHandle(self._reader)
        _kernel32.CloseHandle(self._writer)

    def __enter__(self) -> "AtmosLCD":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
