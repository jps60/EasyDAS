"""The program is killed, or stumbles: is there a report, and does the next start know?"""
import json
import os
import subprocess
import sys
from pathlib import Path

import easydas
from easydas import crash, session

CHILD = """
import sys, time
from pathlib import Path
from easydas import crash
f = Path(sys.argv[1]); log = f / "logs" / "a.txt"
crash.watch(f); crash.begin(f, log); log.write_text("Backing up the monitor's settings...")
crash.doing("calibrating the monitor"); {last}
"""


def child(folder, last):
    return subprocess.Popen([sys.executable, "-c", CHILD.format(last=last), str(folder)], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, cwd=Path(easydas.__file__).parents[1])


def test_killed_and_noticed_at_the_next_start(tmp_path):
    p = child(tmp_path, "print('ready', flush=True); time.sleep(60)")
    assert p.stdout.readline().strip() == "ready"
    assert easydas.alive(p.pid)
    p.kill()
    p.wait()
    old = crash.begin(tmp_path, tmp_path / "logs" / "b.txt")
    assert old["doing"] == "calibrating the monitor"
    text = Path(old["report"]).read_text(encoding="utf-8")
    assert "Backing up" in text and "calibrating" in text and easydas.__version__ in text
    crash.end()
    assert crash.begin(tmp_path, tmp_path / "logs" / "c.txt") is None  # closed normally this time


def test_errors_that_nobody_catches_leave_a_report(tmp_path):
    p = child(tmp_path, "import threading; t = threading.Thread(target=lambda: 1 / 0); t.start(); t.join(); [][1]")
    p.communicate(timeout=30)
    text = "".join(f.read_text(encoding="utf-8") for f in (tmp_path / "logs").glob("crash-*.txt"))
    assert "ZeroDivisionError" in text and "IndexError" in text


def test_a_running_copy_is_not_called_crashed(tmp_path):
    (tmp_path / "running.json").write_text(json.dumps({"pid": os.getpid(), "log": "", "doing": "x"}))
    assert crash.begin(tmp_path, tmp_path / "a.txt") is None


def test_damaged_note(tmp_path):
    for junk in ("", "{", "[]", "{}", "null"):
        (tmp_path / "running.json").write_text(junk)
        assert crash.begin(tmp_path, tmp_path / "a.txt") is None


def test_number_of_a_dead_process_in_use_by_another_program(tmp_path):
    p = subprocess.Popen(["cmd", "/c", "pause"] if sys.platform == "win32" else ["cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        assert not easydas.alive(p.pid)
        (tmp_path / "b.json").write_text("{}")
        session.marker(tmp_path).write_text(f"{tmp_path / 'b.json'}\n{p.pid}\n")
        assert session.unfinished(tmp_path) == tmp_path / "b.json"
    finally:
        p.communicate(b"x")
