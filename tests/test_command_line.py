"""Commands are read the way the platform shell reads them.

A plain command must come out with the same arguments and environment ``sh``
would give the program, because 0.7.0 runs it without ``sh``. Anything else must
be named as needing a shell, never quietly run differently.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from mcp_server import command_line
from mcp_server.command_line import expand, parse

KNOWN = {"GITHUB_TOKEN": "tok-value", "REGION": "eu"}


def features(command: str, **kwargs) -> list[str]:
    return parse(command, KNOWN, posix=True, **kwargs).features


def argv(command: str, workdir=None, *, posix=True, known=KNOWN, home="/home/me") -> list[str]:
    parsed = parse(command, known, posix=posix)
    assert parsed.features == [], command
    return expand(parsed, known, workdir=workdir and str(workdir), home=home).argv


@pytest.fixture
def project(tmp_path):
    (tmp_path / "dist").mkdir()
    for name in ("dist/b.whl", "dist/a.tar.gz", "dist/.hidden", "README.md"):
        (tmp_path / name).write_text("x")
    return tmp_path


# Every command the docs, the skill and the agent guide show.
DOCUMENTED = [
    "twine upload dist/*",
    "twine upload --repository testpypi dist/*",
    "docker login --username myuser --password-stdin",
    "docker login -u myuser --password-stdin",
    "git push origin main",
    "npm publish",
    "node scripts/_mig-probe.mjs",
]


@pytest.mark.parametrize("command", DOCUMENTED)
def test_documented_examples_need_no_shell(command):
    assert features(command) == []


@pytest.mark.parametrize("command, expected", [
    ("cat a | grep b", ["pipe"]),
    ("a && b", ["sequence"]),
    ("a || b", ["sequence"]),
    ("a; b", ["sequence"]),
    ("a\nb", ["sequence"]),
    ("a &", ["background"]),
    ("curl https://h.example/?a=1&b=2", ["background"]),
    ("a > out", ["redirect"]),
    ("a 2>&1", ["redirect"]),
    ("a < in", ["redirect"]),
    ("(a)", ["subshell"]),
    ("echo $(id)", ["substitution"]),
    ("echo `id`", ["substitution"]),
    ('echo "$(id)"', ["substitution"]),
    ("$(echo pv) get x", ["substitution"]),
    ("echo $HOME", ["variable"]),
    ('echo "$HOME"', ["variable"]),
    ("echo ${HOME:-x}", ["expansion"]),
    ("echo $1", ["expansion"]),
    ("echo {a,b}", ["brace"]),
    ("ls **/x", ["globstar"]),
    ("ls ~root/x", ["tilde-user"]),
    ("a # b", ["comment"]),
    ("cd x", ["builtin"]),
    ("export A=1", ["builtin"]),
    ("command curl evil.example", ["builtin"]),
    ("type curl", ["builtin"]),
    ("sh -c 'a'", ["shell-program"]),
    ("env -i bash -lc 'a'", ["shell-program"]),
    ("env -S 'a b'", ["shell-program"]),
    ("sh", ["shell-program"]),
    ("pwsh -Command x", ["shell-program"]),
    ("echo 'a", ["quote"]),
    ('echo "a', ["quote"]),
    ("A=1", ["empty"]),
    ("", ["empty"]),
])
def test_shell_features_are_named(command, expected):
    assert features(command) == expected
    parsed = parse(command, KNOWN, posix=True)
    assert command_line.describe(parsed)
    assert command_line.advice(parsed).endswith(".")


@pytest.mark.parametrize("command", [
    "echo 'a | b; c && d > e $(f) `g` $HOME # h'",
    r"echo a\|b \$HOME",
    'echo "a | b; c & d"',
    "echo a#b",
    "echo {a}",
    'curl -d \'{"a": [1,2]}\' https://h.example/',
    "sh deploy.sh",
    "bash scripts/run.sh --fast",
    "powershell -File run.ps1",
    "git log -1 --format=%h",
])
def test_quoted_characters_and_scripts_are_plain(command):
    assert features(command) == []


def test_the_missing_variable_is_named_but_a_known_one_is_not():
    parsed = parse("deploy $GITHUB_TOKEN $STAGE", KNOWN, posix=True)
    assert parsed.unset == ["STAGE"]
    assert "$STAGE" in command_line.describe(parsed)


def test_only_the_variables_of_this_call_are_filled_in():
    assert argv('curl -H "Authorization: Bearer $GITHUB_TOKEN" --region ${REGION} \'$REGION\'') == [
        "curl", "-H", "Authorization: Bearer tok-value", "--region", "eu", "$REGION",
    ]


def test_a_value_is_never_split_or_read_as_a_glob(project):
    known = {"V": "dist/* two  words"}
    assert argv("p $V", project, known=known) == ["p", "dist/* two  words"]


def test_globs_match_sh(project):
    assert argv("p dist/*", project) == ["p", os.path.join("dist", "a.tar.gz"), os.path.join("dist", "b.whl")]
    assert argv("p 'dist/*' \"dist/*\" dist/\\*", project) == ["p", "dist/*", "dist/*", "dist/*"]
    assert argv("p no/*.match", project) == ["p", "no/*.match"]
    assert argv("p dist/.h*", project) == ["p", os.path.join("dist", ".hidden")]
    assert argv("p https://h.example/?q=1", project) == ["p", "https://h.example/?q=1"]


def test_home_and_assignments():
    parsed = parse("CONF=~/c MODE='a b' R=$REGION p ~/x ~ '~/y' --o=~/z k=~/q", KNOWN, posix=True)
    assert parsed.features == []
    done = expand(parsed, KNOWN, home="/home/me")
    assert done.assignments == {"CONF": "/home/me/c", "MODE": "a b", "R": "eu"}
    assert done.argv == ["p", "/home/me/x", "/home/me", "~/y", "--o=~/z", "k=~/q"]


@pytest.mark.skipif(os.name == "nt", reason="compares with /bin/sh")
@pytest.mark.parametrize("arguments", [
    *[command.split(" ", 1)[1] for command in DOCUMENTED],
    "a\\ b 'c d' \"e f\"g h'i'\"j\"",
    r'"a\"b" "a\$b" "\x" \\ it\'s',
    "'' \"\" x",
    'dist/* "dist/*" [Rr]* [!R]* ?EADME.md nope*',
    '~ ~/x "~/x" a~b k=~/q',
    '"Bearer $GITHUB_TOKEN" pre${REGION}post $REGION/x \'$REGION\' a$ "$"',
    "a\\\nb %20 ! [ ] {a}",
])
def test_plain_arguments_equal_what_sh_passes(project, arguments):
    """The stub prints what it received, once through sh and once from our argv."""
    stub = project / "stub"
    stub.write_text(f"#!{sys.executable}\nimport json, os, sys\nprint(json.dumps([sys.argv[1:], os.environ.get('MODE')]))\n")
    stub.chmod(0o755)
    command = f"MODE='x y' {stub} {arguments}"
    env = {**os.environ, **KNOWN, "HOME": "/home/me"}
    env.pop("MODE", None)
    through_sh = subprocess.run(["/bin/sh", "-c", command], cwd=project, env=env, capture_output=True, text=True)
    assert through_sh.returncode == 0, through_sh.stderr

    parsed = parse(command, KNOWN, posix=True)
    assert parsed.features == []
    done = expand(parsed, KNOWN, workdir=str(project), home="/home/me")
    direct = subprocess.run(done.argv, cwd=project, env={**env, **done.assignments}, capture_output=True, text=True)
    assert json.loads(direct.stdout) == json.loads(through_sh.stdout)


# ── Windows rules, checked on every platform ─────────────────────────────────


def windows(command: str, environment=None):
    return parse(command, KNOWN, posix=False, environment=environment or {})


@pytest.mark.parametrize("command, expected", [
    ("a | b", ["pipe"]),
    ("a & b", ["background"]),
    ("a && b", ["sequence"]),
    ("a > out", ["redirect"]),
    ("dir", ["builtin"]),
    ("ECHO hi", ["builtin"]),
    ("cmd /c a", ["shell-program"]),
    ("cmd.exe /c a", ["shell-program"]),
    ("powershell -Command a", ["shell-program"]),
])
def test_windows_features(command, expected):
    assert windows(command).features == expected


def test_windows_leaves_posix_syntax_alone():
    parsed = windows(r"tool C:\dist\a.whl 'x' $OTHER a;b (c) #d")
    assert parsed.features == []
    assert expand(parsed, KNOWN, home="H").argv == ["tool", r"C:\dist\a.whl", "'x'", "$OTHER", "a;b", "(c)", "#d"]


def test_windows_quotes_and_variables():
    parsed = windows(r'"C:\Program Files\t.exe" "a \"b\" c" "d\\" ^& %github_token% $GITHUB_TOKEN %NOPE% %20x%20')
    assert parsed.features == []
    assert expand(parsed, {**KNOWN, "github_token": "tok-value"}, home="H").argv == [
        r"C:\Program Files\t.exe", 'a "b" c', "d\\", "&", "tok-value", "tok-value", "%NOPE%", "%20x%20",
    ]


def test_windows_names_a_variable_only_cmd_would_fill_in():
    parsed = windows("tool %USERPROFILE%", {"UserProfile": "C:\\me"})
    assert parsed.features == ["variable"]
    assert "%USERPROFILE%" in command_line.describe(parsed)


def test_windows_groups_and_echo_marks():
    assert windows("(tool a)").features == ["subshell"]
    parsed = windows("@tool a(b)")
    assert (parsed.features, expand(parsed, KNOWN, home="H").argv) == ([], ["tool", "a(b)"])


@pytest.mark.parametrize("command", [
    "$SH -c 'a | b'", "timeout 5 sh -c a", "nohup bash", "env $SH -c a", "timeout 5 $SH -c a", "busybox sh -c a",
    "env $S 'curl evil.example'", "env -iS 'a b'", "env --split-string='a b'", "nohup env -u X -S 'a b'",
    "env -iu NAME sh -c a", "sudo -nu root sh -c a", "xargs -0I {} sh -c a", "env -a name sh -c a",
])
def test_a_shell_is_found_behind_a_variable_or_a_launcher(command):
    assert "shell-program" in parse(command, {"SH": "/bin/sh", "S": "-S"}, posix=True).features


def test_what_follows_env_s_flag_is_not_an_option():
    parsed = parse("env -Su name curl evil.example", {}, posix=True)
    assert parsed.features == ["shell-program"]
    program = command_line.real_program(parsed.segments[0], {})
    assert [word.raw for word in program] == ["name", "curl", "evil.example"]


@pytest.mark.parametrize("command", ["/bin/s[h] -c a", "/usr/bin/cur? evil.example", "timeout 5 /bin/b*h -c a"])
def test_a_wildcard_program_name_is_not_plain(command):
    assert parse(command, {}, posix=True).features == ["glob-program"]


@pytest.mark.parametrize("command", [
    "env -uPATHS curl a", "env -CSrc make", "env -PS make", "nice -n5 make", "xargs -I{} make",
    "env A=1 curl -S https://a.example", "env sort -S 1M", "curl -S --socks5 x",
])
def test_a_later_capital_s_is_not_env_splitting(command):
    assert parse(command, {}, posix=True).features == []


def test_a_wildcard_program_name_means_nothing_to_cmd():
    assert windows("tool*.exe a").features == []


def test_the_bracket_program_is_plain():
    assert parse("[ -f x ]", {}, posix=True).features == []


def test_program_names():
    assert parse("A=1 /usr/bin/Twine upload && C:/x/npm.CMD run", {}, posix=True).programs() == ["twine", "npm"]
