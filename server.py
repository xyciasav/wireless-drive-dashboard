import csv
import base64
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import re2
import team
import sensors

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("DASHBOARD_DATA", ROOT / "data"))
MAX_BYTES = 4 * 1024 * 1024
WIGLE_SEARCH = "https://api.wigle.net/api/v2/network/search"
RADIOS = {"BLE", "WIFI", "CLASSIC"}
SIGNAL_STATES = {"review", "saved", "known", "ignored"}
UNNAMED_RADIOS = {"UNNAMED_BLE": "BLE", "UNNAMED_WIFI": "WIFI"}
PHONE_FIELDS = {"NAME", "NAME_REGEX", "WIFI_ADDRESS", "BLUETOOTH_ADDRESS", "BLE_COMPANY", "BLE_SERVICE"} | UNNAMED_RADIOS.keys()
TYPE_PATTERNS = (
    ("Camera", r"camera|dashcam|\bviofo\b|\bblackvue\b|\bthinkware\b|\bgopro\b"),
    ("Vehicle equipment", r"vehicle equipment|infotainment|car audio|carplay|hotspot.*chevrolet|chevrolet.*hotspot|diagnostic adapter|\bvolkswagen ble service\b|^my[ -]+vw\b|^(?:my)?chevrolet[ -]?[a-f0-9]+$|^direct-[a-z0-9]+-car[ -]"),
    ("Phone or tablet", r"\biphone\b|\bipad\b|\bgalaxy (?:s\d|tab)|\bpixel[ _-]+\d"),
    ("Computer", r"computer|windows pc|\bmacbook\b|\bthinkpad\b|\bchromebook\b|^(?:desktop|laptop)-"),
    ("Audio", r"\bairpods\b|\bsoundlink\b|\bspeaker\b|\bheadphones\b|\bjbl (?:flip|charge)\b"),
    ("Wearable", r"\b(?:apple watch|galaxy watch|fitbit)"),
    ("Printer", r"\bprinter\b|\b(?:officejet|deskjet|laserjet|ecotank|pixma)\b|\bbrother[ -]+(?:hl|dcp|mfc)[ -]"),
    ("TV or streaming", r"\b(?:roku|chromecast|fire tv|apple tv)\b"),
)
FIELDS = {"observation", "radio", "rssi_dbm", "age_seconds", "sample_count"}
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/reception-map.js": ("reception-map.js", "text/javascript; charset=utf-8"),
    "/team.js": ("team.js", "text/javascript; charset=utf-8"),
    "/sensors.js": ("sensors.js", "text/javascript; charset=utf-8"),
    "/compare.js": ("compare.js", "text/javascript; charset=utf-8"),
    "/leaflet.js": ("leaflet/leaflet.js", "text/javascript; charset=utf-8"),
    "/leaflet.css": ("leaflet/leaflet.css", "text/css; charset=utf-8"),
}
RECEPTION_EVENTS = {"FIRST_MATCH", "RETURNED", "STRONGER"}
LOCATION_SOURCES = {"GPS", "FUSED", "NETWORK", "PASSIVE"}
TEAM_PHONE_ROUTES = {
    ("GET", "/api/team/v1/rules"),
    ("POST", "/api/team/v1/enroll"),
    ("POST", "/api/team/v1/events"),
}
MAP_POINT_LIMIT = 1_200
CLASSIFICATION_FIELDS = {"rule", "category", "subcategory", "manufacturer", "equipment", "confidence", "source"}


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
            CREATE TABLE IF NOT EXISTS signal_labels (
                name_key TEXT NOT NULL,
                radio TEXT NOT NULL,
                alias TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL DEFAULT 'review',
                PRIMARY KEY (name_key, radio)
            );
            CREATE TABLE IF NOT EXISTS triage_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                field TEXT NOT NULL,
                value TEXT NOT NULL,
                state TEXT NOT NULL,
                UNIQUE(field, value, state)
            );
            CREATE TABLE IF NOT EXISTS phone_rules (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                rules TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS phone_rule_exports (
                radio TEXT NOT NULL,
                field TEXT NOT NULL,
                value_key TEXT NOT NULL,
                value TEXT NOT NULL,
                label TEXT NOT NULL,
                mute INTEGER NOT NULL,
                PRIMARY KEY (radio, field, value_key)
            );
            CREATE TABLE IF NOT EXISTS reception_points (
                snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
                reading_index INTEGER NOT NULL,
                time_ms INTEGER NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                accuracy INTEGER NOT NULL,
                rssi INTEGER,
                event TEXT
            );
            CREATE INDEX IF NOT EXISTS reception_snapshot ON reception_points(snapshot_id, reading_index);
        """)
        with db:
            db.execute("BEGIN IMMEDIATE")
            snapshot_columns = {row["name"] for row in db.execute("PRAGMA table_info(snapshots)")}
            if "sensor_id" not in snapshot_columns:
                db.execute("ALTER TABLE snapshots ADD COLUMN sensor_id TEXT")
                db.execute("ALTER TABLE snapshots ADD COLUMN source_name TEXT")
                db.execute("ALTER TABLE snapshots ADD COLUMN capture_metadata TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS snapshots_sensor_time ON snapshots(sensor_id, captured_at DESC)")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(readings)")}
            if "measurement" not in columns:
                db.execute("ALTER TABLE readings ADD COLUMN measurement TEXT")
            for column in ("export_visibility", "export_followed", "export_visibility_reason"):
                if column not in columns:
                    db.execute(f"ALTER TABLE readings ADD COLUMN {column} TEXT")
            for column in ("address", "company_ids", "service_ids", "classification"):
                if column not in columns:
                    db.execute(f"ALTER TABLE readings ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
            if "name_exported" not in columns:
                db.execute("ALTER TABLE readings ADD COLUMN name_exported INTEGER NOT NULL DEFAULT 0")
            if "reading_index" not in columns:
                db.execute("ALTER TABLE readings ADD COLUMN reading_index INTEGER NOT NULL DEFAULT 0")
            db.execute("CREATE INDEX IF NOT EXISTS readings_snapshot_index ON readings(snapshot_id, reading_index)")
            location_columns = {row["name"] for row in db.execute("PRAGMA table_info(reception_points)")}
            if "source" not in location_columns:
                db.execute("ALTER TABLE reception_points ADD COLUMN source TEXT")
        db.executescript(team.SCHEMA)


normalize_address = sensors.normalize_address


class WiGLEError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def wigle_lookup(address):
    name, token = os.environ.get("WIGLE_API_NAME"), os.environ.get("WIGLE_API_TOKEN")
    if not name or not token:
        raise WiGLEError(503, "WiGLE is not configured on this dashboard. Set its API name and token in Portainer.")
    encoded = base64.b64encode(f"{name}:{token}".encode()).decode("ascii")
    request = Request(WIGLE_SEARCH + "?" + urlencode({"netid": address}),
                      headers={"Accept": "application/json", "Authorization": f"Basic {encoded}"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=6) as response:
            payload = json.loads(response.read(512 * 1024))
    except HTTPError as error:
        if error.code == 429:
            raise WiGLEError(429, "WiGLE's query limit has been reached. Try again later.") from None
        if error.code in {401, 403}:
            raise WiGLEError(502, "WiGLE rejected the dashboard's API credentials or access.") from None
        raise WiGLEError(502, "WiGLE could not complete the lookup.") from None
    except (URLError, OSError, ValueError):
        raise WiGLEError(502, "WiGLE is unreachable or returned an unreadable result.") from None
    if not isinstance(payload, dict) or not payload.get("success") or not isinstance(payload.get("results"), list):
        raise WiGLEError(502, "WiGLE could not complete the lookup.")
    for row in payload["results"]:
        if not isinstance(row, dict) or not isinstance(row.get("netid"), str) or normalize_address(row["netid"]) != address:
            continue
        latitude, longitude = row.get("trilat"), row.get("trilong")
        has_position = (type(latitude) in {int, float} and type(longitude) in {int, float}
                        and -90 <= latitude <= 90 and -180 <= longitude <= 180
                        and (latitude != 0 or longitude != 0))
        return {
            "found": True, "address": address,
            "ssid": row["ssid"][:160] if isinstance(row.get("ssid"), str) else "",
            "last_seen": row["lasttime"][:45] if isinstance(row.get("lasttime"), str) else "",
            "latitude": latitude if has_position else None, "longitude": longitude if has_position else None,
        }
    return {"found": False, "address": address}


def read_phone_rules(db):
    row = db.execute("SELECT rules FROM phone_rules WHERE id = 1").fetchone()
    return json.loads(row["rules"]) if row else []


def phone_rule_key(rule):
    field = rule["field"]
    value = rule["value"]
    if field.endswith("_ADDRESS"):
        value = normalize_address(value)
    elif field != "NAME_REGEX":
        value = value.casefold()
    return rule["radio"], field, value, rule["exact"] if field == "NAME" else False


def phone_export_document(db):
    rules = [
        dict(label=row["label"], radio=row["radio"], field=row["field"], value=row["value"],
             exact=row["field"] == "NAME", mute=bool(row["mute"]))
        for row in db.execute("SELECT * FROM phone_rule_exports ORDER BY label, radio, field, value_key")
    ]
    return {"format": "wireless-awareness-rules", "version": 1, "rules": rules}


def phone_exact_rules(db):
    exact = {}
    for origin, rules in (("phone", read_phone_rules(db)), ("dashboard", phone_export_document(db)["rules"])):
        for rule in rules:
            if rule["field"] == "NAME" and rule["exact"]:
                value = rule["value"].casefold()
            elif rule["field"] in {"WIFI_ADDRESS", "BLUETOOTH_ADDRESS"}:
                value = normalize_address(rule["value"])
            else:
                continue
            exact[(rule["radio"], rule["field"], value)] = {
                "action": "mute" if rule["mute"] else "watch", "origin": origin
            }
    return exact


def save_phone_export_rule(db, payload):
    radio, field = payload["radio"], payload["field"]
    allowed = {"NAME", "WIFI_ADDRESS" if radio == "WIFI" else "BLUETOOTH_ADDRESS"}
    if radio not in RADIOS or field not in allowed:
        raise ValueError("Choose a signal from an uploaded snapshot.")
    value = payload["value"].strip()
    if field != "NAME":
        value = normalize_address(value)
    if not value or len(value) > 4096:
        raise ValueError("The upload does not contain this name or address.")
    key = (radio, field, value.casefold())
    with db:
        if payload.get("remove") is True:
            db.execute("DELETE FROM phone_rule_exports WHERE radio = ? AND field = ? AND value_key = ?", key)
            return "removed"
        if type(payload.get("mute")) is not bool:
            raise ValueError("Choose Watch or Mute.")
        column = "name_key" if field == "NAME" else "address"
        if not db.execute(f"SELECT 1 FROM readings WHERE radio = ? AND {column} = ?", (radio, key[2])).fetchone():
            raise ValueError("The upload does not contain this name or address.")
        action = "mute" if payload["mute"] else "watch"
        previous = phone_exact_rules(db).get(key)
        if previous and previous["action"] == action:
            return "already_" + previous["origin"]
        label = payload.get("label", "").strip()[:80] or value[:80]
        db.execute("""
            INSERT INTO phone_rule_exports(radio, field, value_key, value, label, mute)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(radio, field, value_key) DO UPDATE SET
                value = excluded.value, label = excluded.label, mute = excluded.mute
        """, (*key, value, label, payload["mute"]))
    return "queued"


def import_phone_rules(db, document):
    if (not isinstance(document, dict) or document.get("format") != "wireless-awareness-rules"
            or document.get("version") != 1 or not isinstance(document.get("rules"), list)):
        raise ValueError("Choose a Wireless Awareness rules JSON file.")
    unique = {}
    for rule in document["rules"]:
        if (not isinstance(rule, dict) or rule.get("field") not in PHONE_FIELDS
                or rule.get("radio") not in RADIOS | {""}
                or not isinstance(rule.get("label"), str) or not isinstance(rule.get("value"), str)
                or (rule["field"] not in UNNAMED_RADIOS and not rule["value"].strip())
                or type(rule.get("exact")) is not bool
                or type(rule.get("mute")) is not bool):
            raise ValueError("The rules file contains an invalid rule.")
        if rule["field"] == "NAME_REGEX":
            try:
                if len(rule["value"]) > 120:
                    raise ValueError("Phone regex rules must be at most 120 characters.")
                compile_name_pattern(rule["value"])
            except re2.error:
                raise ValueError("The rules file contains an invalid phone regex.") from None
        identity = phone_rule_key(rule)
        if identity not in unique or (rule["mute"] and not unique[identity]["mute"]):
            unique[identity] = {key: rule[key] for key in ("label", "value", "field", "radio", "exact", "mute")}
    rules = list(unique.values())
    with db:
        db.execute("INSERT OR REPLACE INTO phone_rules(id, rules) VALUES (1, ?)", (json.dumps(rules),))
    return {"muted": sum(rule["mute"] for rule in rules), "watched": sum(not rule["mute"] for rule in rules)}


def combined_phone_rules(db):
    combined = {}
    for rule in read_phone_rules(db):
        identity = phone_rule_key(rule)
        if identity not in combined or rule["mute"]:
            combined[identity] = rule
    combined.update((phone_rule_key(rule), rule) for rule in phone_export_document(db)["rules"])
    return combined


def register_phone_rule_matcher(db):
    combined = combined_phone_rules(db)
    rules = sorted(combined.values(), key=lambda rule: not rule["mute"])
    for rule in rules:
        if rule["field"] == "NAME_REGEX":
            rule["pattern"] = compile_name_pattern(rule["value"])
        rule["value"] = (normalize_address(rule["value"]) if rule["field"].endswith("_ADDRESS")
                         else rule["value"].casefold())

    @lru_cache(maxsize=8192)
    def match(radio, name, name_key, name_exported, address, company_ids, service_ids):
        for rule in rules:
            if rule["radio"] and rule["radio"] != radio:
                continue
            field, value = rule["field"], rule["value"]
            if field == "NAME":
                matched = value == name_key if rule["exact"] else value in name_key
            elif field == "NAME_REGEX":
                matched = bool(name) and rule["pattern"].search(name) is not None
            elif field in UNNAMED_RADIOS:
                matched = radio == UNNAMED_RADIOS[field] and name_exported and not name
            elif field in {"WIFI_ADDRESS", "BLUETOOTH_ADDRESS"}:
                matched = bool(address) and address == value and (radio == "WIFI") == (field == "WIFI_ADDRESS")
            else:
                identifiers = company_ids if field == "BLE_COMPANY" else service_ids
                matched = radio == "BLE" and value in identifiers.split("|")
            if matched:
                return "ignored" if rule["mute"] else "saved"
        return ""

    db.create_function("phone_state", 7, match, deterministic=True)


def parse_reception_points(raw):
    if not raw:
        return []
    points = json.loads(raw)
    if not isinstance(points, list) or len(points) > 20:
        raise ValueError
    parsed = []
    for point in points:
        if not isinstance(point, list) or len(point) not in {6, 7}:
            raise ValueError
        time_ms, lat, lon, accuracy, rssi, event = point[:6]
        source = point[6] if len(point) == 7 else None
        if source is not None and (not isinstance(source, str) or source not in LOCATION_SOURCES):
            raise ValueError
        max_accuracy = 100 if source in {None, "GPS"} else 250
        if (type(time_ms) is not int or not 0 < time_ms < 10**13
                or type(lat) not in {int, float} or not -90 <= lat <= 90
                or type(lon) not in {int, float} or not -180 <= lon <= 180
                or type(accuracy) is not int or not 0 <= accuracy <= max_accuracy
                or (rssi is not None and (type(rssi) is not int or not -200 <= rssi <= 200))
                or (event is not None and (not isinstance(event, str) or event not in RECEPTION_EVENTS))):
            raise ValueError
        parsed.append((time_ms, lat, lon, accuracy, rssi, event, source))
    return parsed


def parse_classification(raw):
    if not raw:
        return ""
    value = json.loads(raw)
    if (not isinstance(value, dict) or set(value) != CLASSIFICATION_FIELDS
            or any(not isinstance(part, str) or len(part) > 160 for part in value.values())):
        raise ValueError
    return json.dumps(value)


def load_csv(payload):
    reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig"), newline=""), strict=True)
    if not reader.fieldnames or not FIELDS.issubset(reader.fieldnames):
        raise ValueError("Choose a Wireless Awareness CSV snapshot.")
    rows = []
    locations = []
    decisions = []
    android = True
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
            classification = parse_classification(row.get("vehicle_classification"))
            index = number - 1
            locations.extend((index, *point) for point in parse_reception_points(row.get("reception_points")))
        except (ValueError, AttributeError, TypeError, KeyError):
            raise ValueError(f"Invalid reading on CSV record {number}.") from None
        address = normalize_address(row.get("radio_address") or "")
        company_ids = (row.get("ble_company_ids") or "").strip().casefold()
        service_ids = (row.get("ble_service_ids") or "").strip().casefold()
        rows.append((radio, rssi, age, samples, name, name.casefold(), hint, address, company_ids, service_ids,
                     int(row.get("broadcast_name") is not None), index, classification))
        visibility = row.get("visibility_status")
        followed = row.get("follow_status")
        decisions.append((visibility if visibility in ("Visible", "Hidden") else None,
                          followed if followed in ("true", "false") else None,
                          (row.get("visibility_reason") or "")[:240] or None))
        android = android and row.get("observation_source") == "android"
    if not rows:
        raise ValueError("The CSV contains no readings.")
    return rows, locations, decisions, android


def capture_time(filename):
    match = re.fullmatch(r"wireless-drive-(\d{13})\.csv", filename, re.IGNORECASE)
    if match:
        try:
            return datetime.fromtimestamp(int(match[1]) / 1000, timezone.utc).isoformat(), "filename"
        except (ValueError, OSError, OverflowError):
            pass
    return datetime.now(timezone.utc).isoformat(), "upload"


def import_snapshot(db, filename, payload):
    rows, locations, decisions, android = load_csv(payload)
    captured_at, time_source = capture_time(filename)
    digest = hashlib.sha256(payload).hexdigest()
    capture = {"sensor_id": None, "source_name": "Android export", "source_type": "android"} if android else None
    return write_snapshot(db, filename, digest, captured_at, time_source, rows, locations, capture, decisions=decisions)


def write_snapshot(db, filename, digest, captured_at, time_source, rows, locations, capture=None, measurements=(), decisions=()):
    with db:
        cursor = db.execute(
            """INSERT OR IGNORE INTO snapshots(digest, filename, captured_at, time_source, sensor_id, source_name, capture_metadata)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (digest, filename, captured_at, time_source, capture["sensor_id"] if capture else None,
             capture["source_name"] if capture else None, json.dumps(capture) if capture else None),
        )
        if cursor.rowcount == 0:
            existing = db.execute("SELECT id FROM snapshots WHERE digest = ?", (digest,)).fetchone()
            if decisions:
                db.executemany("""UPDATE readings SET export_visibility=COALESCE(export_visibility, ?),
                                   export_followed=COALESCE(export_followed, ?),
                                   export_visibility_reason=COALESCE(export_visibility_reason, ?)
                                   WHERE snapshot_id=? AND reading_index=?""",
                               ((*row, existing["id"], index) for index, row in enumerate(decisions, 1)))
            return {"id": existing["id"], "duplicate": True}
        snapshot_id = cursor.lastrowid
        db.executemany("""INSERT INTO readings
                       (snapshot_id, radio, rssi, age, samples, name, name_key, hint, address, company_ids, service_ids,
                        name_exported, reading_index, classification)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                       ((snapshot_id, *row) for row in rows))
        if measurements:
            db.executemany("UPDATE readings SET measurement=? WHERE snapshot_id=? AND reading_index=?",
                           ((json.dumps(row), snapshot_id, index) for index, row in enumerate(measurements, 1)))
        if decisions:
            db.executemany("""UPDATE readings SET export_visibility=?, export_followed=?, export_visibility_reason=?
                               WHERE snapshot_id=? AND reading_index=?""",
                           ((*row, snapshot_id, index) for index, row in enumerate(decisions, 1)))
        db.executemany("""INSERT INTO reception_points(snapshot_id, reading_index, time_ms, latitude, longitude, accuracy, rssi, event, source)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                       ((snapshot_id, *point) for point in locations))
        triaged = apply_triage_rules(db, snapshot_id)
    return {"id": snapshot_id, "duplicate": False, "triaged": triaged}


