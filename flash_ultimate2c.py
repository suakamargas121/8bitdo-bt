#!/usr/bin/env python3
"""8BitDo Ultimate 2C Wireless: Windows USB Boot Flasher & Backup Tool.

Communicates with the Telink B80 USB bootloader using python-hidapi.

Device:
  VID: 0x2DC8 (8BitDo)
  PID: 0x3208 (8BitDo Boot)
  Model: 0x301B (Ultimate 2C Wireless)

Boot Mode:
  Hold LB + RB while plugging the controller into a USB-C cable.
  The controller enumerates as "8BitDo Boot" (2DC8:3208).
"""

import argparse
import datetime
import hashlib
import os
import struct
import sys
import time
import zlib
from pathlib import Path
from typing import Optional

try:
    import hid
except ImportError:
    sys.exit(
        "ERROR: 'hidapi' is required. Install it using:\n"
        "  py -3.12 -m pip install hidapi  (or pip install hidapi)"
    )

if not hasattr(hid, "device"):
    sys.exit(
        "ERROR: Wrong 'hid' package is installed (missing hid.device).\n"
        "Uninstall 'hid' and install 'hidapi':\n"
        "  pip uninstall -y hid && pip install hidapi"
    )

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_FIRMWARE_NAME = "ultimate2c-xbox-windows-rumble.dat"
DEFAULT_BACKUP_DIR = SCRIPT_DIR / "backups"

VENDOR_8BITDO = 0x2DC8
PID_ULTIMATE_2C_BOOT = 0x3208
EXPECTED_CONTROLLER_PID = 0x301B

REPORT_ID_PREFIX = 5
BUFFER_SIZE = 65                                    # 1 hidapi report-ID byte (0x00) + 64 data bytes
BOOT_PAYLOAD_OFFSET = 18                            # payload offset in received report
BOOT_MAX_READ = 46                                  # 46 bytes
BOOT_MAX_WRITE = 46                                 # 46 bytes
DAT_WRAPPER_SIZE = 0x1C                             # 28 bytes

DEFAULT_FLASH_ADDR = 0x6000
DEFAULT_FLASH_LEN = 0x12400                         # 74,752 bytes

KNOWN_FIRMWARE_SHA256 = {
    "184be1a3bcaee2e2b84a1cd52153a1a99644f505cfa0603b6c8c831a9d065a2a": (
        "Windows 11 Native XInput + Continuous Rumble + 16-bit Sticks + Latency 0 (ultimate2c-xbox-windows-rumble.dat)"
    ),
    "d4d2d7f7209487623a2b28cdbbd8e15a4506a2256065cff1b357d780969d15ef": (
        "Windows 11 Native XInput Legacy v1 (8-bit sticks, 2.55s hold)"
    ),
    "11c8d195d3ca76da24a33ba92ad9d7ae8ad6f455244864bed4c66898e9074bfb": (
        "Official 8BitDo Stock v1.06 Beta (model 0x301B)"
    ),
}


def _build_crc16_modbus_table() -> tuple[int, ...]:
    table = []
    for i in range(256):
        crc = i
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if (crc & 1) else (crc >> 1)
        table.append(crc & 0xFFFF)
    return tuple(table)


_CRC16_MODBUS_TABLE = _build_crc16_modbus_table()


def crc16_modbus(data: bytes | bytearray | memoryview) -> int:
    """Calculate Modbus CRC16 matching the Telink / 8BitDo bootloader."""
    crc = 0xFFFF
    table = _CRC16_MODBUS_TABLE
    for byte in data:
        crc = (crc >> 8) ^ table[(crc ^ byte) & 0xFF]
    return crc & 0xFFFF


