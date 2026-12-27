"""
8BitDo Ultimate 2C Wireless: Multi-Backend Latency & Polling Benchmark
======================================================================
Comprehensive controller latency and polling rate benchmark supporting:
- Raw HID (Direct hardware transport packets via hidapi)
- XInput (OS driver dwPacketNumber via xinput1_4.dll / xinput1_3.dll / xinput9_1_0.dll)
- WinMM Joystick (OS state-change polling via winmm.joyGetPosEx; legacy DInput fallback)

Measures:
- Polling Rate (Hz): Mean, Median (p50), Effective Report Rate, Peak, Min
- Interval / Latency (ms): Mean, Median (p50), p95, p99, Min, Max Spike
- Jitter / Stability (σ stdev, BLE dual-packet cadence detection)
- Continuous Live Monitor, Guided BT vs. USB A/B Comparison, & Rumble Stress Test
"""

import argparse
import atexit
from collections import deque
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
import math
import sys
import time
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

# Enable UTF-8 encoding on Windows consoles
if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _enable_windows_ansi() -> bool:
    """Enable VT100 ANSI escapes on Windows console without spawning cmd.exe."""
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        if handle in (0, -1):
            return False
        mode = wintypes.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
        if not (mode.value & ENABLE_VIRTUAL_TERMINAL_PROCESSING):
            kernel32.SetConsoleMode(handle, mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING)
        return True
    except Exception:
        return False


USE_COLOR = False


def _c(code: str, text: str) -> str:
    if not USE_COLOR:
        return text
    return f"{code}{text}\033[0m"


# --- High-Resolution Multimedia Timer & Yield Helpers ---
winmm = None
_kernel32 = None
_SwitchToThread = None
_timer_period_active = False

if sys.platform == "win32":
    try:
        winmm = ctypes.windll.winmm
    except Exception:
        winmm = None
    try:
        _kernel32 = ctypes.windll.kernel32
        _SwitchToThread = _kernel32.SwitchToThread
        _SwitchToThread.argtypes = []
        _SwitchToThread.restype = wintypes.BOOL
    except Exception:
        _SwitchToThread = None


def enable_high_res_timer() -> bool:
    """Request 1ms Windows multimedia timer resolution, cleaned up via atexit."""
    global _timer_period_active
    if not winmm or _timer_period_active:
        return _timer_period_active
    try:
        if winmm.timeBeginPeriod(1) == 0:  # TIMERR_NOERROR
            _timer_period_active = True
            return True
    except Exception:
        pass
    return False


def disable_high_res_timer() -> None:
    """Restore Windows multimedia timer resolution if we enabled it."""
    global _timer_period_active
    if winmm and _timer_period_active:
        try:
            winmm.timeEndPeriod(1)
        except Exception:
            pass
        _timer_period_active = False


atexit.register(disable_high_res_timer)


def _yield_cpu() -> None:
    """Yield briefly to ready threads without incurring Windows ~0.53ms sleep."""
    if _SwitchToThread is not None:
        _SwitchToThread()
    else:
        time.sleep(0)


# --- HIDAPI Optional Import ---
try:
    import hid
    HAS_HIDAPI = True
except ImportError:
    hid = None
    HAS_HIDAPI = False


# --- XInput Setup ---
xinput = None
XINPUT_DLL_NAME = None
if sys.platform == "win32":
    for dll_name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            xinput = ctypes.windll.LoadLibrary(dll_name)
            XINPUT_DLL_NAME = dll_name
            break
        except Exception:
            pass


class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", wintypes.WORD),
        ("bLeftTrigger", wintypes.BYTE),
        ("bRightTrigger", wintypes.BYTE),
        ("sThumbLX", wintypes.SHORT),
        ("sThumbLY", wintypes.SHORT),
        ("sThumbRX", wintypes.SHORT),
        ("sThumbRY", wintypes.SHORT),
    ]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", wintypes.DWORD),
        ("Gamepad", XINPUT_GAMEPAD),
    ]


class XINPUT_VIBRATION(ctypes.Structure):
    _fields_ = [
        ("wLeftMotorSpeed", ctypes.c_ushort),
        ("wRightMotorSpeed", ctypes.c_ushort),
    ]


if xinput:
    XInputGetState = xinput.XInputGetState
    XInputGetState.argtypes = [wintypes.DWORD, ctypes.POINTER(XINPUT_STATE)]
    XInputGetState.restype = wintypes.DWORD

    XInputSetState = getattr(xinput, "XInputSetState", None)
    if XInputSetState:
        XInputSetState.argtypes = [wintypes.DWORD, ctypes.POINTER(XINPUT_VIBRATION)]
        XInputSetState.restype = wintypes.DWORD
else:
    XInputGetState = None
    XInputSetState = None


# --- WinMM Joystick Setup ---
class JOYINFOEX(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("dwXpos", wintypes.DWORD),
        ("dwYpos", wintypes.DWORD),
        ("dwZpos", wintypes.DWORD),
        ("dwRpos", wintypes.DWORD),
        ("dwUpos", wintypes.DWORD),
        ("dwVpos", wintypes.DWORD),
        ("dwButtons", wintypes.DWORD),
        ("dwButtonNumber", wintypes.DWORD),
        ("dwPOV", wintypes.DWORD),
        ("dwReserved1", wintypes.DWORD),
        ("dwReserved2", wintypes.DWORD),
    ]


JOY_RETURNALL = 0x000000FF

if winmm:
    try:
        _joyGetPosEx = winmm.joyGetPosEx
        _joyGetPosEx.argtypes = [wintypes.UINT, ctypes.POINTER(JOYINFOEX)]
        _joyGetPosEx.restype = wintypes.UINT
    except Exception:
        _joyGetPosEx = None
else:
    _joyGetPosEx = None


# Track any active XInput rumble indices for emergency atexit cleanup
_ACTIVE_RUMBLE_INDICES: Set[int] = set()


def _cleanup_all_rumble() -> None:
    if not XInputSetState:
        return
    for idx in list(_ACTIVE_RUMBLE_INDICES):
        try:
            vib = XINPUT_VIBRATION(0, 0)
            XInputSetState(idx, ctypes.byref(vib))
        except Exception:
            pass
    _ACTIVE_RUMBLE_INDICES.clear()


atexit.register(_cleanup_all_rumble)


# =====================================================================
# Poll Result & Base Backend Abstraction
# =====================================================================
@dataclass
class PollResult:
    count: int
    timestamp: float
    coalesced: int = 0
    state_changes: int = 0
    disconnected: bool = False


class ControllerBackend:
    name: str = "Base"
    details: str = ""
    backend_kind: str = "base"
    transport: str = "unknown"          # "bluetooth", "usb", "xinput", "winmm", "unknown"
    measurement_mode: str = "unknown"   # "hardware_transport" or "os_state_change"
    unique_key: str = ""

    def open(self) -> bool:
        raise NotImplementedError

    def poll(self) -> Tuple[bool, Optional[int]]:
        """Legacy helper: returns (has_new_packet, delta_or_count)."""
        res = self.poll_batch()
        if res.count > 0:
            return True, res.count + res.coalesced
        return False, None

    def poll_batch(self) -> PollResult:
        """Poll backend and return PollResult with post-read timestamp."""
        raise NotImplementedError

    def close(self) -> None:
        pass

    def supports_rumble(self) -> bool:
        return False

    def set_rumble(self, pct: int) -> None:
        pass


