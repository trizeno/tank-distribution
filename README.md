# Trizeno Tank Distribution — many-to-many lineage

A small, deterministic HTTP service backed by MongoDB for **Trizeno**, a milk production and distribution system.
It demonstrates a **many-to-many (M:N)** data-lineage relationship: one **bulk tank** supplies many
**retailers**, and one retailer is supplied by many tanks. Each link is a **shipment**.

- Language: Python 3.9+, one runtime dependency: `pymongo`
- Storage: **MongoDB** (local server or MongoDB Atlas), database `trizeno_tank_distribution` by default
- Default port: `8004`

---

## 1. Domain

Processed milk is held in **bulk tanks** at Trizeno's plants. Every day, milk is dispatched from those tanks to
**retailers** (shops and outlets). A single tank is split across many retailers, and a busy retailer receives milk
from several tanks.

Each dispatch is recorded as a **shipment**: which tank, which retailer, how many litres, and on which date.
The shipment is the association entity that makes the many-to-many relationship traceable in both directions:

- **Recall**: a tank is found to be contaminated, so which retailers received milk from it, and how much?
- **Provenance**: a retailer reports a problem, so which tanks did its milk come from?

A tank can never ship more than it holds.

## 2. Lineage relationship: many-to-many

```
   TANKS                SHIPMENTS (links)           RETAILERS
   TANK-01 ──┬── SHP-0001  300 L ───────────► RET-001  FreshMart
   (1000 L)  ├── SHP-0002  250 L ───────────► RET-002  Daily Needs Store
             └── SHP-0005  150 L ───────────► RET-003  City Dairy Outlet
   TANK-02 ──┬── SHP-0003  200 L ───────────► RET-001  FreshMart
   (800 L)   └── SHP-0004  400 L ───────────► RET-003  City Dairy Outlet
```

Seed data shipments (tank → retailer):

| Shipment | Tank | Retailer | Litres |
|---|---|---|---|
| SHP-0001 | TANK-01 | RET-001 | 300 |
| SHP-0002 | TANK-01 | RET-002 | 250 |
| SHP-0003 | TANK-02 | RET-001 | 200 |
| SHP-0004 | TANK-02 | RET-003 | 400 |
| SHP-0005 | TANK-01 | RET-003 | 150 |

So `TANK-01` fans out to 3 retailers, and `RET-001` fans in from 2 tanks.

| Direction | Question answered | Endpoint |
|---|---|---|
| Forward (tank → retailers) | "Where did this tank's milk go?" (recall) | `GET /lineage/tank/{tank_id}` |
| Backward (retailer → tanks) | "Where did this retailer's milk come from?" (provenance) | `GET /lineage/retailer/{retailer_id}` |
| Whole graph | "Show every tank, retailer and link." | `GET /lineage/graph` |

How the M:N rule is modelled:

1. Tanks and retailers do not reference each other directly.
2. Each **shipment** holds one `tank_id` and one `retailer_id`. Any number of shipments may share either side.
3. The same tank–retailer pair may appear in several shipments (for example on different days); the lineage
   views add those up per counterparty.

## 3. Data model

### Tank

| Field | Type | Notes |
|---|---|---|
| `tank_id` | string | Assigned by the server: `TANK-01`, `TANK-02`, … |
| `name` | string | |
| `filled_on` | date `YYYY-MM-DD` | Shipments cannot be dispatched before this date |
| `volume_liters` | number > 0 | Milk the tank was filled with |
| `shipped_liters` | derived | Σ volume of this tank's shipments |
| `available_liters` | derived | `volume_liters − shipped_liters` |

### Retailer

| Field | Type | Notes |
|---|---|---|
| `retailer_id` | string | Assigned by the server: `RET-001`, `RET-002`, … |
| `name` | string | |
| `city` | string | |

### Shipment (association entity)

| Field | Type | Notes |
|---|---|---|
| `shipment_id` | string | Assigned by the server: `SHP-0001`, … |
| `tank_id` | string | Must exist |
| `retailer_id` | string | Must exist |
| `volume_liters` | number > 0 | Cannot exceed the tank's `available_liters` |
| `dispatched_on` | date `YYYY-MM-DD` | Cannot be before the tank's `filled_on` |

