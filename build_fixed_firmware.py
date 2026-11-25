#!/usr/bin/env python3
"""Build the Windows 11 native XInput + 2.4G-matched rumble firmware for 8BitDo Ultimate 2C Wireless."""

import argparse
import hashlib
import struct
import zlib
from pathlib import Path

DEFAULT_SRC = Path("8bitdo-ultimate-2c-wireless_v1.06-beta_model-0x301B.dat")
DEFAULT_DST = Path("ultimate2c-xbox-windows-rumble.dat")

WRAPPER_SIZE = 0x1C
IMAGE_BASE = 0x6000
EXPECTED_FLASH_LEN = 0x12400

PNP_VALUE_FILE = 0x11488
STOCK_PNP = bytes.fromhex("02 c8 2d 02 60 01 00")

REPORT_MAP_FILE = 0x11414
STOCK_MAP_LEN = 0x74
GATT_MAP_ENTRY = 0x11864
STOCK_MAP = bytes.fromhex(
    "05 01 09 05 a1 01 85 01 05 01 15 00 25 07 46 3b 01 95 01 75 04 65 14 09 39"
    " 81 42 75 01 95 04 81 01 15 00 26 ff 00 09 30 09 31 09 32 09 35 95 04 75 08"
    " 81 02 05 02 15 00 26 ff 00 09 c4 09 c5 95 02 75 08 81 02 05 09 19 01 29 10"
    " 15 00 25 01 75 01 95 10 81 02 05 06 09 20 15 00 25 64 75 08 95 01 81 02 05"
    " 0f 09 70 85 05 15 00 25 64 75 08 95 04 91 02 c0"
)

HOOK_FILE = 0x5B38
STOCK_HOOK = bytes.fromhex("40 a0 1d a1 6a 06 0a a3 08 90 88 9d")

CAVE_FILE = 0x12340
TRAILER_LEN = 0xDC

# Windows Xbox BLE Clean HID Report Descriptor with Full Force-Feedback Rumble (116 bytes == 116 byte slot)
# Satisfies xinputhid.sys!0x140003ed4 and eliminates Code 10:
#   - Report 1 (Input, 19 bytes payload):
#       * Left Stick X/Y (0x30/0x31), Right Stick Z/Rz (0x32/0x35) (4x 16-bit)
#       * Triggers: Brake LT (0xC5), Accelerator RT (0xC4) (2x 16-bit)
#       * D-Pad: Hat switch (0x39) (4-bit + 4-bit pad)
#       * Buttons: 1..16 (16-bit)
#       * Elite tail padding (32-bit const)
#   - Report 3 (Output, 8 bytes payload):
#       * Usage 0x97: Motor enable mask (4-bit + 4-bit pad)
#       * Usage 0x70: Motor magnitudes (4x 8-bit array for 4 rumble motors)
#       * Usage 0x50: Duration (8-bit)
#       * Usage 0xA7: Delay (8-bit)
#       * Usage 0x7C: Loop count (8-bit)
NEW_MAP = bytes.fromhex(
    "05010905a1018501"
    "150026ffff751019302932093595048102"
    "050209c509c495028102"
    "050109391501250875049501814275048103"
    "05091901291015002501750195108102"
    "752095018103"
    "050f09218503a102"
    "0997750491029103"
    "09702564750895049102"
    "095009a7097c26ff0095039102"
    "c0c0"
)

assert len(NEW_MAP) <= STOCK_MAP_LEN, f"Map too big: {len(NEW_MAP)} > {STOCK_MAP_LEN}"

