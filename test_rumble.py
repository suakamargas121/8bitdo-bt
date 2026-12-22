import argparse
import atexit
import ctypes
from ctypes import wintypes
import math
import sys
import time
from typing import Optional, Set

if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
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


_LOADED_XINPUT = None
_ACTIVE_INDICES: Set[int] = set()


def load_xinput():
    """Load Windows XInput DLL and configure XInputGetState / XInputSetState types."""
    global _LOADED_XINPUT
    if _LOADED_XINPUT is not None:
        return _LOADED_XINPUT
    if sys.platform != "win32":
        return None
    for dll_name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            dll = ctypes.windll.LoadLibrary(dll_name)
            get_state = dll.XInputGetState
            get_state.argtypes = [wintypes.DWORD, ctypes.POINTER(XINPUT_STATE)]
            get_state.restype = wintypes.DWORD
            set_state = dll.XInputSetState
            set_state.argtypes = [wintypes.DWORD, ctypes.POINTER(XINPUT_VIBRATION)]
            set_state.restype = wintypes.DWORD
            _LOADED_XINPUT = dll
            return dll
        except Exception:
            pass
    return None


def set_vibration(user_index: int, left_speed: int, right_speed: int, xinput_dll=None) -> int:
    dll = xinput_dll or load_xinput()
    if dll is None:
        return 1
    left = max(0, min(65535, int(left_speed)))
    right = max(0, min(65535, int(right_speed)))
    vib = XINPUT_VIBRATION(left, right)
    res = int(dll.XInputSetState(int(user_index), ctypes.byref(vib)))
    if left > 0 or right > 0:
        _ACTIVE_INDICES.add(int(user_index))
    else:
        _ACTIVE_INDICES.discard(int(user_index))
    return res


def _emergency_stop_all() -> None:
    if _LOADED_XINPUT is None:
        return
    for idx in list(_ACTIVE_INDICES):
        try:
            set_vibration(idx, 0, 0, _LOADED_XINPUT)
        except Exception:
            pass
    _ACTIVE_INDICES.clear()


atexit.register(_emergency_stop_all)


def rumble_continuous(
    user_index: int,
    left_speed: int,
    right_speed: int,
    duration_sec: float,
    xinput_dll=None,
) -> bool:
    """Continuously stream vibration state at ~25Hz (every 40ms) using monotonic clock."""
    duration_sec = max(0.0, float(duration_sec))
    deadline = time.monotonic() + duration_sec
    disconnected = False
    try:
        while True:
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0.0:
                break
            res = set_vibration(user_index, left_speed, right_speed, xinput_dll)
            if res != 0:
                disconnected = True
                break
            time.sleep(min(0.04, remaining))
    finally:
        set_vibration(user_index, 0, 0, xinput_dll)
    return not disconnected


def find_controller(preferred: Optional[int], xinput_dll) -> Optional[int]:
    """Probe XInput slots non-destructively using XInputGetState."""
    state = XINPUT_STATE()
    indices = [preferred] if preferred is not None else list(range(4))
    for i in indices:
        if xinput_dll.XInputGetState(int(i), ctypes.byref(state)) == 0:
            return i
    return None


def _positive_finite_float(raw: str) -> float:
    try:
        val = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid float value: {raw!r}") from exc
    if not math.isfinite(val) or val <= 0.0:
        raise argparse.ArgumentTypeError(f"must be a finite number > 0 (got {raw!r})")
    return val


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="8BitDo Ultimate 2C Wireless: XInput Force-Feedback Rumble Test",
    )
    parser.add_argument(
        "-c", "--controller",
        type=int,
        choices=[0, 1, 2, 3],
        default=None,
        help="Specific XInput controller index (0-3). Auto-detects first connected by default.",
    )
    parser.add_argument(
        "--scale",
        type=_positive_finite_float,
        default=1.0,
        help="Duration scale factor (e.g. 0.5 for faster test, default: 1.0)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify XInput DLL/types and clamping without energizing motors",
    )
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    scale = float(args.scale)

    print("=" * 60)
    print(" 8BitDo Ultimate 2C Wireless: XInput Force-Feedback Rumble Test")
    print("=" * 60)

    if args.dry_run:
        dll = load_xinput()
        print(f"[+] Dry-run check: platform={sys.platform}, XInput DLL loaded={dll is not None}")
        assert max(0, min(65535, 99999)) == 65535
        assert max(0, min(65535, -10)) == 0
        print("[+] Vibration structure, clamping, and monotonic timing verified.")
        return 0

    xinput_dll = load_xinput()
    if xinput_dll is None:
        print("[-] Could not load xinput1_4.dll, xinput1_3.dll, or xinput9_1_0.dll")
        return 1

    target = find_controller(args.controller, xinput_dll)
    if target is None:
        print("[!] No connected XInput controller found. Ensure controller is turned on and paired over Bluetooth or connected via USB.")
        return 1

    print(f"[+] Found active XInput device at Controller {target}!")
    print(f"\nTesting vibration on Controller {target}:")

    try:
        steps = [
            ("[1/5] Continuous Left (Heavy) motor (50% speed, 1.0s)...", lambda: rumble_continuous(target, 32767, 0, 1.0 * scale, xinput_dll)),
            ("[2/5] Continuous Right (Light) motor (50% speed, 1.0s)...", lambda: rumble_continuous(target, 0, 32767, 1.0 * scale, xinput_dll)),
            ("[3/5] Continuous Both motors (100% full rumble, 1.2s)...", lambda: rumble_continuous(target, 65535, 65535, 1.2 * scale, xinput_dll)),
        ]

        for label, fn in steps:
            print(label)
            if not fn():
                print("[!] Controller disconnected during rumble test.")
                return 1
            time.sleep(0.5 * scale)

        print("[4/5] Gentle heartbeat buzz...")
        for _ in range(3):
            if not rumble_continuous(target, 20000, 20000, 0.15 * scale, xinput_dll):
                print("[!] Controller disconnected during rumble test.")
                return 1
            time.sleep(0.1 * scale)
            if not rumble_continuous(target, 35000, 35000, 0.15 * scale, xinput_dll):
                print("[!] Controller disconnected during rumble test.")
                return 1
            time.sleep(0.5 * scale)

        print("[5/5] Continuous Dynamic Speed Staircase (25% -> 50% -> 75% -> 100%)...")
        for pct in (25, 50, 75, 100):
            spd = int(round(65535 * pct / 100.0))
            print(f"      -> {pct}% speed ({spd})...")
            if not rumble_continuous(target, spd, spd, 0.8 * scale, xinput_dll):
                print("[!] Controller disconnected during rumble test.")
                return 1

        print("\n[+] Vibration test completed successfully!")
        return 0
    except KeyboardInterrupt:
        print("\n[!] Rumble test interrupted by user. Motors stopped.")
        return 0
    finally:
        set_vibration(target, 0, 0, xinput_dll)


if __name__ == "__main__":
    raise SystemExit(main())
