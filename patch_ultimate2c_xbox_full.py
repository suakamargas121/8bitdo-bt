#!/usr/bin/env python3
"""Xbox Elite BLE emulation for the Ultimate 2C Wireless: full wire-format rewrite.

macOS's GameController framework claims the pad under an Xbox BLE identity and
parses input reports with the real Xbox BLE layout (measured against live
captures and the documented Xbox Bluetooth layout). This build makes the
controller a full Xbox Elite-compatible pad:

  1. Bluetooth PnP ID -> Microsoft Xbox Elite V2 Controller BLE (045E:0B22).
     The Elite identity is what makes GameController expose the two extra
     paddle buttons (GCXboxGamepad.paddleButton1/2): Apple's documentation
     states the standard Xbox Wireless Controller has no paddle buttons while
     the Elite has four extra digital buttons.
  2. HID report map replaced in place (fits the stock 116-byte
     slot): 16-bit X/Y/Rx/Ry sticks, 16-bit accel/brake triggers, 4-bit hat
     (1..8, matching the wire), 16 buttons, 4 vendor bytes (the Elite report
     tail: share/select, paddles, profile, trigger settings) - a 19-data-byte
     input report, exactly the Elite BLE report length.
  3. A TC32 code cave in the post-CRC trailer is hooked into the input report
     builder (notify call at 0x5B38). The cave reads the stock 10-byte payload
     and writes the 19-byte Elite payload:

        wire[0..1]   X      (left stick X)      16-bit LE, byte duplicated
        wire[2..3]   Y      (left stick Y)      16-bit LE
        wire[4..5]   Rx     (right stick X)     16-bit LE
        wire[6..7]   Ry     (right stick Y)     16-bit LE
        wire[8..9]   accel  (LT)                10-bit <<2
        wire[10..11] brake  (RT)                10-bit <<2
        wire[12]     hat    (1..8, 0 = none)
        wire[13]     A B X Y LB RB              (bits 0,1,3,4,6,7)
        wire[14]     Options Menu Home L3 R3    (bits 2,3,4,5,6)
        wire[15]     paddles: L4 -> bit0, R4 -> bit1
        wire[16]     paddles, same value (written to both 15 and 16: the
                     Elite PP byte position differs between references)
        wire[17]     0 (profile)
        wire[18]     0 (trigger settings)

     then notifies handle 0x1D with length 19.
  4. Rumble: the stock output-report characteristic is dead (1-byte length and
     a report reference pointing at unpopulated RAM), which is why macOS
     never delivered rumble. Its report reference is repointed to a static
     [03 02] (report 3 = the Xbox BLE rumble report), its length grows to 8,
     and its write callback runs a new TC32 handler that reads the two main
     motor bytes (value[3] = low, value[4] = high - the Xbox BT rumble layout
     SDL uses: [3, 0x0F, LT, RT, LOW, HIGH, 0xFF, 0x00, 0xEB]) and feeds the
     firmware's motor scheduler.
  5. Telink CRC recomputed.

Cave and handler are hand-written TC32 assembled with the tc32-elf toolchain;
the machine code is embedded byte for byte. Everything else stays stock.
"""
import argparse
import hashlib
import struct
from pathlib import Path

from firmware_patch_common import (
    CAVE,
    CAVE_FILE,
    ENTRY_REF_OUTPUT,
    ENTRY_VALUE_OUTPUT,
    GATT_MAP_ENTRY,
    HOOK,
    HOOK_FILE,
    PNP_VALUE_FILE,
    REPORT_MAP_FILE,
    STOCK_HOOK,
    STOCK_MAP_LEN,
    STOCK_PNP,
    fw_addr,
    update_telink_crc,
    validate_stock_firmware,
)

XBOX_VID = 0x045E
XBOX_PID = 0x0B22  # Xbox Elite V2 Controller BLE

NEW_MAP_HEX = "05010905a1018501093009310933093426ffff950475108102050209c409c526ffff95027510810205010939250895017504814295017504810305091901291025019510750181020600ff0901750895048102050f092185030970750895089102c0"
HANDLER_HEX = "106504ec204b614b1ea2f797af9b00a0106d"

NEW_MAP = bytes.fromhex(NEW_MAP_HEX)
HANDLER = bytes.fromhex(HANDLER_HEX)

HANDLER_FILE = CAVE_FILE + len(CAVE)
STATIC_REF_FILE = HANDLER_FILE + len(HANDLER)
STATIC_REF = bytes.fromhex("03 02")  # report 3, type output

OUTPUT_VALUE_LEN = 8


