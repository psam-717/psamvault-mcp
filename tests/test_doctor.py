"""Tests for mcp_server/doctor.py — installation drift diagnosis.

The doctor exists because of one real, silent failure: pipx links a package's console scripts only
when pipx itself installs it, so an upgrade performed with `uv pip install` inside the pipx venv
leaves pipx's records stale and any newly added entry point unreachable on PATH. These tests pin the
exact shape of psam's machine (2026-09-14): installed 0.5.2, pipx records 0.4.4, `psamvault-compat`
declared but not linked, the venv held by running MCP servers.
"""

import json
from types import SimpleNamespace

import pytest

from mcp_server import doctor


@pytest.fixture
def fake_machine(monkeypatch):
    """A configurable stand-in for the machine: pipx records, entry points, links, holders."""
    state = {
        "installed": "0.5.2",
        "declared": ["psamvault-compat", "psamvault-mcp"],
        "linked": ["psamvault", "psamvault-mcp"],
        "pipx_records": {
            "psamvault": ["psamvault.exe", "pv.exe"],
            "psamvault-mcp": ["psamvault-mcp.exe"],
        },
        "pipx_version": "0.4.4",
        "holders": [{"pid": 1680, "name": "python.exe", "cmdline": "…psamvault-mcp…"}],
        "import_ok": True,
    }
    monkeypatch.setattr(doctor, "_installed_version", lambda: state["installed"])
    monkeypatch.setattr(doctor, "_declared_entry_points", lambda: list(state["declared"]))
    monkeypatch.setattr(doctor, "_fresh_import", lambda: (state["import_ok"], "0.5.2" if state["import_ok"] else "boom"))
    monkeypatch.setattr(
        doctor, "_install_env",
        lambda: SimpleNamespace(
            linked_apps=lambda: set(state["linked"]),
            holders=lambda: list(state["holders"]),
            is_free=lambda: state.get("free", not state["holders"]),
        ),
    )
    monkeypatch.setattr(
        doctor, "_pipx_records",
        lambda: {"version": state["pipx_version"], "apps_by_venv": state["pipx_records"], "ok": state.get("pipx_ok", True)},
    )
    monkeypatch.setattr(doctor, "_pipx_venv_version", lambda: state.get("pipx_venv_version"))
    monkeypatch.setattr(
        "mcp_server.compat.check",
        lambda **k: {
            "installed_skill": "1.8.0", "skill_floor": "1.8.0", "skill_drift": False,
            "latest_published": state["installed"], "published_newer": None,
        },
    )
    state["browser"] = {"ok": True, "name": "chrome", "missing": False, "error": None, "tried": []}
    state["browser_sessions"] = False
    monkeypatch.setattr(doctor, "_browser_status", lambda: state["browser"])
    monkeypatch.setattr(doctor, "_browser_sessions_exist", lambda: state["browser_sessions"])
    return state


class TestDiagnoseFindsRealDrift:
    def test_reports_the_unlinked_entry_point(self, fake_machine):
        """The exact defect that made `psamvault-compat` unreachable."""
        report = doctor.diagnose(probe_index=False)
        assert report["missing_links"] == ["psamvault-compat"]
        assert any("psamvault-compat" in f and "NOT linked" in f for f in report["findings"])
        assert report["exit_code"] == 1

    def test_reports_stale_pipx_records(self, fake_machine):
        report = doctor.diagnose(probe_index=False)
        assert any("pipx records say 0.4.4" in f for f in report["findings"])

    def test_reports_venv_holders(self, fake_machine):
        report = doctor.diagnose(probe_index=False)
        assert report["venv_free"] is False
        assert any("hold the venv" in f for f in report["findings"])

    def test_does_not_flag_another_packages_app_as_stale(self, fake_machine):
        """`psamvault` belongs to the CLI's venv — not a leftover of this package."""
        report = doctor.diagnose(probe_index=False)
        assert report["stale_links"] == []

    def test_flags_a_genuine_leftover(self, fake_machine):
        """A bin-dir app that no package claims IS stale."""
        fake_machine["linked"] = ["psamvault", "psamvault-mcp", "psamvault-old"]
        report = doctor.diagnose(probe_index=False)
        assert report["stale_links"] == ["psamvault-old"]

    def test_reports_missing_and_published_update(self, fake_machine):
        monkeypatch_check = {
            "installed_skill": "1.8.0", "skill_floor": "1.8.0", "skill_drift": False,
            "latest_published": "0.6.0", "published_newer": "0.6.0",
        }
        import mcp_server.compat as compat

        original = compat.check
        compat.check = lambda **k: monkeypatch_check
        try:
            report = doctor.diagnose(probe_index=True)
        finally:
            compat.check = original
        assert any("0.6.0 is published" in f for f in report["findings"])


