#!/usr/bin/env python3
"""Build the Windows 11 native XInput + continuous rumble + 16-bit stick firmware for 8BitDo Ultimate 2C Wireless."""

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
    STOCK_MAP_LEN,
    STOCK_PNP,
    TRAILER_LEN,
    fw_addr,
    update_telink_crc,
    validate_stock_firmware,
)

DEFAULT_SRC = Path("8bitdo-ultimate-2c-wireless_v1.06-beta_model-0x301B.dat")
DEFAULT_DST = Path("ultimate2c-xbox-windows-rumble.dat")

# Additional validated stock patch sites (file offsets)
BLE_LOOP_STOP_FILE = 0x0456C
STOCK_BLE_LOOP_STOP = bytes.fromhex("00 a0 00 a1 00 a2 05 90 dd 9a")  # 0x9B30(0,0,0)

TIMER_TICK_HOOK_FILE = 0x09B7C
STOCK_TIMER_TICK = bytes.fromhex("11 48 00 a9 0e c1 11 40")  # countdown inside 0x09B68
TIMER_HOOK_CAVE_FILE = 0x02500  # 28 unused zero bytes inside 0x24D0..0x251C gap
TIMER_HOOK_CAVE_LEN = 0x1C

CONN_LATENCY_FILE = 0x04100
STOCK_CONN_LATENCY = bytes.fromhex("3b a2")  # tmovs r2, #59 (BLE slave_latency)

# Firmware landmarks (file offsets / RAM addresses)
FN_MOTOR_SCHED = 0x09B30
FN_ATT_NOTIFY = 0x0E654
FN_HOOK_RETURN = 0x05B44
RAM_STICK_BASE = 0x008433EC  # RX=+0, RY=+2, LX=+8, LY=+18
RAM_MOTOR_TIMER = 0x008434F9
RAM_BLE_CONNECTED = 0x008436C4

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

STATIC_REF = bytes.fromhex("03 02")


