#!/usr/bin/env python3
"""End-to-end check for session-staleness.py's herdr compact-and-resend.

Runs the hook against a synthetic stale transcript with a fake `herdr` or `hc`
on PATH, and asserts it refuses the prompt (exit 2) while it clears the input
box, dispatches /compact and then the refused prompt to the terminal named by
HC_TERMINAL_ID (Herdr app) or HERDR_PANE_ID (herdr TUI).

Ported from the dotfiles copy this plugin was extracted from, so the hook keeps
the coverage it had there. Only the path to the hook changed - it lives under
hooks/scripts/ here rather than beside the test.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOOK = Path(__file__).parent / "hooks" / "scripts" / "session-staleness.py"
PROMPT = "the refused prompt"


def run_hook(tmp_path, tool, env_extra, expect=3):
    """Run the hook on a stale transcript with a fake `tool` on PATH.

    Returns (proc, calls): the hook's result and the fake tool's argv lines,
    once the detached dispatch has made `expect` calls.
    """
    stale = datetime.now(timezone.utc) - timedelta(hours=2)
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "timestamp": stale.isoformat().replace("+00:00", "Z"),
                "message": {"usage": {"cache_read_input_tokens": 300_000}},
            }
        )
        + "\n"
    )

    log = tmp_path / "calls.log"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / tool
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> {log}\n')
    fake.chmod(0o755)

    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("HC_TERMINAL_ID", "HERDR_ENV", "HERDR_PANE_ID")
    }
    env.update(
        {
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "CLAUDE_STALE_SETTLE_SECONDS": "0",  # nothing is racing us here
            "TMPDIR": str(tmp_path),  # keep the once-per-session marker out of /tmp
            **env_extra,
        }
    )
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(
            {
                "transcript_path": str(transcript),
                "session_id": "test-session",
                "prompt": PROMPT,
            }
        ),
        capture_output=True,
        text=True,
        env=env,
    )

    # The dispatch is detached and sleeps before typing, so poll rather than
    # assume it has run by the time the hook exits.
    for _ in range(80 if expect else 0):
        if log.exists() and len(log.read_text().splitlines()) == expect:
            break
        time.sleep(0.1)
    return proc, log.read_text().splitlines() if log.exists() else []


def test_herdr_tui_clears_then_compacts_then_resends(tmp_path):
    proc, calls = run_hook(
        tmp_path, "herdr", {"HERDR_ENV": "1", "HERDR_PANE_ID": "w9:p1"}
    )
    assert proc.returncode == 2, proc.stderr
    assert "resending" in proc.stderr
    clear, compact, resend = calls
    assert clear == "pane send-keys w9:p1 ctrl+c"
    assert compact.startswith("agent prompt w9:p1 /compact --wait --until idle")
    assert resend == f"agent prompt w9:p1 {PROMPT}"


def test_herdr_app_clears_then_compacts_then_resends(tmp_path):
    # HERDR_ENV is set too: the app path must win.
    proc, calls = run_hook(
        tmp_path,
        "hc",
        {"HC_TERMINAL_ID": "t7", "HERDR_ENV": "1", "HERDR_PANE_ID": "w9:p1"},
    )
    assert proc.returncode == 2, proc.stderr
    assert "resending" in proc.stderr
    clear, compact, resend = calls
    assert clear == "keys t7 ctrl+c"
    assert compact == "send --wait --timeout 900 t7 /compact"
    assert resend == f"send t7 {PROMPT}"


def test_outside_herdr_leaves_the_compact_to_the_user(tmp_path):
    proc, calls = run_hook(tmp_path, "hc", {}, expect=0)
    time.sleep(2.5)  # past the dispatch sleep: nothing may run late
    calls = (
        (tmp_path / "calls.log").read_text().splitlines()
        if (tmp_path / "calls.log").exists()
        else []
    )
    assert proc.returncode == 2, proc.stderr
    assert "Run /compact, then send it again" in proc.stderr
    assert calls == []


if __name__ == "__main__":
    for test in (
        test_herdr_tui_clears_then_compacts_then_resends,
        test_herdr_app_clears_then_compacts_then_resends,
        test_outside_herdr_leaves_the_compact_to_the_user,
    ):
        with tempfile.TemporaryDirectory() as d:
            test(Path(d))
    print("ok")
