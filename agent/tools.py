"""Safe, read-only investigation tools for the LogSleuth agent.

Design rules (the same ones you'd give a junior on-call engineer):
- Read-only: no tool can restart, delete or change anything.
- No shell: commands run with fixed argument lists, never a shell string,
  so the model can't inject `; rm -rf /`.
- Bounded: every output is capped so a huge log can't flood the model.
- Local only: network checks are limited to this machine.
- Never crash: every tool returns a string, including errors, so the agent
  can read what went wrong and try something else.
"""

import os
import re
import socket
import subprocess
import time
from collections import Counter
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = Path(os.getenv("LOGSLEUTH_LOG", ROOT / "logs" / "app.log"))
RUNBOOK_PATH = Path(os.getenv("LOGSLEUTH_RUNBOOK", ROOT / "runbooks" / "runbook.md"))
APP_URL = os.getenv("LOGSLEUTH_APP_URL", "http://127.0.0.1:8000")

MAX_LINES = 200          # hard cap on log lines returned
MAX_CHARS = 4000         # hard cap on any tool output
STOPWORDS = {"must", "with", "from", "that", "this", "have", "were", "when", "most", "recent", "error", "errors"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
LOG_LINE = re.compile(r"^\d{4}-\d{2}-\d{2} [\d:,]+ (\w+) \[[^\]]+\] (.*)$")


def _cap(text: str) -> str:
    """Keep the END of long output: in logs, the newest lines matter most."""
    if len(text) <= MAX_CHARS:
        return text
    return "...(truncated)...\n" + text[-MAX_CHARS:]


def _read_log_lines() -> list[str]:
    if not LOG_PATH.exists():
        raise FileNotFoundError(f"log file not found: {LOG_PATH}")
    text = LOG_PATH.read_text(errors="replace")
    # Shorten absolute paths in tracebacks: the small model has limited context
    text = text.replace(str(ROOT) + "/", "")
    return text.splitlines()


# ---------------------------------------------------------------- tools

def tail_logs(lines: int = 50) -> str:
    """Return the last N lines of the application log (like `tail -n`)."""
    try:
        lines = max(1, min(int(lines), MAX_LINES))
        return _cap("\n".join(_read_log_lines()[-lines:]) or "(log is empty)")
    except Exception as e:
        return f"error: {e}"


def grep_errors(pattern: str = "", max_matches: int = 30) -> str:
    """Summarize problems in the log.

    With no pattern: counts lines per level, lists the most common
    WARNING/ERROR messages, and shows the most recent traceback.
    With a pattern: returns matching lines (case-insensitive, like `grep -i`).
    """
    try:
        all_lines = _read_log_lines()
        max_matches = max(1, min(int(max_matches), MAX_LINES))

        if pattern:
            try:
                rx = re.compile(pattern, re.IGNORECASE)
            except re.error:
                rx = re.compile(re.escape(pattern), re.IGNORECASE)  # treat as plain text
            hits = [f"{i}: {l}" for i, l in enumerate(all_lines, 1) if rx.search(l)]
            if not hits:
                return f"no lines match {pattern!r}"
            return _cap(f"{len(hits)} matching lines (showing last {min(len(hits), max_matches)}):\n"
                        + "\n".join(hits[-max_matches:]))

        levels, problems = Counter(), Counter()
        for line in all_lines:
            m = LOG_LINE.match(line)
            if m:
                level, msg = m.groups()
                levels[level] += 1
                if level in ("WARNING", "ERROR", "CRITICAL"):
                    # Normalize IDs so "user 1"/"user 2" group together,
                    # but keep IPs, ports and timings: those are clues
                    normalized = re.sub(r"(?<=user )\d+|(?<=users/)\d+", "N", msg)
                    problems[f"{level}: {normalized}"] += 1

        out = ["Lines per level: " + (", ".join(f"{k}={v}" for k, v in levels.most_common()) or "none")]
        if problems:
            out.append("Most common problems:")
            out += [f"  {n}x  {msg}" for msg, n in problems.most_common(5)]
        else:
            out.append("No WARNING/ERROR lines found.")

        # Last traceback: from the last "Traceback" line up to the next log line
        starts = [i for i, l in enumerate(all_lines) if l.startswith("Traceback")]
        if starts:
            block = []
            for l in all_lines[starts[-1]:]:
                if block and LOG_LINE.match(l):
                    break
                block.append(l)
            out.append("Most recent traceback:\n" + "\n".join(block))
        return _cap("\n".join(out))
    except Exception as e:
        return f"error: {e}"


def check_port(port: int, host: str = "127.0.0.1") -> str:
    """Check whether something is listening on a local TCP port."""
    try:
        port = int(port)
        if not 1 <= port <= 65535:
            return "error: port must be 1-65535"
        if host not in LOCAL_HOSTS:
            return "error: only local hosts can be checked"
        with socket.create_connection((host, port), timeout=2):
            return f"port {port} on {host}: OPEN (something is listening)"
    except ConnectionRefusedError:
        return f"port {port} on {host}: REFUSED (nothing is listening, the service is likely down)"
    except socket.timeout:
        return f"port {port} on {host}: TIMEOUT (no answer; firewall or overloaded host)"
    except Exception as e:
        return f"error: {e}"


def _is_shell_wrapper(ps_row: str) -> bool:
    """True for `zsh -c "..."`-style rows: a shell whose command TEXT mentions
    the name isn't the process itself (e.g. the script that started it)."""
    parts = ps_row.split()
    cmd = parts[4:6]                       # after pid, pcpu, pmem, etime
    return len(cmd) == 2 and Path(cmd[0]).name in {"sh", "bash", "zsh"} and cmd[1] == "-c"


def check_process(name: str) -> str:
    """List running processes whose command line contains `name` (like `ps aux | grep`)."""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,50}", name or ""):
        return "error: name may only contain letters, digits, . _ -"
    try:
        result = subprocess.run(
            ["ps", "-axo", "pid,pcpu,pmem,etime,command"],   # list args, no shell
            capture_output=True, text=True, timeout=5,
        )
        rows = result.stdout.splitlines()
        matches = [r for r in rows[1:] if name.lower() in r.lower()
                   and "check_process" not in r and not _is_shell_wrapper(r)]
        if not matches:
            return f"no running process matches {name!r}"
        matches = [m[:160] for m in matches[:10]]   # long command lines are noise
        return _cap(f"{len(matches)} process(es) match {name!r}:\n{rows[0]}\n" + "\n".join(matches))
    except Exception as e:
        return f"error: {e}"