class XInputBackend(ControllerBackend):
    def __init__(self, index: int = 0):
        self.index = index
        self.backend_kind = "xinput"
        self.transport = "xinput"
        self.measurement_mode = "os_state_change"
        self.unique_key = f"xinput:{index}"
        self.name = f"XInput (Controller {index})"
        dll = XINPUT_DLL_NAME or "xinput"
        self.details = f"OS State/Packet Counter ({dll} XInputGetState)"
        self._last_pkt: Optional[int] = None
        self._state = XINPUT_STATE()
        self._rumble_active = False

    def open(self) -> bool:
        if not XInputGetState:
            return False
        self._last_pkt = None
        return XInputGetState(self.index, ctypes.byref(self._state)) == 0

    def poll_batch(self) -> PollResult:
        if not XInputGetState:
            return PollResult(0, time.perf_counter(), disconnected=True)
        res = XInputGetState(self.index, ctypes.byref(self._state))
        now = time.perf_counter()
        if res == 0:
            pkt = self._state.dwPacketNumber
            if self._last_pkt is None:
                self._last_pkt = pkt
                return PollResult(count=1, timestamp=now, coalesced=0, state_changes=1)
            if pkt != self._last_pkt:
                delta = (pkt - self._last_pkt) & 0xFFFFFFFF
                self._last_pkt = pkt
                # delta > 1 means multiple driver packets arrived between polls (coalesced)
                return PollResult(
                    count=1,
                    timestamp=now,
                    coalesced=max(0, delta - 1),
                    state_changes=1,
                )
            return PollResult(0, now)
        # 1167 == ERROR_DEVICE_NOT_CONNECTED
        return PollResult(0, now, disconnected=(res == 1167))

    def supports_rumble(self) -> bool:
        return XInputSetState is not None

    def set_rumble(self, pct: int) -> None:
        if not self.supports_rumble():
            return
        clamped = max(0, min(100, int(pct)))
        val = int(round(65535 * (clamped / 100.0)))
        vib = XINPUT_VIBRATION(val, val)
        XInputSetState(self.index, ctypes.byref(vib))
        if clamped > 0:
            self._rumble_active = True
            _ACTIVE_RUMBLE_INDICES.add(self.index)
        else:
            self._rumble_active = False
            _ACTIVE_RUMBLE_INDICES.discard(self.index)

    def close(self) -> None:
        if self._rumble_active:
            try:
                self.set_rumble(0)
            except Exception:
                pass


class DirectInputBackend(ControllerBackend):
    """Legacy WinMM joystick polling backend (not direct COM dinput8.dll)."""

    def __init__(self, index: int = 0):
        self.index = index
        self.backend_kind = "winmm"
        self.transport = "winmm"
        self.measurement_mode = "os_state_change"
        self.unique_key = f"winmm:{index}"
        self.name = f"WinMM Joystick (Joystick {index})"
        self.details = "OS State-Change Polling (winmm.joyGetPosEx; legacy DInput fallback, no pkt counter)"
        self._ji = JOYINFOEX()
        self._ji.dwSize = ctypes.sizeof(JOYINFOEX)
        self._ji.dwFlags = JOY_RETURNALL
        self._last_state: Optional[bytes] = None

    def open(self) -> bool:
        if not _joyGetPosEx:
            return False
        self._last_state = None
        return _joyGetPosEx(self.index, ctypes.byref(self._ji)) == 0

    def poll_batch(self) -> PollResult:
        if not _joyGetPosEx:
            return PollResult(0, time.perf_counter(), disconnected=True)
        res = _joyGetPosEx(self.index, ctypes.byref(self._ji))
        now = time.perf_counter()
        if res == 0:
            curr_state = bytes(self._ji)
            if self._last_state is None:
                self._last_state = curr_state
                return PollResult(count=1, timestamp=now, state_changes=1)
            if curr_state != self._last_state:
                self._last_state = curr_state
                return PollResult(count=1, timestamp=now, state_changes=1)
            return PollResult(0, now)
        return PollResult(0, now, disconnected=True)


class RawHIDBackend(ControllerBackend):
    def __init__(
        self,
        path: bytes,
        name: str = "8BitDo Controller",
        transport: str = "unknown",
        vid: int = 0,
        pid: int = 0,
    ):
        self.path = path
        self.backend_kind = "rawhid"
        self.transport = transport
        self.measurement_mode = "hardware_transport"
        self.vid = vid
        self.pid = pid
        path_key = path.decode("utf-8", errors="ignore") if isinstance(path, bytes) else str(path)
        self.unique_key = f"rawhid:{path_key}"
        tag = f" [{transport.upper()}]" if transport in ("usb", "bluetooth") else ""
        self.name = f"Raw HID ({name}){tag}"
        self.details = f"Hardware-Direct HID Reports (hidapi, transport={transport})"
        self._dev = None
        self._last_report: Optional[bytes] = None

    def open(self) -> bool:
        if not HAS_HIDAPI or hid is None:
            return False
        self.close()
        try:
            self._dev = hid.device()
            self._dev.open_path(self.path)
            self._dev.set_nonblocking(True)
            self._last_report = None
            return True
        except Exception:
            self._dev = None
            return False

    def poll_batch(self) -> PollResult:
        if not self._dev:
            return PollResult(0, time.perf_counter(), disconnected=True)
        try:
            data = self._dev.read(128)
            now = time.perf_counter()
            if not data:
                return PollResult(0, now)

            changes = 0
            raw = bytes(data)
            if self._last_report is None or raw != self._last_report:
                self._last_report = raw
                changes += 1

            # Drain any additional buffered packets queued in the OS HID ring buffer
            extra = 0
            for _ in range(63):
                nxt = self._dev.read(128)
                if not nxt:
                    break
                extra += 1
                raw_nxt = bytes(nxt)
                if raw_nxt != self._last_report:
                    self._last_report = raw_nxt
                    changes += 1

            return PollResult(
                count=1,
                timestamp=now,
                coalesced=extra,
                state_changes=changes,
            )
        except (OSError, ValueError):
            return PollResult(0, time.perf_counter(), disconnected=True)

    def close(self) -> None:
        if self._dev:
            try:
                self._dev.close()
            except Exception:
                pass
            self._dev = None


# =====================================================================
# Device Discovery & Transport Classification
# =====================================================================
def _classify_hid_transport(dev: Dict[str, Any]) -> str:
    bus_type = dev.get("bus_type", 0)
    if bus_type == 2:
        return "bluetooth"
    if bus_type == 1:
        return "usb"
    raw_path = dev.get("path", b"")
    path_lower = raw_path.decode("utf-8", errors="ignore").lower() if isinstance(raw_path, bytes) else str(raw_path).lower()
    if any(tok in path_lower for tok in ("00001812", "00001124", "bthle", "bthenum")):
        return "bluetooth"
    if "vid_" in path_lower:
        return "usb"
    return "unknown"


def enumerate_available_backends() -> List[ControllerBackend]:
    backends: List[ControllerBackend] = []

    # 1. Raw HID (ONLY real Gamepad/Joystick collections: UsagePage 1, Usage 4/5)
    # Filtering strictly by UsagePage=1 & Usage in (4, 5) avoids vendor/firmware/consumer phantom interfaces.
    if HAS_HIDAPI and hid is not None:
        try:
            for dev in hid.enumerate():
                usage_page = dev.get("usage_page", 0)
                usage = dev.get("usage", 0)
                if usage_page == 1 and usage in (4, 5):
                    prod = (dev.get("product_string") or "").strip()
                    vid = dev.get("vendor_id", 0)
                    pid = dev.get("product_id", 0)
                    name = prod if prod else f"VID:{vid:04x} PID:{pid:04x}"
                    transport = _classify_hid_transport(dev)
                    backends.append(RawHIDBackend(dev["path"], name, transport=transport, vid=vid, pid=pid))
        except Exception:
            pass

    # 2. XInput
    if XInputGetState:
        state = XINPUT_STATE()
        for idx in range(4):
            if XInputGetState(idx, ctypes.byref(state)) == 0:
                backends.append(XInputBackend(idx))

    # 3. WinMM Joystick (Legacy DInput fallback)
    if _joyGetPosEx:
        ji = JOYINFOEX()
        ji.dwSize = ctypes.sizeof(JOYINFOEX)
        ji.dwFlags = JOY_RETURNALL
        for idx in range(16):
            if _joyGetPosEx(idx, ctypes.byref(ji)) == 0:
                backends.append(DirectInputBackend(idx))

    return backends


def _try_open_close(b: ControllerBackend) -> bool:
    if b.open():
        b.close()
        return True
    return False


