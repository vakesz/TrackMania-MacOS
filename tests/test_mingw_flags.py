"""The MinGW flags check.yml compiles the helpers with match the real build."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from trackmania_mac.build import runtime_builder
from trackmania_mac.session import monitor

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/check.yml"
PREFIX_MAP = "-ffile-prefix-map="


def compile_command(step: str) -> list[str]:
    """The tokens of the gcc command in the named check.yml step."""
    lines = WORKFLOW.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {step}")
    text = ""
    for line in lines[start + 1 :]:
        if line.startswith("      - name:"):
            break
        text += line.strip() + " "
    text = text.replace("\\ ", "")
    match = re.search(r"x86_64-w64-mingw32-gcc (-(?!-version)\S.*)", text)
    assert match, f"no gcc command in step {step!r}"
    return match.group(1).replace('"', "").split()


def flags(tokens: list[str]) -> list[str]:
    """The compiler flags, without the output option and the prefix map."""
    return [t for t in tokens if t.startswith("-") and t != "-o" and not t.startswith(PREFIX_MAP)]


class MingwFlagTests(unittest.TestCase):
    def test_session_flags_match_the_build(self):
        command = compile_command("Compile session.c")
        self.assertIn("src/c/session.c", command)
        self.assertEqual(flags(command), flags(list(runtime_builder.SESSION_CFLAGS)))
        self.assertTrue(any(t.startswith(PREFIX_MAP) for t in command))

    def test_connect_idle_flags_match_the_build(self):
        command = compile_command("Compile connect-idle.c")
        self.assertIn("src/c/connect-idle.c", command)
        self.assertEqual(flags(command), flags(list(runtime_builder.CONNECT_IDLE_CFLAGS)))
        self.assertTrue(any(t.startswith(PREFIX_MAP) for t in command))

    def test_game_state_flags_match_the_monitor(self):
        command = compile_command("Compile game-state.c")
        self.assertIn("src/c/game-state.c", command)
        self.assertEqual(flags(command), flags(list(monitor.GAME_STATE_CFLAGS)))


if __name__ == "__main__":
    unittest.main()