def check_http(path: str = "/health") -> str:
    """Send a GET to the local app and report status code and response time."""
    if not path.startswith("/"):
        return "error: path must start with / (only the local app can be checked)"
    url = APP_URL.rstrip("/") + path
    start = time.perf_counter()
    try:
        r = requests.get(url, timeout=10)
        ms = (time.perf_counter() - start) * 1000
        return f"GET {url} -> {r.status_code} in {ms:.0f}ms; body: {r.text[:300]}"
    except requests.ConnectionError:
        return f"GET {url} -> CONNECTION FAILED (app not reachable; is it running?)"
    except requests.Timeout:
        return f"GET {url} -> TIMEOUT after 10s"
    except Exception as e:
        return f"error: {e}"


def read_runbook(query: str = "") -> str:
    """Find runbook sections matching a query (error text or keywords).

    With no query, lists the section titles.
    """
    try:
        text = RUNBOOK_PATH.read_text()
        sections = [s.strip() for s in re.split(r"^## ", text, flags=re.M)[1:]]
        if not query:
            return "Runbook sections:\n" + "\n".join("- " + s.splitlines()[0] for s in sections)

        # Skip short/common words: "not" in "not 'str'" used to match "not found"
        words = {w for w in re.findall(r"[a-z0-9]+", query.lower())
                 if len(w) > 3 and w not in STOPWORDS}
        scored = []
        for s in sections:
            low = s.lower()
            kw = next((l for l in low.splitlines() if l.startswith("keywords:")), "")
            # A hit in the Keywords line counts 3x: that's what the line is for
            score = sum(low.count(w) + 2 * kw.count(w) for w in words)
            if query.lower() in low:
                score += 10          # exact phrase match counts most
            if score:
                scored.append((score, s))
        if not scored:
            return f"no runbook section matches {query!r}. Call read_runbook() with no query to list sections."
        scored.sort(key=lambda x: x[0], reverse=True)
        return _cap("\n\n".join("## " + s for _, s in scored[:2]))
    except Exception as e:
        return f"error: {e}"