class _TC32Asm:
    """Minimal verified TC32 assembler operating in file-offset space."""

    def __init__(self, base: int) -> None:
        self.base = base
        self.buf = bytearray()
        self.labels: dict[str, int] = {}
        self.fixups: list[tuple[str, int, str]] = []

    @property
    def pc(self) -> int:
        return self.base + len(self.buf)

    def label(self, name: str) -> None:
        if name in self.labels:
            raise ValueError(f"duplicate label: {name}")
        self.labels[name] = self.pc

    def align4(self) -> None:
        if self.pc % 4 != 0:
            self.h(0x06C0)  # TC32 tnop (NOT ARM's 0x46C0, which is tstorerb r0,[r0,#27]!)

    def h(self, word: int) -> None:
        self.buf += struct.pack("<H", word & 0xFFFF)

    def w(self, word: int) -> None:
        if self.pc % 4 != 0:
            raise ValueError(f"unaligned word literal at 0x{self.pc:x}")
        self.buf += struct.pack("<I", word & 0xFFFFFFFF)

    def tpush(self, mask: int, lr: bool = False) -> None:
        self.h(0x6400 | (0x100 if lr else 0) | (mask & 0xFF))

    def tpop(self, mask: int, pc: bool = False) -> None:
        self.h(0x6C00 | (0x100 if pc else 0) | (mask & 0xFF))

    def tmovs(self, rd: int, imm8: int) -> None:
        self.h(0xA000 | (rd << 8) | (imm8 & 0xFF))

    def tcmp(self, rd: int, imm8: int) -> None:
        self.h(0xA800 | (rd << 8) | (imm8 & 0xFF))

    def tadds_imm3(self, rd: int, rm: int, imm3: int) -> None:
        self.h(0xEC00 | ((imm3 & 7) << 6) | (rm << 3) | rd)

    def tadds_reg(self, rd: int, rm: int, rn: int) -> None:
        self.h(0xE800 | (rn << 6) | (rm << 3) | rd)

    def tsubs_imm8(self, rd: int, imm8: int) -> None:
        self.h(0xB800 | (rd << 8) | (imm8 & 0xFF))

    def tshftl(self, rd: int, rm: int, imm5: int) -> None:
        self.h(0xF000 | ((imm5 & 31) << 6) | (rm << 3) | rd)

    def tshftr(self, rd: int, rm: int, imm5: int) -> None:
        self.h(0xF800 | ((imm5 & 31) << 6) | (rm << 3) | rd)

    def tmvn(self, rd: int, rm: int) -> None:
        self.h(0x03C0 | (rm << 3) | rd)

    def tloadrb(self, rd: int, rb: int, imm5: int) -> None:
        self.h(0x4800 | ((imm5 & 31) << 6) | (rb << 3) | rd)

    def tstorerb(self, rd: int, rb: int, imm5: int) -> None:
        self.h(0x4000 | ((imm5 & 31) << 6) | (rb << 3) | rd)

    def tloadrh(self, rd: int, rb: int, byte_off: int) -> None:
        assert 0 <= byte_off <= 62 and byte_off % 2 == 0
        self.h(0x2800 | ((byte_off // 2) << 6) | (rb << 3) | rd)

    def tstorerh(self, rd: int, rb: int, byte_off: int) -> None:
        assert 0 <= byte_off <= 62 and byte_off % 2 == 0
        self.h(0x2000 | ((byte_off // 2) << 6) | (rb << 3) | rd)

    def tloadr_pc(self, rd: int, label: str) -> None:
        self.fixups.append(("pcrel", len(self.buf), label))
        self.h(0x0800 | (rd << 8))

    def tjcond(self, cond: int, label: str) -> None:
        self.fixups.append(("jcond", len(self.buf), label))
        self.h(0xC000 | ((cond & 0xF) << 8))

    def tjl(self, target: int) -> None:
        self.buf += _encode_tjl(self.pc, target)

    def finalize(self) -> bytes:
        for kind, off, label in self.fixups:
            pc = self.base + off
            tgt = self.labels[label]
            if kind == "pcrel":
                assert tgt % 4 == 0, f"unaligned literal {label} @ 0x{tgt:x}"
                delta = tgt - ((pc + 4) & ~3)
                assert 0 <= delta <= 255 * 4 and delta % 4 == 0
                word = struct.unpack_from("<H", self.buf, off)[0]
                struct.pack_into("<H", self.buf, off, word | (delta // 4))
            elif kind == "jcond":
                diff = tgt - (pc + 4)
                assert diff % 2 == 0
                rel = diff // 2
                assert -128 <= rel <= 127
                word = struct.unpack_from("<H", self.buf, off)[0]
                struct.pack_into("<H", self.buf, off, word | (rel & 0xFF))
        return bytes(self.buf)


def _encode_tjl(pc: int, target: int) -> bytes:
    diff = target - (pc + 4)
    assert diff % 2 == 0
    off = diff // 2
    assert -(1 << 21) <= off < (1 << 21)
    return struct.pack("<HH", 0x9000 | ((off >> 11) & 0x7FF), 0x9800 | (off & 0x7FF))


def _build_16bit_cave(base: int) -> bytes:
    """Remap Xbox input report using native 16-bit Hall-effect stick RAM + clean wire[16]=0."""
    a = _TC32Asm(base)
    a.buf += CAVE[0x00:0x08]
    a.tloadr_pc(3, "stick_base")  # r3 = 0x008433EC
    a.tloadrh(0, 3, 8)            # LX (0x008433F4)
    a.tmvn(0, 0)                  # match stock BLE 0x05AF6 X inversion
    a.tstorerh(0, 4, 0)           # wire[0..1]
    a.tloadrh(0, 3, 18)           # LY (0x008433FE)
    a.tstorerh(0, 4, 2)           # wire[2..3]
    a.tloadrh(0, 3, 0)            # RX (0x008433EC)
    a.tmvn(0, 0)                  # match stock BLE 0x05B0E X inversion
    a.tstorerh(0, 4, 4)           # wire[4..5]
    a.tloadrh(0, 3, 2)            # RY (0x008433EE)
    a.tstorerh(0, 4, 6)           # wire[6..7]

    # Reuse proven triggers/hat/buttons/paddles/notify/return, clearing wire[16] to 0
    tail = bytearray(CAVE[0x20:])
    assert tail[0x4A:0x52] == bytes.fromhex("22 44 00 a0 60 44 a0 44")
    tail[0x4A:0x52] = bytes.fromhex("00 a0 20 44 60 44 a0 44")
    orig_notify_pc = CAVE_FILE + 0x7A
    orig_ret_pc = CAVE_FILE + 0x80
    assert tail[0x5A:0x5E] == _encode_tjl(orig_notify_pc, FN_ATT_NOTIFY)
    assert tail[0x60:0x64] == _encode_tjl(orig_ret_pc, FN_HOOK_RETURN)
    tail[0x5A:0x5E] = _encode_tjl(a.pc + 0x5A, FN_ATT_NOTIFY)
    tail[0x60:0x64] = _encode_tjl(a.pc + 0x60, FN_HOOK_RETURN)
    a.buf += tail

    a.align4()
    a.label("stick_base")
    a.w(RAM_STICK_BASE)
    return a.finalize()


def _build_continuous_handler(base: int) -> bytes:
    """Clamp 0..100, scale 2.5x (0..250), clear timed-buzz counter, call 0x9B30(l, r, 0)."""
    a = _TC32Asm(base)
    a.tpush(1 << 4, lr=True)
    a.tadds_imm3(4, 0, 0)         # r4 = report buffer
    a.tloadrb(0, 4, 12)           # left magnitude
    a.tcmp(0, 100)
    a.tjcond(9, "left_ok")        # tjls
    a.tmovs(0, 100)
    a.label("left_ok")
    a.tshftr(3, 0, 1)
    a.tshftl(0, 0, 1)
    a.tadds_reg(0, 0, 3)          # 2.5x (0..250)

    a.tloadrb(1, 4, 13)           # right magnitude
    a.tcmp(1, 100)
    a.tjcond(9, "right_ok")       # tjls
    a.tmovs(1, 100)
    a.label("right_ok")
    a.tshftr(3, 1, 1)
    a.tshftl(1, 1, 1)
    a.tadds_reg(1, 1, 3)          # 2.5x (0..250)

    a.tloadr_pc(3, "motor_timer") # 0x008434F9
    a.tmovs(2, 0)
    a.tstorerb(2, 3, 0)           # override any active timed buzz
    a.tjl(FN_MOTOR_SCHED)         # 0x09B30(left, right, 0) -- infinite hold matching 2.4G/USB
    a.tmovs(0, 0)
    a.tpop(1 << 4, pc=True)

    a.align4()
    a.label("motor_timer")
    a.w(RAM_MOTOR_TIMER)
    return a.finalize()


def _build_ble_stop_stub(base: int) -> bytes:
    """Replace BLE loop's unconditional 0x9B30(0,0,0) wipe at 0x0456C: stop only when disconnected."""
    a = _TC32Asm(base)
    a.tpush(0, lr=True)
    a.tloadr_pc(3, "ble_conn")    # 0x008436C4
    a.tloadrb(0, 3, 0)
    a.tcmp(0, 0)
    a.tjcond(1, "done")           # tjne: stay running while BLE connected
    a.tmovs(0, 0)
    a.tmovs(1, 0)
    a.tmovs(2, 0)
    a.tjl(FN_MOTOR_SCHED)
    a.label("done")
    a.tpop(0, pc=True)

    a.align4()
    a.label("ble_conn")
    a.w(RAM_BLE_CONNECTED)
    return a.finalize()


def _build_timer_tick_hook(base: int) -> bytes:
    """Hook 0x09B7C in 10ms tick (r2 = 0x008434F9): auto-stop motors on timed buzz 1->0 transition."""
    a = _TC32Asm(base)
    a.tpush(0, lr=True)
    a.tloadrb(1, 2, 0)
    a.tcmp(1, 0)
    a.tjcond(0, "done")           # tjeq: already 0 (continuous game rumble) -> untouched
    a.tsubs_imm8(1, 1)
    a.tstorerb(1, 2, 0)
    a.tcmp(1, 0)
    a.tjcond(1, "done")           # tjne: still counting down
    a.tsubs_imm8(2, 2)            # r2 = 0x008434F7 (left)
    a.tstorerb(1, 2, 0)           # *0x008434F7 = 0
    a.tstorerb(1, 2, 1)           # *0x008434F8 = 0
    a.label("done")
    a.tpop(0, pc=True)
    return a.finalize()


def build_firmware(src: Path, dst: Path) -> None:
    if not src.is_file():
        raise SystemExit(f"input firmware not found: {src}")
    if src.resolve() == dst.resolve():
        raise SystemExit(f"refusing to overwrite input firmware in-place: {dst}")

    data = bytearray(src.read_bytes())

    # Assemble trailer blocks in file-offset space
    cave_addr = CAVE_FILE
    cave_bytes = _build_16bit_cave(cave_addr)

    handler_addr = cave_addr + len(cave_bytes)
    handler_bytes = _build_continuous_handler(handler_addr)

    stop_stub_addr = handler_addr + len(handler_bytes)
    stop_stub_bytes = _build_ble_stop_stub(stop_stub_addr)

    static_ref_addr = stop_stub_addr + len(stop_stub_bytes)
    total_trailer = (static_ref_addr + len(STATIC_REF)) - CAVE_FILE

    validate_stock_firmware(data, total_trailer=total_trailer, map_len=len(NEW_MAP))
    if data[BLE_LOOP_STOP_FILE : BLE_LOOP_STOP_FILE + len(STOCK_BLE_LOOP_STOP)] != STOCK_BLE_LOOP_STOP:
        raise SystemExit(f"BLE loop stop site is not stock at 0x{BLE_LOOP_STOP_FILE:x}")
    if data[TIMER_TICK_HOOK_FILE : TIMER_TICK_HOOK_FILE + len(STOCK_TIMER_TICK)] != STOCK_TIMER_TICK:
        raise SystemExit(f"timer tick site is not stock at 0x{TIMER_TICK_HOOK_FILE:x}")
    if data[TIMER_HOOK_CAVE_FILE : TIMER_HOOK_CAVE_FILE + TIMER_HOOK_CAVE_LEN] != bytes(TIMER_HOOK_CAVE_LEN):
        raise SystemExit(f"timer hook cave is not empty at 0x{TIMER_HOOK_CAVE_FILE:x}")
    if data[CONN_LATENCY_FILE : CONN_LATENCY_FILE + len(STOCK_CONN_LATENCY)] != STOCK_CONN_LATENCY:
        raise SystemExit(f"conn latency site is not stock at 0x{CONN_LATENCY_FILE:x}")

    timer_hook_bytes = _build_timer_tick_hook(TIMER_HOOK_CAVE_FILE)
    if len(timer_hook_bytes) > TIMER_HOOK_CAVE_LEN:
        raise SystemExit(f"timer hook too large: {len(timer_hook_bytes)} > {TIMER_HOOK_CAVE_LEN}")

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

    # 3. Hook + Cave + Handler + Disconnect-only stop stub + Static Ref
    data[HOOK_FILE : HOOK_FILE + len(HOOK)] = HOOK
    data[cave_addr : cave_addr + len(cave_bytes)] = cave_bytes
    data[handler_addr : handler_addr + len(handler_bytes)] = handler_bytes
    data[stop_stub_addr : stop_stub_addr + len(stop_stub_bytes)] = stop_stub_bytes
    data[static_ref_addr : static_ref_addr + len(STATIC_REF)] = STATIC_REF

    # 4. Patch BLE loop wipe (0x0456C) to call disconnect-only stop stub + TC32 tnop (0x06C0)
    data[BLE_LOOP_STOP_FILE : BLE_LOOP_STOP_FILE + len(STOCK_BLE_LOOP_STOP)] = (
        _encode_tjl(BLE_LOOP_STOP_FILE, stop_stub_addr) + bytes.fromhex("c0 06 c0 06 c0 06")
    )

    # 5. Patch 10ms timer tick (0x09B7C) so timed buzzes (e.g. 200ms connect buzz) still auto-stop
    data[TIMER_HOOK_CAVE_FILE : TIMER_HOOK_CAVE_FILE + len(timer_hook_bytes)] = timer_hook_bytes
    data[TIMER_TICK_HOOK_FILE : TIMER_TICK_HOOK_FILE + len(STOCK_TIMER_TICK)] = (
        _encode_tjl(TIMER_TICK_HOOK_FILE, TIMER_HOOK_CAVE_FILE) + bytes.fromhex("c0 06 c0 06")
    )

    # 6. Set BLE slave_latency = 0 (0x04100: tmovs r2, #59 -> tmovs r2, #0)
    data[CONN_LATENCY_FILE : CONN_LATENCY_FILE + 2] = bytes.fromhex("00 a2")

    # 7. Output report characteristic entries
    struct.pack_into("<I", data, ENTRY_VALUE_OUTPUT + 4, 8)
    struct.pack_into("<I", data, ENTRY_VALUE_OUTPUT + 16, fw_addr(handler_addr) | 1)
    struct.pack_into("<I", data, ENTRY_REF_OUTPUT + 12, fw_addr(static_ref_addr))

    # 8. Telink CRC
    stored_crc = update_telink_crc(data)

    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    print(f"Generated {dst.name} ({len(data)} bytes, CRC 0x{stored_crc:08x}, SHA-256 {sha})")
    print("  PnP ID: VID=0x045E PID=0x0B13 (Xbox Wireless Controller)")
    print(f"  Report Map: {len(NEW_MAP)} bytes (Full Input + 5-usage Force-Feedback Output Report 3)")
    print(
        f"  Trailer: {total_trailer}/{TRAILER_LEN} bytes "
        f"(16-bit sticks + clamped continuous rumble + disconnect stop)"
    )
    print(f"  Timer tick hook: {len(timer_hook_bytes)}/{TIMER_HOOK_CAVE_LEN} bytes at 0x{TIMER_HOOK_CAVE_FILE:x}")
    print("  BLE conn params: min=7.5ms max=7.5ms slave_latency=0")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Build Windows 11 native XInput + continuous 2.4G-matched rumble + "
            "16-bit sticks + slave_latency=0 firmware for Ultimate 2C Wireless."
        )
    )
    parser.add_argument("src", nargs="?", type=Path, default=DEFAULT_SRC)
    parser.add_argument("dst", nargs="?", type=Path, default=DEFAULT_DST)
    args = parser.parse_args()
    build_firmware(args.src, args.dst)


if __name__ == "__main__":
    main()
