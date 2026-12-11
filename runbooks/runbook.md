# demo_app runbook

Known incidents and how to handle them. Each section starts with `## ` and lists
the keywords that identify it, so the agent's `read_runbook` tool can find it.

## Database connection refused
Keywords: ConnectionError, connection refused, MySQL, 3306, database, db
Symptoms: every /users request returns 500; log shows `ConnectionError: could not connect to MySQL at 127.0.0.1:3306 (Connection refused)`. Requests for missing users also return 500, because the DB fails before the lookup.
Likely cause: the database process is down, or nothing is listening on port 3306.
Checks:
1. `check_port(3306)`: "refused" confirms nothing is listening.
2. `check_process("mysqld")`: is the database process running?
Fix: start the database again with `python demo_app/mysqld.py` (this demo's database). In production: `brew services restart mysql` (macOS) or `sudo systemctl restart mysql` (Linux). If it keeps dying, check its own error log and disk space.
Severity: high (full outage of user lookups).

## Slow queries / high latency
Keywords: slow query, latency, timeout, threshold, 3000ms, slow
Symptoms: requests succeed (200) but take seconds; log shows `WARNING slow query: users lookup took 3000ms (threshold 500ms)`.
Likely cause: a missing database index, lock contention, or an overloaded database host.
Checks:
1. `check_http("/health")`: is the app itself fast? If yes, the slowness is in the DB call.
2. Count slow-query warnings with `grep_errors("slow query")` to see how widespread it is.
Fix: find the slow query, add an index or optimize it; scale the DB if it's overloaded. Short term, raise client timeouts.
Severity: medium (degraded, not down).

## Application code error (TypeError / KeyError / AttributeError)
Keywords: TypeError, AttributeError, string indices, bug, traceback, exception
Symptoms: 500s on one endpoint; traceback ends in a Python error that points at a line in `demo_app/app.py`.
Likely cause: a bug introduced by a recent deploy (wrong data type, missing field).
Checks:
1. Read the last traceback bottom-up with `grep_errors()`: the last line is the error, the line above is the code location.
2. Compare with the most recent deploy or config change.
Fix: roll back the last deploy, then fix the line and add a test that reproduces it.
Severity: high if the endpoint is critical.

## Application not responding
Keywords: app down, port 8000, uvicorn, not listening, health check failed
Symptoms: `check_http("/health")` fails; clients get connection errors.
Likely cause: the uvicorn process crashed or was never started.
Checks:
1. `check_port(8000)`: "refused" means nothing is listening.
2. `check_process("uvicorn")`: is the process alive?
Fix: restart the service (`uvicorn demo_app.app:app --port 8000`); check the log tail for the crash reason.
Severity: critical (full outage).

## Spike in 404 Not Found
Keywords: 404, not found, user not found
Symptoms: many `WARNING user N not found` lines but no errors.
Likely cause: clients requesting IDs that don't exist (bad links, scraping, a client bug). Not a server fault.
Fix: usually none on the server; identify the caller and fix the client.
Severity: low.
