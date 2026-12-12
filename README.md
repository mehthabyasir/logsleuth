# 🔎 LogSleuth

**An AI agent that investigates production incidents the way an on-call engineer would.**
It reads the logs, checks ports and processes, reads the failing code, looks up the team runbook, and writes an incident report. It runs on a local LLM, and every action goes through safe, read-only tools.

```
$ python demo.py db
• fake MySQL NOT started (simulated outage)
• app started on :8000
• sent traffic, status codes: [500, 500, 500, 500, 500, 500]

→ grep_errors()                    Lines per level: INFO=6, ERROR=6
→ check_port(port=3306)            port 3306 on 127.0.0.1: REFUSED (nothing is listening)
→ check_process(name='mysqld')     no running process matches 'mysqld'
→ read_runbook(query='ConnectionError MySQL')   ## Database connection refused

# Incident report: Database connection refused
Severity: HIGH: full outage of user lookups   ·   Confidence: high
Root cause: The MySQL database process is down, preventing connections on port 3306.
Evidence:  ✅ port 3306 on 127.0.0.1: REFUSED   ✅ no running process matches 'mysqld'
Fix (from runbook): Start the database again with `python demo_app/mysqld.py` ...
```

👉 Full example: [docs/sample-report.md](docs/sample-report.md)

**Web demo:** `uvicorn web:app --port 7860`, then pick a scenario and watch the agent's steps stream in live, followed by the report. It's deployed as a Hugging Face Space running on Groq's free API (see [Deploy](#deploy-a-public-demo)).

---

## How it works

```mermaid
flowchart LR
    Q[Incident question] --> T[Triage in code:<br/>grep_errors]
    T --> L{LLM<br/>qwen2.5:7b}
    L -- tool call --> R[run_tool:<br/>validate + execute]
    R -- result --> L
    L -- "done" --> G{Guardrails}
    G -- "missing check /<br/>invented evidence" --> L
    G -- pass --> S[Structured output<br/>JSON schema]
    S --> V[Code: verify evidence,<br/>copy fix + severity<br/>from runbook]
    V --> P[📄 Incident report<br/>Markdown + JSON]
```

**The LLM makes the judgment calls; code handles anything that must always happen or must be exact.**

| The model decides | Code guarantees |
|---|---|
| Which tool to call next | Triage always runs first |
| What the root cause is | Guardrails before any answer is accepted |
| Which evidence matters | Each evidence line is checked against real tool output (✅ / ⚠️) |
| Which runbook section matches (from an enum of real titles) | Severity and fix are copied **verbatim** from that section |

### Tools (read-only, sandboxed)
| Tool | Like running | Safety |
|---|---|---|
| `tail_logs` | `tail -n 50 app.log` | output capped |
| `grep_errors` | `grep -i error` + counting | summary: levels, top problems, latest traceback |
| `check_port` | `nc -z 127.0.0.1 3306` | localhost only |
| `check_process` | `ps aux \| grep mysqld` | no shell, allowlisted names |
| `check_http` | `curl -w %{time_total}` | local app only |
| `read_source` | `cat -n app.py` | `demo_app/*.py` only, no `../` |
| `read_runbook` | searching the team wiki | keyword-weighted section match |

### Guardrails
The loop rejects a final answer, and sends back a specific correction (at most 3), if:
- no verification check was run (port, process, HTTP or source)
- the traceback shows a code error (`TypeError`, `KeyError`, …) but the code wasn't read
- the runbook wasn't consulted
- the answer cites a tool that was never called (hallucinated evidence)

It always stops: when the model finishes, after a step budget, or when it repeats the same call.

---

## Quick start

### Option A: local (fastest on a Mac, since Ollama uses the GPU)
```bash
# 1. Install Ollama from https://ollama.com, then:
ollama pull qwen2.5:7b

# 2. Set up Python 3.11+
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 3. Run the demo
python demo.py all        # or: db | slow | bug
```

### Option B: Docker
```bash
docker compose up --build
```
This starts Ollama, pulls the model (about 4.7 GB the first time), and runs all three scenarios. Reports are saved to `./reports/`.

On a Mac, Docker can't use the GPU. Run the Ollama app natively instead and point the container at it:
```bash
OLLAMA_URL=http://host.docker.internal:11434 docker compose run --rm --no-deps logsleuth
```

### Option C: no GPU at all (Groq's free API)
```bash
export GROQ_API_KEY=...            # free key from console.groq.com/keys
python demo.py bug                 # uses openai/gpt-oss-120b on Groq
uvicorn web:app --port 7860        # or the web demo
```