def read_source(path: str, line: int = 0) -> str:
    """Show source code of the app, with line numbers (read-only).

    Only .py files inside demo_app/ can be read. With `line`, shows the start
    of the file (imports, config, data) plus 8 lines around that line.
    """
    try:
        base = (ROOT / "demo_app").resolve()
        target = (ROOT / path).resolve()
        if base not in target.parents or target.suffix != ".py":
            return "error: only .py files inside demo_app/ can be read"
        if not target.exists():
            return f"error: file not found: {path}"
        src = target.read_text().splitlines()
        numbered = [f"{i:4}: {l}" for i, l in enumerate(src, 1)]
        line = int(line or 0)
        if not line or len(src) <= 80:
            return _cap("\n".join(numbered))
        lo, hi = max(0, line - 9), min(len(src), line + 8)
        return _cap("\n".join(numbered[:30] + ["   ..."] + numbered[lo:hi]))
    except Exception as e:
        return f"error: {e}"


def runbook_sections() -> dict[str, dict]:
    """Parse the runbook into {title: {severity, fix, likely_cause, text}}.
    Used by the report so fix and severity are copied exactly, never retyped by the model."""
    out = {}
    for sec in re.split(r"^## ", RUNBOOK_PATH.read_text(), flags=re.M)[1:]:
        lines = sec.strip().splitlines()
        fields = {}
        for line in lines[1:]:
            m = re.match(r"^(Keywords|Symptoms|Likely cause|Fix|Severity):\s*(.*)", line)
            if m:
                fields[m.group(1).lower()] = m.group(2).strip()
        out[lines[0].strip()] = {
            "severity": fields.get("severity", ""),
            "fix": fields.get("fix", ""),
            "likely_cause": fields.get("likely cause", ""),
            "text": "## " + sec.strip(),
        }
    return out


# ------------------------------------------------- registry for the agent

TOOLS = {
    "tail_logs": tail_logs,
    "grep_errors": grep_errors,
    "check_port": check_port,
    "check_process": check_process,
    "check_http": check_http,
    "read_runbook": read_runbook,
    "read_source": read_source,
}

# JSON Schema descriptions the LLM reads to decide which tool to call.
# The descriptions matter: they are the model's only documentation.
TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "tail_logs",
        "description": "Show the last N lines of the application log. Good first step to see recent activity.",
        "parameters": {"type": "object", "properties": {
            "lines": {"type": "integer", "description": "How many lines (1-200). Default 50."}}},
    }},
    {"type": "function", "function": {
        "name": "grep_errors",
        "description": "Summarize log problems: counts per level, most common warnings/errors, and the most recent traceback. Pass a pattern to search for specific text instead.",
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string", "description": "Optional text or regex to search for, e.g. 'slow query'."}}},
    }},
    {"type": "function", "function": {
        "name": "check_port",
        "description": "Check whether a service is listening on a local TCP port, e.g. 3306 for MySQL or 8000 for the app.",
        "parameters": {"type": "object", "properties": {
            "port": {"type": "integer", "description": "Port number."}}, "required": ["port"]},
    }},
    {"type": "function", "function": {
        "name": "check_process",
        "description": "Check whether a process is running, e.g. 'mysqld' or 'uvicorn'.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "Process name to look for."}}, "required": ["name"]},
    }},
    {"type": "function", "function": {
        "name": "check_http",
        "description": "Send a GET request to the local app and report the status code and response time, e.g. '/health' or '/users/1'.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "URL path starting with /. Default /health."}}},
    }},
    {"type": "function", "function": {
        "name": "read_runbook",
        "description": "Look up known incidents and fixes in the team runbook. Pass the error message or keywords.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Error text or keywords, e.g. 'ConnectionError MySQL'."}}},
    }},
    {"type": "function", "function": {
        "name": "read_source",
        "description": "Read the app's source code with line numbers, e.g. the file and line from a traceback, to understand a code error.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "File path from the traceback, e.g. 'demo_app/app.py'."},
            "line": {"type": "integer", "description": "Line number from the traceback."}}, "required": ["path"]},
    }},
]


def run_tool(name: str, args: dict | None) -> str:
    """Dispatch a tool call from the model. Unknown tools or bad args return an error string."""
    fn = TOOLS.get(name)
    if fn is None:
        return f"error: unknown tool {name!r}. Available: {', '.join(TOOLS)}"
    try:
        return fn(**(args or {}))
    except TypeError as e:          # model passed wrong argument names
        return f"error: bad arguments for {name}: {e}"
