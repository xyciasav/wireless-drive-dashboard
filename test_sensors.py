import json
import os
import socket
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet

import sensors


class SensorTests(unittest.TestCase):
    def setUp(self):
        self.config = dict(name="Test sensor", type="mikrotik", host="10.0.0.140", protocol="api",
                           port=8728, username="collector", password="test-only", interface="wlan1",
                           duration=5, interval=60)
        self.environment = patch.dict(os.environ, {
            "SENSOR_ALLOWED_NETWORKS": "10.0.0.140/32",
            "SENSOR_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_settings_and_secret_are_separate_and_edit_keeps_secret(self):
        with tempfile.TemporaryDirectory() as directory, closing(sensors.connect(Path(directory))) as db:
            sensor_id = sensors.save(db, self.config)["id"]
            self.assertNotIn("password", json.dumps(sensors.list_sensors(db)))
            first = sensors.get(db, sensor_id)["secret"]
            self.assertNotIn(b"test-only", first)
            overview = sensors.status_overview(db)[0]
            self.assertEqual(overview["name"], "Test sensor")
            self.assertEqual(overview["state"], "Awaiting connection test")
            self.assertTrue({"host", "username", "password", "secret", "status"}.isdisjoint(overview))
            sensors.save(db, dict(self.config, id=sensor_id, name="Renamed", password=""))
            self.assertEqual(sensors.get(db, sensor_id)["secret"], first)

    def test_targets_and_ports_must_be_explicitly_allowed(self):
        for changes in ({"host": "10.0.0.139"}, {"host": "127.0.0.1"}, {"port": 80}):
            with self.subTest(changes=changes), self.assertRaises(sensors.SensorError):
                sensors.settings(dict(self.config, **changes))

    def test_successful_bench_scan_creates_an_unarchived_preview(self):
        report = {"checks": {"scan": {"terminal": "!done", "elapsed_ms": 5000, "rows": [
            {"address": "12:34:56:78:9a:bc", "ssid": "Bench", "sig": "-60"}
        ]}}}
        with tempfile.TemporaryDirectory() as directory, closing(sensors.connect(Path(directory))) as db:
            saved = sensors.save(db, dict(self.config, archive=True))
            with (patch.object(sensors, "diagnose", return_value=report),
                  patch.object(sensors, "LAST_START", -100), patch.object(sensors, "NEXT_START", 0)):
                result = sensors.run(db, saved, "scan")
            capture = sensors.collection_action(db, saved, "latest")["capture"]
            self.assertEqual(capture["id"], result["capture_id"])
            self.assertEqual(capture["collection_mode"], "manual-diagnostic")
            self.assertEqual(db.execute("SELECT pending FROM sensor_captures").fetchone()[0], 0)

    def test_api_preserves_blank_and_long_ssids_and_reports_tagged_terminal(self):
        client, peer = socket.socketpair()
        with client, peer:
            name = "Long SSID with spaces and punctuation"
            peer.sendall(sensors.packet(["!re", "=ssid=" + name, "=sig=0", ".tag=scan"]) +
                         sensors.packet(["!re", "=ssid=", ".tag=scan"]) +
                         sensors.packet(["!done", ".tag=scan"]))
            result = sensors.RouterAPI(client).query("/interface/wireless/scan", [], "scan")
            self.assertEqual(result["rows"], [{"ssid": name, "sig": "0"}, {"ssid": ""}])
            self.assertEqual(result["terminals"], {"scan": "!done"})

    def test_api_timeout_is_bounded(self):
        client, peer = socket.socketpair()
        with client, peer:
            result = sensors.RouterAPI(client).query("/interface/wireless/scan", [], "scan", timeout=.02)
            self.assertIn("timed out", result["error"])
            self.assertNotIn("terminal", result)


if __name__ == "__main__":
    unittest.main()
