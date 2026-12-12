"""Offline checks for the CLI tools: frame builders, validation, ROM identities."""
import hashlib
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import mibeacon            # noqa: E402
import ota_dump            # noqa: E402
import rom_analyze         # noqa: E402
import set_timer           # noqa: E402


class FrameTests(unittest.TestCase):
    def test_set_schedule_frame(self):
        # The frame quoted in README.md and protocol 3.3.
        self.assertEqual(set_timer.timer_frame([(3, 0, 5)]),
                         bytes.fromhex("DB080801030005"))

    def test_duration_is_one_byte(self):
        self.assertEqual(set_timer.timer_frame([(3, 0, 9)])[-1], 9)
        self.assertEqual(set_timer.timer_frame([(3, 0, 0x0F)])[-1], 0x0F)

    def test_five_entries_rejected(self):
        with self.assertRaises(SystemExit):
            set_timer.timer_frame([(1, 0, 5)] * 5)
        with self.assertRaises(SystemExit):
            set_timer.validate([(1, 0, 5)] * 5)

    def test_four_entries_fit_the_write_limit(self):
        frame = set_timer.timer_frame([(1, 0, 5), (3, 0, 5), (5, 0, 5), (7, 0, 5)])
        self.assertEqual(len(frame), 16)
        self.assertLessEqual(len(frame), 20)

    def test_parse_at_defaults_and_errors(self):
        self.assertEqual(set_timer.parse_at("03:00=5,15:30=4"),
                         [(3, 0, 5), (15, 30, 4)])
        self.assertEqual(set_timer.parse_at("03:00", 4), [(3, 0, 4)])
        with self.assertRaises(SystemExit):
            set_timer.parse_at("3")
        with self.assertRaises(SystemExit):
            set_timer.parse_at("24:00=5")

    def test_vendor_rules_and_force(self):
        with self.assertRaises(SystemExit):
            set_timer.validate([(3, 0, 5), (3, 30, 5)])   # < 59 min apart
        with self.assertRaises(SystemExit):
            set_timer.validate([(1, 0, 9)])                # duration outside 3-6
        # --force is what those rules exist to bypass
        set_timer.validate([(3, 0, 5), (3, 30, 5)], force=True)
        set_timer.validate([(1, 0, 9)], force=True)

    def test_ota_crc_and_end_frame(self):
        self.assertEqual(ota_dump.crc16(b"123456789"), bytes.fromhex("374B"))
        press, frames, end = ota_dump.build_frames(bytes(ota_dump.FW_LEN))
        self.assertEqual(press, 2479)
        self.assertEqual(len(frames), 2480)
        self.assertEqual(end.hex().upper(),
                         "02FFAF0950F6000002FFAF0950F60000FBB1")


class ImageTests(unittest.TestCase):
    def test_shipped_rom_hashes(self):
        expected = {
            "rom_512k.bin":
                "ae711549b42f2c1598df7edaf4bf61a8f8aaad96163cfb263afd4ffc2475d096",
            "rom_vendor_firmware.bin":
                "79fa1730ec9f817319ae4414b0c0b91a3f8ea3ca46d0b40e8b304c1b7b468669",
        }
        for name, digest in expected.items():
            data = (ROOT / "firmware" / name).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), digest)

    def test_rom_analyze_survives_partial_image(self):
        # The shipped vendor slice is 57 KiB, not the full 512 KiB; this used to
        # raise struct.error at the second header.
        rom = (ROOT / "firmware" / "rom_vendor_firmware.bin").read_bytes()
        rom_analyze.show_header(rom, 0)
        rom_analyze.show_header(rom, 0x20000)
        rom_analyze.show_logs(rom, False)
        rom_analyze.show_scalars(rom)

    def test_mibeacon_selftest(self):
        mibeacon.selftest()

    def test_mibeacon_rejects_short_payload(self):
        with self.assertRaises(ValueError):
            mibeacon.decode(bytes.fromhex("0f 16 95 fe 30"))


if __name__ == "__main__":
    unittest.main()
