"""A stand-in for the MySQL server: it just listens on port 3306 and accepts connections.

Running it makes the demo's evidence real: when it's up, port 3306 is OPEN and a
process named "mysqld" exists; stop it (Ctrl+C) and both checks fail, exactly
like a real database outage.

    python demo_app/mysqld.py
"""

import os
import socket

HOST = os.getenv("DB_HOST", "127.0.0.1")
PORT = int(os.getenv("DB_PORT", "3306"))

with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((HOST, PORT))
    srv.listen()
    print(f"fake mysqld listening on {HOST}:{PORT}  (Ctrl+C to simulate a database outage)", flush=True)
    try:
        while True:
            conn, _ = srv.accept()
            conn.close()          # accept and hang up: enough for a connection check
    except KeyboardInterrupt:
        pass
