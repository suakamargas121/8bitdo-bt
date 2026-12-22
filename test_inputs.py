import argparse
import ctypes
from ctypes import wintypes
import math
import sys
import time
from typing import Optional, Tuple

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


BUTTON_NAMES = {
    0x0001: "DPAD_UP",
    0x0002: "DPAD_DOWN",
    0x0004: "DPAD_LEFT",
    0x0008: "DPAD_RIGHT",
    0x0010: "START",
    0x0020: "BACK",
    0x0040: "LEFT_THUMB",
    0x0080: "RIGHT_THUMB",
    0x0100: "LB",
    0x0200: "RB",
    0x1000: "A",
    0x2000: "B",
    0x4000: "X",
    0x8000: "Y",
}


def load_xinput() -> Tuple[Optional[object], Optional[str]]:
    """Load XInput DLL and configure XInputGetState signature."""
    if sys.platform != "win32":
        return None, None
    for dll_name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            dll = ctypes.windll.LoadLibrary(dll_name)
            get_state = dll.XInputGetState
            get_state.argtypes = [wintypes.DWORD, ctypes.POINTER(XINPUT_STATE)]
            get_state.restype = wintypes.DWORD
            return dll, dll_name
        except Exception:
            pass
    return None, None


def format_state(state: XINPUT_STATE) -> str:
    gp = state.Gamepad
    pressed = [name for mask, name in BUTTON_NAMES.items() if (gp.wButtons & mask)]
    btns = ",".join(pressed) if pressed else "None"
    return (
        f"LX:{gp.sThumbLX:6d} LY:{gp.sThumbLY:6d} | "
        f"RX:{gp.sThumbRX:6d} RY:{gp.sThumbRY:6d} | "
        f"LT:{gp.bLeftTrigger:3d} RT:{gp.bRightTrigger:3d} | "
        f"Buttons: {btns}"
    )


def find_controller(preferred: Optional[int], get_state_fn) -> Optional[int]:
    state = XINPUT_STATE()
    indices = [preferred] if preferred is not None else list(range(4))
    for idx in indices:
        if get_state_fn(idx, ctypes.byref(state)) == 0:
            return idx
    return None


def _non_negative_finite_float(raw: str) -> float:
    try:
        val = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid float value: {raw!r}") from exc
    if not math.isfinite(val) or val < 0.0:
        raise argparse.ArgumentTypeError(f"must be a finite number >= 0 (got {raw!r})")
    return val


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
        description="8BitDo Controller Live Input Test (XInput)",
    )
    parser.add_argument(
        "-c", "--controller",
        type=int,
        choices=[0, 1, 2, 3],
        default=None,
        help="Specific XInput controller index (0-3). Auto-detects first connected by default.",
    )
    parser.add_argument(
        "--duration",
        type=_non_negative_finite_float,
        default=0.0,
        help="Optional test duration in seconds (0 = run until Ctrl+C)",
    )
    parser.add_argument(
        "--interval",
        type=_positive_finite_float,
        default=15.0,
        help="Polling interval in milliseconds (default: 15.0)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Print current controller state once and exit",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify XInput DLL loading and state formatting without requiring a controller",
    )
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    print("=" * 60)
    print(" 8BitDo Controller Input Test (XInput)")
    print("=" * 60)

    xinput_dll, dll_name = load_xinput()

    if args.dry_run:
        sample = XINPUT_STATE()
        sample.Gamepad.wButtons = 0x1000 | 0x0100
        sample.Gamepad.sThumbLX = 12345
        sample.Gamepad.bLeftTrigger = 255
        formatted = format_state(sample)
        print(f"[+] Dry-run check: platform={sys.platform}, loaded={dll_name}")
        print(f"[+] Sample format: {formatted}")
        assert "A" in formatted and "LB" in formatted
        return 0

    if not xinput_dll:
        print("[-] Failed to load XInput DLL (xinput1_4.dll, xinput1_3.dll, xinput9_1_0.dll).")
        return 1

    print(f"[+] Loaded {dll_name}")
    print("\nScanning for active XInput controller...")
    get_state_fn = xinput_dll.XInputGetState
    connected_idx = find_controller(args.controller, get_state_fn)

    if connected_idx is None:
        print("[-] No XInput controller connected.")
        print("    Check Windows Device Manager to ensure the device has started without errors.")
        return 1

    print(f"[+] Controller {connected_idx} is CONNECTED!")
    state = XINPUT_STATE()

    if args.once:
        if get_state_fn(connected_idx, ctypes.byref(state)) == 0:
            print(format_state(state))
            return 0
        print("[-] Failed to read controller state.")
        return 1

    print(f"Streaming live input data from Controller {connected_idx} (Press Ctrl+C to stop)...")
    print("Move sticks, squeeze triggers, and press buttons:\n")

    poll_sec = max(0.001, float(args.interval) / 1000.0)
    deadline = (time.monotonic() + float(args.duration)) if args.duration > 0 else None
    last_packet: Optional[int] = None
    was_disconnected = False

    try:
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                print("\n[+] Timed input test completed.")
                return 0

            res = get_state_fn(connected_idx, ctypes.byref(state))
            if res == 0:
                if was_disconnected:
                    print(f"\n[+] Controller {connected_idx} reconnected!")
                    was_disconnected = False
                    last_packet = None
                if state.dwPacketNumber != last_packet:
                    last_packet = state.dwPacketNumber
                    print(format_state(state))
            elif not was_disconnected:
                print(f"\n[!] Controller {connected_idx} disconnected (waiting for reconnect...)")
                was_disconnected = True

            time.sleep(poll_sec)
    except KeyboardInterrupt:
        print("\n[+] Test stopped by user.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
