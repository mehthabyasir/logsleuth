"""The LogSleuth agent loop.

    question ─► LLM ─► wants a tool? ──yes──► run it (our code) ─► append result ─┐
                 ▲                                                                 │
                 └─────────────────────────────────────────────────────────────────┘
                       no ─► guardrails check the answer ─► structured findings (JSON)

Division of labor:
- The model does the JUDGMENT: which tool next, what the root cause is, which
  evidence matters, which runbook section applies.
- Our code does everything that must ALWAYS happen or must be EXACT: the first
  triage step, the guardrail checks, the severity and fix (copied from the
  runbook), and checking that each piece of evidence really appears in tool output.

Stopping conditions (an agent without them can loop forever):
1. The model answers without calling a tool, meaning it is done (then guardrails check it).
2. Step budget used up (max_steps), so we force a final answer.
3. The model repeats the exact same tool call, so we warn once, then force an answer.
"""

import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from agent.llm import default_model, make_client
from agent.tools import TOOL_SCHEMAS, TOOLS, run_tool, runbook_sections

DEFAULT_MODEL = default_model()   # local: qwen2.5:7b via Ollama; cloud: openai/gpt-oss-120b via Groq

SYSTEM_PROMPT = """You are LogSleuth, an on-call site reliability engineer investigating an incident in a Python web service (FastAPI app on port 8000, MySQL database on port 3306).

You can ONLY learn about the system by calling tools. Investigate step by step:
1. The error summary (grep_errors) has already been run for you; read it first.
2. Verify the cause with one or two targeted checks (check_port, check_process, check_http).
   If the traceback points at a line of app code, also call read_source with that file and line.
3. Call read_runbook with the key error message to find the matching known incident.
4. Then STOP calling tools and write a short summary: the root cause in one sentence, then the key evidence.

Rules:
- Base every claim on tool output. Never invent log lines, ports or numbers.
- Find the FIRST failure in the chain (the root cause), not just the symptoms.
- Do not call the same tool with the same arguments twice.
- For code errors, explain exactly what the failing line does wrong."""

# Exceptions that mean "bug in our code" (vs. infrastructure like ConnectionError)
CODE_ERROR = re.compile(r"^(TypeError|KeyError|AttributeError|ValueError|IndexError|NameError):", re.M)
VERIFY_TOOLS = {"check_port", "check_process", "check_http", "read_source"}
MAX_CORRECTIONS = 3


@dataclass
class Step:
    tool: str
    args: dict
    result: str


@dataclass
class Evidence:
    text: str
    verified: bool          # every concrete fact in it appears in some tool output


@dataclass
class Investigation:
    question: str
    model: str = ""
    started_at: str = ""
    duration_s: float = 0.0
    steps: list[Step] = field(default_factory=list)
    stopped_because: str = ""
    corrections: list[str] = field(default_factory=list)   # guardrail messages sent
    summary: str = ""                                       # model's free-text conclusion
    root_cause: str = ""
    evidence: list[Evidence] = field(default_factory=list)
    confidence: str = ""
    runbook_section: str = ""                               # title, or "" if none matched
    severity: str = ""                                      # copied from the runbook
    fix: str = ""                                           # copied from the runbook


# ------------------------------------------------------------------ loop