def auto_select_backend(
    prefer_transport: Optional[str] = None,
    exclude_keys: Optional[Set[str]] = None,
    backend_filter: str = "auto",
    backend_index: Optional[int] = None,
) -> Optional[ControllerBackend]:
    """Auto-detect the best available backend matching optional transport/filter constraints."""
    if backend_index is not None and backend_index < 0:
        return None

    backends = enumerate_available_backends()
    if not backends:
        return None

    exclude = exclude_keys or set()

    if backend_filter != "auto":
        kind = "winmm" if backend_filter in ("dinput", "winmm") else backend_filter
        filtered = [b for b in backends if b.backend_kind == kind]
        if backend_index is not None:
            indexed = [b for b in filtered if hasattr(b, "index")]
            if indexed:
                for b in indexed:
                    if b.index == backend_index and _try_open_close(b):
                        return b
                return None
            if 0 <= backend_index < len(filtered) and _try_open_close(filtered[backend_index]):
                return filtered[backend_index]
            return None
        for b in filtered:
            if b.unique_key not in exclude and _try_open_close(b):
                return b
        for b in filtered:
            if _try_open_close(b):
                return b
        return None

    has_xinput = any(isinstance(b, XInputBackend) for b in backends)

    def _is_windows_xbox_ble_rawhid(b: ControllerBackend) -> bool:
        return (
            sys.platform == "win32"
            and isinstance(b, RawHIDBackend)
            and b.transport == "bluetooth"
            and getattr(b, "vid", 0) == 0x045E
            and getattr(b, "pid", 0) in (0x0B13, 0x0B22)
        )

    def _rawhid_candidates(target_transport: Optional[str]) -> List[ControllerBackend]:
        cands = []
        for b in backends:
            if not isinstance(b, RawHIDBackend):
                continue
            if b.unique_key in exclude:
                continue
            if target_transport and b.transport != target_transport:
                continue
            # On Windows, xinputhid.sys owns Xbox BLE (045E:0B13/0B22) so hidapi yields 0 reports.
            if has_xinput and _is_windows_xbox_ble_rawhid(b):
                continue
            cands.append(b)
        # Prefer 8BitDo / VID 0x2DC8 first
        cands.sort(key=lambda x: (0 if ("8bitdo" in x.name.lower() or getattr(x, "vid", 0) == 0x2DC8) else 1))
        return cands

    if prefer_transport == "bluetooth":
        for b in _rawhid_candidates("bluetooth"):
            if _try_open_close(b):
                return b
        for b in backends:
            if isinstance(b, XInputBackend) and b.unique_key not in exclude and _try_open_close(b):
                return b
        for b in backends:
            if isinstance(b, DirectInputBackend) and b.unique_key not in exclude and _try_open_close(b):
                return b
        return None

    if prefer_transport == "usb":
        # 1. Explicit USB RawHID (never pick Bluetooth RawHID during USB phase!)
        for b in _rawhid_candidates("usb"):
            if _try_open_close(b):
                return b
        # 2. Newly appeared XInput device (USB Xbox/XInput controllers use xusb22.sys with no RawHID)
        for b in backends:
            if isinstance(b, XInputBackend) and b.unique_key not in exclude and _try_open_close(b):
                return b
        # 3. Newly appeared WinMM device
        for b in backends:
            if isinstance(b, DirectInputBackend) and b.unique_key not in exclude and _try_open_close(b):
                return b
        # 4. Fallback to any openable XInput/WinMM (e.g. controller switched BT -> USB on same slot)
        for b in backends:
            if isinstance(b, (XInputBackend, DirectInputBackend)) and _try_open_close(b):
                return b
        return None

    # Default priority: 8BitDo RawHID -> other RawHID -> XInput -> WinMM
    for b in _rawhid_candidates(None):
        if _try_open_close(b):
            return b
    for b in backends:
        if isinstance(b, XInputBackend) and b.unique_key not in exclude and _try_open_close(b):
            return b
    for b in backends:
        if isinstance(b, DirectInputBackend) and b.unique_key not in exclude and _try_open_close(b):
            return b
    return None


def wait_for_backend(
    prompt: str = "Scanning for controller...",
    prefer_transport: Optional[str] = None,
    exclude_keys: Optional[Set[str]] = None,
) -> ControllerBackend:
    print(_c("\033[93m", f"[*] {prompt}"))
    print("    Ensure controller is turned on and connected (Bluetooth or Cable)...", end="", flush=True)
    dots = 0
    while True:
        b = auto_select_backend(prefer_transport=prefer_transport, exclude_keys=exclude_keys)
        if b:
            print(f"\n{_c('\033[92m', f'[+] Connected: {b.name}')} [{b.details}]")
            return b
        time.sleep(0.2)
        dots = (dots + 1) % 4
        print(f"\r    Waiting for connection{'.' * dots}{' ' * (3 - dots)}", end="", flush=True)


# =====================================================================
# Statistics & Stability Scoring
# =====================================================================
def percentile(sorted_vals: List[float], pct: float) -> float:
    """Linear-interpolated percentile (0..100) on an already-sorted list."""
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return float(sorted_vals[0])
    pct_clamped = max(0.0, min(100.0, float(pct)))
    pos = (n - 1) * (pct_clamped / 100.0)
    lo = int(math.floor(pos))
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def _collapse_ble_bursts(intervals_ms: List[float], burst_thresh_ms: float = 2.0) -> Tuple[bool, List[float]]:
    """
    Detect bimodal BLE dual-packet cadence (e.g. [0.4ms, 14.6ms, 0.4ms, 14.6ms])
    and return (is_dual_packet, event_intervals_ms) grouped per connection event.
    """
    if len(intervals_ms) < 8:
        return False, intervals_ms
    short_count = sum(1 for x in intervals_ms if x < burst_thresh_ms)
    long_vals = [x for x in intervals_ms if x >= 5.0]
    if short_count < len(intervals_ms) * 0.15 or len(long_vals) < len(intervals_ms) * 0.15:
        return False, intervals_ms

    event_intervals: List[float] = []
    acc = 0.0
    for dt in intervals_ms:
        acc += dt
        if dt >= burst_thresh_ms:
            event_intervals.append(acc)
            acc = 0.0
    if acc > 0.0 and not event_intervals:
        event_intervals.append(acc)
    if len(event_intervals) < 4:
        return False, intervals_ms
    return True, event_intervals


