"""Runs each test of the window in a process of its own. Tk on macOS can stall when one process opens a second window."""
import subprocess
import sys

listing = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "tests/test_gui.py"], capture_output=True, text=True).stdout
ids, bad = [x for x in listing.splitlines() if "::" in x], []
for i in ids:
    try:
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-o", "faulthandler_timeout=60", i], capture_output=True, text=True, timeout=100)
        ok, text = r.returncode == 0, r.stdout + r.stderr
    except subprocess.TimeoutExpired as e:
        ok, text = False, f"no end after 100 seconds\n{(e.stdout or b'').decode()}{(e.stderr or b'').decode()}"
    print("PASSED" if ok else "FAILED", i, flush=True)
    if not ok:
        bad.append(i)
        print(text[-3500:], flush=True)
        if len(bad) >= 6:
            break
print(f"{len(ids) - len(bad)} of {len(ids)} passed" if len(bad) < 6 else "stopped after 6 failures")
sys.exit(bool(bad) or not ids)
