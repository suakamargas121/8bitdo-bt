"""Shared constants and helpers for 8BitDo Ultimate 2C Wireless firmware patchers."""

import struct
import zlib

WRAPPER_SIZE = 0x1C
IMAGE_BASE = 0x6000
EXPECTED_FLASH_LEN = 0x12400
EXPECTED_CONTROLLER_PID = 0x301B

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

ENTRY_VALUE_OUTPUT = 0x1181C   # attr_len @+4, write callback @+16
ENTRY_REF_OUTPUT = 0x11834     # report reference value pointer @+12

CAVE_FILE = 0x12340
TRAILER_LEN = 0xDC

HOOK_HEX = "0c90029cc006c006c006c006"
CAVE_HEX = "88606c066d0620b5684820406040a848a040e040e848204160412849a041e041a84981f0214281f96142684981f0a14281f9e142284808a801c400a0008001b02043e849dba108006043284a7ca10800a04300a0e84902ec04a10a0092f803ec20a10b001bf91a03e243224400a06044a04440a01da122ec13a3fc974b990860f397c09b"

HOOK = bytes.fromhex(HOOK_HEX)
CAVE = bytes.fromhex(CAVE_HEX)


def fw_addr(file_off: int) -> int:
    """Convert a .dat file offset into its in-flash runtime address."""
    return file_off - WRAPPER_SIZE + IMAGE_BASE


def validate_stock_firmware(
    data: bytearray,
    *,
    total_trailer: int | None = None,
    map_len: int | None = None,
) -> None:
    """Validate that input bytes are unmodified v1.06 beta (model 0x301B) firmware."""
    expected_size = WRAPPER_SIZE + EXPECTED_FLASH_LEN
    if len(data) != expected_size:
        raise SystemExit(f"unexpected firmware size {len(data)} bytes (expected {expected_size})")

    if data[0:4] != bytes.fromhex("6a 00 01 00"):
        raise SystemExit(f"input is not the 1.06 beta (header {data[0:4].hex(' ')})")

    _, addr, length, pid = struct.unpack_from("<IIII", data, 0)
    if addr != IMAGE_BASE or length != EXPECTED_FLASH_LEN or pid != EXPECTED_CONTROLLER_PID:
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

    if total_trailer is not None and total_trailer > TRAILER_LEN:
        raise SystemExit(f"trailer blob too large: {total_trailer} > {TRAILER_LEN}")

    if map_len is not None and map_len > STOCK_MAP_LEN:
        raise SystemExit(f"new map too large: {map_len} > {STOCK_MAP_LEN}")


def update_telink_crc(data: bytearray) -> int:
    """Recompute and store the inverted IEEE CRC32 in a Telink KNLT payload."""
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
