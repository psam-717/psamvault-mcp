"""The runner starts programs directly, and a plain command cannot tell.

The compatibility promise is that a documented command gets the same arguments
and environment it got from the shell. The security promise is that nothing in
the command, or in a value it expands, reaches a shell.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys

import pytest

from mcp_server import cmd_runner
from mcp_server.cmd_runner import run_command_with_credential

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(os.name == "nt", reason="the stub programs are POSIX scripts"),
]

SECRET = "tok-$(touch pwned);*`id`"

STUB = """#!{python}
import json, os, sys
names = {names!r}
print(json.dumps([os.path.basename(sys.argv[0]), sys.argv[1:], {{n: os.environ.get(n) for n in names}}, os.getcwd()]))
"""


@pytest.fixture
def project(tmp_path):
    """dist/ with two files, and stubs for the programs the docs show."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "dist").mkdir()
    (tmp_path / "scripts").mkdir()
    for name in ("pkg-1.0-py3-none-any.whl", "pkg-1.0.tar.gz", ".hidden"):
        (tmp_path / "dist" / name).write_text("x")
    names = ["TWINE_USERNAME", "GITHUB_TOKEN", "STAGE", "PWD", "PSAMVAULT_AGENT"]
    for program in ("twine", "docker", "git", "npm", "node", "gh"):
        path = tmp_path / "bin" / program
        path.write_text(STUB.format(python=sys.executable, names=names))
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return tmp_path


def _path(project) -> dict:
    return {"PATH": f"{project / 'bin'}{os.pathsep}{os.environ['PATH']}"}


async def _run(project, command, **kwargs) -> dict:
    kwargs.setdefault("env_var_name", "GITHUB_TOKEN")
    kwargs["extra_env"] = {**_path(project), **kwargs.get("extra_env", {})}
    return await run_command_with_credential(command, "plain-secret-value", workdir=str(project), **kwargs)


@pytest.mark.parametrize("command", [
    "twine upload dist/*",
    "twine upload --repository testpypi dist/*",
    "docker login --username myuser --password-stdin",
    "git push origin main",
    "npm publish",
    "node scripts/_mig-probe.mjs",
    "gh release upload v1 dist/* --clobber",
    "STAGE=prod npm run 'deploy now'",
])
async def test_a_documented_command_gets_what_the_shell_gave_it(project, command):
    direct = await _run(project, command)
    through = await _run(project, command, allow_shell=True)
    assert direct["exit_code"] == 0, direct
    assert through == direct

    env = {**os.environ, **_path(project), "GITHUB_TOKEN": "[REDACTED]", "PSAMVAULT_AGENT": "1"}
    old = subprocess.run(["/bin/sh", "-c", command], cwd=project, env=env, capture_output=True, text=True)
    assert json.loads(direct["stdout"]) == json.loads(old.stdout)


async def test_allow_shell_still_starts_a_plain_command_directly(project, monkeypatch):
    seen = []
    real = subprocess.Popen

    def spy(*args, **kwargs):
        seen.append(kwargs["shell"])
        return real(*args, **kwargs)

    monkeypatch.setattr(cmd_runner.subprocess, "Popen", spy)
    await _run(project, "git push", allow_shell=True)
    await _run(project, "git push && git status", allow_shell=True)
    assert seen == [False, True]


async def test_a_command_that_needs_a_shell_is_refused(project):
    for command in ("git push; touch pwned", "git push | cat", "git push > pwned", "echo $(touch pwned)",
                    "sh -c 'touch pwned'", "$SH -c 'touch pwned'", "/bin/s[h] -c 'touch pwned'",
                    "timeout 5 sh -c 'touch pwned'", "git push & touch pwned", "echo $HOME"):
        result = await _run(project, command, extra_env={"SH": "sh"})
        assert result["exit_code"] == -1, command
        assert "started without a shell" in result["error"]
    assert not (project / "pwned").exists()


