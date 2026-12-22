import csv
import io
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from cryptography.fernet import Fernet

import collector
import sensors
import server


class CollectorTests(unittest.TestCase):
    def test_manual_collection_preview_and_optional_archive(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(server, "DATA", Path(directory)), patch.dict(
            "os.environ", {"SENSOR_ALLOWED_NETWORKS": "10.0.0.140/32",
                           "SENSOR_ENCRYPTION_KEY": Fernet.generate_key().decode()}
        ):
            server.initialize()
            with closing(sensors.connect(server.DATA)) as db:
                config = dict(name="Receiver", type="mikrotik", host="10.0.0.140", protocol="api-ssl",
                              port=8729, username="collector", password="test-only", interface="wlan1",
                              duration=5, interval=60)
                sensor = sensors.save(db, config)
                collector.tick(db)
                self.assertIsNone(sensors.collection_action(db, sensor, "latest")["capture"])
                sensors.collection_action(db, sensor, "collect")
                report = {"checks": {"firmware": {"rows": [{"current-firmware": "6.49.24"}]},
                          "scan": {"terminal": "!done", "elapsed_ms": 5000, "rows": [
                              {"address": "12:34:56:78:9a:bc", "ssid": "Bench", "sig": "-60"}
                          ]}}}
                with patch.object(sensors, "diagnose", return_value=report) as diagnose:
                    collector.tick(db)
                    diagnose.assert_called_once()
                preview = sensors.collection_action(db, sensor, "latest")
                self.assertIsNone(preview["snapshot_id"])
                with db:
                    db.execute("UPDATE sensor_captures SET pending=1 WHERE id=?", (preview["capture"]["id"],))
                collector.tick(db)
                self.assertIsNotNone(sensors.collection_action(db, sensor, "latest")["snapshot_id"])
                sensors.collection_action(db, sensor, "start")
                sensors.collection_action(db, sensor, "pause")
                self.assertFalse(sensors.list_sensors(db)[0]["automatic"])

    def test_summary_archive_retries_and_legacy_import(self):
        addr = "12:34:56:78:9a:bc"
        rows = sensors.summarize([
            {"address": addr, "channel": "2412/20/g", "ssid": "Long network name", "sig": "-70"},
            {"address": addr, "channel": "2412/20/gn", "ssid": "", "sig": "-63", "nf": "-95", "snr": "32"},
        ])
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["ssid"], rows[0]["sig"], rows[0]["reply_count"]), ("Long network name", "-63", 2))
        capture = {"id": "one", "sensor_id": "A", "source_name": "Bench", "ended_at": "2026-01-01T00:00:00+00:00",
                   "timestamp_source": "collector",
                   "capture_end_ms": 1767225600000, "receiver_location": [45, -122], "readings": rows}
        with tempfile.TemporaryDirectory() as directory, patch.object(server, "DATA", Path(directory)):
            server.initialize()
            server.initialize()
            self.assertEqual(server.archive_sensor_capture(capture), server.archive_sensor_capture(capture))
            server.archive_sensor_capture(dict(capture, id="two", sensor_id="B", receiver_location=[46, -123]))
            with closing(server.connect()) as db:
                payload = io.StringIO()
                writer = csv.writer(payload)
                writer.writerow(["observation", "radio", "rssi_dbm", "age_seconds", "sample_count"])
                writer.writerow([1, "WIFI", -80, 0, 1])
                server.import_snapshot(db, "legacy.csv", payload.getvalue().encode())
                self.assertEqual(db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 3)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM readings WHERE address=?", (addr,)).fetchone()[0], 2)
                stats = server.archive_stats(db)
                self.assertEqual((stats["observations"], stats["addresses"], stats["samples"]), (3, 1, 3))
                points = server.reception_map(db, {"scope": ["archive"], "sensor": ["B"]})["points"]
                self.assertEqual([(point["sensor_id"], point["latitude"]) for point in points], [("B", 46)])
                history = server.sensor_signal_history(db, "A", addr, 2412)
                self.assertEqual(len(history), 1)
                self.assertEqual((history[0]["rssi"], history[0]["noise"], history[0]["snr"]), (-63, -95, 32))
                self.assertEqual(server.sensor_signal_history(db, "A", addr, 2437), [])
                other = server.sensor_signal_history(db, "B", addr, 2412)
                self.assertNotEqual(history[0]["snapshot_id"], other[0]["snapshot_id"])
                compared = server.compare_snapshots(db, history[0]["snapshot_id"], other[0]["snapshot_id"])
                self.assertEqual(compared["overlap"], 1)
                self.assertEqual(compared["left"]["radios"], {"WIFI": 1})
                self.assertEqual(compared["left"]["location_points"], 1)
                self.assertEqual(compared["right"]["categories"], {"Unknown": 1})
                self.assertEqual(compared["strongest_shared"][0]["left_rssi"], -63)
                self.assertTrue(server.write_archive(db, Path(directory)).is_file())
            with closing(sensors.connect(Path(directory))) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM sensor_jobs").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