### Use it directly
```bash
python main.py "Why is the users API slow?"
python main.py --model qwen2.5:3b --max-steps 10 -v
```
| Env var | Default | Purpose |
|---|---|---|
| `LOGSLEUTH_PROVIDER` | `groq` if `GROQ_API_KEY` is set, else `ollama` | `ollama`, `groq` or `openai` (any OpenAI-compatible API) |
| `LOGSLEUTH_MODEL` | `qwen2.5:7b` (Ollama) / `openai/gpt-oss-120b` (Groq) | model name |
| `GROQ_API_KEY` | none | Groq key, for the cloud model |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | where Ollama runs |
| `LOGSLEUTH_LOG` | `logs/app.log` | log file to investigate |
| `LOGSLEUTH_APP_URL` | `http://127.0.0.1:8000` | app for `check_http` |
| `LOGSLEUTH_RUNBOOK` | `runbooks/runbook.md` | runbook to search |

---

## Deploy a public demo

The Docker image's default command is the web demo on port 7860, so it runs on Hugging Face Spaces as is:
```bash
pip install -r requirements-dev.txt
hf auth login                      # a WRITE token from huggingface.co/settings/tokens
python deploy_hf.py                # creates/updates the Space <you>/logsleuth
```
Then add `GROQ_API_KEY` as a secret in the Space's settings. To protect the free API quota, the web demo only runs the three fixed scenarios, one at a time, caches each result for 15 minutes, and caps live runs at 12 a day (`LOGSLEUTH_CACHE_SECONDS`, `LOGSLEUTH_MAX_RUNS_PER_DAY`).

The model backend is an adapter ([agent/llm.py](agent/llm.py)): the agent loop is identical for local Ollama and any OpenAI-compatible API.

---

## The demo scenarios

The demo service ([demo_app/app.py](demo_app/app.py)) is a small FastAPI app with three switchable failure modes, one for each classic incident type:

| Scenario | Incident type | How it's caused | What the agent finds |
|---|---|---|---|
| `db` | Dependency down | fake MySQL ([demo_app/mysqld.py](demo_app/mysqld.py)) is **really** not running | port 3306 refused, no `mysqld` process → HIGH |
| `slow` | Performance | `FAULT=slow` adds 3 s per query | 200s in ~3000 ms, slow-query warnings → MEDIUM |
| `bug` | Code bug | `FAULT=bug` triggers a `TypeError` | the exact failing line in `app.py` → HIGH |

Results with `qwen2.5:7b` on an M3 MacBook (16 GB): **3/3 correct root causes**, 30 to 75 s per investigation, at most one guardrail correction each.

---

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -v
```
These 39 tests run in under a second **without an LLM**. A scripted `FakeClient` replays model replies, so the tests cover the logic: stopping conditions, every guardrail, evidence verification, report rendering, tool sandboxing (path traversal, command injection, remote hosts) and runbook matching. CI runs them on every push, both directly and inside the Docker image.

---

## Project structure
```
logsleuth/
├── demo_app/
│   ├── app.py          # FastAPI service with switchable faults
│   ├── mysqld.py       # stand-in database listening on :3306
│   └── traffic.py      # sends fake user requests
├── agent/
│   ├── tools.py        # 7 read-only tools + JSON schemas + dispatcher
│   ├── agent.py        # the agent loop, guardrails, structured output
│   └── report.py       # Markdown/JSON incident report
├── runbooks/runbook.md # known incidents: symptoms, checks, fix, severity
├── tests/              # 39 tests, no LLM needed
├── agent/llm.py        # model backends: Ollama or OpenAI-compatible (Groq)
├── web.py, web_static/ # web demo with live streaming (Server-Sent Events)
├── deploy_hf.py        # one-command deploy to Hugging Face Spaces
├── main.py             # CLI
├── demo.py             # one-command end-to-end demo
├── Dockerfile, docker-compose.yml
└── .github/workflows/ci.yml
```

## Design decisions
- **Local LLM (Ollama).** Free and private; logs often contain sensitive data. The model is a single setting.
- **7B over 3B.** Measured: 3B invented evidence and fixes, while 7B stayed grounded and needed fewer correction rounds.
- **Read-only tools.** The agent diagnoses and a human applies the fix. Logs are untrusted input (prompt injection), so the worst case should be a wrong report, never a changed system.
- **Fix text never comes from the model.** It's copied from the runbook, so commands are always the team's real procedure.
- **Errors are data.** Tools return error strings instead of raising, so the agent can adapt instead of crashing.

## Limitations and next steps
- Evidence checking verifies concrete facts (error names, ports, timings), not interpretations.
- Runbook search is keyword-based; embeddings would handle paraphrased symptoms better.
- Next: an evaluation suite (N runs per scenario, accuracy score), more incident types, Slack delivery of reports, and an optional hosted-model backend.