def patch_firmware(src, dst):
    if not src.is_file():
        raise SystemExit(f"input firmware not found: {src}")
    if src.resolve() == dst.resolve():
        raise SystemExit(f"refusing to overwrite input firmware in-place: {dst}")

    data = bytearray(src.read_bytes())
    validate_stock_firmware(
        data,
        total_trailer=len(CAVE) + len(HANDLER) + len(STATIC_REF),
        map_len=len(NEW_MAP),
    )

    # 1. PnP ID -> Microsoft Xbox Elite identity.
    pnp = bytearray(STOCK_PNP)
    struct.pack_into("<H", pnp, 1, XBOX_VID)
    struct.pack_into("<H", pnp, 3, XBOX_PID)
    data[PNP_VALUE_FILE:PNP_VALUE_FILE + len(pnp)] = pnp

    # 2. New report map in place; GATT length updated.
    data[REPORT_MAP_FILE:REPORT_MAP_FILE + STOCK_MAP_LEN] = NEW_MAP + bytes(STOCK_MAP_LEN - len(NEW_MAP))
    struct.pack_into("<I", data, GATT_MAP_ENTRY + 4, len(NEW_MAP))

    # 3. Hook + cave + motor handler + static report reference.
    data[HOOK_FILE:HOOK_FILE + len(HOOK)] = HOOK
    data[CAVE_FILE:CAVE_FILE + len(CAVE)] = CAVE
    data[HANDLER_FILE:HANDLER_FILE + len(HANDLER)] = HANDLER
    data[STATIC_REF_FILE:STATIC_REF_FILE + len(STATIC_REF)] = STATIC_REF

    # 4. Output report: usable length, static [03 02] reference, motor handler.
    struct.pack_into("<I", data, ENTRY_VALUE_OUTPUT + 4, OUTPUT_VALUE_LEN)
    struct.pack_into("<I", data, ENTRY_VALUE_OUTPUT + 16, fw_addr(HANDLER_FILE) | 1)
    struct.pack_into("<I", data, ENTRY_REF_OUTPUT + 12, fw_addr(STATIC_REF_FILE))

    stored_crc = update_telink_crc(data)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()

    print(f"patched {src} -> {dst}")
    print(f"PnP ID      @0x{PNP_VALUE_FILE:x}: {STOCK_PNP.hex(' ')} -> {bytes(pnp).hex(' ')}")
    print(f"    VID 0x{XBOX_VID:04X} (Microsoft), PID 0x{XBOX_PID:04X} (Xbox Elite V2 Controller BLE)")
    print(f"report map  @0x{REPORT_MAP_FILE:x}: {STOCK_MAP_LEN} -> {len(NEW_MAP)} bytes (19 data bytes, Elite tail)")
    print(f"GATT len    @0x{GATT_MAP_ENTRY + 4:x}: {STOCK_MAP_LEN} -> {len(NEW_MAP)}")
    print(f"hook        @0x{HOOK_FILE:x}: {STOCK_HOOK.hex(' ')} -> {HOOK.hex(' ')}")
    print(f"cave        @0x{CAVE_FILE:x} (fw 0x{fw_addr(CAVE_FILE):x}): {len(CAVE)} bytes")
    print(f"handler     @0x{HANDLER_FILE:x} (fw 0x{fw_addr(HANDLER_FILE):x}): {len(HANDLER)} bytes, cb=0x{fw_addr(HANDLER_FILE) | 1:x}")
    print(f"static ref  @0x{STATIC_REF_FILE:x} (fw 0x{fw_addr(STATIC_REF_FILE):x}): {STATIC_REF.hex(' ')} (report 3, output)")
    print(f"output att  @0x{ENTRY_VALUE_OUTPUT:x}: len {OUTPUT_VALUE_LEN}, ref -> 0x{fw_addr(STATIC_REF_FILE):x}")
    print(f"updated Telink CRC: 0x{stored_crc:08x}")
    print(f"SHA-256:            {sha}")


def main():
    parser = argparse.ArgumentParser(
        description="Ultimate 2C Wireless: Xbox Elite BLE identity, full Xbox wire format, rumble path."
    )
    parser.add_argument("src", nargs="?",
                        default="8bitdo-ultimate-2c-wireless_v1.06-beta_model-0x301B.dat")
    parser.add_argument("dst", nargs="?", default="ultimate2c-1.06beta-xbox-full.dat")
    args = parser.parse_args()
    patch_firmware(Path(args.src), Path(args.dst))


if __name__ == "__main__":
    main()
