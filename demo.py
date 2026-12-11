"""One-command demo: start the app with a fault, send traffic, run the agent, clean up.

    python demo.py db          # database outage (the fake MySQL is not started)
    python demo.py slow        # slow queries
    python demo.py bug         # code bug
    python demo.py all         # all three, one after another
    python demo.py bug --model qwen2.5:3b
"""

import argparse
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
PY = sys.executable
APP_URL = "http://127.0.0.1:8000"

SCENARIOS = {
    "db":   {"fault": "none", "start_db": False,
             "question": "Users are reporting errors from the users API. Investigate and find the root cause."},
    "slow": {"fault": "slow", "start_db": True,
             "question": "Users say the users API has become very slow. Investigate and find the root cause."},
    "bug":  {"fault": "bug",  "start_db": True,
             "question": "Users are reporting errors from the users API. Investigate and find the root cause."},
}


def port_in_use(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def wait_for_app(timeout: float = 10) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            requests.get(f"{APP_URL}/health", timeout=1)
            return True
        except requests.RequestException:
            time.sleep(0.2)
    return False


def run_scenario(name: str, extra_args: list[str]) -> int:
    sc = SCENARIOS[name]
    print(f"\n{'#' * 70}\n# Scenario: {name}\n{'#' * 70}")
    for port, what in [(8000, "app"), (3306, "database")]:
        if port_in_use(port):
            print(f"✗ Port {port} ({what}) is already in use. Stop whatever is running there first.")
            return 1

    log = ROOT / "logs" / "app.log"
    log.parent.mkdir(exist_ok=True)
    log.write_text("")                               # fresh log per scenario

    procs = []
    try:
        if sc["start_db"]:
            procs.append(subprocess.Popen([PY, "demo_app/mysqld.py"], cwd=ROOT,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            print("• fake MySQL started on :3306")
        else:
            print("• fake MySQL NOT started (simulated outage)")
        procs.append(subprocess.Popen([PY, "-m", "uvicorn", "demo_app.app:app", "--port", "8000"],
                                      cwd=ROOT, env={**os.environ, "FAULT": sc["fault"]},
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        if not wait_for_app():
            print("✗ App didn't start on :8000")
            return 1
        print(f"• app started on :8000 with FAULT={sc['fault']}")

        codes = []
        for uid in (1, 2, 3, 1, 2, 1):
            try:
                codes.append(requests.get(f"{APP_URL}/users/{uid}", timeout=10).status_code)
            except requests.RequestException:
                codes.append("ERR")
        print(f"• sent traffic, status codes: {codes}\n")

        return subprocess.call([PY, "main.py", sc["question"], *extra_args], cwd=ROOT)
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()


def main() -> int:
    sys.stdout.reconfigure(line_buffering=True)   # keep our lines in order with main.py's output
    p = argparse.ArgumentParser(description="Run a LogSleuth demo scenario end to end.")
    p.add_argument("scenario", choices=[*SCENARIOS, "all"])
    a, extra = p.parse_known_args()          # anything else (e.g. --model) goes to main.py
    names = list(SCENARIOS) if a.scenario == "all" else [a.scenario]
    results = {n: run_scenario(n, extra) for n in names}
    if len(names) > 1:
        print("\nSummary: " + ", ".join(f"{n}={'ok' if rc == 0 else f'exit {rc}'}" for n, rc in results.items()))
    return max(results.values())


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
