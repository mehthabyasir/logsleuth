"""Agent-loop tests with a scripted fake LLM: they test OUR logic
(stopping conditions, guardrails, report fields), not the model's intelligence."""

import json
from types import SimpleNamespace

import pytest

from agent import agent as agent_mod
from agent import tools
from agent.agent import Step, investigate, repair_truncated, verify_evidence
from agent.report import render_markdown
from tests.test_tools import DB_LOG


def call(name, **args):
    return ("call", name, args)


def say(text):
    return ("say", text)


class FakeClient:
    """Replays a script of replies. Structured-output requests (format=...) get `final_json`."""

    def __init__(self, script, final_json=None):
        self.script = list(script)
        self.final_json = final_json or {}
        self.requests = []

    def chat(self, model, messages, tools=None, format=None, options=None):
        self.requests.append(messages)
        if format is not None:
            return SimpleNamespace(message=SimpleNamespace(content=json.dumps(self.final_json), tool_calls=None))
        kind, *rest = self.script.pop(0) if self.script else ("say", "done")
        if kind == "call":
            name, args = rest
            tc = SimpleNamespace(function=SimpleNamespace(name=name, arguments=args))
            return SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))
        return SimpleNamespace(message=SimpleNamespace(content=rest[0], tool_calls=None))


@pytest.fixture(autouse=True)
def db_log(tmp_path, monkeypatch):
    log = tmp_path / "app.log"
    log.write_text(DB_LOG)
    monkeypatch.setattr(tools, "LOG_PATH", log)
    # Deterministic tool results: pretend port 3306 is down
    monkeypatch.setitem(tools.TOOLS, "check_port",
                        lambda port, host="127.0.0.1": f"port {port} on {host}: REFUSED (nothing is listening)")


GOOD_JSON = {
    "root_cause": "MySQL is down.",
    "evidence": ["port 3306 on 127.0.0.1: REFUSED", "ConnectionError at 127.0.0.1:3306", "took 9999ms"],
    "runbook_section": "Database connection refused",
    "confidence": "high",
}


def test_happy_path_copies_fix_and_severity_from_runbook():
    client = FakeClient([call("check_port", port=3306), call("read_runbook", query="ConnectionError MySQL"),
                         say("Root cause: MySQL is down.")], GOOD_JSON)
    inv = investigate("why errors?", client=client)
    assert inv.stopped_because == "model finished"
    assert [s.tool for s in inv.steps] == ["grep_errors", "check_port", "read_runbook"]   # triage first
    assert inv.severity.startswith("high")
    assert "python demo_app/mysqld.py" in inv.fix          # verbatim from runbook
    assert inv.corrections == []


def test_evidence_with_invented_numbers_is_flagged():
    client = FakeClient([call("check_port", port=3306), call("read_runbook", query="MySQL"), say("done")], GOOD_JSON)
    inv = investigate("q", client=client)
    flags = {e.text: e.verified for e in inv.evidence}
    assert flags["port 3306 on 127.0.0.1: REFUSED"] is True
    assert flags["took 9999ms"] is False                   # no tool ever said 9999ms


def test_guardrail_demands_verification_and_runbook():
    client = FakeClient([say("It's the database."),                     # no checks → corrected
                         call("check_port", port=3306),
                         say("It's the database."),                     # no runbook → corrected
                         call("read_runbook", query="MySQL"),
                         say("It's the database.")], GOOD_JSON)
    inv = investigate("q", client=client)
    assert len(inv.corrections) == 2
    assert "verify" in inv.corrections[0] and "read_runbook" in inv.corrections[1]
    assert inv.stopped_because == "model finished"


def test_guardrail_catches_cited_but_never_called_tool():
    client = FakeClient([call("check_port", port=3306), call("read_runbook", query="MySQL"),
                         say("check_process shows mysqld is gone."), say("MySQL is down.")], GOOD_JSON)
    inv = investigate("q", client=client)
    assert any("never called" in c for c in inv.corrections)


def test_step_limit_forces_a_summary():
    client = FakeClient([call("check_port", port=p) for p in range(1, 10)], GOOD_JSON)
    inv = investigate("q", client=client, max_steps=3)
    assert inv.stopped_because == "step limit (3) reached"


def test_repeated_call_warns_then_stops():
    client = FakeClient([call("check_port", port=3306)] * 4, GOOD_JSON)
    inv = investigate("q", client=client)
    assert inv.stopped_because == "repeated tool call"
    assert [s.tool for s in inv.steps].count("check_port") == 1   # ran only once


def test_unknown_runbook_section_means_no_fix():
    client = FakeClient([call("check_port", port=3306), call("read_runbook", query="x"), say("unclear")],
                        {**GOOD_JSON, "runbook_section": "none"})
    inv = investigate("q", client=client)
    assert inv.fix == "" and inv.runbook_section == ""
    assert "Escalate" in render_markdown(inv)


def test_report_has_all_sections():
    client = FakeClient([call("check_port", port=3306), call("read_runbook", query="MySQL"), say("done")], GOOD_JSON)
    md = render_markdown(investigate("q", client=client))
    for heading in ["# Incident report: Database connection refused", "## Root cause", "## Evidence",
                    "## Recommended fix", "## Investigation timeline", "HIGH"]:
        assert heading in md


def test_verify_evidence_unit():
    steps = [Step("t", {}, "GET /users/1 -> 200 in 3016ms; TypeError at 127.0.0.1:8000")]
    assert verify_evidence("responses took 3016ms", steps)
    assert verify_evidence("a TypeError happened", steps)
    assert not verify_evidence("a KeyError happened", steps)
    assert verify_evidence("the app is slow", steps)      # no concrete facts → nothing to contradict


def test_text_tool_call_parsing():
    assert agent_mod._parse_text_tool_call('{"name": "tail_logs", "arguments": {"lines": 5}}') == ("tail_logs", {"lines": 5})
    assert agent_mod._parse_text_tool_call('{"name": "rm_rf", "arguments": {}}') is None
    assert agent_mod._parse_text_tool_call("no json here") is None


def test_repair_truncated_evidence_restores_code_line():
    steps = [Step("read_source", {}, '  51:             return {"user": db[user_id]["name"]}')]
    assert repair_truncated("Line 51 is `return {", steps) == 'Line 51 is `return {"user": db[user_id]["name"]}`'
    assert repair_truncated("fine `code` here", steps) == "fine `code` here"
    assert repair_truncated("cut `zz", steps) == "cut zz…"