class TestHealthyMachine:
    def test_clean_when_everything_lines_up(self, fake_machine):
        fake_machine["declared"] = ["psamvault-mcp"]
        fake_machine["linked"] = ["psamvault", "psamvault-mcp"]
        fake_machine["pipx_version"] = "0.5.2"
        fake_machine["holders"] = []
        report = doctor.diagnose(probe_index=False)
        assert report["findings"] == []
        assert report["exit_code"] == 0
        assert "healthy" in doctor.render(report)

    def test_broken_import_is_a_finding(self, fake_machine):
        fake_machine["declared"] = ["psamvault-mcp"]
        fake_machine["linked"] = ["psamvault", "psamvault-mcp"]
        fake_machine["pipx_version"] = "0.5.2"
        fake_machine["holders"] = []
        fake_machine["import_ok"] = False
        report = doctor.diagnose(probe_index=False)
        assert any("does not import cleanly" in f for f in report["findings"])


class TestFix:
    def test_refuses_while_the_venv_is_in_use(self, fake_machine, capsys):
        """Recreating the venv would fight a running python.exe — refuse and explain."""
        report = doctor.diagnose(probe_index=False)
        rc = doctor._fix(report)
        out = capsys.readouterr().out
        assert rc == 2
        assert "refusing to repair" in out

    def test_reinstalls_when_free(self, fake_machine, capsys, monkeypatch):
        fake_machine["holders"] = []
        calls = []
        import mcp_server.compat as compat

        monkeypatch.setattr(
            compat, "_install",
            lambda v, force_uv=False, assume_free=False: (
                calls.append((v, force_uv, assume_free)), {"ok": True, "installer": "pipx"}
            )[1],
        )
        report = doctor.diagnose(probe_index=False)
        rc = doctor._fix(report)
        out = capsys.readouterr().out
        assert calls == [("0.5.2", False, True)]
        assert "reinstall psamvault-mcp==0.5.2 via pipx: ok" in out
        assert rc in (0, 1)  # re-diagnoses afterwards; the fixture keeps the drift


class TestPipxUnavailableOnPath:
    """No pipx means ownership of an unclaimed bin-dir app is UNKNOWN — not "ours, therefore stale".

    Independent verification reproduced the false positive: with pipx removed from PATH, the CLI's own
    `psamvault` app was reported as a leftover of this package.
    """

    def test_no_stale_links_claimed_when_pipx_cannot_be_asked(self, fake_machine):
        fake_machine["pipx_ok"] = False
        fake_machine["pipx_version"] = None
        report = doctor.diagnose(probe_index=False)
        assert report["stale_links"] == []
        assert not any("no longer declares" in f for f in report["findings"]), report["findings"]

    def test_render_says_pipx_is_unavailable_instead_of_stale(self, fake_machine):
        fake_machine["pipx_ok"] = False
        fake_machine["pipx_version"] = None
        rendered = doctor.render(doctor.diagnose(probe_index=False))
        assert "unknown (pipx not available on PATH)" in rendered
        assert "[stale]" not in rendered

    def test_a_genuine_leftover_is_still_caught_when_pipx_answers(self, fake_machine):
        fake_machine["linked"] = ["psamvault", "psamvault-mcp", "psamvault-old"]
        report = doctor.diagnose(probe_index=False)
        assert report["stale_links"] == ["psamvault-old"]


