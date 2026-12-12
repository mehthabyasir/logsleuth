"""LogSleuth CLI.

Usage:
    python main.py                                   # default question
    python main.py "why is the users endpoint slow?"
    python main.py --model qwen2.5:3b --max-steps 10 -v

Exit codes: 0 = report written, 1 = environment problem (Ollama, model, log file), 130 = interrupted.
"""

import argparse
import os
import sys

import httpx
import ollama

from agent.agent import DEFAULT_MODEL, Step, investigate
from agent.llm import LLMError, provider
from agent.report import render_markdown, save
from agent.tools import LOG_PATH

DEFAULT_QUESTION = "Users are reporting errors from the users API. Investigate and find the root cause."
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")


def preflight(model: str) -> str | None:
    """Check everything the agent needs BEFORE starting. Returns an error message or None.
    Failing fast with a clear message beats a stack trace halfway through."""
    if not LOG_PATH.exists():
        return f"Log file not found: {LOG_PATH}\n  Start the demo app first, or set LOGSLEUTH_LOG to your log file."
    if provider() == "groq":
        return None if os.getenv("GROQ_API_KEY") else "GROQ_API_KEY is not set. Get a free key at console.groq.com/keys."
    if provider() != "ollama":
        return None
    try:
        installed = {m.model for m in ollama.Client(timeout=5).list().models}
    except (ConnectionError, httpx.HTTPError):
        return (f"Can't reach Ollama at {OLLAMA_HOST}.\n"
                "  Start it: open the Ollama app, or run `ollama serve`.")
    if model not in installed and f"{model}:latest" not in installed:
        return (f"Model {model!r} is not installed. Installed: {', '.join(sorted(installed)) or 'none'}\n"
                f"  Install it: ollama pull {model}")
    return None


def main() -> int:
    p = argparse.ArgumentParser(description="LogSleuth: an AI agent that investigates incidents from logs.")
    p.add_argument("question", nargs="?", default=DEFAULT_QUESTION)
    p.add_argument("--model", default=DEFAULT_MODEL, help=f"model name (default {DEFAULT_MODEL})")
    p.add_argument("--max-steps", type=int, default=8, help="maximum model turns before forcing an answer")
    p.add_argument("--no-save", action="store_true", help="print the report without saving it")
    p.add_argument("-v", "--verbose", action="store_true", help="print full tool output")
    a = p.parse_args()

    problem = preflight(a.model)
    if problem:
        print(f"✗ {problem}", file=sys.stderr)
        return 1

    print(f"🔎 LogSleuth  provider={provider()}  model={a.model}\nQuestion: {a.question}\n")

    def show(step: Step):
        args = ", ".join(f"{k}={v!r}" for k, v in step.args.items())
        print(f"→ {step.tool}({args})")
        text = step.result if a.verbose else step.result.splitlines()[0][:150]
        print("  " + text.replace("\n", "\n  ") + "\n", flush=True)

    try:
        inv = investigate(a.question, model=a.model, max_steps=a.max_steps, on_step=show)
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
    except LLMError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1
    except ollama.ResponseError as e:
        print(f"✗ Ollama error: {e.error}", file=sys.stderr)
        return 1
    except (ConnectionError, httpx.HTTPError) as e:
        print(f"✗ Lost connection to Ollama: {e}", file=sys.stderr)
        return 1

    report = render_markdown(inv)
    print("═" * 70)
    print(report)
    if not a.no_save:
        try:
            path = save(inv)
            print(f"📄 Saved {path.relative_to(path.parent.parent)} (+ .json)")
        except OSError as e:          # e.g. a read-only or root-owned reports/ volume
            print(f"⚠️  Couldn't save the report ({e}); it's printed above.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
