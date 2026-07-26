"""
Tests for the command-line entry point (cli.py).

Like the rest of the suite, these need no live tenant: `build` and
`capabilities` are credential-free by design, and the tests that touch
`deploy`/`report` error paths monkeypatch just enough to avoid a real
network call while still exercising the actual argparse + main() path.
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cpi_automation.cli as cli_mod
from cpi_automation.cli import main

SPECS_DIR = Path(__file__).resolve().parents[1] / "specs"


def test_cmd_build_creates_zip_and_prints_summary(tmp_path, capsys):
    out_dir = tmp_path / "out"
    rc = main(["build", str(SPECS_DIR / "example_order_sync.yaml"), "--out", str(out_dir)])
    assert rc == 0
    zip_path = out_dir / "OrderSync.zip"
    assert zip_path.exists()
    with zipfile.ZipFile(zip_path) as zf:
        assert "META-INF/MANIFEST.MF" in zf.namelist()
    out = capsys.readouterr().out
    assert "OrderSync" in out
    assert "OrderIntegrations" in out


def test_main_reports_clean_error_for_missing_spec_file(capsys):
    """A typo'd/missing spec path must not crash with a raw traceback --
    regression test for the FileNotFoundError gap fixed this session."""
    rc = main(["build", "specs/does_not_exist_at_all.yaml"])
    assert rc == 1
    err = capsys.readouterr().err
    assert err.startswith("error:")
    assert "Traceback" not in err


def test_main_reports_clean_error_for_malformed_yaml(tmp_path, capsys):
    """Malformed YAML syntax must not crash with a raw traceback --
    regression test for the yaml.YAMLError gap fixed this session."""
    bad = tmp_path / "bad.yaml"
    bad.write_text("id: [unterminated\nname: x\n")
    rc = main(["build", str(bad)])
    assert rc == 1
    err = capsys.readouterr().err
    assert err.startswith("error:")
    assert "Traceback" not in err


def test_main_reports_clean_error_for_spec_validation(tmp_path, capsys):
    bad = tmp_path / "no_id.yaml"
    bad.write_text("name: No Id\n")
    rc = main(["build", str(bad)])
    assert rc == 1
    err = capsys.readouterr().err
    assert "error: spec: missing required field 'id'" in err


def test_main_reports_clean_error_for_missing_env(tmp_path, monkeypatch, capsys):
    """`deploy` before `.env` is configured must not crash with a raw
    traceback -- regression test for the Settings RuntimeError gap
    fixed this session. Monkeypatched so this never touches the real
    tenant credentials configured in this repo's own .env."""
    def _raise_missing_env():
        raise RuntimeError(
            "Missing required environment variables: CPI_OAUTH_TOKEN_URL. "
            "Copy .env.example to .env ..."
        )
    monkeypatch.setattr("cpi_automation.config.Settings.load", staticmethod(_raise_missing_env))

    rc = main(["deploy", str(SPECS_DIR / "example_order_sync.yaml")])
    assert rc == 1
    err = capsys.readouterr().err
    assert err.startswith("error: Missing required environment variables")
    assert "Traceback" not in err


def test_no_sender_warning_is_printed_but_build_still_succeeds(tmp_path, capsys):
    spec_path = tmp_path / "no_sender.yaml"
    spec_path.write_text(
        "id: NoSender\nname: NoSender\npackage: {id: Pkg, name: Pkg}\n"
        "steps:\n  - type: content_modifier\n    name: s\n"
        "    config: {headers: [{name: H, value: '1'}]}\n"
    )
    rc = main(["build", str(spec_path), "--out", str(tmp_path / "out")])
    assert rc == 0
    err = capsys.readouterr().err
    assert "no 'sender' adapter" in err


def test_report_status_accepts_a_value_outside_the_old_hardcoded_list(monkeypatch, capsys):
    """Regression test: --status used to be restricted to a guessed,
    unverified list of enum values via argparse `choices`, which
    rejected a real-but-unlisted status (e.g. ESCALATED) before the API
    was ever called. Confirm argparse now accepts anything and passes
    it through to cmd_report untouched."""
    seen = {}

    def _fake_cmd_report(args):
        seen["status"] = args.status
        return 0

    monkeypatch.setattr(cli_mod, "cmd_report", _fake_cmd_report)
    rc = main(["report", "--status", "ESCALATED"])
    assert rc == 0
    assert seen["status"] == "ESCALATED"


def test_cmd_capabilities_lists_adapters_and_step_types(capsys):
    rc = main(["capabilities"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "HTTPS" in out
    assert "verified against a live deploy" in out
    assert "MAIL" in out
    assert "NOT verified" in out
    assert "content_modifier" in out
    assert "router" in out
    assert "extra_properties" in out