class TestNotRunningInsideThePipxVenv:
    """Doctor run from a sandbox/other venv must not compare pipx's records with ITS OWN version."""

    def test_records_are_compared_against_the_pipx_venv_not_this_interpreter(self, fake_machine):
        fake_machine["installed"] = "0.5.3"        # the interpreter running doctor (a sandbox)
        fake_machine["pipx_version"] = "0.5.3"     # pipx's records, for the pipx venv
        fake_machine["pipx_venv_version"] = "0.5.2"  # what the pipx venv actually has
        report = doctor.diagnose(probe_index=False)
        assert report["pipx_venv_version"] == "0.5.2"
        assert any("pipx records say 0.5.3 but 0.5.2 is installed" in f for f in report["findings"]), report["findings"]
        assert "this interpreter is a different install" in doctor.render(report)

    def test_no_finding_when_records_match_the_pipx_venv(self, fake_machine):
        fake_machine["installed"] = "0.5.3"
        fake_machine["pipx_version"] = "0.5.2"
        fake_machine["pipx_venv_version"] = "0.5.2"
        report = doctor.diagnose(probe_index=False)
        assert not any("pipx records say" in f for f in report["findings"]), report["findings"]


class TestFailedProbeIsNotFree:
    """A probe that cannot answer must read as BUSY — the safe direction.

    `holders()` returns [] both for "nothing is running" and "the probe failed" (no powershell/pgrep,
    timeout, unparseable output). Deciding `--fix` on `not holders` would let pipx recreate the venv
    underneath a live server — the exact failure this module exists to prevent.
    """

    def test_probe_failure_reports_unknown_not_free(self, fake_machine):
        fake_machine["holders"] = []
        fake_machine["free"] = False  # probe failed, despite naming no holder
        report = doctor.diagnose(probe_index=False)
        assert report["venv_free"] is False
        assert report["venv_probe_uncertain"] is True
        assert any("could not confirm" in f for f in report["findings"])
        assert "unknown (probe failed)" in doctor.render(report)

    def test_fix_refuses_when_the_probe_failed(self, fake_machine, capsys):
        fake_machine["holders"] = []
        fake_machine["free"] = False
        report = doctor.diagnose(probe_index=False)
        rc = doctor._fix(report)
        assert rc == 2
        assert "refusing to repair" in capsys.readouterr().out


class TestFixRepairsPipxsVersion:
    """`--fix` must repair what PIPX has, never the interpreter that happens to run doctor.

    Run doctor from an older sandbox — the usage this PR documents — and the naive choice would
    `pipx install --force` that older version over a working install: a silent downgrade, with
    `assume_free=True` skipping the second opinion.
    """

    def test_repairs_the_pipx_version_not_the_running_one(self, fake_machine, capsys, monkeypatch):
        fake_machine.update({"installed": "0.5.2", "pipx_venv_version": "0.5.3", "holders": []})
        calls: list[str] = []
        import mcp_server.compat as compat

        monkeypatch.setattr(
            compat, "_install",
            lambda v, force_uv=False, assume_free=False: (
                calls.append(v), {"ok": True, "installer": "pipx"})[1],
        )
        report = doctor.diagnose(probe_index=False)
        doctor._fix(report)
        assert calls == ["0.5.3"], "never downgrade the live install to the sandbox's version"

    def test_refuses_when_no_version_can_be_determined(self, fake_machine, capsys):
        fake_machine["installed"] = None
        fake_machine["pipx_venv_version"] = None
        fake_machine["holders"] = []
        report = doctor.diagnose(probe_index=False)
        assert doctor._fix(report) == 2
        assert "could not be determined" in capsys.readouterr().out


class TestTheAdvertisedUpgradeCommandCarriesTheFlag:
    """doctor's advice must be the same command compat's gate will accept."""

    def test_finding_uses_the_command_compat_decided_on(self, fake_machine, monkeypatch):
        import mcp_server.compat as compat

        monkeypatch.setattr(compat, "check", lambda **k: {
            "installed_skill": "1.9.0", "skill_floor": "1.9.0", "skill_drift": False,
            "latest_published": "0.6.0", "published_newer": "0.6.0",
            "apply_command": "psamvault-mcp compat --apply --latest --allow-breaking",
        })
        report = doctor.diagnose(probe_index=True)
        assert any("--apply --latest --allow-breaking" in f for f in report["findings"]), report["findings"]


class TestRender:
    def test_shows_the_manual_fix_when_the_venv_is_busy(self, fake_machine):
        report = doctor.diagnose(probe_index=False)
        text = doctor.render(report)
        assert "stop the gateway" in text
        assert "doctor --fix" in text
        assert "pipx install --force" not in text, (
            "the busy path must not advertise a raw recreate that bypasses doctor's own checks"
        )

    def test_shows_the_fix_command_when_free(self, fake_machine):
        fake_machine["holders"] = []
        report = doctor.diagnose(probe_index=False)
        assert "psamvault-mcp doctor --fix" in doctor.render(report)


