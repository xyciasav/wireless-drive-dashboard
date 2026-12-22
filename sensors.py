"""Phase 1 sensor configuration and bounded RouterOS bench diagnostics."""
import ipaddress
import hashlib
import json
import os
import re
import socket
import sqlite3
import ssl
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken

PORTS = {"api": 8728, "api-ssl": 8729}
LOCK = threading.Lock()
LAST_START = 0.0
NEXT_START = 0.0
MAX_ROWS = 500
FIELDS = {
    "identity": {"name"},
    "resource": {"board-name", "version", "uptime", "free-hdd-space", "free-memory", "cpu-load"},
    "firmware": {"model", "current-firmware"},
    "interfaces": {".id", "name", "disabled", "running"},
    "scan": {"address", "ssid", "channel", "frequency", "channel-width", "sig", "nf", "snr",
             "signal-strength", "noise-floor", "signal-to-noise", "flags"},
    "file": {"name", "size", "type"},
}


class SensorError(ValueError):
    pass


def connect(data):
    db = sqlite3.connect(data / "sensors.sqlite3")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS sensors (
        id TEXT PRIMARY KEY, settings TEXT NOT NULL, secret BLOB NOT NULL, status TEXT NOT NULL DEFAULT '{}'
    )""")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sensor_leases (
            target TEXT PRIMARY KEY, owner TEXT NOT NULL, expires REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sensor_jobs (
            sensor_id TEXT PRIMARY KEY, requested INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'Idle'
        );
        CREATE TABLE IF NOT EXISTS sensor_captures (
            id TEXT PRIMARY KEY, sensor_id TEXT NOT NULL, captured REAL NOT NULL, payload TEXT NOT NULL,
            pending INTEGER NOT NULL DEFAULT 0, snapshot_id INTEGER
        );
    """)
    return db


def cipher():
    try:
        return Fernet(os.environ.get("SENSOR_ENCRYPTION_KEY", "").encode())
    except ValueError:
        raise SensorError("Configure a valid SENSOR_ENCRYPTION_KEY on the dashboard backend.") from None


def target(host):
    # Explicit hostname aliases resolve to administrator-pinned IPs, never user-controlled DNS.
    try:
        aliases = json.loads(os.environ.get("SENSOR_HOST_ALIASES") or "{}")
        address = ipaddress.ip_address(aliases.get(host, host))
        networks = [ipaddress.ip_network(item.strip()) for item in
                    os.environ.get("SENSOR_ALLOWED_NETWORKS", "").split(",") if item.strip()]
    except (ValueError, AttributeError, TypeError):
        raise SensorError("Use an IP or a configured sensor hostname alias.") from None
    if (address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast
            or not any(address in network for network in networks)):
        raise SensorError("The sensor address is outside the approved networks.")
    return str(address)


def settings(payload):
    result = {}
    for key, maximum in {"name": 80, "host": 253, "username": 64, "interface": 64, "notes": 500}.items():
        value = payload.get(key, "")
        if not isinstance(value, str) or len(value) > maximum or (key != "notes" and not value.strip()):
            raise SensorError("Invalid " + key + ".")
        result[key] = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9._:-]+", result["host"]):
        raise SensorError("Invalid sensor hostname.")
    target(result["host"])
    protocol = payload.get("protocol")
    if protocol not in PORTS or payload.get("type") != "mikrotik":
        raise SensorError("Choose a supported type and protocol.")
    result.update(type="mikrotik", protocol=protocol)
    for key, low, high in [("port", 1, 65535), ("duration", 1, 15), ("interval", 30, 86400)]:
        value = payload.get(key)
        if type(value) is not int or not low <= value <= high:
            raise SensorError("Invalid " + key + ".")
        result[key] = value
    check_port(result["port"])
    for key, bound in [("latitude", 90), ("longitude", 180)]:
        value = payload.get(key)
        if value is not None and (type(value) not in (int, float) or not -bound <= value <= bound):
            raise SensorError("Invalid receiver " + key + ".")
        result[key] = value
    if (result["latitude"] is None) != (result["longitude"] is None):
        raise SensorError("Enter both receiver coordinates or leave both blank.")
    for key in ("automatic", "archive"):
        result[key] = payload.get(key) is True
    return result


