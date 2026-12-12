"""Deploy LogSleuth to a Hugging Face Space (Docker), no git needed.

One-time setup:
    pip install -r requirements-dev.txt
    hf auth login          # paste a WRITE token from huggingface.co/settings/tokens

Then:
    python deploy_hf.py    # creates or updates https://huggingface.co/spaces/<you>/logsleuth

The Space needs one secret, set in its Settings -> Variables and secrets:
    GROQ_API_KEY = your key from console.groq.com/keys
"""

import fnmatch
import sys
from pathlib import Path

from huggingface_hub import CommitOperationAdd, HfApi

ROOT = Path(__file__).resolve().parent
SPACE_NAME = "logsleuth"

# Hugging Face reads Space settings from YAML at the top of README.md
FRONT_MATTER = """---
title: LogSleuth
emoji: 🔎
colorFrom: blue
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
short_description: AI agent that investigates incidents from logs
---

"""

INCLUDE_DIRS = ["agent", "demo_app", "runbooks", "tests", "web_static", "docs"]
INCLUDE_FILES = ["Dockerfile", ".dockerignore", "requirements.txt", "requirements-dev.txt",
                 "main.py", "demo.py", "web.py", "docker-compose.yml", "logs/.gitkeep"]
EXCLUDE = ["*.pyc", "*/__pycache__/*", "*.log", ".DS_Store"]


def files_to_upload() -> list[Path]:
    paths = [ROOT / f for f in INCLUDE_FILES]
    for d in INCLUDE_DIRS:
        paths += [p for p in (ROOT / d).rglob("*") if p.is_file()]
    rel = lambda p: p.relative_to(ROOT).as_posix()
    return sorted({p for p in paths if p.exists() and not any(fnmatch.fnmatch(rel(p), x) for x in EXCLUDE)})


def main() -> int:
    api = HfApi()
    try:
        user = api.whoami()["name"]
    except Exception:
        print("✗ Not logged in to Hugging Face. Run: hf auth login", file=sys.stderr)
        return 1
    repo = f"{user}/{SPACE_NAME}"
    api.create_repo(repo, repo_type="space", space_sdk="docker", exist_ok=True)

    files = files_to_upload()
    ops = [CommitOperationAdd(path_in_repo=p.relative_to(ROOT).as_posix(), path_or_fileobj=str(p)) for p in files]
    readme = FRONT_MATTER + (ROOT / "README.md").read_text()
    ops.append(CommitOperationAdd(path_in_repo="README.md", path_or_fileobj=readme.encode()))
    api.create_commit(repo, repo_type="space", operations=ops, commit_message="Deploy LogSleuth")

    print(f"✓ Uploaded {len(ops)} files to https://huggingface.co/spaces/{repo}")
    print("  Make sure the Space has the GROQ_API_KEY secret (Settings -> Variables and secrets).")
    print("  The Space builds for about 2-4 minutes, then the demo is live.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