class TestMain:
    def test_json_output_is_machine_readable(self, fake_machine, capsys):
        rc = doctor.main(["--json", "--no-index"])
        payload = json.loads(capsys.readouterr().out)
        assert payload["exit_code"] == rc
        assert payload["missing_links"] == ["psamvault-compat"]

    def test_install_browser_calls_the_installer(self, fake_machine, monkeypatch, capsys):
        called = []
        monkeypatch.setattr(doctor, "_install_browser", lambda: called.append(True) or 0)
        doctor.main(["--install-browser", "--no-index"])
        assert called == [True]

    def test_install_browser_failure_returns_2(self, fake_machine, monkeypatch, capsys):
        monkeypatch.setattr(doctor, "_install_browser", lambda: 1)
        assert doctor.main(["--install-browser", "--no-index"]) == 2


class TestBrowserReport:
    def test_render_names_the_browser_that_starts(self, fake_machine):
        text = doctor.render(doctor.diagnose(probe_index=False))
        assert "browser          : Chrome" in text

    def test_missing_browser_with_sessions_is_a_finding(self, fake_machine):
        fake_machine["declared"] = ["psamvault-mcp"]
        fake_machine["linked"] = ["psamvault", "psamvault-mcp"]
        fake_machine["pipx_version"] = "0.5.2"
        fake_machine["holders"] = []
        fake_machine["browser"] = {"ok": False, "name": None, "missing": True, "error": "none", "tried": []}
        fake_machine["browser_sessions"] = True
        report = doctor.diagnose(probe_index=False)
        assert report["exit_code"] == 1
        assert any("doctor --install-browser" in f for f in report["findings"])

    def test_missing_browser_without_sessions_is_optional(self, fake_machine):
        fake_machine["declared"] = ["psamvault-mcp"]
        fake_machine["linked"] = ["psamvault", "psamvault-mcp"]
        fake_machine["pipx_version"] = "0.5.2"
        fake_machine["holders"] = []
        fake_machine["browser"] = {"ok": False, "name": None, "missing": True, "error": "none", "tried": []}
        fake_machine["browser_sessions"] = False
        report = doctor.diagnose(probe_index=False)
        assert report["findings"] == []
        assert "not available (optional — run: psamvault-mcp doctor --install-browser)" in doctor.render(report)

    def test_unavailable_browser_that_is_not_missing_shows_error_without_install(self, fake_machine):
        fake_machine["declared"] = ["psamvault-mcp"]
        fake_machine["linked"] = ["psamvault", "psamvault-mcp"]
        fake_machine["pipx_version"] = "0.5.2"
        fake_machine["holders"] = []
        reason = "PSAMVAULT_BROWSER must be one of auto, chrome, msedge, chromium, not 'bogus'."
        fake_machine["browser"] = {"ok": False, "name": None, "missing": False, "error": reason, "tried": []}
        fake_machine["browser_sessions"] = True
        report = doctor.diagnose(probe_index=False)
        assert any("cannot start a browser" in f and reason in f for f in report["findings"])
        assert not any("--install-browser" in f for f in report["findings"])
        text = doctor.render(report)
        assert f"could not start — {reason}" in text
        assert "--install-browser" not in text

    @pytest.mark.parametrize("missing", [True, False])
    def test_browser_status_reports_missing_flag(self, monkeypatch, missing):
        from mcp_server import browser_launch

        class FakePlaywright:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        async def fail(*_args, **_kwargs):
            raise browser_launch.BrowserUnavailable([("chrome", "not installed")], missing)

        monkeypatch.setattr("playwright.async_api.async_playwright", lambda: FakePlaywright())
        monkeypatch.setattr(browser_launch, "launch", fail)
        result = doctor._browser_status()
        assert result["ok"] is False
        assert result["missing"] is missing

    def test_install_browser_sends_installer_output_to_stderr(self, monkeypatch):
        import sys
        from mcp_server import browser_launch

        seen = {}

        def fake_install(*, python=None, output=None):
            seen["output"] = output
            return 0

        monkeypatch.setattr(browser_launch, "install", fake_install)
        assert doctor._install_browser() == 0
        assert seen["output"] is sys.stderr


