from __future__ import annotations

import sqlite3
import sys
import time

path = sys.argv[1]
duration = float(sys.argv[2]) if len(sys.argv) > 2 else 2.0
connection = sqlite3.connect(path, timeout=5.0)
try:
    connection.execute("BEGIN IMMEDIATE")
    print("LOCKED", flush=True)
    time.sleep(duration)
    connection.rollback()
    print("RELEASED", flush=True)
finally:
    connection.close()