### Storage in MongoDB

| Collection | Key | Indexes |
|---|---|---|
| `tanks` | `_id` = `tank_id` | — |
| `retailers` | `_id` = `retailer_id` | — |
| `shipments` | `_id` = `shipment_id` | on `tank_id` and on `retailer_id` (both lineage directions) |
| `counters` | `_id` = counter name (`tank`, `retailer`, `shipment`) | — |

- Each document's `_id` is its business id, so a lookup by id is a primary-key read.
- Each document also stores a hidden `_seq` number used to return lists in creation order.
  `_id` and `_seq` are never returned by the API.
- New ids come from the `counters` collection using an atomic `$inc`, so they stay sequential across
  restarts and across processes. An id is only taken after the request passes validation, so a rejected
  request never leaves a gap.
- Derived values (totals, blends, remaining volume) are calculated from the stored documents on every read;
  they are never stored, so they cannot go stale.

## 4. Deterministic rules

- All numbers are rounded to 2 decimals.
- Lists are in creation order; `retailers` and `source_tanks` in lineage views are sorted by id.
- Ids are sequential; there are no random values, clocks or UUIDs.

## 5. Running

### 5.1 Install

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt          # pymongo
```

For a `mongodb+srv://` (Atlas) connection string, `pymongo` also needs `dnspython`, which `pip install "pymongo[srv]"` adds.

### 5.2 Configure

Settings come from environment variables; each one can also be passed as a command-line flag.

| Variable | Flag | Default | Meaning |
|---|---|---|---|
| `MONGODB_URI` | `--mongodb-uri` | `mongodb://localhost:27017` | MongoDB connection string |
| `MONGODB_DB` | `--db` | `trizeno_tank_distribution` | Database name |
| `PORT` | `--port` | `8004` | HTTP port |
| `HOST` | `--host` | `127.0.0.1` | Interface to listen on (`0.0.0.0` in a container) |

Keep credentials out of the code and out of git. Put them in your shell or in a local `.env` file (already in
`.gitignore`), for example:

```bash
export MONGODB_URI='mongodb+srv://<user>:<password>@<cluster-host>/'
```

A local MongoDB for development:

```bash
docker run -d --name trizeno-mongo -p 27017:27017 mongo:7
```

### 5.3 Start

```bash
python app.py              # use whatever is already in the database
python app.py --seed       # DROP this app's collections, then load the sample data below
```

The service pings MongoDB at start-up and exits with an error if it cannot connect. Data now survives restarts.
`--seed` only touches this app's own collections (and its `counters`) in the configured database.

### Sample data (`--seed`)

The shipments table in section 2 is the seed data.
Seed tanks: `TANK-01` Anand Bulk Tank 1 (1000 L), `TANK-02` Kheda Bulk Tank 2 (800 L), both filled 2026-12-01.
Seed retailers: `RET-001` FreshMart (Ahmedabad), `RET-002` Daily Needs Store (Vadodara), `RET-003` City Dairy Outlet (Surat).
All seed shipments are dispatched on 2026-12-02.

## 6. API

All requests and responses are JSON. Send `Content-Type: application/json` on `POST`.

| Method | Path | Purpose | Success |
|---|---|---|---|
| GET | `/health` | Liveness check | 200 |
| POST | `/tanks` | Register a filled bulk tank | 201 |
| GET | `/tanks` | List tanks with shipped/available volume | 200 |
| GET | `/tanks/{tank_id}` | Get one tank | 200 |
| POST | `/retailers` | Register a retailer | 201 |
| GET | `/retailers` | List retailers | 200 |
| GET | `/retailers/{retailer_id}` | Get one retailer | 200 |
| POST | `/shipments` | Dispatch milk from a tank to a retailer | 201 |
| GET | `/shipments` | List shipments | 200 |
| GET | `/shipments/{shipment_id}` | Get one shipment | 200 |
| GET | `/lineage/tank/{tank_id}` | Tank → its shipments and retailers | 200 |
| GET | `/lineage/retailer/{retailer_id}` | Retailer → its shipments and source tanks | 200 |
| GET | `/lineage/graph` | All nodes (tanks, retailers) and edges (shipments) | 200 |