def numeric(value):
    try:
        number = int(value)
    except (ValueError, TypeError):
        return None
    return number if -200 <= number <= 200 else None


def archive_sensor_capture(capture):
    readings, locations = [], []
    for index, observation in enumerate(capture["readings"], 1):
        name = observation.get("ssid", "")
        rssi = numeric(observation.get("sig"))
        readings.append(("WIFI", rssi, 0, 1, name, name.casefold(), "", observation["address"],
                         "", "", int("ssid" in observation), index, ""))
        if capture["receiver_location"] is not None:
            lat, lon = capture["receiver_location"]
            locations.append((index, capture["capture_end_ms"], lat, lon, 0, rssi, None, "STATIONARY"))
    metadata = {key: value for key, value in capture.items() if key != "readings"}
    with closing(connect()) as db:
        return write_snapshot(db, capture["source_name"] + " · Wi-Fi scan", "sensor:" + capture["id"],
                                     capture["ended_at"], capture["timestamp_source"], readings, locations, metadata,
                                     capture["readings"])["id"]


def sensor_signal_history(db, sensor_id, address, frequency):
    """Return comparable readings for one receiver, address and frequency."""
    address = normalize_address(address) if isinstance(address, str) else ""
    if not address or type(frequency) is not int or not 2000 <= frequency <= 7000:
        raise sensors.SensorError("Choose a valid Wi-Fi reading.")
    rows = db.execute("""
        SELECT s.captured_at, s.id AS snapshot_id, r.rssi, r.measurement
        FROM snapshots s JOIN readings r ON r.snapshot_id = s.id
        WHERE s.sensor_id = ? AND r.radio = 'WIFI' AND r.address = ?
          AND json_extract(r.measurement, '$.frequency_mhz') = ?
        ORDER BY s.captured_at DESC, s.id DESC LIMIT 60
    """, (sensor_id, address, frequency))
    result = []
    for row in rows:
        measurement = json.loads(row["measurement"]) if row["measurement"] else {}
        result.append({"captured_at": row["captured_at"], "snapshot_id": row["snapshot_id"],
                       "rssi": row["rssi"], "noise": numeric(measurement.get("nf")),
                       "snr": numeric(measurement.get("snr"))})
    return list(reversed(result))


