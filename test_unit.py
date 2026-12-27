#!/usr/bin/env python3
"""Hardware-free unit tests for firmware builder, flasher safety guards, and benchmark stats."""

import hashlib
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

import build_fixed_firmware as bff
import firmware_patch_common as fpc
import flash_ultimate2c as flasher


def _make_fake_payload(size: int = flasher.DEFAULT_FLASH_LEN, hsize: int = 0x12324) -> bytes:
    buf = bytearray(size)
    buf[0x08:0x0C] = b"KNLT"
    struct.pack_into("<I", buf, 0x18, hsize)
    crc = (~zlib.crc32(buf[: hsize - 4])) & 0xFFFFFFFF
    struct.pack_into("<I", buf, hsize - 4, crc)
    return bytes(buf)


class TestFirmwareCommon(unittest.TestCase):
    def test_fw_addr_roundtrip(self):
        self.assertEqual(fpc.fw_addr(0x12340), 0x18324)
        self.assertEqual(fpc.fw_addr(0x1C), 0x6000)

    def test_update_telink_crc(self):
        payload = _make_fake_payload()
        wrapped = bytearray(bytes(fpc.WRAPPER_SIZE) + payload)
        wrapped[fpc.WRAPPER_SIZE + 0x100] ^= 0x55  # corrupt byte
        new_crc = fpc.update_telink_crc(wrapped)
        self.assertEqual(flasher.verify_telink_payload(bytes(wrapped[fpc.WRAPPER_SIZE :])), new_crc)


class TestBuildFixedFirmware(unittest.TestCase):
    def test_rejects_wrong_input_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.dat"
            out = Path(tmp) / "out.dat"
            bad.write_bytes(b"not stock firmware")
            with self.assertRaises(SystemExit):
                bff.build_firmware(bad, out)
            self.assertFalse(out.exists())

    @unittest.skipUnless(bff.DEFAULT_SRC.is_file(), "stock v1.06-beta firmware not present")
    def test_deterministic_pinned_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "built.dat"
            sha = bff.build_firmware(bff.DEFAULT_SRC, out)
            self.assertEqual(sha, bff.EXPECTED_OUTPUT_SHA256)
            self.assertEqual(hashlib.sha256(out.read_bytes()).hexdigest(), bff.EXPECTED_OUTPUT_SHA256)
            self.assertEqual(out.stat().st_size, fpc.WRAPPER_SIZE + fpc.EXPECTED_FLASH_LEN)


class TestFlasherSafetyGuards(unittest.TestCase):
    def test_parse_valid_wrapped_and_raw(self):
        payload = _make_fake_payload()
        header = struct.pack("<IIII", 0x0001006A, 0x6000, len(payload), 0x301B) + bytes(12)
        wrapped = header + payload
        addr, length, parsed, crc = flasher.parse_firmware_bytes(wrapped, "test.dat")
        self.assertEqual((addr, length, parsed), (0x6000, len(payload), payload))
        addr2, length2, parsed2, crc2 = flasher.parse_firmware_bytes(payload, "dump.bin")
        self.assertEqual((addr2, length2, parsed2, crc2), (0x6000, len(payload), payload, crc))

    def test_parse_rejects_bad_crc(self):
        payload = bytearray(_make_fake_payload())
        payload[0x200] ^= 0xFF
        with self.assertRaises(ValueError):
            flasher.parse_firmware_bytes(bytes(payload), "bad.bin")

    def test_unique_backup_path_avoids_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            p1 = flasher._unique_backup_path(d, "pre-flash")
            p1.write_bytes(b"existing")
            p2 = flasher._unique_backup_path(d, "pre-flash")
            self.assertNotEqual(p1, p2)
            self.assertFalse(p2.exists())

    def test_perform_backup_verifies_and_refuses_overwrite(self):
        fake_data = b"\xAB" * flasher.DEFAULT_FLASH_LEN
        fake_dev = mock.Mock()
        fake_dev.dump_flash.return_value = fake_data
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "backup.bin"
            out = flasher.perform_backup(fake_dev, target)
            self.assertEqual(out, fake_data)
            self.assertEqual(target.read_bytes(), fake_data)
            with self.assertRaises(FileExistsError):
                flasher.perform_backup(fake_dev, target)

    def test_open_refuses_multiple_boot_devices(self):
        with mock.patch.object(
            flasher.hid,
            "enumerate",
            return_value=[{"path": b"dev1"}, {"path": b"dev2"}],
        ):
            with self.assertRaises(RuntimeError) as ctx:
                flasher.Ultimate2cBootDevice.open()
            self.assertIn("2 8BitDo Boot devices", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
