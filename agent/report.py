"""Render an Investigation as a Markdown incident report and save it."""

import json
from dataclasses import asdict
from pathlib import Path

from agent.agent import Investigation

ROOT = Path(__file__).resolve().parent.parent
REPORTS_DIR = ROOT / "reports"


def _first_line(text: str, width: int = 110) -> str:
    line = text.strip().splitlines()[0] if text.strip() else ""
    return line if len(line) <= width else line[: width - 1] + "…"


def render_markdown(inv: Investigation) -> str:
    # "high (full outage of user lookups)." -> "HIGH: full outage of user lookups"
    level, _, detail = inv.severity.partition(" ")
    detail = detail.strip(" .()")
    sev = (level.rstrip(".").upper() or "UNKNOWN") + (f": {detail}" if detail else "")
    lines = [
        f"# Incident report: {inv.runbook_section or 'unclassified incident'}",
        "",
        f"| | |",
        f"|---|---|",
        f"| **Severity** | {sev if inv.severity else 'UNKNOWN (no runbook match)'} |",
        f"| **Confidence** | {inv.confidence} |",
        f"| **Reported** | {inv.started_at} |",
        f"| **Question** | {inv.question} |",
        f"| **Investigated by** | LogSleuth · `{inv.model}` · {len(inv.steps)} tool calls · {inv.duration_s}s |",
        "",
        "## Root cause",
        inv.root_cause or "_Not determined._",
        "",
        "## Evidence",
    ]
    if inv.evidence:
        for e in inv.evidence:
            mark = "✅" if e.verified else "⚠️ unverified"
            lines.append(f"- {mark} {e.text}")
        lines.append("")
        lines.append("_✅ = every concrete fact (error names, IPs, ports, timings) appears in tool output. "
                     "⚠️ = contains a fact no tool returned: check it by hand._")
    else:
        lines.append("_No evidence extracted._")

    lines += ["", "## Recommended fix"]
    if inv.fix:
        lines.append(f"From the runbook section **{inv.runbook_section}** (copied verbatim, not model-written):")
        lines.append("")
        lines.append(f"> {inv.fix[:1].upper() + inv.fix[1:]}")
    else:
        lines.append("_No matching runbook section. Escalate to the service owner._")

    lines += ["", "## Investigation timeline", "", "| # | Tool call | Result |", "|---|---|---|"]
    for i, s in enumerate(inv.steps, 1):
        args = ", ".join(f"{k}={v!r}" for k, v in s.args.items())
        result = _first_line(s.result).replace("|", "\\|")
        lines.append(f"| {i} | `{s.tool}({args})` | {result} |")

    lines += ["", "## Agent's summary", "", inv.summary or "_none_", ""]
    if inv.corrections:
        lines += ["## Guardrail corrections", ""]
        lines += [f"- {c}" for c in inv.corrections]
        lines.append("")
    lines.append(f"_Stopped because: {inv.stopped_because}._")
    return "\n".join(lines) + "\n"


def save(inv: Investigation, directory: Path = REPORTS_DIR) -> Path:
    """Write report-<timestamp>.md plus a .json copy (for tooling)."""
    directory.mkdir(parents=True, exist_ok=True)
    stamp = inv.started_at.replace(":", "").replace("-", "")
    md = directory / f"incident-{stamp}.md"
    md.write_text(render_markdown(inv))
    md.with_suffix(".json").write_text(json.dumps(asdict(inv), indent=2))
    return md