def signal_type(name, hint):
    for text, field in ((hint, "App hint"), (name, "Broadcast name")):
        for category, pattern in TYPE_PATTERNS:
            if re.search(pattern, text.replace("_", " "), re.IGNORECASE):
                return {"type": category, "evidence": f"{field} · {text}"}
    return {"type": "Unknown", "evidence": hint or ""}


def compile_name_pattern(value):
    options = re2.Options()
    options.case_sensitive = False
    options.log_errors = False
    return re2.compile(value, options)


def apply_triage_rules(db, snapshot_id=None):
    rules = db.execute("SELECT field, value, state FROM triage_rules ORDER BY id").fetchall()
    if not rules:
        return 0
    patterns = {rule["value"]: compile_name_pattern(rule["value"])
                for rule in rules if rule["field"] == "regex"}
    candidates = db.execute("""
        SELECT r.name_key, r.radio, MIN(r.name) AS name, MAX(r.hint) AS hint
        FROM readings r
        LEFT JOIN signal_labels l ON r.name_key = l.name_key AND r.radio = l.radio
        WHERE r.name_key <> '' AND l.name_key IS NULL
          AND (? IS NULL OR r.snapshot_id = ?)
        GROUP BY r.name_key, r.radio
    """, (snapshot_id, snapshot_id))
    chosen = []
    for candidate in candidates:
        category = signal_type(candidate["name"], candidate["hint"])["type"]
        for rule in rules:
            field, value = rule["field"], rule["value"]
            if field == "regex":
                matched = patterns[value].search(candidate["name"]) is not None
            elif field == "name":
                matched = value in candidate["name_key"]
            else:
                matched = value == category
            if matched:
                chosen.append((candidate["name_key"], candidate["radio"], rule["state"]))
                break
    result = db.executemany("INSERT OR IGNORE INTO signal_labels(name_key, radio, state) VALUES (?, ?, ?)", chosen)
    return result.rowcount