class BenchmarkStats:
    def __init__(
        self,
        intervals_ms: List[float],
        coalesced_packets: int,
        total_packets: int,
        duration_sec: float,
        backend_name: str = "",
        transport: str = "unknown",
        measurement_mode: str = "unknown",
        state_changes: int = 0,
        idle_gaps: int = 0,
    ):
        self.intervals_ms = list(intervals_ms)
        self.coalesced_packets = coalesced_packets
        # Backward-compat alias (now represents coalesced/burst packets, not false drops)
        self.packet_drops = coalesced_packets
        self.total_packets = total_packets
        self.duration_sec = duration_sec
        self.backend_name = backend_name
        self.transport = transport
        self.measurement_mode = measurement_mode
        self.state_changes = state_changes
        self.idle_gaps = idle_gaps
        self.is_dual_packet_cadence = False
        self.event_mean_ms = 0.0
        self.event_jitter_ms = 0.0
        self.spike_rate_pct = 0.0

        if self.intervals_ms:
            sorted_intervals = sorted(self.intervals_ms)
            n = len(sorted_intervals)
            self.count = n
            self.mean_ms = sum(sorted_intervals) / n
            self.min_ms = sorted_intervals[0]
            self.max_ms = sorted_intervals[-1]

            variance = sum((x - self.mean_ms) ** 2 for x in sorted_intervals) / n
            self.jitter_ms = math.sqrt(variance)

            self.p50_ms = percentile(sorted_intervals, 50.0)
            self.median_ms = self.p50_ms
            self.p95_ms = percentile(sorted_intervals, 95.0)
            self.p99_ms = percentile(sorted_intervals, 99.0)

            self.avg_hz = 1000.0 / self.mean_ms if self.mean_ms > 0 else 0.0
            self.median_hz = 1000.0 / self.median_ms if self.median_ms > 0 else 0.0
            self.max_hz = 1000.0 / self.min_ms if self.min_ms > 0 else 0.0
            self.min_hz = 1000.0 / self.max_ms if self.max_ms > 0 else 0.0

            active_ms = sum(sorted_intervals)
            self.effective_hz = (total_packets * 1000.0 / active_ms) if active_ms > 0 else self.avg_hz

            total_reports = max(total_packets, n)
            self.coalesced_rate = (coalesced_packets / total_reports * 100.0) if total_reports > 0 else 0.0
            self.drop_rate = self.coalesced_rate

            # Detect BLE dual-packet burst cadence only on Bluetooth so USB/2.4G stutter is never masked
            if self.transport == "bluetooth":
                self.is_dual_packet_cadence, event_intervals = _collapse_ble_bursts(self.intervals_ms)
            else:
                self.is_dual_packet_cadence, event_intervals = False, self.intervals_ms
            if self.is_dual_packet_cadence:
                ev_sorted = sorted(event_intervals)
                self.event_mean_ms = sum(ev_sorted) / len(ev_sorted)
                ev_var = sum((x - self.event_mean_ms) ** 2 for x in ev_sorted) / len(ev_sorted)
                self.event_jitter_ms = math.sqrt(ev_var)
                ref_mean = self.event_mean_ms
                ref_median = percentile(ev_sorted, 50.0)
                ref_jitter = self.event_jitter_ms
                spike_thresh = max(ref_median * 2.5, 35.0)
                spikes = sum(1 for x in ev_sorted if x > spike_thresh)
                self.spike_rate_pct = (spikes / len(ev_sorted)) * 100.0
            else:
                self.event_mean_ms = self.mean_ms
                self.event_jitter_ms = self.jitter_ms
                ref_mean = self.mean_ms
                ref_median = self.median_ms
                ref_jitter = self.jitter_ms
                spike_thresh = max(ref_median * 3.0, 30.0)
                spikes = sum(1 for x in sorted_intervals if x > spike_thresh)
                self.spike_rate_pct = (spikes / n) * 100.0

            # Relative jitter (CV) + mild absolute jitter + severe spike rate
            cv = ref_jitter / max(ref_mean, 0.5)
            cv_penalty = min(cv * 35.0, 50.0)
            abs_penalty = min(ref_jitter * 2.0, 15.0)
            spike_penalty = min(self.spike_rate_pct * 4.0, 35.0)
            self.stability_score = max(0.0, 100.0 - cv_penalty - abs_penalty - spike_penalty)
        else:
            self.count = 0
            self.mean_ms = self.median_ms = self.min_ms = self.max_ms = 0.0
            self.jitter_ms = self.p50_ms = self.p95_ms = self.p99_ms = 0.0
            self.avg_hz = self.median_hz = self.max_hz = self.min_hz = self.effective_hz = 0.0
            self.coalesced_rate = self.drop_rate = 0.0
            self.stability_score = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "backend_name": self.backend_name,
            "transport": self.transport,
            "measurement_mode": self.measurement_mode,
            "duration_sec": round(self.duration_sec, 3),
            "intervals_count": self.count,
            "total_packets": self.total_packets,
            "coalesced_packets": self.coalesced_packets,
            "state_changes": self.state_changes,
            "idle_gaps": self.idle_gaps,
            "avg_hz": round(self.avg_hz, 2),
            "effective_hz": round(self.effective_hz, 2),
            "median_hz": round(self.median_hz, 2),
            "max_hz": round(self.max_hz, 2),
            "min_hz": round(self.min_hz, 2),
            "mean_ms": round(self.mean_ms, 3),
            "median_ms": round(self.median_ms, 3),
            "p95_ms": round(self.p95_ms, 3),
            "p99_ms": round(self.p99_ms, 3),
            "min_ms": round(self.min_ms, 3),
            "max_ms": round(self.max_ms, 3),
            "jitter_ms": round(self.jitter_ms, 3),
            "is_dual_packet_cadence": self.is_dual_packet_cadence,
            "event_mean_ms": round(self.event_mean_ms, 3),
            "event_jitter_ms": round(self.event_jitter_ms, 3),
            "spike_rate_pct": round(self.spike_rate_pct, 2),
            "stability_score": round(self.stability_score, 1),
        }


# =====================================================================
# Session Runner (Adaptive Micro-Poll + Post-Read Timestamping)
# =====================================================================
def _cadence_quantiles(window: Deque[float]) -> Tuple[float, float]:
    """Return (p25_ms, p75_ms) cadence guide from recent inter-packet intervals."""
    s = sorted(window)
    return percentile(s, 25.0), percentile(s, 75.0)


def _adaptive_wait(
    last_time: Optional[float],
    now: float,
    typical_ms: float,
    p75_ms: Optional[float] = None,
) -> None:
    """
    Hybrid sleep + SwitchToThread spin-yield:
    - Sleeps ~0.5ms when idle or well before next expected slow packet (BLE/125Hz).
    - For bimodal BLE dual-packet cadence (p25 < 2.0ms, p75 >= 5.0ms), yields tightly
      during the burst window and near expected arrival, while sleeping during the long gap.
    - Spins via SwitchToThread near expected packet arrival and on high-rate (<= 2.5ms) USB links.
    """
    if last_time is None:
        time.sleep(0.0005)
        return
    since_pkt_ms = (now - last_time) * 1000.0
    if since_pkt_ms > 30.0:
        time.sleep(0.0005)
        return
    if typical_ms > 2.5:
        if 1.5 <= since_pkt_ms < (typical_ms - 1.5):
            time.sleep(0.0001)
            return
    elif p75_ms is not None and typical_ms < 2.0 and p75_ms >= 5.0:
        if 2.0 <= since_pkt_ms < (p75_ms - 2.0):
            time.sleep(0.0005)
            return
    _yield_cpu()


def run_benchmark_session(
    backend: ControllerBackend,
    duration_sec: float = 10.0,
    label: str = "Benchmark",
    rumble_pct: int = 0,
    quiet: bool = False,
) -> BenchmarkStats:
    duration_sec = max(0.1, float(duration_sec))
    rumble_pct = max(0, min(100, int(rumble_pct)))

    if not backend.open():
        print(_c("\033[91m", f"[-] Failed to open backend: {backend.name}"))
        return BenchmarkStats([], 0, 0, 0.0, backend.name, backend.transport, backend.measurement_mode)

    enable_high_res_timer()

    if not quiet:
        print(f"\n{_c('\033[1;36m', f'>>> {label} ({duration_sec:.1f}s) <<<')}")
        print(f"    Backend: {_c('\033[1;32m', backend.name)} ({backend.details})")
        mode_desc = (
            "Hardware Transport (direct HID reports)"
            if backend.measurement_mode == "hardware_transport"
            else "OS State-Change / Driver Counter"
        )
        print(f"    Mode   : {mode_desc}")
        if rumble_pct > 0:
            if backend.supports_rumble():
                print(_c("\033[95m", f"    [Vibration Active: {rumble_pct}% power]"))
            else:
                print(_c("\033[93m", "    [Note: Rumble requested, not supported on this backend]"))
        print(_c("\033[93m", "[*] INSTRUCTION: Continuously swirl thumbsticks or press buttons rapidly!\n"))

    intervals_ms: List[float] = []
    recent_window: Deque[float] = deque(maxlen=32)
    coalesced_packets = 0
    total_packets = 0
    state_changes = 0
    idle_gaps = 0
    last_time: Optional[float] = None
    typical_ms = 1.0
    p75_ms: Optional[float] = None
    disconnected = False

    start_time = time.perf_counter()
    ui_interval = 0.15
    rumble_interval = 0.25
    next_ui_update = start_time
    next_rumble_refresh = start_time + rumble_interval

    try:
        if rumble_pct > 0 and backend.supports_rumble():
            backend.set_rumble(rumble_pct)

        while True:
            loop_now = time.perf_counter()
            elapsed = loop_now - start_time
            if elapsed >= duration_sec:
                break

            res = backend.poll_batch()
            if res.disconnected:
                disconnected = True
                break

            now = res.timestamp
            if res.count > 0:
                total_packets += res.count + res.coalesced
                coalesced_packets += res.coalesced
                state_changes += res.state_changes

                if last_time is not None:
                    dt_ms = (now - last_time) * 1000.0
                    if dt_ms < 250.0:
                        intervals_ms.append(dt_ms)
                        recent_window.append(dt_ms)
                        if len(recent_window) >= 8:
                            # Track p25/p75 so dual-packet BLE yields in bursts and sleeps in long gaps
                            typical_ms, p75_ms = _cadence_quantiles(recent_window)
                    else:
                        idle_gaps += 1
                last_time = now

            if rumble_pct > 0 and backend.supports_rumble() and now >= next_rumble_refresh:
                backend.set_rumble(rumble_pct)
                next_rumble_refresh = now + rumble_interval

            if not quiet and now >= next_ui_update:
                # Prefer printing right after a packet or if idle, to minimize console I/O overlap with arrival
                since_pkt_ms = (now - last_time) * 1000.0 if last_time is not None else 999.0
                if res.count > 0 or since_pkt_ms > 20.0 or now >= next_ui_update + 0.1:
                    elapsed_ui = min(now - start_time, duration_sec)
                    progress = min(elapsed_ui / duration_sec, 1.0)
                    bar_len = 24
                    filled = int(bar_len * progress)
                    bar = "█" * filled + "░" * (bar_len - filled)

                    if len(intervals_ms) >= 5:
                        recent = intervals_ms[-20:]
                        recent_avg_ms = sum(recent) / len(recent)
                        recent_hz = 1000.0 / recent_avg_ms if recent_avg_ms > 0 else 0.0
                        stats_str = (
                            f"| {_c('\033[92m', f'{recent_hz:5.1f} Hz')} "
                            f"| Lat: {_c('\033[96m', f'{recent_avg_ms:4.1f} ms')} "
                            f"| Pkts: {_c('\033[93m', str(total_packets))}"
                        )
                    else:
                        stats_str = f"| {_c('\033[93m', 'Waiting for movement...')}"

                    clear_tail = "\033[K" if USE_COLOR else "   "
                    print(f"\r  [{bar}] {elapsed_ui:4.1f}s/{duration_sec:4.1f}s {stats_str}{clear_tail}", end="", flush=True)
                    next_ui_update = now + ui_interval

            _adaptive_wait(last_time, now, typical_ms, p75_ms)

    except KeyboardInterrupt:
        if not quiet:
            print(_c("\033[93m", "\n[!] Benchmark interrupted early by user; summarizing captured samples..."))
    finally:
        if backend.supports_rumble():
            try:
                backend.set_rumble(0)
            except Exception:
                pass
        backend.close()

    actual_duration = max(0.0, time.perf_counter() - start_time)
    if not quiet:
        print()
        if disconnected:
            print(_c("\033[91m", "[!] Controller disconnected during benchmark session."))

    return BenchmarkStats(
        intervals_ms=intervals_ms,
        coalesced_packets=coalesced_packets,
        total_packets=total_packets,
        duration_sec=actual_duration,
        backend_name=backend.name,
        transport=backend.transport,
        measurement_mode=backend.measurement_mode,
        state_changes=state_changes,
        idle_gaps=idle_gaps,
    )