def verify_telink_payload(payload: bytes) -> int:
    """Verify Telink KNLT magic and header-size CRC32 before erasing flash."""
    if len(payload) != DEFAULT_FLASH_LEN:
        raise ValueError(f"Invalid payload length: {len(payload)} (expected {DEFAULT_FLASH_LEN})")
    if payload[0x08:0x0C] != b"KNLT":
        raise ValueError("Invalid firmware payload: missing Telink 'KNLT' signature")
    hsize = struct.unpack_from("<I", payload, 0x18)[0]
    if hsize < 8 or hsize > len(payload) or (hsize & 0x0F) != 4:
        raise ValueError(f"Invalid Telink image size header: 0x{hsize:x}")

    expected_crc = (~zlib.crc32(payload[: hsize - 4])) & 0xFFFFFFFF
    stored_crc = struct.unpack_from("<I", payload, hsize - 4)[0]
    if stored_crc != expected_crc:
        raise ValueError(
            f"Firmware Telink CRC32 mismatch: stored 0x{stored_crc:08x}, expected 0x{expected_crc:08x}"
        )
    return stored_crc


class Ultimate2cBootDevice:
    def __init__(self, device_handle):
        self.dev = device_handle
        self._tx_buf = bytearray(BUFFER_SIZE)

    @classmethod
    def open(cls):
        """Locate and open the single 8BitDo Boot device (2DC8:3208)."""
        devices = hid.enumerate(VENDOR_8BITDO, PID_ULTIMATE_2C_BOOT)
        if not devices:
            return None
        if len(devices) > 1:
            raise RuntimeError(
                f"Found {len(devices)} 8BitDo Boot devices (2DC8:3208). "
                "Disconnect extra controllers so only one target is in BOOT mode."
            )
        last_err = None
        for dev_info in devices:
            h = hid.device()
            try:
                h.open_path(dev_info["path"])
                h.set_nonblocking(False)
                inst = cls(h)
                inst._drain_input()
                return inst
            except Exception as e:
                last_err = e
                try:
                    h.close()
                except Exception:
                    pass
        raise RuntimeError(
            f"Found {len(devices)} 8BitDo Boot device(s) (2DC8:3208) but failed to open: {last_err}"
        )

    def _drain_input(self) -> None:
        """Discard any stale buffered HID input reports without blocking."""
        try:
            self.dev.set_nonblocking(True)
            for _ in range(32):
                if not self.dev.read(64):
                    break
        except Exception:
            pass
        finally:
            try:
                self.dev.set_nonblocking(False)
            except Exception:
                pass

    def close(self):
        try:
            self.dev.close()
        except Exception:
            pass

    def send_boot_command(
        self,
        cmd: int,
        cmd_params: int = 0,
        length: int = 0,
        crc: int = 0,
        total_len: int = 0,
        offset: int = 0,
        payload: bytes | bytearray | memoryview = b"",
        wait_response: bool = True,
        timeout_ms: int = 2000,
        expected_cmd: Optional[int] = None,
        expected_param: Optional[int] = None,
    ) -> bytes:
        """Send a 65-byte Output Report (0x00 hidapi report ID + 0x05 prefix + 63 bytes) and read response."""
        report = self._tx_buf
        report[0] = 0                       # hidapi dummy report ID (device has no HID report IDs)
        report[1] = REPORT_ID_PREFIX        # 8BitDo prefix byte (0x05)
        struct.pack_into("<HHHHII", report, 2, cmd, cmd_params, length, crc, total_len, offset)

        plen = len(payload)
        if plen > BOOT_MAX_WRITE:
            raise ValueError(f"Payload too large: {plen} > {BOOT_MAX_WRITE}")
        if plen:
            report[BOOT_PAYLOAD_OFFSET : BOOT_PAYLOAD_OFFSET + plen] = payload
        if plen < BOOT_MAX_WRITE:
            tail_start = BOOT_PAYLOAD_OFFSET + plen
            report[tail_start:BUFFER_SIZE] = b"\x00" * (BUFFER_SIZE - tail_start)

        try:
            res = self.dev.write(bytes(report))
        except Exception as e:
            raise IOError(f"hid_write failed while sending boot command {cmd}: {e}") from e
        if res <= 0:
            raise IOError(f"hid_write failed while sending boot command {cmd} (returned {res})")

        if not wait_response:
            return b""

        # Read response report (block cleanly in hid_read_timeout until matching packet arrives)
        deadline = time.monotonic() + (timeout_ms / 1000.0)
        while True:
            remaining_ms = int((deadline - time.monotonic()) * 1000.0)
            if remaining_ms <= 0:
                break
            wait_ms = min(200, max(1, remaining_ms))
            t0 = time.monotonic()
            try:
                resp = self.dev.read(64, wait_ms)
            except Exception as e:
                raise IOError(f"hid_read failed on command {cmd}: {e}") from e
            if resp:
                resp_bytes = bytes(resp)
                if len(resp_bytes) >= BOOT_PAYLOAD_OFFSET:
                    if expected_cmd is not None or expected_param is not None:
                        resp_cmd, resp_param = struct.unpack_from("<HH", resp_bytes, 2)
                        if (expected_cmd is not None and resp_cmd != expected_cmd) or (
                            expected_param is not None and resp_param != expected_param
                        ):
                            continue
                    return resp_bytes
            elif time.monotonic() - t0 < 0.0005:
                time.sleep(0.001)

        raise TimeoutError(f"Timeout waiting for response to command {cmd}")

    @staticmethod
    def _expect_ack(resp: bytes, expected_param: int, label: str) -> None:
        if len(resp) < BOOT_PAYLOAD_OFFSET:
            raise RuntimeError(f"{label} short ack: {len(resp)} bytes")
        resp_cmd, resp_param = struct.unpack_from("<HH", resp, 2)
        if resp_cmd != 0 or resp_param != expected_param:
            raise RuntimeError(f"{label} unexpected ack: cmd={resp_cmd} param={resp_param}")

    @staticmethod
    def _validate_flash_range(address: int, length: int) -> None:
        if length <= 0:
            raise ValueError(f"Invalid flash length: {length} (must be > 0)")
        if address < 0:
            raise ValueError(f"Invalid flash address: {address} (must be >= 0)")
        if address + length > 0x100000000:
            raise ValueError(
                f"Flash range out of bounds: 0x{address:x} + 0x{length:x} > 0x100000000"
            )

    def identify(self) -> int:
        """Command 8: returns controller model PID (0x301B)."""
        last_err = None
        for attempt in range(3):
            try:
                resp = self.send_boot_command(
                    cmd=8,
                    cmd_params=0,
                    length=4,
                    total_len=4,
                    offset=0,
                    expected_cmd=0,
                    expected_param=8,
                )
                self._expect_ack(resp, 8, "identify")
                if len(resp) < BOOT_PAYLOAD_OFFSET + 2:
                    raise RuntimeError(f"identify response too short: {len(resp)} bytes")
                return struct.unpack_from("<H", resp, BOOT_PAYLOAD_OFFSET)[0]
            except (TimeoutError, IOError, RuntimeError) as e:
                last_err = e
                if attempt < 2:
                    self._drain_input()
                    time.sleep(0.02)
        raise last_err

    def read_version(self) -> tuple[int, int, bytes]:
        """Read 8 bytes at 0x01017040 (version string)."""
        ver_bytes = self.boot_read(0x01017040, 8)
        main_ver = struct.unpack_from("<H", ver_bytes, 0)[0]
        beta_ver = struct.unpack_from("<H", ver_bytes, 4)[0]
        return main_ver, beta_ver, ver_bytes

    def boot_read(self, address: int, length: int) -> bytes:
        """Command 5: Read flash chunk (up to 46 bytes) with transient retry."""
        if length <= 0:
            raise ValueError(f"Invalid read length: {length}")
        if length > BOOT_MAX_READ:
            length = BOOT_MAX_READ
        last_err = None
        for attempt in range(3):
            try:
                resp = self.send_boot_command(
                    cmd=5,
                    cmd_params=0,
                    length=length,
                    total_len=length,
                    offset=address,
                    expected_cmd=0,
                    expected_param=5,
                )
                self._expect_ack(resp, 5, f"read at 0x{address:x}")
                if len(resp) < BOOT_PAYLOAD_OFFSET + length:
                    raise RuntimeError(
                        f"Short read payload at 0x{address:x}: got {len(resp)} bytes, need {BOOT_PAYLOAD_OFFSET + length}"
                    )
                return resp[BOOT_PAYLOAD_OFFSET : BOOT_PAYLOAD_OFFSET + length]
            except (TimeoutError, IOError, RuntimeError) as e:
                last_err = e
                if attempt < 2:
                    self._drain_input()
                    time.sleep(0.01)
        raise last_err

    def boot_erase(self, address: int, length: int):
        """Command 4: Erase flash region."""
        resp = self.send_boot_command(
            cmd=4,
            cmd_params=0,
            length=0,
            crc=0,
            total_len=length,
            offset=address,
            timeout_ms=10000,
            expected_cmd=0,
            expected_param=4,
        )
        self._expect_ack(resp, 4, "erase")

    def boot_write_chunk(self, address: int, chunk: bytes | bytearray | memoryview, total_len: int):
        """Command 3: Write flash chunk (up to 46 bytes) with Modbus CRC."""
        crc = crc16_modbus(chunk)
        for attempt in range(2):
            try:
                resp = self.send_boot_command(
                    cmd=3,
                    cmd_params=0,
                    length=len(chunk),
                    crc=crc,
                    total_len=total_len,
                    offset=address,
                    payload=chunk,
                    expected_cmd=0,
                    expected_param=3,
                )
                self._expect_ack(resp, 3, f"write chunk at 0x{address:x}")
                return
            except (TimeoutError, IOError):
                if attempt == 0:
                    self._drain_input()
                    time.sleep(0.01)
                    continue
                raise

    def boot_reset(self):
        """Command 7: Reset controller back into runtime firmware."""
        self.send_boot_command(cmd=7, wait_response=False)

    def dump_flash(self, address: int, length: int, progress_cb=None) -> bytes:
        """Read flash memory sequentially in 46-byte chunks."""
        self._validate_flash_range(address, length)
        data = bytearray(length)
        done = 0
        while done < length:
            chunk_len = min(length - done, BOOT_MAX_READ)
            chunk = self.boot_read(address + done, chunk_len)
            data[done : done + len(chunk)] = chunk
            done += len(chunk)
            if progress_cb:
                progress_cb(done, length)
        return bytes(data)

    def write_flash(self, address: int, payload: bytes, progress_cb=None):
        """Erase and write flash memory sequentially."""
        total_len = len(payload)
        self._validate_flash_range(address, total_len)
        view = memoryview(payload)
        self.boot_erase(address, total_len)

        done = 0
        while done < total_len:
            chunk_len = min(total_len - done, BOOT_MAX_WRITE)
            self.boot_write_chunk(address + done, view[done : done + chunk_len], total_len)
            done += chunk_len
            if progress_cb:
                progress_cb(done, total_len)

    def verify_flash(self, address: int, expected: bytes, progress_cb=None):
        """Read back and verify byte-for-byte."""
        total_len = len(expected)
        self._validate_flash_range(address, total_len)
        view = memoryview(expected)
        done = 0
        while done < total_len:
            chunk_len = min(total_len - done, BOOT_MAX_READ)
            chunk = self.boot_read(address + done, chunk_len)
            expected_chunk = view[done : done + chunk_len]
            if memoryview(chunk) != expected_chunk:
                for i, (b_got, b_exp) in enumerate(zip(chunk, expected_chunk)):
                    if b_got != b_exp:
                        offset = address + done + i
                        raise ValueError(
                            f"Verification mismatch at offset 0x{offset:x}: "
                            f"got 0x{b_got:02x}, expected 0x{b_exp:02x}"
                        )
            done += len(chunk)
            if progress_cb:
                progress_cb(done, total_len)