def check_port(port):
    allowed = os.environ.get("SENSOR_ALLOWED_PORTS", "8728,8729").split(",")
    if str(port) not in {value.strip() for value in allowed}:
        raise SensorError("This port is outside the approved sensor ports.")


def list_sensors(db):
    return [{"id": row["id"], **json.loads(row["settings"]), "status": json.loads(row["status"]),
             "collection_status": row["collection_status"] or "Idle"}
            for row in db.execute("""SELECT sensors.*, sensor_jobs.status AS collection_status
                FROM sensors LEFT JOIN sensor_jobs ON sensor_jobs.sensor_id=sensors.id ORDER BY sensors.rowid""")]


def status_overview(db):
    overview = []
    for sensor in list_sensors(db):
        status = sensor["status"]
        resources = status.get("checks", {}).get("resource", {}).get("rows", [])
        overview.append({
            "name": sensor["name"],
            "type": sensor["type"],
            "model": resources[0].get("board-name") if resources else None,
            "state": "Connection test failed" if status.get("error") else
                     "Connection verified" if status.get("last_connection") else "Awaiting connection test",
            "collection_status": sensor["collection_status"],
            "last_connection": status.get("last_connection"),
            "last_scan": status.get("last_scan"),
            "observations": status.get("observations"),
        })
    return overview


def save(db, payload):
    sensor_id = payload.get("id")
    old = get(db, sensor_id) if sensor_id else None
    config = settings(payload)
    password = payload.get("password", "")
    if not isinstance(password, str) or len(password) > 256 or (not password and old is None):
        raise SensorError("Enter a sensor password.")
    secret = cipher().encrypt(password.encode()) if password else old["secret"]
    sensor_id = sensor_id or str(uuid.uuid4())
    with db:
        db.execute("""INSERT INTO sensors(id, settings, secret) VALUES (?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET settings=excluded.settings, secret=excluded.secret, status='{}'""",
                   (sensor_id, json.dumps(config), secret))
    return {"id": sensor_id}


def get(db, sensor_id):
    if not isinstance(sensor_id, str):
        raise SensorError("Choose a sensor.")
    row = db.execute("SELECT * FROM sensors WHERE id=?", (sensor_id,)).fetchone()
    if row is None:
        raise SensorError("Sensor not found.")
    return row


def packet(words):
    result = bytearray()
    for word in words:
        raw = word.encode()
        size = len(raw)
        result.extend(bytes([size]) if size < 128 else (size | 0x8000).to_bytes(2, "big"))
        result.extend(raw)
    return bytes(result) + b"\0"