### GET /health

```json
{ "status": "ok", "app": "trizeno-tank-distribution", "relationship": "many-to-many", "database": "mongodb" }
```

### POST /tanks

Request:

```json
{ "name": "Nadiad Bulk Tank 3", "filled_on": "2026-12-02", "volume_liters": 600 }
```

Response `201` (with seed data loaded):

```json
{
  "tank_id": "TANK-03",
  "name": "Nadiad Bulk Tank 3",
  "filled_on": "2026-12-02",
  "volume_liters": 600.0,
  "shipped_liters": 0.0,
  "available_liters": 600.0
}
```

### GET /tanks · GET /tanks/{tank_id}

`GET /tanks/TANK-01` on seed data, response `200`:

```json
{
  "tank_id": "TANK-01",
  "name": "Anand Bulk Tank 1",
  "filled_on": "2026-12-01",
  "volume_liters": 1000.0,
  "shipped_liters": 700.0,
  "available_liters": 300.0
}
```

### POST /retailers

Request:

```json
{ "name": "Corner Milk Booth", "city": "Rajkot" }
```

Response `201`:

```json
{ "retailer_id": "RET-004", "name": "Corner Milk Booth", "city": "Rajkot" }
```

### GET /retailers · GET /retailers/{retailer_id}

`{ "retailers": [ <Retailer>, ... ] }` and a single Retailer. Unknown id: `404`.

### POST /shipments

Request:

```json
{ "tank_id": "TANK-02", "retailer_id": "RET-002", "volume_liters": 150, "dispatched_on": "2026-12-03" }
```

Response `201`:

```json
{
  "shipment_id": "SHP-0006",
  "tank_id": "TANK-02",
  "retailer_id": "RET-002",
  "volume_liters": 150.0,
  "dispatched_on": "2026-12-03"
}
```

Asking for more than the tank holds (`TANK-01`, 500 L, with 300 L available), response `422`:

```json
{
  "error": {
    "code": "insufficient_volume",
    "message": "500.0 L requested but 'TANK-01' has only 300.0 L available"
  }
}
```

### GET /shipments · GET /shipments/{shipment_id}

`{ "shipments": [ <Shipment>, ... ] }` and a single Shipment. Unknown id: `404`.

### GET /lineage/tank/{tank_id}

`GET /lineage/tank/TANK-02` (after `SHP-0006` above), response `200`:

```json
{
  "relationship": "many-to-many",
  "tank": {
    "tank_id": "TANK-02",
    "name": "Kheda Bulk Tank 2",
    "filled_on": "2026-12-01",
    "volume_liters": 800.0,
    "shipped_liters": 750.0,
    "available_liters": 50.0
  },
  "shipments": [
    { "shipment_id": "SHP-0003", "tank_id": "TANK-02", "retailer_id": "RET-001", "volume_liters": 200.0, "dispatched_on": "2026-12-02" },
    { "shipment_id": "SHP-0004", "tank_id": "TANK-02", "retailer_id": "RET-003", "volume_liters": 400.0, "dispatched_on": "2026-12-02" },
    { "shipment_id": "SHP-0006", "tank_id": "TANK-02", "retailer_id": "RET-002", "volume_liters": 150.0, "dispatched_on": "2026-12-03" }
  ],
  "retailers": [
    { "retailer_id": "RET-001", "name": "FreshMart", "city": "Ahmedabad", "received_liters": 200.0 },
    { "retailer_id": "RET-002", "name": "Daily Needs Store", "city": "Vadodara", "received_liters": 150.0 },
    { "retailer_id": "RET-003", "name": "City Dairy Outlet", "city": "Surat", "received_liters": 400.0 }
  ]
}
```

### GET /lineage/retailer/{retailer_id}

`GET /lineage/retailer/RET-001`, response `200`:

```json
{
  "relationship": "many-to-many",
  "retailer": { "retailer_id": "RET-001", "name": "FreshMart", "city": "Ahmedabad" },
  "shipments": [
    { "shipment_id": "SHP-0001", "tank_id": "TANK-01", "retailer_id": "RET-001", "volume_liters": 300.0, "dispatched_on": "2026-12-02" },
    { "shipment_id": "SHP-0003", "tank_id": "TANK-02", "retailer_id": "RET-001", "volume_liters": 200.0, "dispatched_on": "2026-12-02" }
  ],
  "source_tanks": [
    { "tank_id": "TANK-01", "name": "Anand Bulk Tank 1", "filled_on": "2026-12-01", "volume_liters": 1000.0, "supplied_liters": 300.0 },
    { "tank_id": "TANK-02", "name": "Kheda Bulk Tank 2", "filled_on": "2026-12-01", "volume_liters": 800.0, "supplied_liters": 200.0 }
  ],
  "total_received_liters": 500.0
}
```

### GET /lineage/graph

Response `200` on seed data:

```json
{
  "relationship": "many-to-many",
  "nodes": [
    { "id": "TANK-01", "type": "tank" },
    { "id": "TANK-02", "type": "tank" },
    { "id": "RET-001", "type": "retailer" },
    { "id": "RET-002", "type": "retailer" },
    { "id": "RET-003", "type": "retailer" }
  ],
  "edges": [
    { "from": "TANK-01", "to": "RET-001", "via": "SHP-0001", "volume_liters": 300.0 },
    { "from": "TANK-01", "to": "RET-002", "via": "SHP-0002", "volume_liters": 250.0 },
    { "from": "TANK-02", "to": "RET-001", "via": "SHP-0003", "volume_liters": 200.0 },
    { "from": "TANK-02", "to": "RET-003", "via": "SHP-0004", "volume_liters": 400.0 },
    { "from": "TANK-01", "to": "RET-003", "via": "SHP-0005", "volume_liters": 150.0 }
  ]
}
```

## 7. Errors

Every error has the same shape:

```json
{ "error": { "code": "<code>", "message": "<human readable explanation>" } }
```

| Status | Code | When |
|---|---|---|
| 400 | `invalid_json` | Body is not a JSON object |
| 400 | `validation_error` | A field is missing or has the wrong type or range |
| 404 | `not_found` | Unknown tank, retailer, shipment or route |
| 405 | `method_not_allowed` | Known path, wrong HTTP method |
| 503 | `database_unavailable` | MongoDB could not be reached or returned an error |
| 422 | `invalid_date` | `dispatched_on` is before the tank's `filled_on` |
| 422 | `insufficient_volume` | The tank does not have enough milk left |

## 8. Example session with curl

```bash
python app.py --seed &
curl -s localhost:8004/lineage/graph
curl -s -X POST localhost:8004/shipments -H 'Content-Type: application/json' \
     -d '{"tank_id":"TANK-02","retailer_id":"RET-002","volume_liters":150,"dispatched_on":"2026-12-03"}'
curl -s localhost:8004/lineage/retailer/RET-002
```

## 9. Tests

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m unittest -v
```

By default the tests run against `mongomock`, an in-memory stand-in for MongoDB, so no server is needed.
To run the same tests against a real MongoDB, set `TRIZENO_TEST_MONGODB_URI`. The tests then use the database
`trizeno_tank_distribution_test`, reset it before each test and drop it at the end; they never touch `trizeno_tank_distribution`.

```bash
TRIZENO_TEST_MONGODB_URI='mongodb://localhost:27017' python -m unittest -v
```

## 10. Files

| File | Purpose |
|---|---|
| `app.py` | The whole service: HTTP plumbing, MongoDB store, domain rules, routes, seed data |
| `test_app.py` | `unittest` suite (mongomock by default, real MongoDB optional) |
| `requirements.txt` | Runtime dependency (`pymongo`) |
| `requirements-dev.txt` | Test dependency (`mongomock`) |
| `README.md` | This document |