def print_stats_table(stats: BenchmarkStats, title: str = "Benchmark Results") -> None:
    print("\n" + "=" * 65)
    print(f" {title:^63} ")
    print("=" * 65)

    if stats.count == 0:
        print(_c("\033[91m", "[-] Warning: No inter-packet intervals recorded!"))
        print("    Did you move the thumbsticks continuously during the test?")
        print(f"    Total packets seen   : {stats.total_packets} ({stats.duration_sec:.1f}s duration)")
        print("=" * 65)
        return

    if stats.count < 10:
        print(_c("\033[93m", f"[!] Low sample count ({stats.count} intervals) — results may be noisy."))

    mode_label = (
        "Hardware Transport (HID Reports)"
        if stats.measurement_mode == "hardware_transport"
        else "OS State-Change / Driver Poll"
    )
    print(f"  Backend Used         : {_c('\033[1;32m', stats.backend_name)}")
    print(f"  Measurement Mode     : {mode_label}")
    print(f"  Captured Intervals   : {stats.count} intervals / {stats.total_packets} packets ({stats.duration_sec:.1f}s)")
    if stats.measurement_mode == "hardware_transport" and stats.total_packets > 0:
        print(f"  Input State Changes  : {stats.state_changes} / {stats.total_packets} packets")
    if stats.coalesced_packets > 0:
        print(f"  Coalesced / Burst    : {stats.coalesced_packets} packets ({stats.coalesced_rate:.2f}% batched between polls)")
    if stats.idle_gaps > 0:
        print(f"  Idle Pauses (>=250ms): {stats.idle_gaps} skipped from interval stats")
    print("-" * 65)
    print(f"  {_c('\033[1m', 'POLLING RATE (Hz)')}")
    print(f"    • Average (Poll)   : {_c('\033[1;32m', f'{stats.avg_hz:6.1f} Hz')}")
    if abs(stats.effective_hz - stats.avg_hz) >= 1.0:
        print(f"    • Effective Total  : {_c('\033[1;32m', f'{stats.effective_hz:6.1f} Hz')} (incl. coalesced/burst)")
    print(f"    • Median (p50)     : {stats.median_hz:6.1f} Hz")
    print(f"    • Peak (Max)       : {stats.max_hz:6.1f} Hz")
    print(f"    • Lowest (Min)     : {stats.min_hz:6.1f} Hz")
    print("-" * 65)
    print(f"  {_c('\033[1m', 'REPORT INTERVAL (ms)')}")
    print(f"    • Average Interval : {_c('\033[1;36m', f'{stats.mean_ms:6.2f} ms')}")
    print(f"    • Median (p50)     : {stats.median_ms:6.2f} ms")
    print(f"    • 95th Percentile  : {stats.p95_ms:6.2f} ms")
    print(f"    • 99th Percentile  : {_c('\033[93m', f'{stats.p99_ms:6.2f} ms')}")
    print(f"    • Min Interval     : {stats.min_ms:6.2f} ms")
    print(f"    • Max Spike        : {_c('\033[91m', f'{stats.max_ms:6.2f} ms')}")
    print(f"    • Jitter (σ stdev) : {_c('\033[1;35m', f'±{stats.jitter_ms:5.2f} ms')}")
    if stats.is_dual_packet_cadence:
        print(f"    • BLE Burst Event  : ~{stats.event_mean_ms:.2f} ms (±{stats.event_jitter_ms:.2f} ms event jitter)")
    print("-" * 65)

    score = stats.stability_score
    if score >= 90:
        color, rating = "\033[1;32m", "EXCELLENT (Rock solid, minimal jitter)"
    elif score >= 75:
        color, rating = "\033[1;36m", "VERY GOOD (Normal wireless variation)"
    elif score >= 50:
        color, rating = "\033[1;33m", "FAIR (Occasional spikes or jitter)"
    else:
        color, rating = "\033[1;31m", "POOR (High jitter or severe spikes)"

    print(f"  Connection Stability : {_c(color, f'{score:5.1f} / 100 - {rating}')}")
    print("=" * 65)