class TestBusyPathAdviceMatchesTheRepairTarget:
    """The busy path is the one users copy — `--fix` refuses while holders exist.

    Round 1 fixed the *automated* downgrade; the printed one-liner still said
    `pipx install --force psamvault-mcp==<running version>`, which is the sandbox's version when
    doctor runs from a sandbox, and recommends a raw recreate even when the probe could not be trusted.
    """

    def test_never_pins_the_running_interpreters_version(self, fake_machine):
        fake_machine.update({"installed": "0.5.2", "pipx_venv_version": "0.5.3"})
        text = doctor.render(doctor.diagnose(probe_index=False))
        assert "==0.5.2" not in text, "the sandbox's version must never be the advertised pin"
        assert "psamvault-mcp doctor --fix" in text

    def test_uncertain_probe_does_not_recommend_recreating_the_venv(self, fake_machine):
        fake_machine.update({"holders": [], "free": False})  # probe failed -> treated as busy
        report = doctor.diagnose(probe_index=False)
        text = doctor.render(report)
        assert report["venv_probe_uncertain"] is True
        assert "pipx install --force" not in text
        assert "could not be trusted" in text

    def test_free_venv_still_points_at_fix(self, fake_machine):
        fake_machine["holders"] = []
        text = doctor.render(doctor.diagnose(probe_index=False))
        assert "doctor --fix" in text


# ── Round 3: polish & merge-bar ───────────────────────────────────────────────
class TestDoctorDoesNotAdvertiseFixForWhatItCannotRepair:
    """`--fix` reinstalls the SAME version to relink apps — it cannot apply an update or a skill fix.

    A report whose only finding is "0.6.0 is published" used to end with `fix: doctor --fix`: a wasted
    reinstall that leaves the finding, followed by the command the finding already named.
    """

    @staticmethod
    def _no_install_drift(fake_machine):
        fake_machine.update({
            "declared": ["psamvault-mcp"],
            "linked": ["psamvault", "psamvault-mcp"],
            "pipx_version": "0.5.2",
            "holders": [],
        })

    def test_update_only_report_is_not_fixable(self, fake_machine, monkeypatch):
        import mcp_server.compat as compat

        self._no_install_drift(fake_machine)
        monkeypatch.setattr(compat, "check", lambda **k: {
            "installed_skill": "1.9.0", "skill_floor": "1.9.0", "skill_drift": False,
            "latest_published": "0.6.0", "published_newer": "0.6.0",
            "apply_command": "psamvault-mcp compat --apply --latest --allow-breaking",
        })
        report = doctor.diagnose(probe_index=True)
        assert report["fixable"] is False
        text = doctor.render(report)
        assert "doctor --fix" not in text, text
        assert "nothing to relink" in text

    def test_fix_refuses_and_names_the_real_repair(self, fake_machine, monkeypatch, capsys):
        import mcp_server.compat as compat

        self._no_install_drift(fake_machine)
        monkeypatch.setattr(compat, "check", lambda **k: {
            "installed_skill": "1.9.0", "skill_floor": "1.9.0", "skill_drift": False,
            "latest_published": "0.6.0", "published_newer": "0.6.0",
            "apply_command": "psamvault-mcp compat --apply --latest --allow-breaking",
        })
        report = doctor.diagnose(probe_index=True)
        rc = doctor._fix(report)
        out = capsys.readouterr().out
        assert rc == 0  # a no-op, not a failure
        assert "psamvault-mcp compat --apply --latest --allow-breaking" in out

    def test_an_absent_skill_is_not_a_finding(self, fake_machine, monkeypatch):
        """No Hermes skill on a fresh public install must not fail doctor."""
        import mcp_server.compat as compat

        self._no_install_drift(fake_machine)
        monkeypatch.setattr(compat, "check", lambda **k: {
            "installed_skill": None, "skill_floor": "1.9.1", "skill_drift": False,
            "skill_absent": True, "latest_published": "0.5.2", "published_newer": None,
            "apply_command": None,
        })
        report = doctor.diagnose(probe_index=False)
        assert report["exit_code"] == 0
        assert report["findings"] == []
        text = doctor.render(report)
        assert "not installed (optional)" in text
        assert "sync-skill" not in text
        assert "healthy" in text

    def test_a_skill_only_gap_points_at_sync_skill(self, fake_machine, monkeypatch, capsys):
        import mcp_server.compat as compat

        self._no_install_drift(fake_machine)
        monkeypatch.setattr(compat, "check", lambda **k: {
            "installed_skill": "1.8.0", "skill_floor": "1.9.0", "skill_drift": True,
            "latest_published": "0.5.2", "published_newer": None, "apply_command": None,
        })
        report = doctor.diagnose(probe_index=True)
        assert report["fixable"] is False
        doctor._fix(report)
        assert "compat --sync-skill" in capsys.readouterr().out

    def test_install_drift_is_still_fixable(self, fake_machine):
        report = doctor.diagnose(probe_index=False)  # the fixture: unlinked entry point + stale records
        assert report["fixable"] is True
        assert "doctor --fix" in doctor.render(report)


