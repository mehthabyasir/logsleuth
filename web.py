"""LogSleuth web demo: pick a fault, watch the agent investigate live, read the report.

    uvicorn web:app --port 7860        # then open http://127.0.0.1:7860

Public-demo safeguards (the LLM API is a free tier with a small quota):
- Only the three fixed scenarios can be run: no free-text questions, so no prompt abuse.
- One investigation at a time (the scenarios share ports 8000/3306).
- Results are cached per scenario for LOGSLEUTH_CACHE_SECONDS (default 15 min).
- At most LOGSLEUTH_MAX_RUNS_PER_DAY live runs per day (default 12); after that, cached results.
"""

import json
import os
import queue
import threading
import time
from dataclasses import asdict
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse

from agent.agent import DEFAULT_MODEL, investigate
from agent.llm import LLMError, make_client, provider
from agent.report import render_markdown
from demo import SCENARIOS, ScenarioError, scenario_env

CACHE_SECONDS = int(os.getenv("LOGSLEUTH_CACHE_SECONDS", "900"))
MAX_RUNS_PER_DAY = int(os.getenv("LOGSLEUTH_MAX_RUNS_PER_DAY", "12"))

app = FastAPI(title="LogSleuth")
RUN_LOCK = threading.Lock()
CACHE: dict[str, tuple[float, list[dict]]] = {}     # scenario -> (finished_at, events)
RUNS = {"day": date.today(), "count": 0}
PAGE = (Path(__file__).parent / "web_static" / "index.html").read_text()


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event)}\n\n"


def _run(name: str, out: "queue.Queue[dict | None]"):
    """Run one scenario in a background thread, pushing events onto `out`."""
    events: list[dict] = []

    def emit(e: dict):
        events.append(e)
        out.put(e)

    ok = False
    try:
        emit({"type": "status", "text": f"Setting up scenario '{name}'…"})
        with scenario_env(name, say=lambda m: emit({"type": "status", "text": m})):
            emit({"type": "status", "text": f"Agent started ({provider()} · {DEFAULT_MODEL})"})
            client = make_client(on_status=lambda m: emit({"type": "status", "text": m}))
            inv = investigate(
                SCENARIOS[name]["question"], client=client,
                on_step=lambda s: emit({"type": "step", "tool": s.tool, "args": s.args,
                                        "result": s.result[:1500]}),
            )
        emit({"type": "report", "markdown": render_markdown(inv),
              "summary": {k: v for k, v in asdict(inv).items() if k not in ("steps", "summary")}})
        ok = True
    except (ScenarioError, LLMError) as e:
        emit({"type": "error", "text": str(e)})
    except Exception as e:                      # never leave the browser hanging
        emit({"type": "error", "text": f"Unexpected error: {type(e).__name__}: {e}"})
    finally:
        if ok:
            CACHE[name] = (time.time(), events)
        out.put(None)
        RUN_LOCK.release()


def _replay(name: str, age: float, reason: str):
    yield _sse({"type": "cached", "text": f"{reason} Showing the run from {age / 60:.0f} min ago."})
    for e in CACHE[name][1]:
        yield _sse(e)
        time.sleep(0.15)                        # replay at a readable pace
    yield _sse({"type": "done"})


@app.get("/", response_class=HTMLResponse)
def index():
    return PAGE


@app.get("/health")
def health():
    return {"status": "ok", "provider": provider(), "model": DEFAULT_MODEL}


@app.get("/api/run/{name}")
def run(name: str):
    if name not in SCENARIOS:
        raise HTTPException(404, "unknown scenario")

    def stream():
        if RUNS["day"] != date.today():
            RUNS.update(day=date.today(), count=0)
        cached = CACHE.get(name)
        age = time.time() - cached[0] if cached else None
        if cached and age < CACHE_SECONDS:
            yield from _replay(name, age, "This scenario ran recently, so the free API quota is being saved.")
            return
        if RUNS["count"] >= MAX_RUNS_PER_DAY:
            if cached:
                yield from _replay(name, age, "Today's live-run limit for this free demo is used up.")
            else:
                yield _sse({"type": "error", "text": "Today's live-run limit for this free demo is used up. Try again tomorrow."})
            return
        if not RUN_LOCK.acquire(blocking=False):
            yield _sse({"type": "error", "text": "Another investigation is running right now. Try again in a minute."})
            return
        RUNS["count"] += 1
        q: "queue.Queue[dict | None]" = queue.Queue()
        threading.Thread(target=_run, args=(name, q), daemon=True).start()
        while True:
            try:
                e = q.get(timeout=15)
            except queue.Empty:
                yield ": keepalive\n\n"          # keeps proxies from closing a quiet stream
                continue
            if e is None:
                break
            yield _sse(e)
        yield _sse({"type": "done"})

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
