# Incident report: Application code error (TypeError / KeyError / AttributeError)

| | |
|---|---|
| **Severity** | HIGH: if the endpoint is critical |
| **Confidence** | high |
| **Reported** | 2026-12-12T02:20:53 |
| **Question** | Users are reporting errors from the users API. Investigate and find the root cause. |
| **Investigated by** | LogSleuth · `qwen2.5:7b` · 4 tool calls · 104.5s |

## Root cause
The `get_user` function incorrectly attempts to index a string with a string, raising a `TypeError`.

## Evidence
- ✅ The most recent traceback points to `demo_app/app.py:51` where `return {'user': db[user_id]['name']}` is executed.
- ✅ The `get_db_connection` function returns a dictionary `USERS` with integer keys, but the code mistakenly treats the result as if it were a more complex structure that supports string indexing.
- ✅ The error message matches the runbook section on `TypeError` and `string indices must be integers, not 'str'`.

_✅ = every concrete fact (error names, IPs, ports, timings) appears in tool output. ⚠️ = contains a fact no tool returned: check it by hand._

## Recommended fix
From the runbook section **Application code error (TypeError / KeyError / AttributeError)** (copied verbatim, not model-written):

> Roll back the last deploy, then fix the line and add a test that reproduces it.

## Investigation timeline

| # | Tool call | Result |
|---|---|---|
| 1 | `grep_errors()` | Lines per level: INFO=6, ERROR=5, WARNING=1 |
| 2 | `read_source(line=51, path='demo_app/app.py')` | 1: import logging |
| 3 | `check_http(path='/users/1')` | GET http://127.0.0.1:8000/users/1 -> 500 in 33ms; body: {"detail":"internal error"} |
| 4 | `read_runbook(query="TypeError: string indices must be integers, not 'str'")` | ## Application code error (TypeError / KeyError / AttributeError) |

## Agent's summary

Summary:
The root cause of the issue is a code error in the `get_user` function where a `TypeError` is raised because the `db` variable is treated as a dictionary when it should be a simple integer key-value mapping. Specifically, the line `return {"user": db[user_id]["name"]}` attempts to index a string with a string, which is invalid.

Key evidence:
- The most recent traceback points to `demo_app/app.py:51`, where `db[user_id]["name"]` is executed, raising a `TypeError: string indices must be integers, not 'str'`.
- The `get_db_connection` function returns a dictionary `USERS` with integer keys, but the code mistakenly treats the result as if it were a more complex structure that supports string indexing.

## Guardrail corrections

- Before writing the summary, call read_runbook with the key error message from the logs, so the incident is matched to the team runbook.

_Stopped because: model finished._
