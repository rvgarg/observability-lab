"""ticket-webhook: turns Grafana webhook notifications into ticket records.

POST /            Grafana alert notification (JSON). One ticket per alert instance.
GET  /tickets     all tickets, newest first (optional ?status=open|resolved)
GET  /tickets/<id>
GET  /healthz

Dedupe: an alert instance is identified by its Grafana fingerprint. While a ticket for that
fingerprint is open, repeated "firing" notifications only bump last_updated and notifications.
"resolved" closes the open ticket. A firing alert after a resolve opens a new ticket.
Stdlib only.
"""
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

DB_PATH = os.environ.get("TICKET_DB", "/data/tickets.db")
PORT = int(os.environ.get("PORT", "8088"))
MAX_BODY = 1 << 20
LOCK = threading.Lock()


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def log(event, **fields):
    print(json.dumps({"ts": now(), "event": event, **fields}), flush=True)


def db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fingerprint TEXT NOT NULL,
            alertname TEXT, severity TEXT, container TEXT, summary TEXT,
            value REAL, value_string TEXT,
            fired_at TEXT, resolved_at TEXT,
            status TEXT NOT NULL, notifications INTEGER NOT NULL DEFAULT 1,
            last_updated TEXT NOT NULL)""")


def number(alert):
    """Numeric value of the alert: the reduce expression B if present, else any number."""
    values = alert.get("values") or {}
    for key in ["B", *values]:
        v = values.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
    return None


def apply_alert(conn, alert):
    labels = alert.get("labels") or {}
    annotations = alert.get("annotations") or {}
    fp = alert.get("fingerprint") or json.dumps(labels, sort_keys=True)
    status = alert.get("status", "firing")
    stamp = now()
    open_row = conn.execute(
        "SELECT * FROM tickets WHERE fingerprint=? AND status='open' ORDER BY id DESC LIMIT 1",
        (fp,)).fetchone()
    if status == "resolved":
        if not open_row:
            return None, "ignored-resolved"
        conn.execute("UPDATE tickets SET status='resolved', resolved_at=?, last_updated=?, "
                     "notifications=notifications+1 WHERE id=?",
                     (alert.get("endsAt") or stamp, stamp, open_row["id"]))
        return open_row["id"], "resolved"
    if open_row:
        conn.execute("UPDATE tickets SET notifications=notifications+1, last_updated=?, "
                     "value=COALESCE(?, value), value_string=COALESCE(?, value_string), "
                     "summary=COALESCE(?, summary) WHERE id=?",
                     (stamp, number(alert), alert.get("valueString"),
                      annotations.get("summary"), open_row["id"]))
        return open_row["id"], "deduped"
    cur = conn.execute(
        "INSERT INTO tickets (fingerprint, alertname, severity, container, summary, value, "
        "value_string, fired_at, status, last_updated) VALUES (?,?,?,?,?,?,?,?, 'open', ?)",
        (fp, labels.get("alertname"), labels.get("severity", "unknown"), labels.get("name"),
         annotations.get("summary"), number(alert), alert.get("valueString"),
         alert.get("startsAt") or stamp, stamp))
    return cur.lastrowid, "created"


def handle_payload(payload):
    alerts = payload.get("alerts")
    if not isinstance(alerts, list):
        raise ValueError("payload has no alerts list")
    results = []
    with LOCK, db() as conn:
        for alert in alerts:
            if not isinstance(alert, dict):
                raise ValueError("alert is not an object")
            ticket_id, action = apply_alert(conn, alert)
            results.append({"ticket": ticket_id, "action": action})
    for r in results:
        log("alert_processed", **r)
    return results


def row_dict(row):
    return {k: row[k] for k in row.keys() if k != "fingerprint"} | {"fingerprint": row["fingerprint"]}


class Handler(BaseHTTPRequestHandler):
    def send_json(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        parts = [p for p in url.path.split("/") if p]
        if parts == ["healthz"]:
            return self.send_json(200, {"ok": True})
        with db() as conn:
            if parts == ["tickets"]:
                status = parse_qs(url.query).get("status", [None])[0]
                sql, args = "SELECT * FROM tickets", ()
                if status:
                    sql, args = sql + " WHERE status=?", (status,)
                rows = conn.execute(sql + " ORDER BY id DESC", args).fetchall()
                return self.send_json(200, {"tickets": [row_dict(r) for r in rows]})
            if len(parts) == 2 and parts[0] == "tickets" and parts[1].isdigit():
                row = conn.execute("SELECT * FROM tickets WHERE id=?", (int(parts[1]),)).fetchone()
                if row:
                    return self.send_json(200, row_dict(row))
        self.send_json(404, {"error": "not found"})

    def do_POST(self):
        if urlparse(self.path).path not in ("/", "/alert"):
            return self.send_json(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self.send_json(413, {"error": "body too large"})
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("payload is not an object")
            log("payload_received", payload=payload)
            results = handle_payload(payload)
        except (ValueError, json.JSONDecodeError) as err:
            log("payload_rejected", error=str(err))
            return self.send_json(400, {"error": str(err)})
        self.send_json(200, {"results": results})

    def log_message(self, *args):  # request lines are noise; events are logged explicitly
        pass


if __name__ == "__main__":
    init_db()
    log("started", port=PORT, db=DB_PATH)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