class RouterAPI:
    def __init__(self, connection):
        self.connection = connection

    def read(self, count, deadline):
        data = bytearray()
        while len(data) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            self.connection.settimeout(remaining)
            block = self.connection.recv(count - len(data))
            if not block:
                raise EOFError
            data.extend(block)
        return bytes(data)

    def sentence(self, deadline):
        words = []
        for _ in range(128):
            lead = self.read(1, deadline)[0]
            if lead < 128:
                size = lead
            elif lead < 192:
                size = ((lead & 63) << 8) | self.read(1, deadline)[0]
            else:
                raise SensorError("Unexpected oversized API word.")
            if size == 0:
                return words
            if size > 12000:
                raise SensorError("API word exceeded diagnostic limit.")
            words.append(self.read(size, deadline))
        raise SensorError("API sentence exceeded diagnostic limit.")

    def query(self, command, args, label, timeout=4, expect=()):
        start = time.monotonic()
        deadline = start + timeout
        self.connection.settimeout(timeout)
        self.connection.sendall(packet([command, *args, ".tag=" + label]))
        report = {"command": command, "reply_types": {}, "fields": [], "rows": []}
        fields = set()
        terminals = {}
        try:
            for _ in range(MAX_ROWS + 5):
                words = self.sentence(deadline)
                if not words:
                    raise SensorError("Empty API sentence.")
                kind = words[0].decode("ascii", "replace")
                if kind not in {"!re", "!done", "!trap", "!fatal", "!empty"}:
                    raise SensorError("Unexpected API reply type.")
                report["reply_types"][kind] = report["reply_types"].get(kind, 0) + 1
                report.setdefault("first_reply_ms", round((time.monotonic() - start) * 1000))
                values = {}
                for word in words[1:]:
                    if re.match(rb"^=[A-Za-z0-9._-]{1,64}=", word):
                        key, value = word[1:].split(b"=", 1)
                        key = key.decode("ascii")
                        if label == "file" and key == "contents":
                            report["file_bytes"] = len(value)
                            report["file_sha256"] = hashlib.sha256(value).hexdigest()
                            values[key] = ""
                        else:
                            values[key] = value.decode("utf-8", "replace")
                fields.update(values)
                tag = next((word[5:].decode("ascii", "replace") for word in words if word.startswith(b".tag=")), label)
                if kind == "!re":
                    report["rows"].append({key: value for key, value in values.items() if key in FIELDS.get(label, ())})
                if kind in {"!trap", "!fatal"}:
                    # Router messages can echo command inputs. Report protocol status and numeric category only.
                    report["error"] = "RouterOS returned " + kind
                    if values.get("category", "").isdigit():
                        report["error_category"] = values["category"]
                if kind in {"!done", "!fatal"}:
                    terminals[tag] = kind
                    if kind == "!fatal" or {label, *expect}.issubset(terminals):
                        report["terminal"] = terminals.get(label, kind)
                        break
            else:
                report["error"] = "Diagnostic reply limit reached."
        except TimeoutError:
            report["error"] = "API response timed out."
        except EOFError:
            report["error"] = "Connection closed before completion."
        report.update(fields=sorted(fields), terminals=terminals, elapsed_ms=round((time.monotonic() - start) * 1000))
        return report


