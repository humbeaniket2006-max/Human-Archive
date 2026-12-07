"""The CLI builds and every subcommand is wired to a function (catches a command lost in a refactor)."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
COMMANDS = ["discover", "enrich", "preflight", "draft", "send", "followup", "mark-replied", "sheet"]


def run_cli(*args):
    return subprocess.run([sys.executable, "-m", "agent.run", *args], cwd=ROOT, capture_output=True, text=True, timeout=60)


def test_top_level_help_lists_every_command():
    r = run_cli("--help")
    assert r.returncode == 0, r.stderr
    for cmd in COMMANDS:
        assert cmd in r.stdout


@pytest.mark.parametrize("cmd", COMMANDS)
def test_each_command_help(cmd):
    r = run_cli(cmd, "--help")
    assert r.returncode == 0, r.stderr


def test_sheet_command_pushes_final_rows(tmp_path, monkeypatch):
    from agent import output, run
    from agent.schema import Company, Sourced

    output.save_json([Company(key="k", name=Sourced("Alpha Repair"), sub_type="x", city="Delhi NCR")], tmp_path / "final.json")
    pushed = {}
    monkeypatch.setattr(output, "push_sheet", lambda rows, sid, tab: pushed.update(n=len(rows), sid=sid, tab=tab) or "https://sheet")
    monkeypatch.setenv("SHEET_ID", "sid-1")
    run.cmd_sheet(type("A", (), {"run": str(tmp_path), "tab": "local_test", "sheet_id": None})())
    assert pushed == {"n": 1, "sid": "sid-1", "tab": "local_test"}
