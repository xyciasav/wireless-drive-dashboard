import csv
import hashlib
import io
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("DASHBOARD_DATA", ROOT / "data"))
MAX_BYTES = 4 * 1024 * 1024
RADIOS = {"BLE", "WIFI", "CLASSIC"}
FIELDS = {"observation", "radio", "rssi_dbm", "age_seconds", "sample_count"}
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


def connect():
    db = sqlite3.connect(DATA / "drives.sqlite3")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def initialize():
    DATA.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as db:
        db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY,
                digest TEXT UNIQUE NOT NULL,
                filename TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                time_source TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS readings (
                snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
                radio TEXT NOT NULL,
                rssi INTEGER,
                age INTEGER NOT NULL,
                samples INTEGER NOT NULL,
                name TEXT NOT NULL,
                name_key TEXT NOT NULL,
                hint TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS readings_snapshot ON readings(snapshot_id);
            CREATE INDEX IF NOT EXISTS readings_name ON readings(name_key, radio);
        """)


def load_csv(payload):
    reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig"), newline=""), strict=True)
    if not reader.fieldnames or not FIELDS.issubset(reader.fieldnames):
        raise ValueError("Choose a Wireless Awareness CSV snapshot.")
    rows = []
    for number, row in enumerate(reader, 2):
        try:
            radio = row["radio"].strip().upper()
            age = int(row["age_seconds"])
            samples = int(row["sample_count"])
            rssi = int(row["rssi_dbm"]) if row["rssi_dbm"].strip() else None
            if radio not in RADIOS or not 0 <= age <= 2147483647 or not 0 <= samples <= 2147483647:
                raise ValueError
            if rssi is not None and not -200 <= rssi <= 200:
                raise ValueError
            name = (row.get("broadcast_name") or "").strip()
            hint = (row.get("equipment_hint") or "").strip()
            if len(name) > 4096 or len(hint) > 4096:
                raise ValueError
        except (ValueError, AttributeError, TypeError, KeyError):
            raise ValueError(f"Invalid reading on CSV record {number}.") from None
        rows.append((radio, rssi, age, samples, name, name.casefold(), hint))
    if not rows:
        raise ValueError("The CSV contains no readings.")
    return rows


def capture_time(filename):
    match = re.fullmatch(r"wireless-drive-(\d{13})\.csv", filename, re.IGNORECASE)
    if match:
        try:
            return datetime.fromtimestamp(int(match[1]) / 1000, timezone.utc).isoformat(), "filename"
        except (ValueError, OSError, OverflowError):
            pass
    return datetime.now(timezone.utc).isoformat(), "upload"


def import_snapshot(db, filename, payload):
    rows = load_csv(payload)
    captured_at, time_source = capture_time(filename)
    digest = hashlib.sha256(payload).hexdigest()
    with db:
        cursor = db.execute(
            "INSERT OR IGNORE INTO snapshots(digest, filename, captured_at, time_source) VALUES (?, ?, ?, ?)",
            (digest, filename, captured_at, time_source),
        )
        if cursor.rowcount == 0:
            existing = db.execute("SELECT id FROM snapshots WHERE digest = ?", (digest,)).fetchone()
            return {"id": existing["id"], "duplicate": True}
        snapshot_id = cursor.lastrowid
        db.executemany("INSERT INTO readings VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       ((snapshot_id, *row) for row in rows))
    return {"id": snapshot_id, "duplicate": False}


class DashboardHandler(BaseHTTPRequestHandler):
    def send_data(self, status, content_type, data):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, status, value):
        self.send_data(status, "application/json", json.dumps(value).encode())

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in ASSETS:
            filename, mime = ASSETS[url.path]
            self.send_data(200, mime, (ROOT / "static" / filename).read_bytes())
            return
        with closing(connect()) as db:
            if url.path == "/api/snapshots":
                rows = db.execute("""
                    SELECT s.id, s.filename, s.captured_at, s.time_source, COUNT(*) AS total,
                           SUM(r.radio = 'WIFI') AS wifi, SUM(r.radio = 'BLE') AS ble,
                           SUM(r.radio = 'CLASSIC') AS classic, SUM(r.hint <> '') AS hints
                    FROM snapshots s JOIN readings r ON r.snapshot_id = s.id
                    GROUP BY s.id ORDER BY s.captured_at DESC, s.id DESC
                """)
            elif re.fullmatch(r"/api/snapshots/\d{1,15}", url.path):
                rows = db.execute("""
                    SELECT radio, rssi, age, samples, name, hint
                    FROM readings WHERE snapshot_id = ?
                    ORDER BY rssi IS NULL, rssi DESC
                """, (int(url.path.rsplit("/", 1)[1]),))
            elif url.path == "/api/names":
                query = parse_qs(url.query).get("q", [""])[0].casefold()[:150]
                rows = db.execute("""
                    SELECT MIN(r.name) AS name, r.radio, COUNT(DISTINCT r.snapshot_id) AS snapshots,
                           COUNT(*) AS rows, MAX(r.rssi) AS strongest, MAX(s.captured_at) AS latest_snapshot
                    FROM readings r JOIN snapshots s ON r.snapshot_id = s.id
                    WHERE r.name_key <> '' AND instr(r.name_key, ?) > 0
                    GROUP BY r.name_key, r.radio
                    ORDER BY snapshots DESC, latest_snapshot DESC, name LIMIT 100
                """, (query,))
            elif url.path == "/api/name-history":
                params = parse_qs(url.query)
                name = params.get("name", [""])[0].casefold()
                radio = params.get("radio", [""])[0]
                rows = db.execute("""
                    SELECT s.id, s.captured_at, COUNT(*) AS rows, MAX(r.rssi) AS strongest
                    FROM readings r JOIN snapshots s ON s.id = r.snapshot_id
                    WHERE r.name_key = ? AND r.radio = ?
                    GROUP BY s.id ORDER BY s.captured_at DESC, s.id DESC LIMIT 60
                """, (name, radio))
            else:
                self.send_json(404, {"error": "Page not found."})
                return
            self.send_json(200, [dict(row) for row in rows])

    def do_POST(self):
        if urlsplit(self.path).path != "/api/snapshots":
            self.send_json(404, {"error": "Page not found."})
            return
        if self.headers.get_content_type() != "text/csv":
            self.send_json(415, {"error": "Send a CSV file."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BYTES:
                self.send_json(413, {"error": "Choose a CSV smaller than 4 MB."})
                return
            filename = self.headers.get("X-Filename", "snapshot.csv").replace("\\", "/").rsplit("/", 1)[-1][:180]
            payload = self.rfile.read(length)
            if len(payload) != length:
                raise ValueError("Upload is incomplete.")
            with closing(connect()) as db:
                result = import_snapshot(db, filename or "snapshot.csv", payload)
        except (ValueError, csv.Error) as error:
            self.send_json(400, {"error": str(error)})
            return
        self.send_json(200 if result["duplicate"] else 201, result)


if __name__ == "__main__":
    initialize()
    address = os.environ.get("DASHBOARD_BIND", "127.0.0.1")
    port = int(os.environ.get("DASHBOARD_PORT", "8080"))
    print(f"Wireless dashboard on {address}:{port}", flush=True)
    with ThreadingHTTPServer((address, port), DashboardHandler) as server:
        server.serve_forever()
