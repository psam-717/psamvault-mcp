"""The calls of the 0.7.0 Windows test, through the tool itself with real npm and twine.

CI runs these on Windows, where npm is a batch file. Elsewhere they run when the
program is installed.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from test_default_policy import SECRET, _listed, _run, clean, key  # noqa: F401  (fixtures)

pytestmark = pytest.mark.asyncio
needs_npm = pytest.mark.skipif(not shutil.which("npm"), reason="npm is not installed")


@pytest.fixture
def project(tmp_path):
    scripts = {
        "check": "node -e \"console.log(process.env.NPM_TOKEN ? 'token arrived' : 'token missing')\"",
        "leak": "node -e \"console.log(process.env.NPM_TOKEN)\"",
    }
    package = {"name": "psamvault-win-test", "version": "1.0.0", "private": True, "scripts": scripts}
    (tmp_path / "package.json").write_text(json.dumps(package), encoding="utf-8")
    return str(tmp_path)


async def _npm(command: str, project: str) -> dict:
    return await _run(command, env_var_name="NPM_TOKEN", workdir=project)


async def test_1_an_unlisted_tool_is_refused_and_names_the_command(key, project):
    error = (await _npm("npm run check", project))["error"]
    assert error.startswith("STOP")
    assert "psamvault policy allow-tool ledger-key run_with_credential" in error


@needs_npm
async def test_2_the_token_reaches_npm(key, project):
    _listed("run_with_credential")
    result = await _npm("npm run check", project)
    assert result["exit_code"] == 0, result
    assert "token arrived" in result["stdout"].splitlines()


@needs_npm
async def test_3_a_printed_token_is_scrubbed(key, project):
    _listed("run_with_credential")
    result = await _npm("npm run leak", project)
    assert result["exit_code"] == 0, result
    assert "[REDACTED]" in result["stdout"]
    assert SECRET not in json.dumps(result)


@needs_npm
@pytest.mark.skipif(os.name != "nt", reason="npm is a batch file only on Windows")
async def test_4_a_character_cmd_acts_on_is_refused(key, project):
    _listed("run_with_credential")
    result = await _npm('npm run check -- "a&b"', project)
    assert result["exit_code"] == -1, result
    assert "it is a batch file, and an argument has a character that cmd.exe would act on" in result["error"]


async def test_5_a_chained_command_needs_a_shell(key, project):
    _listed("run_with_credential")
    result = await _npm("npm run check && npm --version", project)
    assert result["exit_code"] == -1, result
    assert "it uses several commands in one" in result["error"]
    assert "started without a shell" in result["error"]


@pytest.mark.skipif(not shutil.which("twine"), reason="twine is not installed")
async def test_6_twine_gets_the_files_of_a_glob(key, tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
        '[project]\nname = "wintest"\nversion = "1.0"\ndescription = "test"\nreadme = "README.md"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["wintest"]\n', encoding="utf-8")
    (tmp_path / "README.md").write_text("# wintest\n", encoding="utf-8")
    (tmp_path / "wintest").mkdir()
    (tmp_path / "wintest" / "__init__.py").write_text("", encoding="utf-8")
    subprocess.run([sys.executable, "-m", "build", str(tmp_path)], check=True, capture_output=True, timeout=300)
    _listed("run_with_credential")
    result = await _run("twine check dist/*", env_var_name="TWINE_PASSWORD", workdir=str(tmp_path))
    assert result["exit_code"] == 0, result
    assert result["stdout"].count("PASSED") == 2
