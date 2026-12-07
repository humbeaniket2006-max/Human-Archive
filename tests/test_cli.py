"""The CLI builds and every subcommand is wired to a function (catches a command lost in a refactor)."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
COMMANDS = ["discover", "enrich", "preflight", "draft", "send", "followup", "mark-replied"]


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