def test_the_dead_pipx_version_wrapper_is_gone():
    """It was a second `pipx list --json` waiting to happen; diagnose reads the records it already has."""
    assert not hasattr(doctor, "_pipx_metadata_version")


class TestHolderReporting:
    """The refusal must say WHAT holds the venv, and the advice must fit the situation.

    Reported from a real run on 0.5.3: the gateways were already stopped, the venv was held anyway,
    and the message said "2 process(es) holding it ... stop the gateway first" — an instruction to
    repeat what had just been done, naming nothing. The holders were the desktop app's MCP server
    and a shell's wrapper, neither of which the text mentioned.
    """

    def test_refusal_names_every_holder(self, fake_machine, capsys):
        fake_machine["holders"] = [
            {"pid": 6492, "name": "python.exe", "cmdline": 'python.exe -c "from mcp_server.main import main; main()"'},
            {"pid": 7812, "name": "bash.exe", "cmdline": "source /c/… "},
        ]

        doctor._fix(doctor.diagnose(probe_index=False))

        out = capsys.readouterr().out
        assert "pid 6492 python.exe" in out and "pid 7812 bash.exe" in out

    def test_advice_points_at_the_desktop_app_for_mcp_servers(self, fake_machine, capsys):
        """ "stop the gateway" is not enough: every open desktop session holds an MCP server, and the
        app spawns a new one the moment you kill it."""
        fake_machine["holders"] = [
            {"pid": 1, "name": "python.exe", "cmdline": 'python.exe -c "from mcp_server.main import main; main()"'},
        ]

        doctor._fix(doctor.diagnose(probe_index=False))

        out = capsys.readouterr().out
        assert "gateway stop --all" in out and "desktop app" in out
        assert "stop the gateway first" not in out

    def test_render_names_the_holders_in_the_venv_row(self, fake_machine):
        fake_machine["holders"] = [{"pid": 42, "name": "python.exe", "cmdline": "…"}]

        text = doctor.render(doctor.diagnose(probe_index=False))

        assert "1 process(es) holding it: python.exe(42)" in text

    def test_render_still_marks_a_failed_probe_as_unknown(self, fake_machine):
        fake_machine["holders"] = []
        fake_machine["free"] = False

        text = doctor.render(doctor.diagnose(probe_index=False))

        assert "unknown (probe failed)" in text


