"""Real-time Windows WASAPI Loopback audio capture with automatic default-device switching."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import threading
import time
from typing import Callable, Optional
import uuid

import numpy as np
import pyaudiowpatch as pyaudio

# ISO 226:2003 70-phon equal-loudness contour (dB SPL required for 70 phon)
_ISO226_FREQS = np.array(
    [
        20, 25, 31.5, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500,
        630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000,
        10000, 12500, 16000, 20000,
    ],
    dtype=np.float64,
)
_ISO226_70PHON_SPL = np.array(
    [
        109.5, 104.2, 99.1, 94.2, 89.9, 85.9, 82.4, 79.4, 76.9, 74.7, 73.0,
        71.7, 70.7, 70.0, 69.5, 69.3, 69.5, 70.0, 71.2, 71.2, 69.0, 66.5,
        65.5, 66.0, 68.5, 72.5, 77.5, 80.5, 79.0, 85.0, 98.0,
    ],
    dtype=np.float64,
)
_ISO226_GAIN_DB = 70.0 - _ISO226_70PHON_SPL


def _iso226_equal_loudness_weights(center_freqs: np.ndarray) -> np.ndarray:
    """Linear perceptual loudness weights from ISO 226 (70 phon), normalized at 1 kHz."""
    clipped = np.clip(center_freqs, _ISO226_FREQS[0], _ISO226_FREQS[-1])
    db = np.interp(np.log10(clipped), np.log10(_ISO226_FREQS), _ISO226_GAIN_DB)
    return (10.0 ** (db / 20.0)).astype(np.float32)

# Windows Core Audio COM GUIDs
class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _make_guid(guid_str: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(guid_str).bytes_le)


_CLSID_MMDeviceEnumerator = _make_guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_IMMDeviceEnumerator = _make_guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")

_COINIT_MULTITHREADED = 0x0
_CLSCTX_ALL = 23
_E_RENDER = 0
_E_CONSOLE = 0

_ole32 = ctypes.WinDLL("ole32")
_ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
_ole32.CoInitializeEx.restype = ctypes.c_long
_ole32.CoUninitialize.argtypes = []
_ole32.CoUninitialize.restype = None
_ole32.CoCreateInstance.argtypes = [
    ctypes.POINTER(_GUID),
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(_GUID),
    ctypes.POINTER(ctypes.c_void_p),
]
_ole32.CoCreateInstance.restype = ctypes.c_long
_ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
_ole32.CoTaskMemFree.restype = None

_RELEASE_PROTO = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
_GET_DEFAULT_ENDPOINT_PROTO = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
)
_GET_ID_PROTO = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_void_p),
)


def _com_vtable(ptr: ctypes.c_void_p):
    return ctypes.cast(
        ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0],
        ctypes.POINTER(ctypes.c_void_p),
    )


def _com_release(ptr: ctypes.c_void_p) -> None:
    if ptr and ptr.value:
        vt = _com_vtable(ptr)
        _RELEASE_PROTO(vt[2])(ptr)


class _DefaultRenderWatcher:
    """Lightweight Windows Core Audio endpoint ID reader for the current thread."""

    def __init__(self) -> None:
        hr_init = _ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
        # S_OK (0) or S_FALSE (1) mean we must pair with CoUninitialize;
        # RPC_E_CHANGED_MODE (0x80010106) means COM is already initialized on this thread.
        self._did_init = hr_init in (0, 1)
        self._enum_ptr = ctypes.c_void_p()
        hr = _ole32.CoCreateInstance(
            ctypes.byref(_CLSID_MMDeviceEnumerator),
            None,
            _CLSCTX_ALL,
            ctypes.byref(_IID_IMMDeviceEnumerator),
            ctypes.byref(self._enum_ptr),
        )
        if hr != 0 or not self._enum_ptr.value:
            if self._did_init:
                _ole32.CoUninitialize()
                self._did_init = False
            raise OSError(f"CoCreateInstance(MMDeviceEnumerator) failed: 0x{hr & 0xFFFFFFFF:08X}")
        self._get_default = _GET_DEFAULT_ENDPOINT_PROTO(_com_vtable(self._enum_ptr)[4])

    def get_default_endpoint_id(self) -> Optional[str]:
        dev_ptr = ctypes.c_void_p()
        hr = self._get_default(self._enum_ptr, _E_RENDER, _E_CONSOLE, ctypes.byref(dev_ptr))
        if hr != 0 or not dev_ptr.value:
            return None
        try:
            get_id = _GET_ID_PROTO(_com_vtable(dev_ptr)[5])
            raw_id = ctypes.c_void_p()
            hr = get_id(dev_ptr, ctypes.byref(raw_id))
            if hr != 0 or not raw_id.value:
                return None
            try:
                return ctypes.wstring_at(raw_id.value)
            finally:
                _ole32.CoTaskMemFree(raw_id)
        finally:
            _com_release(dev_ptr)

    def close(self) -> None:
        if self._enum_ptr.value:
            _com_release(self._enum_ptr)
            self._enum_ptr = ctypes.c_void_p()
        if self._did_init:
            _ole32.CoUninitialize()
            self._did_init = False


def get_default_render_endpoint_id() -> Optional[str]:
    """Return the Windows Core Audio endpoint ID of the current default playback device."""
    watcher = _DefaultRenderWatcher()
    try:
        return watcher.get_default_endpoint_id()
    finally:
        watcher.close()


def list_loopback_devices() -> list[dict]:
    """Return available WASAPI loopback capture devices."""
    pa = pyaudio.PyAudio()
    try:
        return list(pa.get_loopback_device_info_generator())
    finally:
        pa.terminate()


def resolve_loopback_device(
    pa: pyaudio.PyAudio, selector: Optional[str] = None
) -> dict:
    """Resolve default WASAPI loopback device, or match by index / name substring."""
    if selector is None:
        return pa.get_default_wasapi_loopback()

    if selector.isdigit():
        idx = int(selector)
        return pa.get_device_info_by_index(idx)

    needle = selector.lower()
    for dev in pa.get_loopback_device_info_generator():
        if needle in dev["name"].lower():
            return dev
    raise ValueError(f"No WASAPI loopback device matched '{selector}'")


class AudioSpectrumCapture:
    """Non-blocking WASAPI loopback capture with optional automatic default-device switching."""

    def __init__(
        self,
        num_bands: int = 32,
        fft_size: int = 4096,
        min_freq: float = 20.0,
        max_freq: float = 20000.0,
        device_selector: Optional[str] = None,
        gain: float = 1.0,
        decay: float = 14.0,
        sharpness: float = 1.3,
        auto_switch: bool = True,
        poll_interval: float = 0.5,
        on_device_change: Optional[Callable[[Optional[dict]], None]] = None,
    ) -> None:
        self.num_bands = num_bands
        self.fft_size = fft_size
        self.min_freq = min_freq
        self.max_freq = max_freq
        self.device_selector = device_selector
        self.gain = gain
        self.decay = max(1.0, min(40.0, float(decay)))
        self.sharpness = max(0.5, min(4.0, float(sharpness)))
        self.auto_switch = auto_switch and (device_selector is None)
        self.poll_interval = max(0.15, float(poll_interval))
        self.on_device_change = on_device_change

        self.device_info: Optional[dict] = None
        self.sample_rate: int = 48000
        self.channels: int = 2

        self._ring = np.zeros(self.fft_size, dtype=np.float32)
        self._lock = threading.Lock()
        self._stream_lock = threading.Lock()
        self._last_callback_ts = 0.0
        self._last_sound_ts = 0.0
        self._sound_threshold = 2e-4

        self._window = np.hanning(self.fft_size).astype(np.float32)
        self._window_sum = float(np.sum(self._window))
        self._freqs, self._band_ranges, self._band_centers = self._build_band_layout(
            self.sample_rate
        )
        self._band_weights = _iso226_equal_loudness_weights(self._band_centers)

        self._levels = np.zeros(self.num_bands, dtype=np.float32)
        self._agc_peak = 0.008

        self._pa: Optional[pyaudio.PyAudio] = None
        self._stream = None
        self._current_endpoint_id: Optional[str] = None
        self._stop_event = threading.Event()
        self._watch_thread: Optional[threading.Thread] = None

    def _build_band_layout(
        self, sample_rate: int
    ) -> tuple[np.ndarray, list[tuple[int, int]], np.ndarray]:
        freqs = np.fft.rfftfreq(self.fft_size, d=1.0 / sample_rate)
        hi = min(self.max_freq, sample_rate * 0.48)
        lo = max(10.0, min(self.min_freq, hi * 0.5))
        edges = np.geomspace(lo, hi, self.num_bands + 1)
        centers = np.sqrt(edges[:-1] * edges[1:])
        ranges: list[tuple[int, int]] = []
        for i in range(self.num_bands):
            lo_idx = int(np.searchsorted(freqs, edges[i], side="left"))
            hi_idx = int(np.searchsorted(freqs, edges[i + 1], side="right"))
            lo_idx = max(1, min(lo_idx, len(freqs) - 1))
            hi_idx = max(lo_idx, min(hi_idx, len(freqs)))
            ranges.append((lo_idx, hi_idx))
        return freqs, ranges, centers

    def _make_callback(self, channels: int):
        def _callback(in_data, frame_count, time_info, status):
            samples = np.frombuffer(in_data, dtype=np.float32)
            if channels > 1:
                samples = samples.reshape(-1, channels).mean(axis=1)

            n = len(samples)
            peak = float(np.max(np.abs(samples))) if n > 0 else 0.0
            now_cb = time.monotonic()
            with self._lock:
                if n >= self.fft_size:
                    self._ring[:] = samples[-self.fft_size :]
                elif n > 0:
                    self._ring[:-n] = self._ring[n:]
                    self._ring[-n:] = samples
                self._last_callback_ts = now_cb
                if peak >= self._sound_threshold:
                    self._last_sound_ts = now_cb
            return (None, pyaudio.paContinue)

        return _callback

    def _close_stream_locked(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop_stream()
            except Exception:
                pass
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None

    def _open_stream_locked(self) -> Optional[dict]:
        """Re-initialize PortAudio and open the current target WASAPI loopback stream."""
        self._close_stream_locked()

        pa = pyaudio.PyAudio()
        try:
            dev_info = resolve_loopback_device(pa, self.device_selector)
            sample_rate = int(dev_info["defaultSampleRate"])
            channels = max(1, int(dev_info["maxInputChannels"]))
            chunk_frames = max(256, int(sample_rate / 100))

            freqs, band_ranges, band_centers = self._build_band_layout(sample_rate)
            band_weights = _iso226_equal_loudness_weights(band_centers)
            stream = pa.open(
                format=pyaudio.paFloat32,
                channels=channels,
                rate=sample_rate,
                input=True,
                input_device_index=int(dev_info["index"]),
                frames_per_buffer=chunk_frames,
                stream_callback=self._make_callback(channels),
            )
            stream.start_stream()
        except Exception:
            try:
                pa.terminate()
            except Exception:
                pass
            raise

        with self._lock:
            self._ring.fill(0.0)
            self._last_callback_ts = 0.0
            self._freqs = freqs
            self._band_ranges = band_ranges
            self._band_centers = band_centers
            self._band_weights = band_weights
            self.sample_rate = sample_rate
            self.channels = channels
            self.device_info = dev_info

        self._pa = pa
        self._stream = stream
        return dev_info

    def _stream_is_healthy_locked(self) -> bool:
        if self._stream is None:
            return False
        try:
            return bool(self._stream.is_active())
        except Exception:
            return False

    def _watch_loop(self) -> None:
        watcher: Optional[_DefaultRenderWatcher] = None
        try:
            watcher = _DefaultRenderWatcher()
        except Exception:
            return

        try:
            while not self._stop_event.wait(self.poll_interval):
                try:
                    endpoint_id = watcher.get_default_endpoint_id()
                except Exception:
                    continue

                with self._stream_lock:
                    if self._stop_event.is_set():
                        break
                    healthy = self._stream_is_healthy_locked()
                    changed = endpoint_id != self._current_endpoint_id

                    if not changed and healthy:
                        continue

                    if endpoint_id is None:
                        had_device = self.device_info is not None
                        self._close_stream_locked()
                        self._current_endpoint_id = None
                        with self._lock:
                            self._ring.fill(0.0)
                            self._last_callback_ts = 0.0
                            self.device_info = None
                        if had_device and self.on_device_change:
                            self.on_device_change(None)
                        continue

                    # Small settle delay when Windows switches or hot-plugs an endpoint
                    if changed:
                        if self._stop_event.wait(0.12):
                            break

                    try:
                        new_dev = self._open_stream_locked()
                        self._current_endpoint_id = endpoint_id
                        if self.on_device_change:
                            self.on_device_change(new_dev)
                    except Exception:
                        # Endpoint may still be initializing; retry on next poll
                        self._close_stream_locked()
                        with self._lock:
                            self._ring.fill(0.0)
                            self._last_callback_ts = 0.0
                            self.device_info = None
        finally:
            if watcher is not None:
                watcher.close()

    def start(self) -> None:
        self._stop_event.clear()
        with self._stream_lock:
            if self.auto_switch:
                try:
                    self._current_endpoint_id = get_default_render_endpoint_id()
                except Exception:
                    self._current_endpoint_id = None

            try:
                self._open_stream_locked()
            except Exception:
                if not self.auto_switch:
                    raise
                # In auto-switch mode, stay alive even if no output device is plugged in yet
                self._close_stream_locked()
                self.device_info = None

        if self.auto_switch:
            self._watch_thread = threading.Thread(
                target=self._watch_loop, name="audio-device-watcher", daemon=True
            )
            self._watch_thread.start()

    def get_bands(self, dt: float = 1.0 / 60.0) -> np.ndarray:
        """Compute smoothed normalized [0..1] band levels without blocking on silence."""
        now = time.monotonic()
        with self._lock:
            stale = (now - self._last_callback_ts) > 0.08
            buf = None if stale else self._ring.copy()
            freqs = self._freqs
            band_ranges = self._band_ranges
            band_centers = self._band_centers
            band_weights = self._band_weights

        if buf is None or float(np.max(np.abs(buf))) < 1e-5:
            target = np.zeros(self.num_bands, dtype=np.float32)
            self._agc_peak = max(0.004, self._agc_peak * (0.985 ** (dt * 60.0)))
        else:
            # Coherent single-sided FFT amplitude spectrum
            mag = np.abs(np.fft.rfft(buf * self._window)) * (2.0 / self._window_sum)
            raw = np.empty(self.num_bands, dtype=np.float32)
            for i, (lo, hi) in enumerate(band_ranges):
                if hi - lo <= 2:
                    raw[i] = float(np.interp(band_centers[i], freqs, mag))
                else:
                    seg = mag[lo:hi]
                    # Hann-window Parseval band RMS (1.5 = ENBW of Hann window):
                    # gives exact amplitude A for pure tones and flat energy for pink noise.
                    raw[i] = float(np.sqrt(np.sum(seg * seg) / 1.5))

            weighted = raw * band_weights
            # Track AGC on pre-gain signal so user gain scales output directly
            frame_max = float(np.max(weighted))
            if frame_max > self._agc_peak:
                self._agc_peak = self._agc_peak * 0.70 + frame_max * 0.30
            else:
                self._agc_peak = max(0.004, self._agc_peak * (0.993 ** (dt * 60.0)))

            base_norm = weighted / max(self._agc_peak, 1e-4)
            scaled = np.clip(base_norm * (0.92 * self.gain), 0.0, 1.0)
            target = np.power(scaled, self.sharpness)

        # Snappy attack + stepless user-configurable decay rate
        attack = min(1.0, 1.0 - np.exp(-dt * 55.0))
        decay_rate = max(1.0, min(40.0, float(self.decay)))
        release = min(1.0, 1.0 - np.exp(-dt * decay_rate))
        rising = target > self._levels
        self._levels = np.where(
            rising,
            self._levels + (target - self._levels) * attack,
            self._levels + (target - self._levels) * release,
        )
        self._levels[self._levels < 0.004] = 0.0
        return self._levels.copy()

    def has_recent_sound(self, within_sec: float = 0.2) -> bool:
        """Return True if audible audio samples arrived within the last `within_sec` seconds."""
        with self._lock:
            last_sound = self._last_sound_ts
        if last_sound <= 0.0:
            return False
        return (time.monotonic() - last_sound) <= within_sec

    def close(self) -> None:
        self._stop_event.set()
        if self._watch_thread is not None:
            self._watch_thread.join(timeout=2.0)
            self._watch_thread = None
        with self._stream_lock:
            self._close_stream_locked()

    def __enter__(self) -> "AudioSpectrumCapture":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