HOOK_HEX = "0c90029cc006c006c006c006"
# Proven Stable Windows Input Code Cave:
# Translates stock reports into 19-byte Xbox reports with verified 16-bit stick & trigger axes
CAVE_HEX = "88606c066d0620b5684820406040a848a040e040e848204160412849a041e041a84981f0214281f96142684981f0a14281f9e142284808a801c400a0008001b02043e849dba108006043284a7ca10800a04300a0e84902ec04a10a0092f803ec20a10b001bf91a03e243224400a06044a04440a01da122ec13a3fc974b990860f397c09b"
# 2.4G-Matched Full Power Motor Scheduler Handler (0x9B30):
# Restores the 8BitDo motor scheduler (0x9B30) which drives the background 10ms PWM tick (0x9B68).
# Scales Windows 0..100 (enforced by Logical Max 100 in NEW_MAP) to 2.4G range 0..250
# (2.5x: (val<<1) + (val>>1); values >102 would wrap uint8_t inside 0x9B30):
#   - 100% vibration -> 250 (Full 98% 2.4G Power)
#   - 50% vibration  -> 125 (Strong 2.4G Rumble)
#   - 25% vibration  -> 62  (Distinct 2.4G Buzz)
# r2 = 255 (ffa2): 2.55s continuous hold timer
HANDLER_HEX = "106504ec204b43f840f0c0e8614b4bf849f0c9e8ffa2f797a99b00a0106d"
STATIC_REF = bytes.fromhex("03 02")

HOOK = bytes.fromhex(HOOK_HEX)
CAVE = bytes.fromhex(CAVE_HEX)
HANDLER = bytes.fromhex(HANDLER_HEX)
HANDLER_FILE = CAVE_FILE + len(CAVE)
STATIC_REF_FILE = HANDLER_FILE + len(HANDLER)

ENTRY_VALUE_OUTPUT = 0x1181C
ENTRY_REF_OUTPUT = 0x11834


def fw_addr(file_off: int) -> int:
    return file_off - WRAPPER_SIZE + IMAGE_BASE


def validate_stock_firmware(data: bytearray) -> None:
    expected_size = WRAPPER_SIZE + EXPECTED_FLASH_LEN
    if len(data) != expected_size:
        raise SystemExit(f"unexpected firmware size {len(data)} bytes (expected {expected_size})")

    if data[0:4] != bytes.fromhex("6a 00 01 00"):
        raise SystemExit(f"input is not the 1.06 beta (header {data[0:4].hex(' ')})")

    _, addr, length, pid = struct.unpack_from("<IIII", data, 0)
    if addr != IMAGE_BASE or length != EXPECTED_FLASH_LEN or pid != 0x301B:
        raise SystemExit(
            f"unexpected wrapper metadata: addr=0x{addr:x} len=0x{length:x} pid=0x{pid:x}"
        )

    got_pnp = bytes(data[PNP_VALUE_FILE : PNP_VALUE_FILE + len(STOCK_PNP)])
    if got_pnp != STOCK_PNP:
        raise SystemExit(f"PnP ID is not stock at 0x{PNP_VALUE_FILE:x}: {got_pnp.hex(' ')}")

    got_map = bytes(data[REPORT_MAP_FILE : REPORT_MAP_FILE + STOCK_MAP_LEN])
    if got_map != STOCK_MAP:
        raise SystemExit("report map is not stock")

    ent = struct.unpack_from("<HBBIIIII", data, GATT_MAP_ENTRY)
    if ent[3] != STOCK_MAP_LEN:
        raise SystemExit(
            f"GATT map entry length is 0x{ent[3]:x}, expected 0x{STOCK_MAP_LEN:x}"
        )

    got_hook = bytes(data[HOOK_FILE : HOOK_FILE + len(STOCK_HOOK)])
    if got_hook != STOCK_HOOK:
        raise SystemExit(f"hook site is not stock at 0x{HOOK_FILE:x}: {got_hook.hex(' ')}")

    out_val = struct.unpack_from("<HBBIIIII", data, ENTRY_VALUE_OUTPUT)
    if out_val[3] != 1 or out_val[6] != 0:
        raise SystemExit(
            f"output value entry is not stock at 0x{ENTRY_VALUE_OUTPUT:x}: len={out_val[3]} cb=0x{out_val[6]:x}"
        )

    out_ref = struct.unpack_from("<HBBIIIII", data, ENTRY_REF_OUTPUT)
    if out_ref[3] != 2:
        raise SystemExit(
            f"output ref entry is not stock at 0x{ENTRY_REF_OUTPUT:x}: len={out_ref[3]}"
        )

    if data[CAVE_FILE : CAVE_FILE + TRAILER_LEN] != bytes(TRAILER_LEN):
        raise SystemExit("trailer is not empty")

    total_trailer = len(CAVE) + len(HANDLER) + len(STATIC_REF)
    if total_trailer > TRAILER_LEN:
        raise SystemExit(f"trailer blob too large: {total_trailer} > {TRAILER_LEN}")


