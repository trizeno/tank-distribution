"""Tests for this app. Run with:  python -m unittest -v

By default the tests use `mongomock` (an in-memory MongoDB stand-in), so no
server is needed. Set TRIZENO_TEST_MONGODB_URI to run them against a real
MongoDB instead; they then use (and drop) the database named in TEST_DB.
"""
import json
import os
import threading
import unittest
import urllib.error
import urllib.request

from app import DEFAULT_DB, ROUTES, Store, build_server, seed

TEST_DB = DEFAULT_DB + "_test"


def open_test_db():
    uri = os.environ.get("TRIZENO_TEST_MONGODB_URI")
    if uri:
        from pymongo import MongoClient
        return MongoClient(uri, serverSelectionTimeoutMS=10000)[TEST_DB]
    import mongomock
    return mongomock.MongoClient()[TEST_DB]


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = open_test_db()

    @classmethod
    def tearDownClass(cls):
        cls.db.client.drop_database(TEST_DB)

    def setUp(self):
        self.store = Store(self.db)
        self.store.reset()
        seed(self.store)
        self.server = build_server(ROUTES, self.store, port=0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())


class ManyToManyTest(ApiTest):
    def test_health(self):
        self.assertEqual(self.call("GET", "/health")[1]["relationship"], "many-to-many")

    def test_tank_fans_out_to_many_retailers(self):
        b = self.call("GET", "/lineage/tank/TANK-01")[1]
        self.assertEqual([r["retailer_id"] for r in b["retailers"]], ["RET-001", "RET-002", "RET-003"])
        self.assertEqual((b["tank"]["shipped_liters"], b["tank"]["available_liters"]), (700.0, 300.0))

    def test_retailer_fans_in_from_many_tanks(self):
        b = self.call("GET", "/lineage/retailer/RET-001")[1]
        self.assertEqual([t["tank_id"] for t in b["source_tanks"]], ["TANK-01", "TANK-02"])
        self.assertEqual(b["total_received_liters"], 500.0)

    def test_graph(self):
        b = self.call("GET", "/lineage/graph")[1]
        self.assertEqual((len(b["nodes"]), len(b["edges"])), (5, 5))

    def test_overdraw_rejected(self):
        s, b = self.call("POST", "/shipments", {"tank_id": "TANK-02", "retailer_id": "RET-002",
                                                "volume_liters": 201, "dispatched_on": "2026-12-03"})
        self.assertEqual((s, b["error"]["code"]), (422, "insufficient_volume"))
        s, b = self.call("POST", "/shipments", {"tank_id": "TANK-02", "retailer_id": "RET-002",
                                                "volume_liters": 200, "dispatched_on": "2026-12-03"})
        self.assertEqual((s, b["shipment_id"]), (201, "SHP-0006"))

    def test_errors(self):
        self.assertEqual(self.call("POST", "/shipments", {"tank_id": "TANK-09", "retailer_id": "RET-001",
                                                          "volume_liters": 1, "dispatched_on": "2026-12-03"})[0], 404)
        self.assertEqual(self.call("POST", "/shipments", {"tank_id": "TANK-01"})[0], 400)


if __name__ == "__main__":
    unittest.main()
