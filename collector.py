"""Stationary collection using the dashboard data volume."""
import json
import os
import signal
import sqlite3
import ssl
import threading
import time
from contextlib import closing

from cryptography.fernet import InvalidToken

import sensors
import server

STOP = threading.Event()
KEEP_PER_SENSOR = sensors.preview_limit()


def collect(db, row, config):
    sensor_id = row["id"]
    claim = sensors.lease(db, config)
    cooldown = 30
    try:
        with db:
            current = sensors.get(db, sensor_id)
            job = db.execute("SELECT * FROM sensor_jobs WHERE sensor_id=?", (sensor_id,)).fetchone()
            if (current["settings"] != row["settings"] or not job
                    or not (job["requested"] or config["automatic"] and job["next_at"] <= time.time())):
                cooldown = 0
                return
            db.execute("UPDATE sensor_jobs SET status='Scanning', next_at=? WHERE sensor_id=?",
                       (time.time() + config["interval"], sensor_id))
        if config["protocol"] != "api-ssl":
            raise sensors.SensorError("Collection requires verified API-SSL.")
        password = sensors.cipher().decrypt(current["secret"]).decode()
        started = time.time()
        report = sensors.diagnose(config, password, "scan", None)
        ended = time.time()
        scan = report.get("checks", {}).get("scan", {})
        if report.get("error") or scan.get("terminal") != "!done" or scan.get("error"):
            raise sensors.SensorError(report.get("error") or "Scan did not complete.")
        cooldown = 0
        capture = sensors.scan_capture(sensor_id, config, report, started, ended, "scheduled-collector")
        readings = capture["readings"]
        with db:
            result = db.execute("UPDATE sensors SET status=? WHERE id=?",
                                (json.dumps({**report, "checks": {key: value for key, value in report["checks"].items()
                                                                  if key != "scan"}}), sensor_id))
            if result.rowcount:
                sensors.store_capture(db, capture, ended, pending=bool(readings and config["archive"]))
        status = f"Last scan returned {len(readings)} unique observations"
    except InvalidToken:
        status = "Cannot decrypt sensor credential"
    except ssl.SSLError:
        status = "API-SSL certificate or TLS verification failed"
    except (OSError, EOFError):
        status = "Receiver connection failed or timed out"
    except sensors.SensorError as error:
        status = str(error)
    finally:
        sensors.release(db, claim, cooldown)
    with db:
        # A pause or new request made while scanning supersedes this status.
        db.execute("UPDATE sensor_jobs SET requested=0, status=? WHERE sensor_id=? AND status='Scanning'",
                   (status, sensor_id))


def tick(db):
    pending = db.execute("SELECT id, payload FROM sensor_captures WHERE pending=1 ORDER BY captured LIMIT 10").fetchall()
    for row in pending:
        capture = json.loads(row["payload"])
        snapshot = server.archive_sensor_capture(capture) if capture["readings"] else None
        with db:
            db.execute("UPDATE sensor_captures SET pending=0, snapshot_id=? WHERE id=?", (snapshot, row["id"]))
    for row in db.execute("""SELECT sensors.*, coalesce(sensor_jobs.requested,0) AS requested,
                   coalesce(sensor_jobs.next_at,0) AS next_at FROM sensors LEFT JOIN sensor_jobs
                   ON sensors.id=sensor_jobs.sensor_id""").fetchall():
        if STOP.is_set():
            break
        config = json.loads(row["settings"])
        if row["next_at"] <= time.time() and (row["requested"] or config["automatic"]):
            with db:
                db.execute("INSERT OR IGNORE INTO sensor_jobs(sensor_id) VALUES (?)", (row["id"],))
                pending_count = db.execute("SELECT COUNT(*) FROM sensor_captures WHERE sensor_id=? AND pending=1",
                                           (row["id"],)).fetchone()[0]
                if pending_count >= KEEP_PER_SENSOR:
                    db.execute("UPDATE sensor_jobs SET status='Archive queue full; waiting for storage' WHERE sensor_id=?",
                               (row["id"],))
                    continue
            try:
                collect(db, row, config)
            except sensors.SensorError:
                continue


def main():
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    if os.environ.get("SENSOR_COLLECTOR_ENABLED") != "1":
        print("Sensor collector disabled", flush=True)
        while not STOP.wait(10):
            pass
        return
    print("Sensor collector ready", flush=True)
    while not STOP.is_set():
        try:
            if (server.DATA / "drives.sqlite3").exists():
                with closing(sensors.connect(server.DATA)) as db:
                    tick(db)
        except (sqlite3.Error, OSError):
            print("Sensor storage temporarily unavailable; retrying", flush=True)
        STOP.wait(3)


if __name__ == "__main__":
    main()