def investigate(
    question: str,
    model: str = DEFAULT_MODEL,
    max_steps: int = 8,
    on_step: Callable[[Step], None] | None = None,
    client=None,
) -> Investigation:
    client = client or make_client()          # Ollama or Groq, chosen by LOGSLEUTH_PROVIDER
    inv = Investigation(question=question, model=model,
                        started_at=datetime.now().isoformat(timespec="seconds"))
    start = time.time()
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]
    seen_calls: set[tuple[str, str]] = set()
    warned_repeat = False
    options = {"temperature": 0}                # deterministic: same evidence, same answer

    def record(name: str, args: dict, result: str):
        inv.steps.append(Step(name, args, result))
        if on_step:
            on_step(inv.steps[-1])

    # Triage: every investigation starts with the error summary, so run it in code
    # instead of hoping the model picks it. Anchors the model in real evidence.
    triage = run_tool("grep_errors", {})
    record("grep_errors", {}, triage)
    seen_calls.add(("grep_errors", "{}"))
    messages.append({"role": "assistant", "content": "",
                     "tool_calls": [{"function": {"name": "grep_errors", "arguments": {}}}]})
    messages.append({"role": "tool", "tool_name": "grep_errors", "content": triage})

    for _ in range(max_steps):
        reply = client.chat(model=model, messages=messages, tools=TOOL_SCHEMAS, options=options).message

        calls = [(c.function.name, dict(c.function.arguments or {})) for c in (reply.tool_calls or [])]
        if not calls:
            parsed = _parse_text_tool_call(reply.content)
            if parsed:
                calls = [parsed]

        # Stopping condition 1: no tool call means the model thinks it's done.
        if not calls:
            answer = (reply.content or "").strip()
            problem = _check_answer(answer, inv)
            if problem and len(inv.corrections) < MAX_CORRECTIONS:
                inv.corrections.append(problem)
                messages.append({"role": "assistant", "content": answer})
                messages.append({"role": "user", "content": problem})
                continue
            inv.summary = answer
            inv.stopped_because = "model finished"
            break

        messages.append({"role": "assistant", "content": reply.content or "",
                         "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in calls]})

        repeated = False
        for name, args in calls:
            key = (name, json.dumps(args, sort_keys=True))
            if key in seen_calls:
                # Stopping condition 3: repeating itself. Warn once, then force an answer.
                if warned_repeat:
                    repeated = True
                    break
                warned_repeat = True
                result = ("You already called this with the same arguments; the result has not changed. "
                          "Use a different tool, or write the summary now.")
            else:
                seen_calls.add(key)
                result = run_tool(name, args)
                record(name, args, result)
            messages.append({"role": "tool", "tool_name": name, "content": result})
        if repeated:
            inv.stopped_because = "repeated tool call"
            inv.summary = _force_summary(client, model, messages, options)
            break
    else:
        # Stopping condition 2: out of budget
        inv.stopped_because = f"step limit ({max_steps}) reached"
        inv.summary = _force_summary(client, model, messages, options)

    _structure_findings(client, model, messages, options, inv)
    inv.duration_s = round(time.time() - start, 1)
    return inv


# ------------------------------------------------------------ guardrails

def _check_answer(answer: str, inv: Investigation) -> str | None:
    """Return a correction message if the answer breaks the rules, else None.
    Don't trust model output: check it like you'd review a junior's write-up."""
    called = {s.tool for s in inv.steps}
    triage = inv.steps[0].result if inv.steps else ""
    if not answer:
        return "Your reply was empty. Write the summary: root cause in one sentence, then the key evidence."
    if not called & VERIFY_TOOLS:
        return ("Before writing the summary, verify the cause with at least one check: "
                "check_port, check_process, check_http or read_source.")
    if CODE_ERROR.search(triage) and "read_source" not in called:
        return ("The traceback shows an error in the app's code. Call read_source with the file and "
                "line from the traceback, then explain exactly what that line does wrong.")
    if "read_runbook" not in called:
        return ("Before writing the summary, call read_runbook with the key error message "
                "from the logs, so the incident is matched to the team runbook.")
    invented = [t for t in TOOLS if t in answer and t not in called]
    if invented:
        return (f"Your summary cites {', '.join(invented)}, but you never called "
                f"{'it' if len(invented) == 1 else 'them'}. Only use results you actually received: "
                "call the tool now, or remove that claim.")
    return None


# Concrete facts worth checking: error names, IPs/ports, numbers with units, HTTP codes
FACT = re.compile(r"\b[A-Z][a-zA-Z]+Error\b|\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b|\b\d+(?:ms|s)\b|\b\d{3,}\b")


def verify_evidence(text: str, steps: list[Step]) -> bool:
    """True if every concrete fact in `text` appears in some tool output."""
    corpus = "\n".join(s.result for s in steps)
    return all(f in corpus for f in FACT.findall(text))


def repair_truncated(text: str, steps: list[Step]) -> str:
    """With JSON-constrained output, a double quote inside a string ENDS the string,
    so `return {"user": ...` comes back as `return {`. An odd number of backticks
    means we were cut off: find the full line in tool output and restore it."""
    if text.count("`") % 2 == 0:
        return text
    head, frag = text.rsplit("`", 1)
    if len(frag.strip()) >= 3:
        for step in steps:
            for line in step.result.splitlines():
                code = re.sub(r"^\s*\d+:\s?", "", line).strip()   # drop read_source line numbers
                if code.startswith(frag.strip()):
                    return f"{head}`{code}`"
    return f"{head}{frag}…"


# ------------------------------------------------------ structured output

def _structure_findings(client, model, messages, options, inv: Investigation):
    """Turn the conversation into JSON with a fixed shape (Ollama structured outputs).
    The runbook section is an ENUM of real titles, so the model can only pick one that exists;
    the severity and fix are then copied from that section in code."""
    sections = runbook_sections()
    schema = {
        "type": "object",
        "properties": {
            "root_cause": {"type": "string"},
            "evidence": {"type": "array", "items": {"type": "string"}},
            "runbook_section": {"type": "string", "enum": list(sections) + ["none"]},
            "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        },
        "required": ["root_cause", "evidence", "runbook_section", "confidence"],
    }
    ask = ("Convert your findings to JSON. root_cause: one sentence. evidence: 2-4 short facts copied "
           "from the tool results above. runbook_section: the section that matches the root cause. "
           "confidence: how sure the evidence makes you. Inside strings, never use double quotes: "
           "write code in backticks with single quotes, like `return {'user': db[user_id]}`.")
    try:
        reply = client.chat(model=model, messages=messages + [{"role": "user", "content": ask}],
                            format=schema, options=options).message
        data = json.loads(reply.content)
    except (json.JSONDecodeError, TypeError):
        data = {}

    inv.root_cause = (data.get("root_cause") or inv.summary.split("\n")[0]).strip()
    items = [repair_truncated(e, inv.steps) for e in data.get("evidence", [])][:6]
    inv.evidence = [Evidence(e, verify_evidence(e, inv.steps)) for e in items]
    inv.confidence = data.get("confidence", "low")
    title = data.get("runbook_section", "none")
    if title in sections:
        inv.runbook_section = title
        inv.severity = sections[title]["severity"]
        inv.fix = sections[title]["fix"]


# ---------------------------------------------------------------- helpers

def _parse_text_tool_call(content: str):
    """Small models sometimes write a tool call as JSON text instead of using
    the tool-calling API. Recognize {"name": ..., "arguments": {...}} in the text."""
    m = re.search(r"\{.*\}", content or "", re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if isinstance(data, dict) and data.get("name") in TOOLS:
        args = data.get("arguments") or data.get("parameters") or {}
        return data["name"], args if isinstance(args, dict) else {}
    return None


def _force_summary(client, model, messages, options) -> str:
    """Ask for the summary with NO tools offered, so the model must write text."""
    messages = messages + [{"role": "user", "content":
                            "Stop investigating. Using only the tool results above, write the summary now."}]
    reply = client.chat(model=model, messages=messages, options=options).message
    return (reply.content or "").strip()
