"""Trizeno — see README.md. Python 3.9+, data persisted in MongoDB (pymongo)."""
# ---------------------------------------------------------------------------
# HTTP/JSON plumbing and MongoDB helpers. No randomness, no clock reads.
# ---------------------------------------------------------------------------
import argparse
import json
import os
import re
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer

from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

DEFAULT_MONGODB_URI = "mongodb://localhost:27017"
HIDDEN = {"_id": 0, "_seq": 0}   # internal fields never returned by the API


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def not_found(kind, ident):
    return ApiError(404, "not_found", f"{kind} '{ident}' does not exist")


def field(body, name, kind):
    """Read and validate one required field from a JSON body."""
    if name not in body:
        raise ApiError(400, "validation_error", f"'{name}' is required")
    value = body[name]
    if kind == "str":
        if not isinstance(value, str) or not value.strip():
            raise ApiError(400, "validation_error", f"'{name}' must be a non-empty string")
        return value.strip()
    if kind == "date":
        try:
            return date.fromisoformat(value).isoformat()
        except (TypeError, ValueError):
            raise ApiError(400, "validation_error", f"'{name}' must be a date in YYYY-MM-DD format")
    if kind in ("positive", "percent", "non_negative_int"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ApiError(400, "validation_error", f"'{name}' must be a number")
        if kind == "positive" and value <= 0:
            raise ApiError(400, "validation_error", f"'{name}' must be greater than 0")
        if kind == "percent" and not 0 <= value <= 100:
            raise ApiError(400, "validation_error", f"'{name}' must be between 0 and 100")
        if kind == "non_negative_int" and (not isinstance(value, int) or value < 0):
            raise ApiError(400, "validation_error", f"'{name}' must be a whole number >= 0")
        return round(float(value), 2) if kind != "non_negative_int" else value
    raise ValueError(kind)


def r2(x):
    return round(x + 0.0, 2)


class MongoStore:
    """Thin layer over one MongoDB database.

    * Every document's `_id` is its business id (e.g. BATCH-0001).
    * `_seq` keeps creation order; lists are sorted by it.
    * Ids come from the `counters` collection ($inc), so they are sequential
      and survive restarts.
    """
    COLLECTIONS = ()

    def __init__(self, db):
        self.db = db
        self.ensure_indexes()

    def ensure_indexes(self):
        pass

    def reset(self):
        for name in self.COLLECTIONS + ("counters",):
            self.db[name].drop()
        self.ensure_indexes()

    def next_seq(self, counter):
        doc = self.db.counters.find_one_and_update(
            {"_id": counter}, {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER)
        return doc["seq"]

    def insert(self, collection, doc_id, seq, doc):
        self.db[collection].insert_one(dict(doc, _id=doc_id, _seq=seq))
        return doc

    def get(self, collection, doc_id):
        return self.db[collection].find_one({"_id": doc_id}, HIDDEN)

    def find(self, collection, query=None):
        return list(self.db[collection].find(query or {}, HIDDEN).sort("_seq", 1))


def make_handler(routes, store):
    compiled = [(m, re.compile("^" + p + "$"), fn) for m, p, fn in routes]

    class Handler(BaseHTTPRequestHandler):
        server_version = "Trizeno/1.1"

        def log_message(self, fmt, *args):  # keep output quiet
            pass

        def _send(self, status, payload):
            data = json.dumps(payload, indent=2).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _dispatch(self, method):
            path = self.path.split("?", 1)[0].rstrip("/") or "/"
            try:
                allowed = False
                for m, rx, fn in compiled:
                    match = rx.match(path)
                    if not match:
                        continue
                    allowed = True
                    if m != method:
                        continue
                    body = {}
                    if method == "POST":
                        length = int(self.headers.get("Content-Length") or 0)
                        raw = self.rfile.read(length) if length else b"{}"
                        try:
                            body = json.loads(raw or b"{}")
                        except json.JSONDecodeError:
                            raise ApiError(400, "invalid_json", "request body must be valid JSON")
                        if not isinstance(body, dict):
                            raise ApiError(400, "invalid_json", "request body must be a JSON object")
                    status, payload = fn(store, *match.groups(), body=body)
                    return self._send(status, payload)
                if allowed:
                    raise ApiError(405, "method_not_allowed", f"{method} is not allowed on {path}")
                raise ApiError(404, "not_found", f"no route for {path}")
            except ApiError as e:
                self._send(e.status, {"error": {"code": e.code, "message": e.message}})
            except PyMongoError as e:
                self._send(503, {"error": {"code": "database_unavailable",
                                           "message": f"MongoDB error: {e.__class__.__name__}"}})

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return Handler


def build_server(routes, store, port, host="127.0.0.1"):
    return HTTPServer((host, port), make_handler(routes, store))


def main(name, routes, store_cls, seed_fn, default_port, default_db):
    ap = argparse.ArgumentParser(description=name)
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", default_port)))
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    ap.add_argument("--mongodb-uri", default=os.environ.get("MONGODB_URI", DEFAULT_MONGODB_URI))
    ap.add_argument("--db", default=os.environ.get("MONGODB_DB", default_db))
    ap.add_argument("--seed", action="store_true",
                    help="DROP this app's collections, then load the deterministic sample data")
    args = ap.parse_args()
    client = MongoClient(args.mongodb_uri, serverSelectionTimeoutMS=5000)
    client.admin.command("ping")  # fail fast if MongoDB is unreachable
    store = store_cls(client[args.db])
    if args.seed:
        store.reset()
        seed_fn(store)
    srv = build_server(routes, store, args.port, args.host)
    print(f"{name} listening on http://{args.host}:{args.port} "
          f"(db={args.db}, seed={'on' if args.seed else 'off'})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


# ---------------------------------------------------------------------------
# Domain: MANY-TO-MANY  —  Bulk Tanks  <->  Retailers   (via Shipments)
# One tank supplies many retailers, and one retailer is supplied by many
# tanks. The Shipment document is the association that carries the link.
# A tank cannot ship more milk than it holds.
# ---------------------------------------------------------------------------

DEFAULT_DB = "trizeno_tank_distribution"


class Store(MongoStore):
    COLLECTIONS = ("tanks", "retailers", "shipments")

    def ensure_indexes(self):
        self.db.shipments.create_index("tank_id")
        self.db.shipments.create_index("retailer_id")


def tank_view(store, tank):
    shipped = sum(s["volume_liters"] for s in store.find("shipments", {"tank_id": tank["tank_id"]}))
    return dict(tank, shipped_liters=r2(shipped), available_liters=r2(tank["volume_liters"] - shipped))


def find(store, collection, kind, ident):
    doc = store.get(collection, ident)
    if doc is None:
        raise not_found(kind, ident)
    return doc


def create_tank(store, body):
    tank = {
        "name": field(body, "name", "str"),
        "filled_on": field(body, "filled_on", "date"),
        "volume_liters": field(body, "volume_liters", "positive"),
    }
    seq = store.next_seq("tank")
    tank = {"tank_id": f"TANK-{seq:02d}", **tank}
    store.insert("tanks", tank["tank_id"], seq, tank)
    return 201, tank_view(store, tank)


def list_tanks(store, body):
    return 200, {"tanks": [tank_view(store, t) for t in store.find("tanks")]}


def get_tank(store, tank_id, body):
    return 200, tank_view(store, find(store, "tanks", "tank", tank_id))


def create_retailer(store, body):
    retailer = {
        "name": field(body, "name", "str"),
        "city": field(body, "city", "str"),
    }
    seq = store.next_seq("retailer")
    retailer = {"retailer_id": f"RET-{seq:03d}", **retailer}
    return 201, store.insert("retailers", retailer["retailer_id"], seq, retailer)


def list_retailers(store, body):
    return 200, {"retailers": store.find("retailers")}


def get_retailer(store, retailer_id, body):
    return 200, find(store, "retailers", "retailer", retailer_id)


def create_shipment(store, body):
    tank_id = field(body, "tank_id", "str")
    retailer_id = field(body, "retailer_id", "str")
    volume = field(body, "volume_liters", "positive")
    dispatched_on = field(body, "dispatched_on", "date")
    tank = find(store, "tanks", "tank", tank_id)
    find(store, "retailers", "retailer", retailer_id)
    if dispatched_on < tank["filled_on"]:
        raise ApiError(422, "invalid_date", "'dispatched_on' cannot be before the tank 'filled_on' date")
    available = tank_view(store, tank)["available_liters"]
    if volume > available:
        raise ApiError(422, "insufficient_volume",
                       f"{volume} L requested but '{tank_id}' has only {available} L available")
    seq = store.next_seq("shipment")
    shipment = {
        "shipment_id": f"SHP-{seq:04d}",
        "tank_id": tank_id,
        "retailer_id": retailer_id,
        "volume_liters": volume,
        "dispatched_on": dispatched_on,
    }
    return 201, store.insert("shipments", shipment["shipment_id"], seq, shipment)


def list_shipments(store, body):
    return 200, {"shipments": store.find("shipments")}


def get_shipment(store, shipment_id, body):
    return 200, find(store, "shipments", "shipment", shipment_id)


def lineage_from_tank(store, tank_id, body):
    tank = get_tank(store, tank_id, body)[1]
    ships = store.find("shipments", {"tank_id": tank_id})
    retailer_ids = sorted({s["retailer_id"] for s in ships})
    return 200, {
        "relationship": "many-to-many",
        "tank": tank,
        "shipments": ships,
        "retailers": [dict(store.get("retailers", r), received_liters=r2(sum(
            s["volume_liters"] for s in ships if s["retailer_id"] == r))) for r in retailer_ids],
    }


def lineage_from_retailer(store, retailer_id, body):
    retailer = get_retailer(store, retailer_id, body)[1]
    ships = store.find("shipments", {"retailer_id": retailer_id})
    tank_ids = sorted({s["tank_id"] for s in ships})
    return 200, {
        "relationship": "many-to-many",
        "retailer": retailer,
        "shipments": ships,
        "source_tanks": [dict(store.get("tanks", t), supplied_liters=r2(sum(
            s["volume_liters"] for s in ships if s["tank_id"] == t))) for t in tank_ids],
        "total_received_liters": r2(sum(s["volume_liters"] for s in ships)),
    }


def lineage_graph(store, body):
    nodes = [{"id": t["tank_id"], "type": "tank"} for t in store.find("tanks")] + \
            [{"id": r["retailer_id"], "type": "retailer"} for r in store.find("retailers")]
    edges = [{"from": s["tank_id"], "to": s["retailer_id"], "via": s["shipment_id"],
              "volume_liters": s["volume_liters"]} for s in store.find("shipments")]
    return 200, {"relationship": "many-to-many", "nodes": nodes, "edges": edges}


def health(store, body):
    store.db.command("ping")
    return 200, {"status": "ok", "app": "trizeno-tank-distribution", "relationship": "many-to-many",
                 "database": "mongodb"}


ROUTES = [
    ("GET", r"/health", health),
    ("POST", r"/tanks", create_tank),
    ("GET", r"/tanks", list_tanks),
    ("GET", r"/tanks/([^/]+)", get_tank),
    ("POST", r"/retailers", create_retailer),
    ("GET", r"/retailers", list_retailers),
    ("GET", r"/retailers/([^/]+)", get_retailer),
    ("POST", r"/shipments", create_shipment),
    ("GET", r"/shipments", list_shipments),
    ("GET", r"/shipments/([^/]+)", get_shipment),
    ("GET", r"/lineage/tank/([^/]+)", lineage_from_tank),
    ("GET", r"/lineage/retailer/([^/]+)", lineage_from_retailer),
    ("GET", r"/lineage/graph", lineage_graph),
]


def seed(store):
    """Deterministic sample data: two tanks, three retailers, five shipments."""
    create_tank(store, {"name": "Anand Bulk Tank 1", "filled_on": "2026-12-01", "volume_liters": 1000})
    create_tank(store, {"name": "Kheda Bulk Tank 2", "filled_on": "2026-12-01", "volume_liters": 800})
    create_retailer(store, {"name": "FreshMart", "city": "Ahmedabad"})
    create_retailer(store, {"name": "Daily Needs Store", "city": "Vadodara"})
    create_retailer(store, {"name": "City Dairy Outlet", "city": "Surat"})
    for tank, ret, vol in [("TANK-01", "RET-001", 300), ("TANK-01", "RET-002", 250),
                           ("TANK-02", "RET-001", 200), ("TANK-02", "RET-003", 400),
                           ("TANK-01", "RET-003", 150)]:
        create_shipment(store, {"tank_id": tank, "retailer_id": ret, "volume_liters": vol,
                                "dispatched_on": "2026-12-02"})


if __name__ == "__main__":
    main("Trizeno Tank Distribution (many-to-many)", ROUTES, Store, seed, 8004, DEFAULT_DB)