def print_comparison_table(
    first_stats: BenchmarkStats,
    second_stats: BenchmarkStats,
    first_label: str = "Bluetooth LE",
    second_label: str = "USB-C Cable",
    header_title: str = "8BitDo Ultimate 2C: BLUETOOTH vs. USB CABLE COMPARISON",
) -> None:
    rows = [
        ("Average Polling Rate", f"{first_stats.avg_hz:5.1f} Hz", f"{second_stats.avg_hz:5.1f} Hz"),
        ("Effective Report Rate", f"{first_stats.effective_hz:5.1f} Hz", f"{second_stats.effective_hz:5.1f} Hz"),
        ("Peak Polling Rate", f"{first_stats.max_hz:5.1f} Hz", f"{second_stats.max_hz:5.1f} Hz"),
        ("Average Interval", f"{first_stats.mean_ms:5.2f} ms", f"{second_stats.mean_ms:5.2f} ms"),
        ("Median Interval (p50)", f"{first_stats.median_ms:5.2f} ms", f"{second_stats.median_ms:5.2f} ms"),
        ("99th Percentile Latency", f"{first_stats.p99_ms:5.2f} ms", f"{second_stats.p99_ms:5.2f} ms"),
        ("Worst Spike (Max)", f"{first_stats.max_ms:5.2f} ms", f"{second_stats.max_ms:5.2f} ms"),
        ("Jitter (σ standard dev)", f"±{first_stats.jitter_ms:4.2f} ms", f"±{second_stats.jitter_ms:4.2f} ms"),
        ("Stability Score", f"{first_stats.stability_score:4.1f}/100", f"{second_stats.stability_score:4.1f}/100"),
    ]
    metric_w = max(26, len("Metric"), *(len(r[0]) for r in rows))
    col1_w = max(19, len(first_label), *(len(r[1]) for r in rows))
    col2_w = max(19, len(second_label), *(len(r[2]) for r in rows))

    inner_w = metric_w + col1_w + col2_w + 8
    min_inner_w = len(header_title) + 2
    if inner_w < min_inner_w:
        extra = min_inner_w - inner_w
        add1 = extra // 2
        add2 = extra - add1
        col1_w += add1
        col2_w += add2
        inner_w = metric_w + col1_w + col2_w + 8

    print("\n" + "╔" + "═" * inner_w + "╗")
    print("║" + f" {header_title} ".center(inner_w) + "║")
    print("╠" + "═" * (metric_w + 2) + "╦" + "═" * (col1_w + 2) + "╦" + "═" * (col2_w + 2) + "╣")
    print(f"║ {'Metric':<{metric_w}} ║ {first_label:^{col1_w}} ║ {second_label:^{col2_w}} ║")
    print("╠" + "═" * (metric_w + 2) + "╬" + "═" * (col1_w + 2) + "╬" + "═" * (col2_w + 2) + "╣")
    for name, a_val, b_val in rows:
        print(f"║ {name:<{metric_w}} ║ {a_val:^{col1_w}} ║ {b_val:^{col2_w}} ║")
    print("╚" + "═" * (metric_w + 2) + "╩" + "═" * (col1_w + 2) + "╩" + "═" * (col2_w + 2) + "╝")

    print(f"\n{_c('\033[1;36m', '[Detailed Analysis & Findings]')}")
    if first_stats.count == 0 or second_stats.count == 0:
        print(_c("\033[91m", "  • Comparison incomplete: one or both phases recorded 0 intervals."))
        print()
        return

    if second_stats.avg_hz > 0 and first_stats.avg_hz > 0:
        rate_mult = second_stats.avg_hz / first_stats.avg_hz
        print(f"  • Polling Speed    : {second_label} is {_c('\033[1;32m', f'{rate_mult:.2f}x')} of {first_label} ({second_stats.avg_hz:.1f} Hz vs. {first_stats.avg_hz:.1f} Hz).")

    if first_stats.mean_ms > second_stats.mean_ms:
        latency_saved = first_stats.mean_ms - second_stats.mean_ms
        pct_saved = (latency_saved / first_stats.mean_ms) * 100.0
        print(f"  • Report Interval  : {second_label} saves {_c('\033[1;32m', f'{latency_saved:.2f} ms')} per packet ({pct_saved:.1f}% lower interval).")
    elif second_stats.mean_ms > first_stats.mean_ms:
        delta_ms = second_stats.mean_ms - first_stats.mean_ms
        print(f"  • Report Interval  : {second_label} is +{delta_ms:.2f} ms slower per interval than {first_label}.")

    if second_stats.jitter_ms < first_stats.jitter_ms:
        print(f"  • Consistency      : {second_label} delivers {_c('\033[1;32m', f'±{second_stats.jitter_ms:.2f} ms')} jitter vs {first_label}'s ±{first_stats.jitter_ms:.2f} ms.")
    else:
        print(f"  • Consistency      : {first_label} ±{first_stats.jitter_ms:.2f} ms vs {second_label} ±{second_stats.jitter_ms:.2f} ms.")
    print()


# =====================================================================
# Guided A/B Comparison, Rumble Stress Test, & Live Monitor
# =====================================================================
def guided_ab_comparison(duration_sec: float = 10.0) -> None:
    print("\n" + "=" * 65)
    print(" GUIDED COMPARISON: BLUETOOTH vs. USB CABLE ")
    print("=" * 65)

    print(_c("\033[1;33m", "[STEP 1 of 2: BLUETOOTH BENCHMARK]"))
    print("Ensure the controller is connected via BLUETOOTH (no USB cable plugged in yet).")
    try:
        input("Press ENTER when ready to start Bluetooth benchmark...")
    except (KeyboardInterrupt, EOFError):
        print(_c("\033[93m", "\n[!] A/B comparison cancelled."))
        return

    bt_backend = wait_for_backend("Detecting Bluetooth controller...", prefer_transport="bluetooth")
    pre_step2_backends = enumerate_available_backends()
    bt_rawhid_keys = {
        b.unique_key for b in pre_step2_backends
        if isinstance(b, RawHIDBackend) and b.transport == "bluetooth"
    }
    bt_xinput_keys = {
        b.unique_key for b in pre_step2_backends
        if isinstance(b, XInputBackend)
    }

    bt_stats = run_benchmark_session(bt_backend, duration_sec=duration_sec, label="Phase 1: Bluetooth LE")
    print_stats_table(bt_stats, "Bluetooth LE Results")

    print(_c("\033[1;33m", "\n[STEP 2 of 2: USB CABLE BENCHMARK]"))
    print("Now PLUG IN the USB-C CABLE to your PC (Bluetooth RawHID interfaces will be ignored).")
    try:
        input("Press ENTER when the USB cable is plugged in...")
    except (KeyboardInterrupt, EOFError):
        print(_c("\033[93m", "\n[!] USB phase cancelled; skipping comparison."))
        return

    print("Re-scanning for USB Wired controller...")
    time.sleep(1.0)

    exclude_for_usb = set(bt_rawhid_keys)
    # Prefer newly appeared XInput slot if BT XInput stayed active
    cable_backend = auto_select_backend(
        prefer_transport="usb",
        exclude_keys=exclude_for_usb | bt_xinput_keys,
    )
    if cable_backend is None:
        cable_backend = wait_for_backend(
            "Detecting USB Wired controller...",
            prefer_transport="usb",
            exclude_keys=exclude_for_usb,
        )
    else:
        print(f"{_c('\033[92m', f'[+] Connected: {cable_backend.name}')} [{cable_backend.details}]")

    cable_stats = run_benchmark_session(cable_backend, duration_sec=duration_sec, label="Phase 2: USB-C Cable")
    print_stats_table(cable_stats, "USB-C Cable Results")

    print_comparison_table(bt_stats, cable_stats)


def run_rumble_stress_test(
    backend: Optional[ControllerBackend] = None,
    duration_sec: float = 10.0,
    rumble_pct: int = 75,
) -> Tuple[BenchmarkStats, BenchmarkStats]:
    """Compare baseline (0% rumble) vs active rumble stress test on the same controller."""
    if backend is None:
        backend = auto_select_backend(backend_filter="xinput") or auto_select_backend() or wait_for_backend()

    if not backend.supports_rumble():
        print(_c("\033[93m", f"[!] {backend.name} does not support XInput rumble; trying XInput backend..."))
        xi_all = [b for b in enumerate_available_backends() if isinstance(b, XInputBackend)]
        if len(xi_all) > 1:
            raise RuntimeError(
                f"Found {len(xi_all)} XInput controllers; refusing to guess which one to rumble. "
                "Re-run with --backend xinput --backend-index <0-3>."
            )
        xi = auto_select_backend(backend_filter="xinput")
        if xi and xi.supports_rumble():
            backend = xi
        else:
            raise RuntimeError(
                f"No rumble-capable backend available ('{backend.name}' does not support rumble "
                "and no XInput controller with rumble support was found)."
            )

    print("\n" + "=" * 65)
    print(f" RUMBLE STRESS TEST (0% Baseline vs. {rumble_pct}% Vibration) ")
    print("=" * 65)

    base_stats = run_benchmark_session(backend, duration_sec=duration_sec, label="Phase 1: Baseline (0% Rumble)", rumble_pct=0)
    print_stats_table(base_stats, "Baseline (No Rumble)")

    rumble_stats = run_benchmark_session(backend, duration_sec=duration_sec, label=f"Phase 2: Rumble Stress ({rumble_pct}% Power)", rumble_pct=rumble_pct)
    print_stats_table(rumble_stats, f"Rumble Stress ({rumble_pct}% Power)")

    print_comparison_table(
        base_stats,
        rumble_stats,
        first_label="Baseline (0%)",
        second_label=f"Rumble ({rumble_pct}%)",
        header_title="RUMBLE STRESS IMPACT COMPARISON",
    )
    return base_stats, rumble_stats