async def test_an_expanded_value_is_one_argument_and_never_a_command(project):
    result = await run_command_with_credential(
        'gh api -H "Authorization: Bearer $GITHUB_TOKEN" $GITHUB_TOKEN $EXTRA',
        SECRET,
        env_var_name="GITHUB_TOKEN",
        extra_env={**_path(project), "EXTRA": "a; touch pwned *"},
        workdir=str(project),
    )
    assert result["exit_code"] == 0, result
    arguments = json.loads(result["stdout"])[1]
    assert arguments == ["api", "-H", "Authorization: Bearer [REDACTED]", "[REDACTED]", "a; touch pwned *"]
    assert not (project / "pwned").exists()


async def test_an_expansion_cannot_name_a_blocked_command(project):
    pv = project / "bin" / "pv"
    pv.write_text("#!/bin/sh\necho revealed\n")
    pv.chmod(0o755)
    for command in ("$X get other", "STAGE=x $X get other", "'p'v get other"):
        result = await _run(project, command, extra_env={"X": "pv"})
        assert result["exit_code"] == -1, command
        assert "secret-revealing" in result["error"]


async def test_every_command_in_a_shell_line_is_checked(project):
    for command in ("git status && pv get other", "git status && $TOOL get other"):
        result = await _run(project, command, extra_env={"TOOL": "pv"}, allow_shell=True)
        assert result["exit_code"] == -1
        assert "secret-revealing" in result["error"]
    # The shell splits an unquoted variable, so this runs ``pv export``.
    result = await _run(project, "git status && $BOTH", extra_env={"BOTH": "pv export"}, allow_shell=True)
    assert "secret-revealing" in result["error"]


async def test_a_path_prefix_decides_which_program_starts(project):
    other = project / "other"
    other.mkdir()
    (other / "git").write_text("#!/bin/sh\necho the other git\n")
    (other / "git").chmod(0o755)
    direct = await _run(project, f"PATH={other} git push")
    assert direct["stdout"] == "the other git\n"


async def test_path_folders_are_read_from_workdir_like_a_shell_does(project):
    """``other`` is not a folder of the server's own directory, and an empty PATH means workdir."""
    for folder, program in (("other", "tool"), ("", "tool-here")):
        (project / folder).mkdir(exist_ok=True)
        stub = project / folder / program
        stub.write_text("#!/bin/sh\necho found\n")
        stub.chmod(0o755)
        command = f"PATH={folder} {program}"
        old = subprocess.run(["/bin/sh", "-c", command], cwd=project, capture_output=True, text=True)
        assert old.stdout == "found\n"
        assert (await _run(project, command))["stdout"] == "found\n"
    assert (await _run(project, "PATH= git status"))["exit_code"] == 127


async def test_an_assignment_cannot_clear_the_agent_marker(project):
    result = await _run(project, "PSAMVAULT_AGENT=0 git status")
    assert json.loads(result["stdout"])[2]["PSAMVAULT_AGENT"] == "1"


async def test_a_missing_program_reads_like_a_shell_error(project):
    result = await _run(project, "no-such-program --x")
    assert result["exit_code"] == 127
    assert result["stderr"] == "no-such-program: command not found"


async def test_a_program_path_is_relative_to_workdir(project):
    result = await _run(project, "./bin/git status")
    assert json.loads(result["stdout"])[0] == "git"


async def test_stdin_and_timeout_work_without_a_shell(project):
    fed = await run_command_with_credential(
        f'"{sys.executable}" -c "import sys; print(len(sys.stdin.read()))"', "12345", inject_as="stdin")
    assert fed["stdout"].strip() == "5"
    slow = await run_command_with_credential(
        f'"{sys.executable}" -c "import time; print(1, flush=True); time.sleep(30)"',
        "s", env_var_name="X", timeout=1)
    assert slow["timed_out"] is True and slow["stdout"].strip() == "1"
