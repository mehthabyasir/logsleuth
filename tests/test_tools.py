"""Tool tests: no app, no database, no LLM needed."""

import pytest

from agent import tools

DB_LOG = """\
2026-12-12 01:21:46,965 INFO [demo_app] GET /users/1
2026-12-12 01:21:46,965 ERROR [demo_app] request failed for user 1: could not connect to MySQL at 127.0.0.1:3306 (Connection refused)
Traceback (most recent call last):
  File "demo_app/app.py", line 46, in get_user
    db = get_db_connection()
ConnectionError: could not connect to MySQL at 127.0.0.1:3306 (Connection refused)
2026-12-12 01:21:46,966 INFO [demo_app] GET /users/2
2026-12-12 01:21:46,966 ERROR [demo_app] request failed for user 2: could not connect to MySQL at 127.0.0.1:3306 (Connection refused)
Traceback (most recent call last):
  File "demo_app/app.py", line 46, in get_user
    db = get_db_connection()
ConnectionError: could not connect to MySQL at 127.0.0.1:3306 (Connection refused)
2026-12-12 01:21:46,967 WARNING [demo_app] user 3 not found
"""


@pytest.fixture
def db_log(tmp_path, monkeypatch):
    log = tmp_path / "app.log"
    log.write_text(DB_LOG)
    monkeypatch.setattr(tools, "LOG_PATH", log)
    return log


def test_tail_logs_returns_last_lines(db_log):
    out = tools.tail_logs(1)
    assert out == "2026-12-12 01:21:46,967 WARNING [demo_app] user 3 not found"


def test_tail_logs_caps_line_count(db_log):
    assert len(tools.tail_logs(10_000).splitlines()) <= tools.MAX_LINES


def test_missing_log_returns_error_not_exception(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "LOG_PATH", tmp_path / "nope.log")
    assert tools.tail_logs().startswith("error: log file not found")


def test_grep_summary_groups_users_but_keeps_ip_and_port(db_log):
    out = tools.grep_errors()
    assert "ERROR=2" in out and "WARNING=1" in out
    assert "2x  ERROR: request failed for user N: could not connect to MySQL at 127.0.0.1:3306" in out
    assert "Most recent traceback" in out and "ConnectionError" in out


def test_grep_pattern_search(db_log):
    out = tools.grep_errors("not found")
    assert out.startswith("1 matching lines") and "user 3" in out


def test_grep_invalid_regex_falls_back_to_plain_text(db_log):
    assert "no lines match" in tools.grep_errors("([unclosed")


def test_check_process_rejects_injection():
    assert tools.check_process("x; echo pwned").startswith("error:")


def test_check_port_rejects_remote_hosts():
    assert tools.check_port(80, host="example.com") == "error: only local hosts can be checked"


def test_check_port_refused_on_closed_port():
    assert "REFUSED" in tools.check_port(1)          # nothing listens on port 1


def test_check_http_rejects_full_urls():
    assert tools.check_http("http://example.com").startswith("error:")


@pytest.mark.parametrize("path", ["../main.py", "demo_app/../agent/tools.py", "/etc/passwd", "demo_app/x.txt"])
def test_read_source_blocks_paths_outside_demo_app(path):
    assert tools.read_source(path).startswith("error:")


def test_read_source_shows_numbered_lines():
    assert "   1: import logging" in tools.read_source("demo_app/app.py")


@pytest.mark.parametrize("query, section", [
    ("TypeError: string indices must be integers, not 'str'", "Application code error"),
    ("could not connect to MySQL at 127.0.0.1:3306 (Connection refused)", "Database connection refused"),
    ("slow query: users lookup took 3000ms", "Slow queries"),
    ("user 3 not found", "Spike in 404"),
    ("health check failed port 8000", "Application not responding"),
])
def test_read_runbook_finds_right_section(query, section):
    assert tools.read_runbook(query).startswith(f"## {section}")


def test_runbook_sections_parse_fix_and_severity():
    secs = tools.runbook_sections()
    db = secs["Database connection refused"]
    assert db["severity"].startswith("high") and "demo_app/mysqld.py" in db["fix"]


def test_run_tool_handles_unknown_tool_and_bad_args():
    assert tools.run_tool("rm", {}).startswith("error: unknown tool")
    assert tools.run_tool("check_port", {"prt": 1}).startswith("error: bad arguments")