class TestRecordsOnlyRepair:
    """`--fix` must be able to correct pipx's recorded version while the venv is BUSY.

    The venv is held by live MCP servers in practice (every open Hermes session owns one, the
    gateways keep more), so a repair that requires a free venv cannot be run at all — which is how
    `pipx records : 0.4.4` sat next to `installed : 0.5.3` for days. The record is one string in
    pipx's JSON and the venv already holds the right code, so it is corrected in place.
    """

    # Built from chr(13)+chr(10) rather than an escape: pipx writes CRLF, and a test that silently
    # lost them would stop covering the "line endings preserved" claim.
    NL = chr(13) + chr(10)
    METADATA = NL.join(
        [
            "{",
            '    "backend": "uv",',
            '    "main_package": {',
            '        "apps": [',
            '            "psamvault-mcp.exe"',
            "        ],",
            '        "package_version": "0.4.4"',
            "    },",
            '    "pipx_metadata_version": "0.12"',
            "}",
            "",
        ]
    )

    def _busy_machine(self, fake_machine, monkeypatch, tmp_path, metadata=None):
        """The reported machine: venv busy, records stale, nothing else wrong."""
        venv = tmp_path / "venvs" / "psamvault-mcp"
        venv.mkdir(parents=True)
        (venv / "pipx_metadata.json").write_text(
            self.METADATA if metadata is None else metadata, encoding="utf-8", newline=""
        )
        env = doctor._install_env()
        monkeypatch.setattr(
            doctor,
            "_install_env",
            lambda: SimpleNamespace(
                venv_dir=lambda: venv,
                holders=env.holders,
                is_free=env.is_free,
                linked_apps=env.linked_apps,
            ),
        )
        fake_machine.update(
            {
                "installed": "0.5.3",
                "declared": ["psamvault-mcp"],
                "linked": ["psamvault", "psamvault-mcp"],
                "pipx_version": "0.4.4",
                "pipx_venv_version": "0.5.3",
                "holders": [{"pid": 42, "name": "python.exe", "cmdline": "…mcp_server.main…"}],
                "free": False,
            }
        )
        return venv

    def test_repairs_the_record_in_place_while_the_venv_is_busy(self, fake_machine, monkeypatch, tmp_path, capsys):
        venv = self._busy_machine(fake_machine, monkeypatch, tmp_path)
        report = doctor.diagnose(probe_index=False)

        rc = doctor._fix(report)

        out = capsys.readouterr().out
        assert rc == 0, "the recorded version is fixable without a free venv"
        assert "0.4.4 -> 0.5.3" in out
        assert "the venv was not touched" in out
        assert '"package_version": "0.5.3"' in (venv / "pipx_metadata.json").read_text(encoding="utf-8")

    def test_the_edit_touches_nothing_else_in_pipx_s_own_file(self, fake_machine, monkeypatch, tmp_path):
        """Surgical means surgical: same indent, same key order, same CRLF endings."""
        venv = self._busy_machine(fake_machine, monkeypatch, tmp_path)

        doctor._fix(doctor.diagnose(probe_index=False))

        after = (venv / "pipx_metadata.json").open("r", encoding="utf-8", newline="").read()
        assert after == self.METADATA.replace('"0.4.4"', '"0.5.3"')
        assert after.count(self.NL) == self.METADATA.count(self.NL), "line endings preserved"

    def test_the_original_is_kept_as_a_dated_backup(self, fake_machine, monkeypatch, tmp_path):
        venv = self._busy_machine(fake_machine, monkeypatch, tmp_path)

        doctor._fix(doctor.diagnose(probe_index=False))

        backups = list(venv.glob("pipx_metadata.json.bak-*"))
        assert len(backups) == 1
        # read_text(newline=…) is Python 3.13+; open() carries the same guarantee here
        assert backups[0].open("r", encoding="utf-8", newline="").read() == self.METADATA

    def test_render_says_the_repair_needs_no_quiet_machine(self, fake_machine, monkeypatch, tmp_path):
        self._busy_machine(fake_machine, monkeypatch, tmp_path)

        text = doctor.render(doctor.diagnose(probe_index=False))

        assert "corrected in place, no need to stop sessions" in text
        assert "stop the gateway and retire the MCP processes" not in text

    def test_an_unlinked_entry_point_still_needs_a_free_venv(self, fake_machine, monkeypatch, tmp_path, capsys):
        """The in-place edit must not become a way to claim a repair that did not happen."""
        venv = self._busy_machine(fake_machine, monkeypatch, tmp_path)
        fake_machine["declared"] = ["psamvault-compat", "psamvault-mcp"]

        rc = doctor._fix(doctor.diagnose(probe_index=False))

        out = capsys.readouterr().out
        assert rc == 2
        assert "refusing to repair" in out
        assert '"package_version": "0.4.4"' in (venv / "pipx_metadata.json").read_text(encoding="utf-8")

    def test_an_unexpected_schema_is_reported_not_guessed(self, fake_machine, monkeypatch, tmp_path, capsys):
        # A second package_version token anywhere in the file: pipx's schema moved, so the in-place
        # edit can no longer be aimed at one unambiguous string and must refuse rather than guess.
        duplicated = self.METADATA.replace(
            '    "backend": "uv",',
            '    "backend": "uv",' + self.NL + '    "dup": {"package_version": "0.4.4"},',
        )
        venv = self._busy_machine(fake_machine, monkeypatch, tmp_path, metadata=duplicated)

        rc = doctor._fix(doctor.diagnose(probe_index=False))

        out = capsys.readouterr().out
        assert rc == 2
        assert "could not correct the pipx record" in out
        assert "expected exactly one" in out
        assert '"package_version": "0.4.4"' in (venv / "pipx_metadata.json").read_text(encoding="utf-8")
