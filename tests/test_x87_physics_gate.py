"""Offline checks for the x87 probes: TmForever.map parsing, call tables, titles and failures.

Needs no game, Wine or compiler; the names are taken from the game's linker map.
"""

import contextlib
import io
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from trackmania_mac.probes import x87_bench, x87_wine
from trackmania_mac.probes import x87_physics_gate as gate

MAP = """
 0001:004dfca0       ?RotateX@GmMat3@@QAEXM@Z   008e0ca0 f   geom:GmMat3.obj
 0001:004e1970       ?Mult@GmIso4@@QAEXABV1@@Z  008e2970 f   geom:GmIso4.obj
 0001:004e21c0       ?SetRotation@GmQuat@@QAEXMABVGmVec3@@@Z 008e31c0 f   geom:GmQuat.obj
 0001:0038b540       ?SetGmIso3FromSimi2@GmSimi2@@SAXABV1@AAVGmIso3@@@Z 0078c540 f i control:ControlEffectSimi.obj
 0001:0003fc60       ?ClampReal@GmFunc@@SAMMMM@Z 00440c60 f i systemengine:SystemEngine_Gpu.obj
 0001:004e10d0       ?ConvertMethodGet@GmUnit@@SAHABVCFastString@@AAW4EConvertMethod@1@AAVCFastStringInt@@@Z 008e20d0 f   geom:GmUnit.obj
 0002:00001000       ?s_Zero@GmVec3@@2V1@B     00b31000     geom:GmVec3.obj
"""


class ParseTests(unittest.TestCase):
    def test_member_and_static_functions(self):
        self.assertEqual(
            gate.parse("?RotateX@GmMat3@@QAEXM@Z"),
            ("RotateX", "GmMat3", "thiscall", "void", ["float"]),
        )
        # V1 refers back to the class name: GmIso4::Mult(const GmIso4&).
        self.assertEqual(
            gate.parse("?Mult@GmIso4@@QAEXABV1@@Z"), ("Mult", "GmIso4", "thiscall", "void", ["buf"])
        )
        self.assertEqual(
            gate.parse("?SetRotation@GmQuat@@QAEXMABVGmVec3@@@Z"),
            ("SetRotation", "GmQuat", "thiscall", "void", ["float", "buf"]),
        )
        self.assertEqual(
            gate.parse("?SetGmIso3FromSimi2@GmSimi2@@SAXABV1@AAVGmIso3@@@Z"),
            ("SetGmIso3FromSimi2", "GmSimi2", "cdecl", "void", ["buf", "buf"]),
        )

    def test_unsupported(self):
        for name in (
            "?ClampReal@GmFunc@@SAMMMM@Z",  # excluded class
            "?ConvertMethodGet@GmUnit@@SAHABVCFastString@@AAW4EConvertMethod@1@AAVCFastStringInt@@@Z",
        ):
            with self.subTest(name=name), self.assertRaises(gate.Unsupported):
                gate.parse(name)


class TableTests(unittest.TestCase):
    def test_functions_from_map(self):
        funcs = gate.functions(MAP, skip={"?RotateX@GmMat3@@QAEXM@Z"})
        self.assertEqual(
            [f[0] for f in funcs],
            [
                "?SetGmIso3FromSimi2@GmSimi2@@SAXABV1@AAVGmIso3@@@Z",
                "?Mult@GmIso4@@QAEXABV1@@Z",
                "?SetRotation@GmQuat@@QAEXMABVGmVec3@@@Z",
            ],
        )
        self.assertEqual(funcs[1][1], 0x4E2970)  # address minus the 0x400000 image base

    def test_buffers_start_after_this(self):
        source = gate.generate(gate.functions(MAP))
        # Members pass "this" in buffer 0; static functions start their arguments at 0.
        self.assertIn("((fn)(c->base + 0x4e2970))(c->buf[0], c->buf[1]);", source)
        self.assertIn("((fn)(c->base + 0x4e31c0))(c->buf[0], c->f, c->buf[1]);", source)
        self.assertIn("((fn)(c->base + 0x38c540))(c->buf[0], c->buf[1]);", source)
        self.assertIn('{"?SetGmIso3FromSimi2@GmSimi2@@SAXABV1@AAVGmIso3@@@Z", call_0, 2},', source)
        self.assertIn("const int FUNCTION_COUNT = 4;", source)


class ProbeRunTests(unittest.TestCase):
    def test_settings_can_name_the_title(self):
        with mock.patch.object(
            x87_wine.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)
        ) as run:
            for title, expected in (("tmn-eswc", "tmn-eswc"), (None, "tmu")):
                with (
                    self.subTest(title=title),
                    mock.patch.dict(os.environ, TRACKMANIA_MAC_TITLE="tmu"),
                    self.assertRaises(SystemExit),
                ):
                    x87_wine.settings(title)
                env = run.call_args.kwargs["env"] or {"TRACKMANIA_MAC_TITLE": "tmu"}
                self.assertEqual(env["TRACKMANIA_MAC_TITLE"], expected)

    def physics_gate(self):
        instance = gate.Gate.__new__(gate.Gate)
        instance.calls, instance.funcs = 1, [("name",)]
        instance.wine = instance.prefix = instance.exe = Path("/fixture")
        return instance

    def test_the_physics_gate_runs_the_selected_forever_game(self):
        with (
            mock.patch.dict(os.environ, TRACKMANIA_MAC_TITLE="tmu"),
            mock.patch.object(x87_wine, "run") as run,
        ):
            self.physics_gate().run(x87_wine.STOCK, [], 1)
            self.assertIn("\\TmUnitedForever\\TmForever.exe", run.call_args.args[1][2])
            os.environ["TRACKMANIA_MAC_TITLE"] = "tm-2020"
            with self.assertRaisesRegex(SystemExit, "needs a Forever game"):
                self.physics_gate().run(x87_wine.STOCK, [], 1)

    def test_explain_stops_when_a_run_fails(self):
        for result in ((1, "ERROR cannot map"), (0, "W pc24-near 0 0 0 0 1\n")):
            with (
                self.subTest(result=result),
                mock.patch.object(x87_wine, "run", return_value=result),
                contextlib.redirect_stdout(io.StringIO()),
                self.assertRaisesRegex(SystemExit, "harness failed"),
            ):
                gate.explain(self.physics_gate(), x87_wine.STOCK, "name")

    def test_the_benchmark_fails_when_a_measurement_does(self):
        settings = (Path("/wine"), Path("/prefix"), Path("/sidecar"), Path("/game"))
        for result, expected in (((1, "boom"), 1), ((0, "mat4 5 x\nsprite 5 x\nint 5 x\n"), 0)):
            with (
                self.subTest(expected=expected),
                mock.patch.object(x87_wine, "settings", return_value=settings),
                mock.patch.object(x87_wine, "compiler"),
                mock.patch.object(x87_wine.subprocess, "run"),
                mock.patch.object(x87_wine, "run", return_value=result),
                mock.patch("sys.argv", ["x87_bench"]),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(x87_bench.main(), expected)


if __name__ == "__main__":
    unittest.main()
