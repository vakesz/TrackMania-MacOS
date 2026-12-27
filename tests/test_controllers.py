"""Which connected controllers Wine can pass to the games (hub/controllers.py).

ioreg output is a fixture; the real ioreg is never asked.
"""

from __future__ import annotations

import plistlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trackmania_mac.hub import controllers

DEVICES = [
    {
        "Product": "Apple Internal Keyboard / Trackpad",
        "PrimaryUsagePage": 1,
        "PrimaryUsage": 6,
        "Transport": "SPI",
    },
    # A keyboard receiver that lists a joystick usage among its pairs: winebus
    # reads only the primary usage, so it is not a controller.
    {
        "Product": "Receiver",
        "PrimaryUsagePage": 140,
        "PrimaryUsage": 1,
        "DeviceUsagePairs": [{"DeviceUsagePage": 1, "DeviceUsage": 4}],
    },
    {
        "Product": "Xbox Wireless Controller",
        "PrimaryUsagePage": 1,
        "PrimaryUsage": 5,
        "VendorID": 0x045E,
        "ProductID": 0x0B13,
        "Transport": "Bluetooth Low Energy",
    },
    {"PrimaryUsagePage": 1, "PrimaryUsage": 4},
    "not a device",
]


def ioreg_output(devices=DEVICES) -> bytes:
    return plistlib.dumps(devices)


class ParseTests(unittest.TestCase):
    def test_keeps_primary_joysticks_and_gamepads_only(self):
        self.assertEqual(
            controllers.parse(ioreg_output()),
            [
                controllers.Gamepad(
                    "Xbox Wireless Controller", 0x045E, 0x0B13, "Bluetooth Low Energy"
                ),
                controllers.Gamepad("Controller", None, None, None),
            ],
        )

    def test_a_list_without_gamepad_usages_is_not_parsed(self):
        # A vendor-defined page may use a gamepad's usage number.
        vendor = {"PrimaryUsagePage": 0xFF00, "PrimaryUsage": 5}
        data = ioreg_output([*DEVICES[:2], vendor])
        with mock.patch.object(controllers.plistlib, "loads") as loads:
            self.assertEqual(controllers.parse(data), [])
        loads.assert_not_called()

    def test_anything_that_may_hold_a_gamepad_is_parsed_in_full(self):
        for usage in (4, 5):
            data = ioreg_output([{"PrimaryUsagePage": 1, "PrimaryUsage": usage}])
            with self.subTest(usage=usage):
                self.assertEqual(len(controllers.parse(data)), 1)
                # The same usage in a notation the quick check does not know.
                odd = data.replace(b"<integer>%d<" % usage, b"<integer>0x%x<" % usage)
                self.assertNotEqual(odd, data)
                self.assertEqual(len(controllers.parse(odd)), 1)

    def test_malformed_output_is_an_error(self):
        truncated = ioreg_output(DEVICES[:2])[:-20]
        for data in (b"garbage", plistlib.dumps({"a": 1}), truncated):
            with self.subTest(data), self.assertRaises(ValueError):
                controllers.parse(data)


class PayloadTests(unittest.TestCase):
    def run_ioreg(self, **result):
        completed = subprocess.CompletedProcess(
            [], result.get("returncode", 0), result.get("stdout", b""), b""
        )
        return mock.patch.object(controllers.subprocess, "run", return_value=completed)

    def test_devices(self):
        with self.run_ioreg(stdout=ioreg_output()) as run:
            payload = controllers.payload()
        self.assertIsNone(payload["error"])
        self.assertEqual(
            payload["devices"][0],
            {
                "name": "Xbox Wireless Controller",
                "vendorId": 0x045E,
                "productId": 0x0B13,
                "transport": "Bluetooth Low Energy",
            },
        )
        self.assertEqual(run.call_args.kwargs["timeout"], controllers.TIMEOUT)
        self.assertLessEqual(controllers.TIMEOUT, 1.0)
        self.assertEqual(run.call_args.args[0][0], "/usr/sbin/ioreg")

    def test_no_output_is_no_devices(self):
        with self.run_ioreg(stdout=b""):
            self.assertEqual(controllers.payload(), {"devices": [], "error": None})

    def test_every_failure_becomes_an_error_payload(self):
        failures = [
            mock.patch.object(
                controllers.subprocess, "run", side_effect=subprocess.TimeoutExpired("ioreg", 1)
            ),
            mock.patch.object(
                controllers.subprocess, "run", side_effect=FileNotFoundError("ioreg")
            ),
            mock.patch.object(controllers.subprocess, "run", side_effect=RuntimeError("boom")),
            self.run_ioreg(returncode=1),
            self.run_ioreg(stdout=b"garbage"),
        ]
        for failure in failures:
            with self.subTest(failure), failure:
                payload = controllers.payload()
            self.assertEqual(payload["devices"], [])
            self.assertTrue(payload["error"])


SYSTEM_REG = """WINE REGISTRY Version 2
;; All keys relative to \\Machine

[System\\\\CurrentControlSet\\\\Services\\\\WineBus] 1700000000
#time=1
"DisableHidraw"=dword:00000001
"""
USER_REG = """WINE REGISTRY Version 2

[Software\\\\Wine\\\\DllOverrides] 1700000000
"d3d9"="native"
"*dinput8"="native,builtin"
"xinput1_3"=""
"dinput"="builtin"
"""


class DoctorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.prefix = Path(temporary.name) / "prefix"
        self.game = Path(temporary.name) / "game"
        self.prefix.mkdir()
        self.game.mkdir()

    def test_a_clean_prefix_has_no_problems(self):
        self.assertEqual(controllers.prefix_problems(self.prefix), [])
        (self.prefix / "system.reg").write_text("WINE REGISTRY Version 2\n")
        self.assertEqual(controllers.prefix_problems(self.prefix), [])

    def test_registry_settings_that_take_controllers_away(self):
        (self.prefix / "user.reg").write_text(USER_REG)
        for control_set in ("CurrentControlSet", "ControlSet001"):
            with self.subTest(control_set):
                (self.prefix / "system.reg").write_text(
                    SYSTEM_REG.replace("CurrentControlSet", control_set)
                )
                problems = controllers.prefix_problems(self.prefix)
                self.assertEqual(len(problems), 3, problems)
                self.assertIn("DisableHidraw", problems[0])
                self.assertIn("dinput8 with native,builtin", problems[1])
                self.assertIn("xinput1_3 with nothing", problems[2])

    def test_doctor_lines(self):
        (self.game / "DInput8.dll").write_bytes(b"")
        with mock.patch.object(
            controllers, "list_gamepads", return_value=controllers.parse(ioreg_output())
        ):
            lines = controllers.doctor(self.prefix, self.game)
        self.assertEqual(
            lines[0],
            "Controllers the game can use: Xbox Wireless Controller (Bluetooth Low Energy), Controller",
        )
        self.assertEqual(
            lines[1:],
            [
                "warning: DInput8.dll in the game folder replaces Wine's DirectInput; controllers may not work."
            ],
        )
        with mock.patch.object(controllers, "list_gamepads", return_value=[]):
            self.assertEqual(
                controllers.doctor(self.prefix, self.prefix)[0],
                "Controllers the game can use: none connected",
            )
        with mock.patch.object(
            controllers, "list_gamepads", side_effect=OSError("ioreg did not answer in time")
        ):
            self.assertEqual(
                controllers.doctor(self.prefix, self.prefix)[0],
                "warning: Could not list the connected controllers: ioreg did not answer in time",
            )


if __name__ == "__main__":
    unittest.main()