def update_telink_crc(data: bytearray) -> int:
    payload = memoryview(data)[WRAPPER_SIZE:]
    if payload[0x08:0x0C].tobytes() != b"KNLT":
        raise SystemExit("not a Telink KNLT firmware payload")
    hsize = struct.unpack_from("<I", payload, 0x18)[0]
    if hsize < 8 or hsize > len(payload) or (hsize & 0x0F) != 4:
        raise SystemExit(f"invalid Telink hsize 0x{hsize:x}")
    crc_without_word = zlib.crc32(payload[: hsize - 4]) & 0xFFFFFFFF
    stored_crc = (~crc_without_word) & 0xFFFFFFFF
    struct.pack_into("<I", data, WRAPPER_SIZE + hsize - 4, stored_crc)
    return stored_crc


def build_firmware(src: Path, dst: Path) -> None:
    if not src.is_file():
        raise SystemExit(f"input firmware not found: {src}")
    if src.resolve() == dst.resolve():
        raise SystemExit(f"refusing to overwrite input firmware in-place: {dst}")

    data = bytearray(src.read_bytes())
    validate_stock_firmware(data)

    # 1. PnP ID: Microsoft Xbox Series X|S Wireless Controller (045E:0B13)
    pnp = bytearray(STOCK_PNP)
    struct.pack_into("<H", pnp, 1, 0x045E)
    struct.pack_into("<H", pnp, 3, 0x0B13)
    data[PNP_VALUE_FILE : PNP_VALUE_FILE + len(pnp)] = pnp

    # 2. Report Map in place
    data[REPORT_MAP_FILE : REPORT_MAP_FILE + STOCK_MAP_LEN] = NEW_MAP + bytes(
        STOCK_MAP_LEN - len(NEW_MAP)
    )
    struct.pack_into("<I", data, GATT_MAP_ENTRY + 4, len(NEW_MAP))

    # 3. Hook + Cave + Handler + Static Ref
    data[HOOK_FILE : HOOK_FILE + len(HOOK)] = HOOK
    data[CAVE_FILE : CAVE_FILE + len(CAVE)] = CAVE
    data[HANDLER_FILE : HANDLER_FILE + len(HANDLER)] = HANDLER
    data[STATIC_REF_FILE : STATIC_REF_FILE + len(STATIC_REF)] = STATIC_REF

    # 4. Output report
    struct.pack_into("<I", data, ENTRY_VALUE_OUTPUT + 4, 8)
    struct.pack_into("<I", data, ENTRY_VALUE_OUTPUT + 16, fw_addr(HANDLER_FILE) | 1)
    struct.pack_into("<I", data, ENTRY_REF_OUTPUT + 12, fw_addr(STATIC_REF_FILE))

    # 5. Telink CRC
    stored_crc = update_telink_crc(data)

    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    print(f"Generated {dst.name} ({len(data)} bytes, CRC 0x{stored_crc:08x}, SHA-256 {sha})")
    print("  PnP ID: VID=0x045E PID=0x0B13 (Xbox Wireless Controller)")
    print(f"  Report Map: {len(NEW_MAP)} bytes (Full Input + 5-usage Force-Feedback Output Report 3)")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build Windows 11 native XInput + 2.4G-matched rumble firmware for Ultimate 2C Wireless."
    )
    parser.add_argument("src", nargs="?", type=Path, default=DEFAULT_SRC)
    parser.add_argument("dst", nargs="?", type=Path, default=DEFAULT_DST)
    args = parser.parse_args()
    build_firmware(args.src, args.dst)


if __name__ == "__main__":
    main()
