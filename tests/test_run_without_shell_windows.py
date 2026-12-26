"""Windows launchers. npm and twine are often ``.cmd`` files, which cmd.exe reads."""
from __future__ import annotations

import pytest

from mcp_server import cmd_runner


@pytest.mark.parametrize("argument, unsafe", [
    ("dist\\pkg-1.0.whl", False),
    ("--message=release (1.0), final", False),
    ("a&calc", True), ("a|b", True), ("%PATH%", True), ('a"b', True), ("a^b", True), ("a\nb", True), ("!x!", True),
])
def test_characters_cmd_would_act_on(argument, unsafe):
    assert bool(cmd_runner._BATCH_UNSAFE.search(argument)) is unsafe