def diagnose(config, password, action, argument):
    address = target(config["host"])
    check_port(config["port"])
    if config["protocol"] == "api" and os.environ.get("SENSOR_ALLOW_PLAINTEXT_BENCH") != "1":
        raise SensorError("Plaintext API is disabled. Explicitly enable it for isolated bench testing.")
    now = datetime.now(timezone.utc).isoformat()
    report = {"checked_at": now, "checks": {}}
    with closing(socket.create_connection((address, config["port"]), timeout=4)) as tcp:
        connection = tcp
        if config["protocol"] == "api-ssl":
            tls = ssl.create_default_context(cafile=os.environ.get("SENSOR_CA_FILE") or None)
            connection = tls.wrap_socket(tcp, server_hostname=config["host"])
        with closing(connection):
            api = RouterAPI(connection)
            auth = api.query("/login", ["=name=" + config["username"], "=password=" + password], "login")
            report["checks"]["login"] = auth
            if auth.get("error") or "ret" in auth["fields"]:
                report["error"] = "RouterOS authentication failed or requires an unsupported login method."
                return report
            for label, command in [("identity", "/system/identity/print"), ("resource", "/system/resource/print"),
                                   ("firmware", "/system/routerboard/print"), ("interfaces", "/interface/wireless/print")]:
                report["checks"][label] = api.query(command, [], label)
                if label in {"identity", "resource", "interfaces"} and report["checks"][label].get("error"):
                    report["error"] = "Required RouterOS diagnostic failed: " + label
                    return report
            report["last_connection"] = now
            if action in {"scan", "cancel"}:
                interfaces = report["checks"]["interfaces"]["rows"]
                iface = next((row for row in interfaces if row.get("name") == config["interface"]), None)
                if iface is None:
                    raise SensorError("The configured interface was not reported by the router.")
                duration = config["duration"]
                args = ["=.id=" + iface.get(".id", config["interface"]), f"=duration={duration}s"]
                if action == "cancel":
                    # Queue a tagged cancel immediately after the bounded scan on the same session.
                    connection.sendall(packet(["/interface/wireless/scan", *args, ".tag=scan"]))
                    scan = api.query("/cancel", ["=tag=scan"], "cancel", timeout=duration + 5, expect=("scan",))
                    scan["note"] = "Terminals are listed by tag. A scan interruption can be reported as a trap."
                else:
                    scan = api.query("/interface/wireless/scan", args, "scan", timeout=duration + 5)
                report["checks"][action] = scan
                if action == "scan" and scan.get("terminal") == "!done" and not scan.get("error"):
                    rows = scan["rows"]
                    counts = {}
                    for row in rows:
                        if row.get("address"):
                            key = (row["address"].casefold(), row.get("channel"))
                            counts[key] = counts.get(key, 0) + 1
                    report.update(last_scan=now, observations=len(rows), unique_network_channels=len(counts),
                                  repeated_rows=sum(count - 1 for count in counts.values()))
                elif scan.get("error"):
                    report["error"] = scan["error"]
            if action == "file":
                if not isinstance(argument, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", argument):
                    raise SensorError("Enter the exact existing fixture filename.")
                file = api.query("/file/print", ["=.proplist=name,size,type,contents", "?name=" + argument], "file")
                metadata = next((row for row in file["rows"] if row.get("name") == argument), {})
                size = metadata.get("size", "")
                file["size_matches"] = size.isdigit() and int(size) == file.get("file_bytes")
                file["note"] = "Only length and digest are shown. Compare the digest with your local fixture."
                report["checks"]["file"] = file
    return report


def run(db, payload, action):
    global LAST_START, NEXT_START
    if not LOCK.acquire(blocking=False):
        raise SensorError("Another sensor diagnostic is running.")
    try:
        if time.monotonic() < max(LAST_START + 5, NEXT_START):
            raise SensorError("Wait for the diagnostic cooldown before trying again.")
        row = get(db, payload.get("id"))
        try:
            password = cipher().decrypt(row["secret"]).decode()
        except InvalidToken:
            raise SensorError("The saved password cannot be decrypted with this key.") from None
        LAST_START = time.monotonic()
        if action in {"scan", "cancel"}:
            # A dropped client does not establish that the router stopped scanning.
            NEXT_START = LAST_START + 30
        previous = json.loads(row["status"])
        config = json.loads(row["settings"])
        claim = lease(db, config)
        started = time.time()
        try:
            report = diagnose(config, password, action, payload.get("filename"))
        except ssl.SSLError:
            report = {"error": "TLS negotiation or certificate verification failed."}
        except (OSError, EOFError):
            report = {"error": "The sensor connection failed or timed out."}
        except SensorError as error:
            report = {"error": str(error)}
        finally:
            release(db, claim, 30 if action in {"scan", "cancel"} else 0)
        report.setdefault("checked_at", datetime.now(timezone.utc).isoformat())
        for key in ("last_connection", "last_scan", "observations"):
            if key in previous:
                report.setdefault(key, previous[key])
        with db:
            updated = db.execute("UPDATE sensors SET status=? WHERE id=? AND settings=? AND secret=?",
                                 (json.dumps(report), row["id"], row["settings"], row["secret"]))
            if updated.rowcount and action == "scan" and "scan" in report.get("checks", {}) and not report.get("error"):
                scan = report["checks"]["scan"]
                if scan.get("terminal") == "!done" and not scan.get("error"):
                    ended = time.time()
                    capture = scan_capture(row["id"], config, report, started, ended, "manual-diagnostic")
                    store_capture(db, capture, ended)
                    report["capture_id"] = capture["id"]
        return report
    finally:
        LOCK.release()

def lease(db, config):
    address = target(config["host"])
    owner = str(uuid.uuid4())
    now = time.time()
    with db:
        result = db.execute("""INSERT INTO sensor_leases VALUES (?, ?, ?)
            ON CONFLICT(target) DO UPDATE SET owner=excluded.owner, expires=excluded.expires
            WHERE sensor_leases.expires <= ?""", (address, owner, now + 90, now))
    if not result.rowcount:
        raise SensorError("The receiver is busy or cooling down.")
    return address, owner


def release(db, claim, cooldown=0):
    with db:
        db.execute("UPDATE sensor_leases SET expires=? WHERE target=? AND owner=?",
                   (time.time() + cooldown, *claim))


def collection_action(db, payload, action):
    row = get(db, payload.get("id"))
    sensor_id = row["id"]
    config = json.loads(row["settings"])
    if action == "latest":
        capture = db.execute("""SELECT id, payload, snapshot_id FROM sensor_captures
            WHERE sensor_id=? ORDER BY captured DESC LIMIT 1""", (sensor_id,)).fetchone()
        return {"capture": json.loads(capture["payload"]) if capture else None,
                "snapshot_id": capture["snapshot_id"] if capture else None}
    if action in {"start", "collect"} and config["protocol"] != "api-ssl":
        raise SensorError("Regular collection requires certificate-validated API-SSL. The plaintext API is for bench diagnostics.")
    with db:
        if action == "collect":
            db.execute("""INSERT INTO sensor_jobs(sensor_id, requested, status) VALUES (?, 1, 'Manual scan queued')
                ON CONFLICT(sensor_id) DO UPDATE SET requested=1, status='Manual scan queued'""", (sensor_id,))
        else:
            config["automatic"] = action == "start"
            db.execute("UPDATE sensors SET settings=? WHERE id=?", (json.dumps(config), sensor_id))
            db.execute("""INSERT INTO sensor_jobs(sensor_id, status) VALUES (?, ?)
                ON CONFLICT(sensor_id) DO UPDATE SET next_at=0, requested=0, status=excluded.status""",
                       (sensor_id, "Scheduled" if config["automatic"] else "Paused"))
    return {"queued": True}


def remove(db, sensor_id):
    with db:
        get(db, sensor_id)
        db.execute("DELETE FROM sensor_captures WHERE sensor_id=?", (sensor_id,))
        db.execute("DELETE FROM sensor_jobs WHERE sensor_id=?", (sensor_id,))
        db.execute("DELETE FROM sensors WHERE id=?", (sensor_id,))


def normalize_address(value):
    value = value.strip().lower().replace("-", ":")
    return value if re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", value) and value not in {
        "00:00:00:00:00:00", "02:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"
    } else ""


