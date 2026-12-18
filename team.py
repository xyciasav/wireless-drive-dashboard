import hashlib
import hmac
import json
import os
import secrets
import time
import uuid


DAY_MS = 86_400_000
EVENTS = {"FIRST_MATCH", "RETURNED", "STRONGER"}
SCHEMA = """
    CREATE TABLE IF NOT EXISTS team_invites (
        digest TEXT PRIMARY KEY, name TEXT NOT NULL, expires INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS team_members (
        digest TEXT PRIMARY KEY, id TEXT UNIQUE NOT NULL, name TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS team_rules (
        id INTEGER PRIMARY KEY CHECK(id = 1), rules TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS team_events (
        member_id TEXT NOT NULL, event_id TEXT NOT NULL, name TEXT NOT NULL,
        rule_id TEXT NOT NULL, label TEXT NOT NULL, time_ms INTEGER NOT NULL,
        latitude REAL NOT NULL, longitude REAL NOT NULL, accuracy INTEGER NOT NULL,
        rssi INTEGER, event TEXT NOT NULL, PRIMARY KEY(member_id,event_id)
    );
    CREATE INDEX IF NOT EXISTS team_events_latest ON team_events(time_ms DESC);
"""


class TeamError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def now_ms():
    return time.time_ns() // 1_000_000


def bearer(headers):
    value = headers.get("Authorization", "")
    return value[7:] if value.startswith("Bearer ") else ""


def admin(headers):
    expected = os.environ.get("TEAM_ADMIN_TOKEN", "")
    if len(expected) < 32:
        raise TeamError(503, "Configure a TEAM_ADMIN_TOKEN of at least 32 characters in Portainer.")
    supplied = bearer(headers)
    if not hmac.compare_digest(digest(supplied), digest(expected)):
        raise TeamError(401, "The team admin token did not match.")


def member(db, headers):
    token = bearer(headers)
    row = db.execute("SELECT id, name FROM team_members WHERE digest = ?", (digest(token),)).fetchone()
    if row is None:
        raise TeamError(401, "This phone is no longer invited to the team.")
    return row


def invite(db, name):
    name = name.strip()
    if not 1 <= len(name) <= 48:
        raise TeamError(400, "Enter a name of up to 48 characters.")
    code = secrets.token_urlsafe(24)
    expires = now_ms() + DAY_MS
    with db:
        db.execute("DELETE FROM team_invites WHERE expires < ?", (now_ms(),))
        db.execute("INSERT INTO team_invites VALUES (?, ?, ?)", (digest(code), name, expires))
    return {"code": code, "expires": expires}


def enroll(db, code):
    token, member_id = secrets.token_urlsafe(32), str(uuid.uuid4())
    with db:
        row = db.execute("DELETE FROM team_invites WHERE digest = ? AND expires >= ? RETURNING name",
                         (digest(code.strip()), now_ms())).fetchone()
        if row is None:
            raise TeamError(404, "This invitation has expired or was already used.")
        db.execute("INSERT INTO team_members VALUES (?, ?, ?)", (digest(token), member_id, row["name"]))
    return {"token": token, "name": row["name"], "rules": rules(db)}


def rules(db):
    row = db.execute("SELECT rules FROM team_rules WHERE id = 1").fetchone()
    return json.loads(row["rules"]) if row else []


def publish(db, by_matcher):
    published = [{"id": digest(json.dumps(key, ensure_ascii=False))[:32], **rule}
                 for key, rule in by_matcher.items()]
    with db:
        db.execute("INSERT OR REPLACE INTO team_rules VALUES (1, ?)", (json.dumps(published),))
    return {"count": len(published)}


def ingest(db, reporter, payload):
    batch = payload["events"]
    if not isinstance(batch, list) or not 1 <= len(batch) <= 50:
        raise TeamError(400, "Send between 1 and 50 watch sightings.")
    accepted, rows = [], []
    now = now_ms()
    with db:
        db.execute("BEGIN IMMEDIATE")
        # Serialize inserts against a concurrent revocation.
        if not db.execute("SELECT 1 FROM team_members WHERE id = ?", (reporter["id"],)).fetchone():
            raise TeamError(401, "This phone is no longer invited to the team.")
        watches = {rule["id"]: rule["label"] for rule in rules(db) if not rule["mute"]}
        for item in batch:
            event_id = item["id"]
            if str(uuid.UUID(event_id)) != event_id:
                raise TeamError(400, "Invalid sighting ID.")
            at, lat, lon = item["time_ms"], item["latitude"], item["longitude"]
            accuracy, rssi, event = item["accuracy"], item["rssi"], item["event"]
            if (type(at) is not int or at > now + 120_000
                    or type(lat) not in {int, float} or not -90 <= lat <= 90
                    or type(lon) not in {int, float} or not -180 <= lon <= 180
                    or type(accuracy) is not int or not 0 <= accuracy <= 250
                    or (rssi is not None and (type(rssi) is not int or not -200 <= rssi <= 200))
                    or not isinstance(event, str) or event not in EVENTS):
                raise TeamError(400, "Invalid watch sighting.")
            rule_id = item["rule_id"]
            label = watches.get(rule_id)
            if label is not None and at >= now - 7 * DAY_MS:
                rows.append((reporter["id"], event_id, reporter["name"], rule_id, label, at,
                             round(lat, 5), round(lon, 5), accuracy, rssi, event))
            accepted.append(event_id)
        db.executemany("INSERT OR IGNORE INTO team_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        db.execute("DELETE FROM team_events WHERE time_ms < ?", (now - 30 * DAY_MS,))
        placeholders = ",".join("?" for _ in accepted)
        on_map = [row["event_id"] for row in db.execute(
            f"SELECT event_id FROM team_events WHERE member_id = ? AND event_id IN ({placeholders})",
            (reporter["id"], *accepted))]
    return {"acknowledged": accepted, "on_map": on_map}


def map_points(db):
    rows = [dict(row) for row in db.execute("""
        SELECT event_id AS id, name AS reporter, label AS name, time_ms, latitude, longitude, accuracy, rssi, event
        FROM team_events WHERE time_ms >= ? ORDER BY time_ms DESC LIMIT 1001
    """, (now_ms() - 30 * DAY_MS,))]
    return {"points": list(reversed(rows[:1000])), "limited": len(rows) > 1000}