def matching_signals(db, params):
    register_phone_rule_matcher(db)
    query = params.get("q", [""])[0].casefold()[:150]
    view = params.get("view", ["review"])[0]
    category = params.get("type", [""])[0]
    snapshot = params.get("snapshot", [""])[0]
    scoped = params.get("scope", ["archive"])[0] == "snapshot"
    focus = db.execute("SELECT id, captured_at FROM snapshots WHERE id = ?", (snapshot,)).fetchone()
    rows = db.execute("""
        SELECT MIN(r.name) AS name, r.name_key, r.radio, MAX(r.hint) AS hint,
               COUNT(DISTINCT r.snapshot_id) AS snapshots, COUNT(*) AS rows,
               MAX(r.rssi) AS strongest, MIN(s.captured_at) AS first_snapshot,
               MAX(s.captured_at) AS latest_snapshot, MAX(s.id = ?) AS in_focus,
               COALESCE(l.alias, '') AS alias,
               CASE
                   WHEN MIN(phone_state(r.radio, r.name, r.name_key, r.name_exported,
                                        r.address, r.company_ids, r.service_ids) = 'ignored')
                       THEN 'ignored'
                   WHEN l.state IS NOT NULL THEN l.state
                   WHEN MAX(phone_state(r.radio, r.name, r.name_key, r.name_exported,
                                        r.address, r.company_ids, r.service_ids) = 'saved')
                       THEN 'saved'
                   ELSE 'review'
               END AS state
        FROM readings r JOIN snapshots s ON r.snapshot_id = s.id
        LEFT JOIN signal_labels l ON r.name_key = l.name_key AND r.radio = l.radio
        WHERE r.name_key <> ''
        GROUP BY r.name_key, r.radio
        ORDER BY latest_snapshot DESC, name
    """, (focus["id"] if focus else None,))
    results = []
    types = {}
    for raw in rows:
        row = dict(raw)
        if scoped and not row["in_focus"]:
            continue
        row["new"] = bool(focus and row["in_focus"] and row["first_snapshot"] == focus["captured_at"])
        if view == "new":
            if row["state"] != "review" or not row["new"]:
                continue
        elif view != "all" and row["state"] != view:
            continue
        if query not in row["name_key"] and query not in row["alias"].casefold():
            continue
        row.update(signal_type(row["name"], row["hint"]))
        types[row["type"]] = types.get(row["type"], 0) + 1
        if not category or category == row["type"]:
            results.append(row)
    return results, types


