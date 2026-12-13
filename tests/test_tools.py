"""Offline checks for the CLI tools: frame builders, validation, ROM identities."""
import asyncio
import hashlib
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import bemfa_bridge        # noqa: E402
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


class BemfaBridgeTests(unittest.TestCase):
    def test_command_frames(self):
        self.assertEqual(bemfa_bridge.command_frame(True), bytes.fromhex("DB020401"))
        self.assertEqual(bemfa_bridge.command_frame(False), bytes.fromhex("DB020400"))

    def test_payload_parsing(self):
        for value in ("on", "ON", b" on\r\n", "Off"):
            self.assertIsNotNone(bemfa_bridge.parse_payload(value))
        self.assertTrue(bemfa_bridge.parse_payload("on"))
        self.assertFalse(bemfa_bridge.parse_payload("off"))
        self.assertIsNone(bemfa_bridge.parse_payload("toggle"))
        # 010-024 categories speak JSON instead of on/off strings.
        self.assertTrue(bemfa_bridge.parse_payload('{"on": true, "v": 3}'))
        self.assertFalse(bemfa_bridge.parse_payload('{"on": false}'))
        self.assertIsNone(bemfa_bridge.parse_payload('{"v": 3}'))
        self.assertIsNone(bemfa_bridge.parse_payload("{broken"))

    def test_status_decoding(self):
        # Idle, battery 100 %, next run present (protocol 5.1 sample).
        frame = bytes.fromhex("BD0E020000B4000064" "6ADA5D30" "6AD9F882")
        state = bemfa_bridge.parse_status(frame)
        self.assertFalse(state["running"])
        self.assertEqual(state["battery"], 100)
        self.assertEqual(state["remaining_s"], 180)
        # Running reply, 11 bytes, no next-run field.
        running = bemfa_bridge.parse_status(bytes.fromhex("BD0B020100B4000064"))
        self.assertTrue(running["running"])
        self.assertIsNone(bemfa_bridge.parse_status(bytes.fromhex("BD0D0703000500")))

    def test_bridge_maps_on_off_to_ble_and_sensor(self):
        class FakeDevice:
            last = None
            async def set_running(self, on):
                FakeDevice.last = on
                return True

        published = []
        a = type("Args", (), {"sensor_topic": "shajun004",
                              "publish": lambda self, topic, payload:
                                  published.append((topic, payload))})()
        bridge = bemfa_bridge.Bridge(a, FakeDevice())
        self.assertTrue(asyncio.run(bridge.apply("on")))
        self.assertTrue(FakeDevice.last)
        self.assertEqual(published, [("shajun004/up", "##on")])
        self.assertFalse(asyncio.run(bridge.apply(b"off")))
        self.assertFalse(FakeDevice.last)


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