def live_monitor(backend: ControllerBackend) -> None:
    print("\n" + "=" * 65)
    print(" CONTINUOUS LIVE POLLING & JITTER MONITOR ")
    print("=" * 65)
    print(f"Active Backend: {_c('\033[1;32m', backend.name)} ({backend.details})")
    print("Move sticks or press buttons to see live polling rate. Press Ctrl+C to return.\n")

    if not backend.open():
        print(_c("\033[91m", f"[-] Failed to open backend: {backend.name}"))
        return

    enable_high_res_timer()
    window: Deque[float] = deque(maxlen=40)
    last_t: Optional[float] = None
    typical_ms = 1.0
    p75_ms: Optional[float] = None
    next_ui = time.perf_counter()

    try:
        while True:
            res = backend.poll_batch()
            if res.disconnected:
                print(_c("\033[91m", "\n[!] Controller disconnected."))
                break
            now = res.timestamp
            if res.count > 0:
                if last_t is not None:
                    dt = (now - last_t) * 1000.0
                    if dt < 200.0:
                        window.append(dt)
                        if len(window) >= 8:
                            typical_ms, p75_ms = _cadence_quantiles(window)
                last_t = now

            if now >= next_ui and len(window) >= 5:
                avg_dt = sum(window) / len(window)
                hz = 1000.0 / avg_dt if avg_dt > 0 else 0.0
                variance = sum((x - avg_dt) ** 2 for x in window) / len(window)
                jitter = math.sqrt(variance)

                meter_val = int(min(hz / 1000.0, 1.0) * 20)
                meter = "■" * meter_val + " " * (20 - meter_val)
                clear_tail = "\033[K" if USE_COLOR else "   "
                print(
                    f"\r  [{meter}] {_c('\033[1;32m', f'{hz:6.1f} Hz')} "
                    f"| Interval: {_c('\033[1;36m', f'{avg_dt:5.2f} ms')} "
                    f"| Jitter: {_c('\033[1;35m', f'±{jitter:4.2f} ms')}{clear_tail}",
                    end="",
                    flush=True,
                )
                next_ui = now + 0.08

            _adaptive_wait(last_t, now, typical_ms, p75_ms)
    except KeyboardInterrupt:
        print("\n[+] Exited live monitor.")
    finally:
        backend.close()


def select_backend_menu() -> Optional[ControllerBackend]:
    backends = enumerate_available_backends()
    print("\nAvailable Controller Backends:")
    if not backends:
        print(_c("\033[91m", "  No active controllers detected! Turn on controller and reconnect."))
        return wait_for_backend()

    for i, b in enumerate(backends, 1):
        print(f"  {_c('\033[1m', f'[{i}]')} {_c('\033[1;32m', b.name)} - {b.details}")

    print(f"  {_c('\033[1m', '[A]')} {_c('\033[1;36m', 'Auto-Detect Recommended Backend')}")

    try:
        choice = input(f"\nSelect backend [1-{len(backends)}, A]: ").strip()
    except (KeyboardInterrupt, EOFError):
        print(_c("\033[93m", "\n[!] Backend selection cancelled."))
        return None
    if choice.isdigit() and 1 <= int(choice) <= len(backends):
        return backends[int(choice) - 1]

    b = auto_select_backend()
    return b if b else wait_for_backend()


# =====================================================================
# Synthetic Dry-Run Self-Test (No Physical Stick Input Required)
# =====================================================================
def run_dry_run_self_test() -> int:
    print("Running synthetic benchmark & statistics self-test...")

    # 1. Linear percentile interpolation checks
    assert percentile([1.0, 2.0], 50.0) == 1.5, "Even median failed"
    assert percentile([1.0, 2.0, 3.0, 4.0], 50.0) == 2.5, "Even 4-elem median failed"
    assert abs(percentile([float(i) for i in range(1, 101)], 95.0) - 95.05) < 1e-6, "p95 interp failed"

    # 2. Empty and short-run guards
    empty_stats = BenchmarkStats([], 0, 0, 0.0, "DryRun-Empty")
    assert empty_stats.count == 0 and empty_stats.avg_hz == 0.0
    one_pkt_stats = BenchmarkStats([], 0, 1, 0.5, "DryRun-OnePkt")
    assert one_pkt_stats.count == 0 and one_pkt_stats.total_packets == 1
    short_stats = BenchmarkStats([1.0, 1.0, 1.0], 0, 4, 0.01, "DryRun-Short")
    assert short_stats.count == 3 and abs(short_stats.avg_hz - 1000.0) < 1e-6

    # 3. BLE dual-packet cadence should NOT falsely tank stability score
    ble_dual_intervals = [0.35, 14.65] * 100
    ble_stats = BenchmarkStats(
        ble_dual_intervals,
        coalesced_packets=15,
        total_packets=216,
        duration_sec=1.5,
        backend_name="DryRun-BLE-Dual",
        transport="bluetooth",
        measurement_mode="hardware_transport",
        state_changes=200,
    )
    assert ble_stats.is_dual_packet_cadence, "Failed to detect BLE dual-packet cadence"
    assert ble_stats.stability_score >= 90.0, f"BLE dual-packet falsely penalized: {ble_stats.stability_score}"

    # 3b. Stuttering USB/2.4G must NOT be misclassified as BLE dual-packet cadence
    usb_stutter_stats = BenchmarkStats(
        [1.0, 15.0] * 100,
        coalesced_packets=0,
        total_packets=201,
        duration_sec=1.6,
        backend_name="DryRun-USB-Stutter",
        transport="usb",
        measurement_mode="hardware_transport",
        state_changes=201,
    )
    assert not usb_stutter_stats.is_dual_packet_cadence, "USB stutter falsely treated as BLE dual-packet"
    assert usb_stutter_stats.stability_score < 85.0, f"USB stutter score too high: {usb_stutter_stats.stability_score}"

    # 4. USB 1000Hz rock-solid baseline
    usb_stats = BenchmarkStats(
        [1.0] * 500,
        coalesced_packets=0,
        total_packets=501,
        duration_sec=0.5,
        backend_name="DryRun-USB-1kHz",
        transport="usb",
        measurement_mode="hardware_transport",
        state_changes=501,
    )
    assert usb_stats.stability_score >= 95.0, f"USB 1kHz score unexpected: {usb_stats.stability_score}"

    # 5. Table & comparison rendering guards (including empty comparison guard)
    print_stats_table(empty_stats, "DryRun Empty Guard")
    print_stats_table(ble_stats, "DryRun BLE Dual-Packet")
    print_comparison_table(ble_stats, empty_stats)
    print_comparison_table(ble_stats, usb_stats)

    # 6. Timer & rumble clamping / cleanup verification
    assert max(0, min(100, 150)) == 100
    xi = XInputBackend(0)
    assert xi.backend_kind == "xinput"
    assert DirectInputBackend(0).backend_kind == "winmm"

    # 7. No redundant double set_rumble() call at t=0
    class _FakeRumbleBackend(ControllerBackend):
        name = "FakeRumble"
        backend_kind = "xinput"
        transport = "xinput"
        measurement_mode = "os_state_change"

        def __init__(self):
            self.calls = 0
            self.rumble_calls: List[int] = []

        def open(self) -> bool:
            return True

        def supports_rumble(self) -> bool:
            return True

        def set_rumble(self, pct: int) -> None:
            self.rumble_calls.append(pct)

        def poll_batch(self) -> PollResult:
            self.calls += 1
            now = time.perf_counter()
            if self.calls == 1:
                return PollResult(1, now, state_changes=1)
            return PollResult(0, now, disconnected=True)

    fake_rumble = _FakeRumbleBackend()
    run_benchmark_session(fake_rumble, duration_sec=0.5, label="DryRun-Rumble", rumble_pct=60, quiet=True)
    assert [p for p in fake_rumble.rumble_calls if p > 0] == [60], (
        f"Expected single initial rumble call, got {fake_rumble.rumble_calls}"
    )

    # 8. Exact --backend-index matching for indexed backends (no silent slot fallback)
    class _StubXInput(XInputBackend):
        def open(self) -> bool:
            return True

        def close(self) -> None:
            pass

    orig_enum = globals()["enumerate_available_backends"]
    try:
        globals()["enumerate_available_backends"] = lambda: [_StubXInput(0), _StubXInput(2)]
        assert auto_select_backend(backend_filter="xinput", backend_index=1) is None, "Fallback to wrong XInput slot"
        assert auto_select_backend(backend_filter="xinput", backend_index=-1) is None, "Negative backend_index accepted"
        matched = auto_select_backend(backend_filter="xinput", backend_index=2)
        assert matched is not None and matched.index == 2, "Failed exact XInput index match"
    finally:
        globals()["enumerate_available_backends"] = orig_enum

    # 9. RawHIDBackend treats ValueError on read as disconnected=True
    class _ClosedDev:
        def read(self, _size: int):
            raise ValueError("HID device is closed")

    hid_stub = RawHIDBackend(b"dummy")
    hid_stub._dev = _ClosedDev()
    assert hid_stub.poll_batch().disconnected is True, "RawHID ValueError did not set disconnected=True"

    print("[+] All synthetic self-tests passed!")
    return 0