def progress_printer(label: str):
    start_time = time.monotonic()
    last_print = [0.0]

    def cb(done, total):
        now = time.monotonic()
        if now - last_print[0] > 0.08 or done == total:
            pct = (done / total) * 100
            bar_len = 30
            filled = int(bar_len * done // total)
            bar = "#" * filled + "-" * (bar_len - filled)
            if done == total:
                elapsed = max(0.001, now - start_time)
                rate_kbs = (total / 1024.0) / elapsed
                sys.stdout.write(
                    f"\r  {label}: [{bar}] {pct:5.1f}% ({done}/{total} bytes, {elapsed:.1f}s, {rate_kbs:.1f} KB/s)\n"
                )
            else:
                sys.stdout.write(f"\r  {label}: [{bar}] {pct:5.1f}% ({done}/{total} bytes)")
            sys.stdout.flush()
            last_print[0] = now

    return cb


def parse_firmware_bytes(raw: bytes, label: str) -> tuple[int, int, bytes, int]:
    """Parse raw .dat firmware or .bin dump bytes and verify Telink CRC32."""
    if len(raw) < DEFAULT_FLASH_LEN:
        raise ValueError(f"Firmware file too small ({len(raw)} bytes)")

    # Check for 8BitDo .dat wrapper (28 bytes)
    if len(raw) == DAT_WRAPPER_SIZE + DEFAULT_FLASH_LEN:
        _, addr, length, pid = struct.unpack_from("<IIII", raw, 0)
        if addr == DEFAULT_FLASH_ADDR and length == DEFAULT_FLASH_LEN and pid == EXPECTED_CONTROLLER_PID:
            payload = raw[DAT_WRAPPER_SIZE : DAT_WRAPPER_SIZE + length]
            crc = verify_telink_payload(payload)
            return addr, length, payload, crc

    # Raw flash dump (74,752 bytes)
    if len(raw) == DEFAULT_FLASH_LEN:
        crc = verify_telink_payload(raw)
        return DEFAULT_FLASH_ADDR, DEFAULT_FLASH_LEN, raw, crc

    raise ValueError(f"Unrecognized firmware format in {label}: size {len(raw)} bytes")


def parse_firmware_file(path: Path) -> tuple[int, int, bytes, int]:
    """Parse a .dat firmware or raw .bin file and verify its Telink CRC32."""
    return parse_firmware_bytes(path.read_bytes(), path.name)


def _unique_backup_path(backup_dir: Path, prefix: str) -> Path:
    """Generate a collision-free backup file path inside backup_dir."""
    timestamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    pid = os.getpid()
    candidate = backup_dir / f"{prefix}-{timestamp}-{pid}.bin"
    counter = 1
    while candidate.exists():
        candidate = backup_dir / f"{prefix}-{timestamp}-{pid}-{counter}.bin"
        counter += 1
    return candidate


def perform_backup(boot_dev: Ultimate2cBootDevice, out_path: Path):
    if out_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing backup file: {out_path}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Reading flash 0x{DEFAULT_FLASH_ADDR:x}..0x{DEFAULT_FLASH_ADDR + DEFAULT_FLASH_LEN:x} ...")
    data = boot_dev.dump_flash(
        DEFAULT_FLASH_ADDR, DEFAULT_FLASH_LEN, progress_printer("Backing up")
    )
    expected_sha = hashlib.sha256(data).hexdigest()
    # Exclusive create ('xb') guarantees we never clobber an existing backup
    with out_path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    readback = out_path.read_bytes()
    actual_sha = hashlib.sha256(readback).hexdigest()
    if len(readback) != len(data) or actual_sha != expected_sha:
        raise IOError(
            f"Backup verification on disk failed for {out_path} "
            f"(size {len(readback)}/{len(data)}, sha {actual_sha} != {expected_sha})"
        )
    print(f"Backup saved and verified: {out_path} ({len(data)} bytes, SHA-256 {actual_sha})")
    return data


def resolve_firmware_path(firmware_arg: str) -> Path:
    path = Path(firmware_arg)
    if not path.exists() and firmware_arg == DEFAULT_FIRMWARE_NAME:
        fallback = SCRIPT_DIR / DEFAULT_FIRMWARE_NAME
        if fallback.exists():
            return fallback
    return path


def main():
    parser = argparse.ArgumentParser(
        description="8BitDo Ultimate 2C Wireless USB Boot Flasher & Backup Tool"
    )
    parser.add_argument(
        "firmware",
        nargs="?",
        default=DEFAULT_FIRMWARE_NAME,
        help="Path to .dat firmware or .bin flash dump to write.",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--backup",
        metavar="FILE",
        nargs="?",
        const="",
        help="Backup current controller flash and exit without flashing.",
    )
    mode_group.add_argument(
        "--info",
        action="store_true",
        help="Detect device in BOOT mode and display info without modifying flash.",
    )
    mode_group.add_argument(
        "--verify-only",
        action="store_true",
        help="Read back controller flash and verify against firmware without writing.",
    )
    parser.add_argument(
        "--confirm",
        "--yes",
        "-y",
        action="store_true",
        help="Acknowledge flash risk and skip interactive prompt for known builds.",
    )
    parser.add_argument(
        "--allow-unknown",
        action="store_true",
        help="Allow flashing a CRC-valid firmware whose SHA-256 is not in KNOWN_FIRMWARE_SHA256.",
    )
    args = parser.parse_args()

    print("==================================================================")
    print(" 8BitDo Ultimate 2C Wireless - USB Bootloader Tool")
    print("==================================================================")

    # Pre-validate firmware before touching hardware (when flashing or verifying)
    fw_path = None
    addr = length = crc = 0
    payload = b""
    fw_sha = ""
    if not args.info and args.backup is None:
        fw_path = resolve_firmware_path(args.firmware)
        if not fw_path.is_file():
            sys.exit(f"[-] Firmware file not found: {fw_path}")

        fw_bytes = fw_path.read_bytes()
        fw_sha = hashlib.sha256(fw_bytes).hexdigest()
        try:
            addr, length, payload, crc = parse_firmware_bytes(fw_bytes, fw_path.name)
        except ValueError as e:
            sys.exit(f"[-] Refusing invalid firmware '{fw_path}': {e}")

    # Pre-validate backup destination before touching hardware
    backup_target = None
    if args.backup is not None:
        if args.backup:
            backup_target = Path(args.backup)
            if backup_target.exists() and backup_target.is_dir():
                sys.exit(f"[-] Backup target is a directory, expected a file path: {backup_target}")
            if backup_target.exists():
                sys.exit(f"[-] Backup file already exists (refusing to overwrite): {backup_target}")
        else:
            backup_target = _unique_backup_path(DEFAULT_BACKUP_DIR, "controller-flash")

    # Locate boot device
    print("\nScanning for 8BitDo controller in BOOT mode (2DC8:3208)...")
    try:
        boot_dev = Ultimate2cBootDevice.open()
    except RuntimeError as e:
        sys.exit(f"[-] {e}")
    if not boot_dev:
        print("\n[!] Controller not found in BOOT mode.")
        print("To enter BOOT mode:")
        print("  1. Disconnect the USB cable and turn off the controller.")
        print("  2. Hold down LB + RB on the controller.")
        print("  3. While holding LB + RB, plug the USB cable into your PC.")
        print("  4. The controller will enumerate as '8BitDo Boot' (2DC8:3208).")
        print("  5. Run this command again.")
        sys.exit(1)

    try:
        pid = boot_dev.identify()
        print(f"[+] Connected! Bootloader identify PID: 0x{pid:04X}")
        if pid != EXPECTED_CONTROLLER_PID:
            sys.exit(
                f"[-] ERROR: Controller PID is 0x{pid:04X}, expected 0x{EXPECTED_CONTROLLER_PID:04X} "
                f"(Ultimate 2C Wireless). Refusing to operate on unknown hardware."
            )

        try:
            main_v, beta_v, ver_bytes = boot_dev.read_version()
            print(f"[+] Version info: Main={main_v} Beta={beta_v} Raw={ver_bytes.hex(' ')}")
        except Exception as e:
            print(f"[*] Note: Could not read version string ({e})")

        # Info mode
        if args.info:
            print("[+] Device check complete.")
            return

        # Backup-only mode
        if backup_target is not None:
            perform_backup(boot_dev, backup_target)
            return

        # Flash / Verify-only info
        print(f"\nFirmware file:     {fw_path}")
        print(f"Firmware SHA-256:  {fw_sha}")
        print(f"Telink CRC32:      0x{crc:08x} (verified)")
        known_desc = KNOWN_FIRMWARE_SHA256.get(fw_sha)
        if known_desc:
            print(f"[+] Verified build: {known_desc}")
        else:
            print("[*] Note: Custom firmware build (Telink KNLT + CRC32 valid).")
        print(f"Target memory:     0x{addr:04X}..0x{addr+length:04X} ({length} bytes)")

        if args.verify_only:
            print("\nReading back flash for byte-for-byte verification (read-only)...")
            try:
                boot_dev.verify_flash(addr, payload, progress_printer("Verifying"))
                print("[+] Verification SUCCESS: Controller flash matches firmware byte-for-byte!")
                return
            except Exception as e:
                sys.exit(f"[-] Verification failed: {e}")

        # Refuse unknown hashes unless explicitly opted in
        if not known_desc and not args.allow_unknown:
            sys.exit(
                f"[-] Refusing to flash unknown firmware SHA-256: {fw_sha}\n"
                "    Pass --allow-unknown only if you built and audited this image yourself."
            )

        # Risk confirmation
        env_risk = os.environ.get("I_UNDERSTAND_BRICK_RISK") == "1"
        if not (args.confirm or env_risk):
            print("\n" + "=" * 66)
            print(" WARNING: Flashing firmware carries risk of bricking.")
            print(" A backup of your current flash will be automatically saved.")
            print("=" * 66)
            try:
                ans = input("Proceed with flashing? [y/N]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\nAborted.")
                sys.exit(1)
            if ans not in ("y", "yes"):
                print("Aborted by user.")
                sys.exit(0)

        # 1. Mandatory pre-flash backup (exclusive create + disk SHA-256 verification)
        backup_file = _unique_backup_path(DEFAULT_BACKUP_DIR, "pre-flash")
        print("\n[Step 1/4] Taking mandatory pre-flash backup...")
        try:
            perform_backup(boot_dev, backup_file)
        except Exception as e:
            sys.exit(f"[-] FATAL: Backup failed ({e}). Aborting flash for safety.")

        # 2. Erase & Write
        print(f"\n[Step 2/4] Erasing flash and writing new firmware ({length} bytes)...")
        boot_dev.write_flash(addr, payload, progress_printer("Writing"))

        # 3. Readback verify
        print("\n[Step 3/4] Reading back flash for byte-for-byte verification...")
        try:
            boot_dev.verify_flash(addr, payload, progress_printer("Verifying"))
            print("[+] Verification SUCCESS: Readback matches payload byte-for-byte!")
        except Exception as e:
            print(f"\n[-] ERROR: Verification failed! {e}")
            print("Controller has been left in BOOT mode for recovery.")
            print(f"To restore your verified pre-flash backup, run:")
            print(f'  py -3.12 "{Path(__file__).resolve()}" --allow-unknown "{backup_file}"')
            sys.exit(2)

        # 4. Reboot
        print("\n[Step 4/4] Resetting controller into runtime firmware...")
        boot_dev.boot_reset()
        print("\n" + "=" * 66)
        print(" FLASH COMPLETE!")
        print(" The controller will automatically reboot.")
        print(" Bluetooth instructions:")
        print("   1. If previously paired on your PC, go to Windows Settings ->")
        print("      Bluetooth & devices -> select your controller and click 'Remove'.")
        print("   2. Turn on the controller, press the Bluetooth pair button,")
        print("      and pair with your PC.")
        print("   3. It will appear as '8BitDo Ultimate 2C Wireless' (GAP name is unchanged)")
        print("      and bind to xinputhid.sys via PnP ID 045E:0B13.")
        print("=" * 66)

    finally:
        boot_dev.close()


if __name__ == "__main__":
    main()