def summarize(rows):
    grouped = {}
    for row in rows:
        address = normalize_address(row.get("address", ""))
        if not address:
            continue
        match = re.match(r"^(\d{4})/(\d+(?:-[CeE]+)?)/", row.get("channel", ""))
        frequency = int(match[1]) if match else None
        key = (address, frequency if frequency is not None else row.get("channel", ""))
        previous = grouped.get(key)
        entry = {**row, "address": address, "frequency_mhz": frequency,
                 "channel_width_label": match[2] if match else None,
                 "reply_count": 1 if previous is None else previous["reply_count"] + 1}
        if previous and not entry.get("ssid"):
            entry["ssid"] = previous.get("ssid", "")
        grouped[key] = entry
    return list(grouped.values())



def preview_limit():
    return min(100, max(1, int(os.environ.get("SENSOR_PREVIEW_LIMIT", "5"))))


def scan_capture(sensor_id, config, report, started, ended, collection_mode):
    scan = report["checks"]["scan"]
    firmware = report["checks"].get("firmware", {}).get("rows", [])
    return {
        "id": str(uuid.uuid4()), "sensor_id": sensor_id, "source_name": config["name"],
        "sensor_type": config["type"], "interface": config["interface"],
        "firmware": firmware[0].get("current-firmware") if firmware else None,
        "mode": "wifi-scan", "collection_mode": collection_mode,
        "started_at": datetime.fromtimestamp(started, timezone.utc).isoformat(),
        "ended_at": datetime.fromtimestamp(ended, timezone.utc).isoformat(),
        "capture_end_ms": round(ended * 1000), "scan_duration_ms": scan["elapsed_ms"],
        "timestamp_source": "collector", "status": "complete",
        "receiver_location": [config["latitude"], config["longitude"]] if config["latitude"] is not None else None,
        "readings": summarize(scan["rows"]),
    }


def store_capture(db, capture, ended, pending=False):
    sensor_id = capture["sensor_id"]
    db.execute("INSERT INTO sensor_captures VALUES (?, ?, ?, ?, ?, NULL)",
               (capture["id"], sensor_id, ended, json.dumps(capture), pending))
    db.execute("""DELETE FROM sensor_captures WHERE sensor_id=? AND pending=0 AND id NOT IN
        (SELECT id FROM sensor_captures WHERE sensor_id=? ORDER BY captured DESC LIMIT ?)""",
               (sensor_id, sensor_id, preview_limit()))