# =====================================================================
# CLI & Interactive Entry Point
# =====================================================================
def _positive_finite_float(raw: str) -> float:
    try:
        val = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid float value: {raw!r}") from exc
    if not math.isfinite(val) or val <= 0.0:
        raise argparse.ArgumentTypeError(f"must be a finite number > 0 (got {raw!r})")
    return val


def _non_negative_int(raw: str) -> int:
    try:
        val = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid int value: {raw!r}") from exc
    if val < 0:
        raise argparse.ArgumentTypeError(f"must be >= 0 (got {val})")
    return val


def _rumble_pct_int(raw: str) -> int:
    try:
        val = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid int value: {raw!r}") from exc
    if not (0 <= val <= 100):
        raise argparse.ArgumentTypeError(f"must be between 0 and 100 (got {val})")
    return val


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="8BitDo Ultimate 2C Wireless: Multi-Backend Latency & Polling Benchmark",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--list", action="store_true", help="List detected controller backends and exit")
    mode_group.add_argument("--quick", action="store_true", help="Run a non-interactive benchmark on the selected backend")
    mode_group.add_argument("--live", action="store_true", help="Run continuous live polling rate & jitter monitor")
    mode_group.add_argument("--ab", action="store_true", help="Run guided Bluetooth vs. USB Cable A/B comparison")
    mode_group.add_argument("--rumble-stress", action="store_true", help="Run 0%% vs active rumble stress test")
    mode_group.add_argument("--dry-run", action="store_true", help="Run synthetic self-test without controller hardware")

    parser.add_argument(
        "--backend",
        choices=["auto", "rawhid", "xinput", "winmm", "dinput"],
        default="auto",
        help="Controller backend to use (default: auto)",
    )
    parser.add_argument("--backend-index", type=_non_negative_int, default=None, help="Specific backend index (0..N)")
    parser.add_argument(
        "--transport",
        choices=["any", "bluetooth", "usb"],
        default="any",
        help="Preferred transport filter when auto-selecting Raw HID",
    )
    parser.add_argument("--duration", type=_positive_finite_float, default=10.0, help="Benchmark duration in seconds (default: 10.0)")
    parser.add_argument("--rumble", type=_rumble_pct_int, default=None, help="Rumble intensity 0-100%% during --quick (1-100%% for --rumble-stress, default 75%%)")
    parser.add_argument("--json", action="store_true", help="Output benchmark results as JSON (for --quick / --list)")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI color escape sequences")
    return parser


def _resolve_cli_backend(args: argparse.Namespace) -> Optional[ControllerBackend]:
    prefer = None if args.transport == "any" else args.transport
    return auto_select_backend(
        prefer_transport=prefer,
        backend_filter=args.backend,
        backend_index=args.backend_index,
    )


def interactive_menu() -> None:
    print(_c("\033[1;36m", "=" * 65))
    print(_c("\033[1;36m", "  8BitDo Controller: Multi-Backend Latency & Stability Benchmark"))
    print(_c("\033[1;36m", "  Supports: Raw HID • XInput • WinMM Joystick (Legacy DInput)"))
    print(_c("\033[1;36m", "=" * 65))

    current_backend: Optional[ControllerBackend] = None

    while True:
        print("\nSelect Benchmark Mode:")
        print(f"  {_c('\033[1m', '[1]')} {_c('\033[1;32m', 'Guided A/B Comparison')} (Bluetooth vs. USB Cable)")
        print(f"  {_c('\033[1m', '[2]')} Quick Benchmark (10-second test on current backend)")
        print(f"  {_c('\033[1m', '[3]')} Continuous Live Monitor (real-time Hz & jitter meter)")
        print(f"  {_c('\033[1m', '[4]')} Rumble Stress Test (0% baseline vs. 75% vibration)")
        print(f"  {_c('\033[1m', '[5]')} Choose Specific Backend (Raw HID, XInput, or WinMM)")
        print(f"  {_c('\033[1m', '[0]')} Exit")

        try:
            choice = input("\nEnter choice [1-5, 0]: ").strip()
        except (KeyboardInterrupt, EOFError):
            break

        if choice == "1":
            guided_ab_comparison()
        elif choice == "2":
            if not current_backend:
                current_backend = auto_select_backend() or wait_for_backend()
            stats = run_benchmark_session(current_backend, duration_sec=10.0, label="Quick 10s Benchmark")
            print_stats_table(stats, "Quick Benchmark Results")
        elif choice == "3":
            if not current_backend:
                current_backend = auto_select_backend() or wait_for_backend()
            live_monitor(current_backend)
        elif choice == "4":
            if not current_backend:
                current_backend = auto_select_backend(backend_filter="xinput") or auto_select_backend() or wait_for_backend()
            try:
                run_rumble_stress_test(current_backend)
            except RuntimeError as exc:
                print(_c("\033[91m", f"[-] {exc}"))
        elif choice == "5":
            selected = select_backend_menu()
            if selected is not None:
                current_backend = selected
                print(_c("\033[92m", f"[+] Selected: {current_backend.name}"))
        elif choice == "0" or choice.lower() == "q":
            break
        else:
            print(_c("\033[91m", "Invalid choice. Please select 0-5."))


def main(argv: Optional[List[str]] = None) -> int:
    global USE_COLOR
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.json and not (args.quick or args.list):
        parser.error("--json is only supported with --quick or --list.")

    if args.rumble_stress and args.rumble == 0:
        parser.error("--rumble must be between 1 and 100 for --rumble-stress (got 0).")

    if args.no_color or not sys.stdout.isatty():
        USE_COLOR = False
    else:
        USE_COLOR = _enable_windows_ansi()

    try:
        if args.dry_run:
            return run_dry_run_self_test()

        if args.list:
            backends = enumerate_available_backends()
            if args.json:
                payload = [
                    {
                        "name": b.name,
                        "kind": b.backend_kind,
                        "transport": b.transport,
                        "measurement_mode": b.measurement_mode,
                        "details": b.details,
                        "supports_rumble": b.supports_rumble(),
                    }
                    for b in backends
                ]
                print(json.dumps(payload, indent=2))
            else:
                print("Detected Controller Backends:")
                if not backends:
                    print("  (none detected)")
                for i, b in enumerate(backends, 1):
                    print(f"  [{i}] {b.name} | mode={b.measurement_mode} | {b.details}")
            return 0

        if args.quick:
            backend = _resolve_cli_backend(args)
            if not backend:
                print(_c("\033[91m", "[-] No matching active controller backend found."))
                return 1
            rumble_pct = 0 if args.rumble is None else args.rumble
            stats = run_benchmark_session(
                backend,
                duration_sec=args.duration,
                label=f"Quick {args.duration:.1f}s Benchmark",
                rumble_pct=rumble_pct,
                quiet=args.json,
            )
            if args.json:
                print(json.dumps(stats.to_dict(), indent=2))
            else:
                print_stats_table(stats, "Quick Benchmark Results")
            return 0

        if args.rumble_stress:
            rumble_pct = 75 if args.rumble is None else args.rumble
            backend = _resolve_cli_backend(args)
            if not backend:
                print(_c("\033[91m", "[-] No matching active controller backend found."))
                return 1
            try:
                run_rumble_stress_test(backend, duration_sec=args.duration, rumble_pct=rumble_pct)
            except RuntimeError as exc:
                print(_c("\033[91m", f"[-] {exc}"), file=sys.stderr)
                return 1
            return 0

        if args.live:
            backend = _resolve_cli_backend(args) or wait_for_backend()
            live_monitor(backend)
            return 0

        if args.ab:
            guided_ab_comparison(duration_sec=args.duration)
            return 0

        interactive_menu()
        return 0
    finally:
        _cleanup_all_rumble()
        disable_high_res_timer()
        if not (args.list or args.dry_run or args.json):
            print("\n[+] Benchmark finished.")


if __name__ == "__main__":
    raise SystemExit(main())
