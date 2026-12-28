#!/usr/bin/env python3
"""Fail when the shared browser files drift from the psamvault CLI.

``login_flow.py`` and ``browser_launch.py`` live in both psamvault-cli and psamvault-mcp.
The CLI copies are the originals. Only the module docstring and the ``public_suffix`` import
may differ. The CLI commit to compare against is pinned as ``CLI_COMMIT`` in CI.
"""

from __future__ import annotations

import ast
import difflib
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "psam-717/psamvault-cli"
PAIRS = (
    ("login_flow.py", "mcp_server/browser_login_flow.py"),
    ("browser_launch.py", "mcp_server/browser_launch.py"),
)
IMPORT_LINES = {"import public_suffix", "from mcp_server import public_suffix"}


def normalize(text: str) -> str:
    text = text.replace("\r\n", "\n")
    lines = text.split("\n")
    tree = ast.parse(text)
    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(tree.body[0].value, ast.Constant)
        and isinstance(tree.body[0].value.value, str)
    ):
        node = tree.body[0]
        del lines[node.lineno - 1 : node.end_lineno]
    lines = [line.rstrip() for line in lines]
    while lines and not lines[0].strip():
        lines.pop(0)
    return "\n".join("import public_suffix" if line in IMPORT_LINES else line for line in lines)


def fetch(commit: str, name: str) -> str:
    url = f"https://raw.githubusercontent.com/{REPO}/{commit}/{name}"
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read().decode("utf-8")


def main() -> int:
    commit = os.environ.get("CLI_COMMIT", "").strip()
    if not commit:
        print("CLI_COMMIT is not set", file=sys.stderr)
        return 2
    problems = []
    for cli_name, mcp_name in PAIRS:
        try:
            expected = normalize(fetch(commit, cli_name))
        except Exception as exc:  # noqa: BLE001
            print(f"could not fetch {cli_name} at {commit}: {exc}", file=sys.stderr)
            return 2
        actual = normalize((ROOT / mcp_name).read_text(encoding="utf-8"))
        if expected != actual:
            problems.append((cli_name, mcp_name, expected, actual))
    for cli_name, mcp_name, expected, actual in problems:
        print(f"✗ {mcp_name} differs from {REPO}@{commit}:{cli_name}", file=sys.stderr)
        for line in difflib.unified_diff(
            expected.splitlines(), actual.splitlines(),
            fromfile=f"CLI/{cli_name}", tofile=mcp_name, lineterm="",
        ):
            print(line, file=sys.stderr)
    if problems:
        print("Change both copies (only the docstring and public_suffix import may differ).", file=sys.stderr)
        return 1
    print("shared browser files match the CLI")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
