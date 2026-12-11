import logging
import os
import socket
import time
from fastapi import FastAPI, HTTPException

# Write logs to a file in a standard format: time, level, source, message
os.makedirs("logs", exist_ok=True)
logging.basicConfig(
    filename="logs/app.log",
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
log = logging.getLogger("demo_app")

# Which failure to simulate: none | slow | bug
# (For a database outage, stop demo_app/mysqld.py: that failure is real, not simulated.)
FAULT = os.getenv("FAULT", "none")
DB_HOST = os.getenv("DB_HOST", "127.0.0.1")
DB_PORT = int(os.getenv("DB_PORT", "3306"))

app = FastAPI()
USERS = {1: "asha", 2: "rahul"}   # pretend table contents


def get_db_connection():
    # A real TCP connection to the (fake) database on every request
    try:
        socket.create_connection((DB_HOST, DB_PORT), timeout=1).close()
    except ConnectionRefusedError:
        raise ConnectionError(f"could not connect to MySQL at {DB_HOST}:{DB_PORT} (Connection refused)")
    except OSError as e:
        raise ConnectionError(f"could not connect to MySQL at {DB_HOST}:{DB_PORT} ({e})")
    return USERS


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/users/{user_id}")
def get_user(user_id: int):
    log.info(f"GET /users/{user_id}")
    try:
        db = get_db_connection()
        if FAULT == "slow":
            time.sleep(3)
            log.warning("slow query: users lookup took 3000ms (threshold 500ms)")
        if FAULT == "bug":
            return {"user": db[user_id]["name"]}
        return {"user": db[user_id]}
    except KeyError:
        log.warning(f"user {user_id} not found")
        raise HTTPException(status_code=404, detail="user not found")
    except Exception as e:
        log.exception(f"request failed for user {user_id}: {e}")   # also writes the traceback
        raise HTTPException(status_code=500, detail="internal error")