def inventory(db, params):
    results, types = matching_signals(db, params)
    try:
        page = max(0, int(params.get("page", ["0"])[0]))
    except ValueError:
        page = 0
    page = min(page, max(0, (len(results) - 1) // 100))
    return {"items": results[page * 100:(page + 1) * 100], "total": len(results), "types": types, "page": page}


def reception_map(db, params):
    snapshot = params.get("snapshot", [""])[0]
    archive = params.get("scope", [""])[0] == "archive"
    radio = params.get("radio", [""])[0]
    name = params.get("name", [""])[0].casefold()
    address = normalize_address(params.get("address", [""])[0])
    if snapshot:
        if not re.fullmatch(r"\d{1,15}", snapshot):
            raise ValueError("Select a snapshot.")
        where, values = "p.snapshot_id = ?", [int(snapshot)]
    elif radio in RADIOS and address:
        where, values = "r.address = ? AND r.radio = ?", [address, radio]
    elif radio in RADIOS and name and len(name) <= 4096:
        where, values = "r.name_key = ? AND r.radio = ?", [name, radio]
    elif archive:
        where, values = "1 = 1", []
    else:
        raise ValueError("Select a snapshot, name, or address.")
    register_phone_rule_matcher(db)
    sensor_id = params.get("sensor", [""])[0]
    if sensor_id == "legacy":
        where += " AND s.sensor_id IS NULL AND s.source_name IS NULL"
    elif sensor_id == "android":
        where += " AND s.sensor_id IS NULL AND s.source_name = 'Android export'"
    elif sensor_id:
        where += " AND s.sensor_id = ?"
        values.append(sensor_id)
    if params.get("kind", [""])[0] == "beeps":
        where += " AND p.event IS NOT NULL"
    if params.get("muted", [""])[0] != "1":
        where += """ AND phone_state(r.radio, r.name, r.name_key, r.name_exported,
                                    r.address, r.company_ids, r.service_ids) <> 'ignored'"""
    order = ("ROW_NUMBER() OVER (PARTITION BY p.snapshot_id ORDER BY p.time_ms DESC, p.rowid DESC), "
             if archive else "")
    rows = db.execute(f"""
        SELECT p.snapshot_id, p.time_ms, p.latitude, p.longitude, p.accuracy, p.rssi, p.event, p.source,
               r.radio, r.name, r.address, s.sensor_id, s.source_name
        FROM reception_points p JOIN readings r
             ON r.snapshot_id = p.snapshot_id AND r.reading_index = p.reading_index
        JOIN snapshots s ON s.id = p.snapshot_id
        WHERE {where}
        ORDER BY {order}p.time_ms DESC, p.rowid DESC
        LIMIT ?
    """, (*values, MAP_POINT_LIMIT + 1)).fetchall()
    return {"points": sorted((dict(row) for row in rows[:MAP_POINT_LIMIT]), key=lambda row: row["time_ms"]),
            "limited": len(rows) > MAP_POINT_LIMIT}


def compare_snapshots(db, left_id, right_id):
    def summarize(snapshot_id):
        snapshot = db.execute("""SELECT id, filename, captured_at, source_name FROM snapshots WHERE id=?""",
                              (snapshot_id,)).fetchone()
        if snapshot is None:
            raise ValueError("A selected snapshot is unavailable.")
        totals = {"observations": 0, "without_address": 0, "samples": 0, "radios": {}, "categories": {}}
        signals = {}
        for row in db.execute("""SELECT radio, address, rssi, name, samples, classification
                                FROM readings WHERE snapshot_id=?""", (snapshot_id,)):
            totals["observations"] += 1
            totals["samples"] += row["samples"]
            radios = totals["radios"]
            radios[row["radio"]] = radios.get(row["radio"], 0) + 1
            classification = json.loads(row["classification"]) if row["classification"] else {}
            confidence = (classification.get("confidence") or "").lower()
            category = classification.get("category") if confidence not in {"", "unknown"} else None
            category = category or "Unknown"
            categories = totals["categories"]
            categories[category] = categories.get(category, 0) + 1
            if not row["address"]:
                totals["without_address"] += 1
                continue
            key = (row["radio"], row["address"])
            previous = signals.get(key)
            if previous is None or (row["rssi"] is not None and
                                    (previous["rssi"] is None or row["rssi"] > previous["rssi"])):
                signals[key] = dict(row)
        totals["addresses"] = len(signals)
        totals["location_points"] = db.execute("SELECT COUNT(*) FROM reception_points WHERE snapshot_id=?",
                                              (snapshot_id,)).fetchone()[0]
        return {"snapshot": dict(snapshot), **totals}, signals

    left, left_signals = summarize(left_id)
    right, right_signals = summarize(right_id)
    common = left_signals.keys() & right_signals.keys()
    rows = [{
        "radio": key[0], "address": key[1],
        "left_name": left_signals[key]["name"], "right_name": right_signals[key]["name"],
        "left_rssi": left_signals[key]["rssi"], "right_rssi": right_signals[key]["rssi"],
    } for key in common]
    rows.sort(key=lambda row: (-max(value for value in [row["left_rssi"], row["right_rssi"], -201]
                                    if value is not None), row["radio"], row["address"]))
    return {"left": left, "right": right, "overlap": len(common), "strongest_shared": rows[:40]}


def archive_stats(db):
    return dict(db.execute("""
        SELECT COUNT(*) AS observations, COALESCE(SUM(samples), 0) AS samples,
               COUNT(DISTINCT CASE WHEN address <> '' THEN radio || ':' || address END) AS addresses,
               COUNT(CASE WHEN address = '' THEN 1 END) AS address_missing,
               COUNT(CASE WHEN classification <> '' AND
                    lower(COALESCE(json_extract(classification, '$.confidence'), 'unknown')) <> 'unknown'
                    THEN 1 END) AS classified,
               COUNT(CASE WHEN export_visibility = 'Visible' THEN 1 END) AS visible,
               COUNT(CASE WHEN export_visibility = 'Hidden' THEN 1 END) AS hidden,
               COUNT(CASE WHEN export_visibility IS NULL THEN 1 END) AS visibility_unknown,
               COUNT(CASE WHEN export_visibility = 'Hidden' AND export_followed = 'true' THEN 1 END) AS followed_hidden
        FROM readings
    """).fetchone())


def write_archive(db, destination):
    backup = destination / "wireless-dashboard.sqlite3"
    with closing(sqlite3.connect(backup)) as copy:
        copy.row_factory = sqlite3.Row
        db.backup(copy)
        copy.execute("PRAGMA journal_mode = DELETE")
        archive_path = destination / "wireless-archive.zip"
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(backup, backup.name)
            for table in ("snapshots", "readings", "reception_points", "team_events"):
                with archive.open(f"{table}.csv", "w", force_zip64=True) as member, io.TextIOWrapper(member, encoding="utf-8", newline="") as stream:
                    rows = copy.execute(f"SELECT * FROM {table}")
                    writer = csv.writer(stream)
                    writer.writerow(column[0] for column in rows.description)
                    for row in rows:
                        writer.writerow(("'" + value if isinstance(value, str)
                                         and value.lstrip().startswith(("=", "-", "+", "@")) else value)
                                        for value in row)
            metadata = {
                "labels": [dict(row) for row in copy.execute("SELECT * FROM signal_labels")],
                "triage_rules": [dict(row) for row in copy.execute("SELECT * FROM triage_rules ORDER BY id")],
                "imported_phone_rules": read_phone_rules(copy),
                "rules_to_send_to_phone": phone_export_document(copy),
                "published_team_rules": team.rules(copy),
            }
            archive.writestr("rules-and-labels.json", json.dumps(metadata, indent=2))
    return archive_path


class DashboardHandler(BaseHTTPRequestHandler):
    def send_data(self, status, content_type, data):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' https://tile.openstreetmap.org; object-src 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, status, value):
        self.send_data(status, "application/json", json.dumps(value).encode())

    def allows_public_team_request(self, path):
        public_host = os.environ.get("TEAM_PUBLIC_HOST", "").strip().rstrip(".").casefold()
        host = self.headers.get("Host", "").split(":", 1)[0].rstrip(".").casefold()
        if public_host and host == public_host and (self.command, path) not in TEAM_PHONE_ROUTES:
            self.send_json(404, {"error": "Page not found."})
            return False
        return True

    def do_GET(self):
        url = urlsplit(self.path)
        if not self.allows_public_team_request(url.path):
            return
        if url.path == "/api/sensor-admin":
            self.sensor_request()
            return
        if url.path == "/api/sensor-status":
            with closing(sensors.connect(DATA)) as db:
                self.send_json(200, sensors.status_overview(db))
            return
        if url.path.startswith(("/api/team/v1/", "/api/team-admin/")):
            self.team_request(url.path, write=False)
            return
        if url.path in ASSETS:
            filename, mime = ASSETS[url.path]
            self.send_data(200, mime, (ROOT / "static" / filename).read_bytes())
            return
        with closing(connect()) as db:
            if url.path == "/api/archive-stats":
                self.send_json(200, archive_stats(db))
                return
            if url.path == "/api/snapshot-compare":
                params = parse_qs(url.query)
                ids = [params.get(side, [""])[0] for side in ("left", "right")]
                if ids[0] == ids[1] or not all(re.fullmatch(r"\d{1,15}", item) for item in ids):
                    self.send_json(400, {"error": "Select two different snapshots."})
                    return
                try:
                    self.send_json(200, compare_snapshots(db, *map(int, ids)))
                except ValueError as error:
                    self.send_json(400, {"error": str(error)})
                return
            if url.path == "/api/archive.zip":
                with tempfile.TemporaryDirectory(dir=DATA) as directory:
                    export = write_archive(db, Path(directory))
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Disposition", 'attachment; filename="wireless-archive.zip"')
                    self.send_header("Content-Length", str(export.stat().st_size))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    with export.open("rb") as source:
                        shutil.copyfileobj(source, self.wfile)
                return
            if url.path == "/api/snapshots":
                rows = db.execute("""
                    SELECT s.id, s.filename, s.captured_at, s.time_source, s.sensor_id, s.source_name, COUNT(*) AS total,
                           SUM(r.radio = 'WIFI') AS wifi, SUM(r.radio = 'BLE') AS ble,
                           SUM(r.radio = 'CLASSIC') AS classic, SUM(r.hint <> '') AS hints
                    FROM snapshots s JOIN readings r ON r.snapshot_id = s.id
                    GROUP BY s.id ORDER BY s.captured_at DESC, s.id DESC
                """)
            elif re.fullmatch(r"/api/snapshots/\d{1,15}", url.path):
                register_phone_rule_matcher(db)
                rows = db.execute("""
                    SELECT radio, rssi, age, samples, name, hint, address, classification, measurement,
                           export_visibility, export_followed, export_visibility_reason,
                           phone_state(radio, name, name_key, name_exported,
                                       address, company_ids, service_ids) AS phone_state
                    FROM readings WHERE snapshot_id = ?
                    ORDER BY rssi IS NULL, rssi DESC
                """, (int(url.path.rsplit("/", 1)[1]),))
            elif url.path == "/api/inventory":
                self.send_json(200, inventory(db, parse_qs(url.query)))
                return
            elif url.path == "/api/reception-map":
                try:
                    self.send_json(200, reception_map(db, parse_qs(url.query)))
                except ValueError as error:
                    self.send_json(400, {"error": str(error)})
                return
            elif url.path == "/api/triage-rules":
                rules = [dict(row) for row in db.execute("SELECT id, field, value, state FROM triage_rules ORDER BY id")]
                self.send_json(200, {"rules": rules, "types": [name for name, _ in TYPE_PATTERNS] + ["Unknown"]})
                return
            elif url.path == "/api/phone-rules":
                self.send_json(200, read_phone_rules(db))
                return
            elif url.path == "/api/phone-export":
                self.send_json(200, phone_export_document(db))
                return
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
            data = [dict(row) for row in rows]
            if url.path.startswith("/api/snapshots/"):
                exact = phone_exact_rules(db)
                for row in data:
                    row.update(signal_type(row["name"], row["hint"]))
                    row["classification"] = json.loads(row["classification"]) if row["classification"] else None
                    row["measurement"] = json.loads(row["measurement"]) if row["measurement"] else None
                    radio, name, address = row["radio"], row["name"].casefold(), row["address"]
                    field = "WIFI_ADDRESS" if radio == "WIFI" else "BLUETOOTH_ADDRESS"
                    row["rule_actions"] = {
                        "name": exact.get((radio, "NAME", name)) or exact.get(("", "NAME", name)),
                        "address": exact.get((radio, field, address)) or exact.get(("", field, address)),
                    }
            self.send_json(200, data)

    def do_POST(self):
        path = urlsplit(self.path).path
        if not self.allows_public_team_request(path):
            return
        if path == "/api/sensor-admin":
            self.sensor_request()
            return
        if path.startswith(("/api/team/v1/", "/api/team-admin/")):
            self.team_request(path, write=True)
            return
        if path == "/api/wigle/lookup":
            self.lookup_wigle()
            return
        if path == "/api/phone-rules":
            self.upload_phone_rules()
            return
        if path == "/api/phone-export":
            self.update_phone_export()
            return
        if path in {"/api/triage-rules", "/api/triage-rules/apply"}:
            self.update_triage_rules(path)
            return
        if path == "/api/signal-bulk":
            self.save_bulk_state()
            return
        if path == "/api/signal-label":
            self.save_signal_label()
            return
        if path != "/api/snapshots":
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

    def sensor_request(self):
        try:
            team.admin(self.headers)
            payload = {"action": "list"}
            if self.command == "POST":
                if self.headers.get_content_type() != "application/json":
                    self.send_json(415, {"error": "Send JSON."})
                    return
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192:
                    self.send_json(413, {"error": "Sensor request exceeds the size limit."})
                    return
                self.connection.settimeout(5)
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ValueError
            action = payload.get("action")
            with closing(sensors.connect(DATA)) as db:
                if action == "list":
                    result = sensors.list_sensors(db)
                elif action == "save":
                    result = sensors.save(db, payload)
                elif action == "remove":
                    sensors.remove(db, payload.get("id"))
                    result = {"removed": True}
                elif action == "archive":
                    sensor_id = sensors.get(db, payload.get("id"))["id"]
                    capture = db.execute("SELECT * FROM sensor_captures WHERE sensor_id=? AND id=?",
                                         (sensor_id, payload.get("capture_id"))).fetchone()
                    if capture is None:
                        raise sensors.SensorError("This capture is unavailable.")
                    details = json.loads(capture["payload"])
                    if not details["readings"]:
                        raise sensors.SensorError("This capture contains no observations.")
                    snapshot_id = capture["snapshot_id"] or archive_sensor_capture(details)
                    with db:
                        db.execute("UPDATE sensor_captures SET pending=0, snapshot_id=? WHERE id=?",
                                   (snapshot_id, capture["id"]))
                    result = {"snapshot_id": snapshot_id}
                elif action == "history":
                    sensor_id = sensors.get(db, payload.get("id"))["id"]
                    with closing(connect()) as archive_db:
                        result = {"points": sensor_signal_history(archive_db, sensor_id, payload.get("address"),
                                                                   payload.get("frequency"))}
                elif action in ("latest", "collect", "start", "pause"):
                    result = sensors.collection_action(db, payload, action)
                elif action in ("test", "scan", "cancel", "file"):
                    result = sensors.run(db, payload, action)
                else:
                    raise sensors.SensorError("Unknown sensor action.")
            self.send_json(200, result)
        except team.TeamError as error:
            self.send_json(error.status, {"error": str(error)})
        except sensors.SensorError as error:
            self.send_json(400, {"error": str(error)})
        except (ValueError, TimeoutError):
            self.send_json(400, {"error": "Invalid sensor request."})

    def team_request(self, path, write):
        try:
            with closing(connect()) as db:
                if path.startswith("/api/team-admin/"):
                    team.admin(self.headers)
                    if not write and path.endswith("/events"):
                        self.send_json(200, team.map_points(db))
                        return
                    if not write and path.endswith("/members"):
                        rows = db.execute("SELECT id, name FROM team_members ORDER BY name")
                        self.send_json(200, {"members": [dict(row) for row in rows], "rules": len(team.rules(db))})
                        return
                    if write:
                        payload = self.team_body()
                        if path.endswith("/invite"):
                            result = team.invite(db, payload["name"])
                        elif path.endswith("/publish"):
                            result = team.publish(db, combined_phone_rules(db))
                        elif path.endswith("/revoke"):
                            with db:
                                db.execute("DELETE FROM team_members WHERE id = ?", (payload["id"],))
                            result = {"revoked": True}
                        else:
                            raise team.TeamError(404, "Unknown team action.")
                        self.send_json(200, result)
                        return
                elif path == "/api/team/v1/enroll" and write:
                    self.send_json(200, team.enroll(db, self.team_body()["code"]))
                    return
                elif path == "/api/team/v1/rules" and not write:
                    team.member(db, self.headers)
                    self.send_json(200, {"rules": team.rules(db)})
                    return
                elif path == "/api/team/v1/events" and write:
                    self.send_json(200, team.ingest(db, team.member(db, self.headers), self.team_body()))
                    return
                raise team.TeamError(404, "Unknown team action.")
        except team.TeamError as error:
            self.send_json(error.status, {"error": str(error)})
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            self.send_json(400, {"error": "Invalid team request."})

    def team_body(self):
        if self.headers.get_content_type() != "application/json":
            raise team.TeamError(415, "Send JSON.")
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 32_768:
            raise team.TeamError(413, "The team request is too large.")
        return json.loads(self.rfile.read(length))

    def lookup_wigle(self):
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "Send a JSON Wi-Fi address."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1024:
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            address = normalize_address(payload["address"])
            if not address:
                raise ValueError
        except (ValueError, TypeError, AttributeError, KeyError):
            self.send_json(400, {"error": "Choose a valid Wi-Fi access-point address."})
            return
        try:
            result = wigle_lookup(address)
        except WiGLEError as error:
            self.send_json(error.status, {"error": str(error)})
            return
        self.send_json(200, result)

    def upload_phone_rules(self):
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "Choose a rules JSON file."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BYTES:
                self.send_json(413, {"error": "Choose a rules file smaller than 4 MB."})
                return
            payload = self.rfile.read(length)
            if len(payload) != length:
                raise ValueError("Upload is incomplete.")
            with closing(connect()) as db:
                result = import_phone_rules(db, json.loads(payload))
        except (ValueError, TypeError) as error:
            self.send_json(400, {"error": str(error)})
            return
        self.send_json(200, result)

    def update_phone_export(self):
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "Send a JSON rule."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 32_768:
                raise ValueError("Invalid phone rule.")
            payload = json.loads(self.rfile.read(length))
            with closing(connect()) as db:
                status = save_phone_export_rule(db, payload)
        except (KeyError, TypeError, AttributeError):
            self.send_json(400, {"error": "Invalid phone rule."})
            return
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
            return
        self.send_json(200, {"status": status})

    def update_triage_rules(self, path):
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "Send a JSON rule request."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError
            if path.endswith("/apply"):
                with closing(connect()) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    count = apply_triage_rules(db)
                self.send_json(200, {"updated": count})
                return
            if "remove" in payload:
                rule_id = int(payload["remove"])
                with closing(connect()) as db, db:
                    db.execute("DELETE FROM triage_rules WHERE id = ?", (rule_id,))
                self.send_json(200, {"removed": rule_id})
                return
            field, state = payload["field"], payload["state"]
            value = payload["value"].strip()
            if field not in {"name", "type", "regex"} or state not in {"known", "ignored"} or not 1 <= len(value) <= 120:
                raise ValueError
            if field == "type" and value not in {name for name, _ in TYPE_PATTERNS} | {"Unknown"}:
                raise ValueError
            if field == "name":
                value = value.casefold()
            if field == "regex":
                try:
                    compile_name_pattern(value)
                except re2.error:
                    self.send_json(400, {"error": "Enter a valid RE2 regular expression. For example, ^UKNOWN_ matches that prefix."})
                    return
            with closing(connect()) as db, db:
                cursor = db.execute("INSERT OR IGNORE INTO triage_rules(field, value, state) VALUES (?, ?, ?)",
                                    (field, value, state))
            self.send_json(201 if cursor.rowcount else 200, {"created": bool(cursor.rowcount)})
        except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
            self.send_json(400, {"error": "Choose a name, regex, or device type and a valid action."})

    def save_signal_label(self):
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "Send a JSON label."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16_384:
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            name = payload["name"].strip().casefold()
            radio, state, alias = payload["radio"], payload["state"], payload["alias"].strip()
            if not name or len(name) > 4096 or radio not in RADIOS or state not in SIGNAL_STATES or len(alias) > 80:
                raise ValueError
        except (ValueError, TypeError, AttributeError, KeyError):
            self.send_json(400, {"error": "Invalid signal label."})
            return
        with closing(connect()) as db, db:
            if not db.execute("SELECT 1 FROM readings WHERE name_key = ? AND radio = ?", (name, radio)).fetchone():
                self.send_json(404, {"error": "Signal name is no longer available."})
                return
            db.execute("""
                INSERT INTO signal_labels(name_key, radio, alias, state) VALUES (?, ?, ?, ?)
                ON CONFLICT(name_key, radio) DO UPDATE SET alias = excluded.alias, state = excluded.state
            """, (name, radio, alias, state))
        self.send_json(200, {"alias": alias, "state": state})

    def save_bulk_state(self):
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "Send a JSON selection."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BYTES:
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            state = payload["state"]
            if state not in {"known", "ignored"}:
                raise ValueError
            filters = payload.get("filters")
            if filters is not None:
                allowed = {"q", "view", "type", "snapshot", "scope"}
                if not isinstance(filters, dict) or any(
                    key not in allowed or not isinstance(value, str) for key, value in filters.items()
                ):
                    raise ValueError
            else:
                signals = payload["signals"]
                if not isinstance(signals, list) or not signals:
                    raise ValueError
                keys = set()
                for signal in signals:
                    name, radio = signal["name"].strip().casefold(), signal["radio"]
                    if not name or len(name) > 4096 or radio not in RADIOS:
                        raise ValueError
                    keys.add((name, radio))
        except (ValueError, TypeError, AttributeError, KeyError):
            self.send_json(400, {"error": "Invalid bulk signal selection."})
            return
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if filters is not None:
                matched, _ = matching_signals(db, {key: [value] for key, value in filters.items()})
                keys = {(row["name_key"], row["radio"]) for row in matched}
            before = db.total_changes
            db.executemany("""
                INSERT INTO signal_labels(name_key, radio, state)
                SELECT ?, ?, ?
                WHERE EXISTS (SELECT 1 FROM readings WHERE name_key = ? AND radio = ?)
                ON CONFLICT(name_key, radio) DO UPDATE SET state = excluded.state
                WHERE signal_labels.state <> excluded.state
            """, ((name, radio, state, name, radio) for name, radio in keys))
            updated = db.total_changes - before
        self.send_json(200, {"updated": updated})


if __name__ == "__main__":
    initialize()
    address = os.environ.get("DASHBOARD_BIND", "127.0.0.1")
    port = int(os.environ.get("DASHBOARD_PORT", "8080"))
    print(f"Wireless dashboard on {address}:{port}", flush=True)
    with ThreadingHTTPServer((address, port), DashboardHandler) as server:
        server.serve_forever()
