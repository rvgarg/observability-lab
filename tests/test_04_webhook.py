"""Stage 4: ticket-webhook creates, dedupes and resolves tickets from Grafana webhook payloads.

The unit-style tests POST hand-made payloads (same shape as a real Grafana one, captured in
docs/04-webhook/NOTES.md) straight to the container. Each uses a fresh fingerprint, so tests
do not depend on each other or on what Grafana is doing. The last test goes through Grafana.
"""
import json
import uuid

from tests import dockerlab as d
from tests.test_02_grafana import api


def payload(fingerprint, status="firing", name="fake-container", severity="critical", value=0.9,
            ends="0001-01-01T00:00:00Z"):
    return {
        "receiver": "lab-ticket-webhook",
        "status": status,
        "alerts": [{
            "status": status,
            "labels": {"alertname": "Container CPU high", "name": name, "severity": severity},
            "annotations": {"summary": f"CPU high on {name}: {value} cores"},
            "startsAt": "2026-01-01T10:00:00Z",
            "endsAt": ends,
            "fingerprint": fingerprint,
            "values": {"A": value, "B": value, "C": 1},
            "valueString": f"[ var='B' value={value} ]",
        }],
    }


def tickets(query=""):
    code, body = d.get(f"{d.WEBHOOK}/tickets{query}")
    assert code == 200, body
    return json.loads(body)["tickets"]


def for_fingerprint(fp):
    return [t for t in tickets() if t["fingerprint"] == fp]


def fresh():
    return uuid.uuid4().hex[:16]


def test_webhook_is_healthy_and_bound_to_localhost(stack):
    assert d.service_health("ticket-webhook") == "healthy"
    cid = d.compose("ps", "-q", "ticket-webhook").stdout.strip()
    ports = json.loads(d.docker("inspect", cid).stdout)[0]["NetworkSettings"]["Ports"]
    assert {b["HostIp"] for b in ports["8088/tcp"]} == {"127.0.0.1"}


def test_webhook_resources_are_labelled(stack):
    cid = d.compose("ps", "-q", "ticket-webhook").stdout.strip()
    info = json.loads(d.docker("inspect", cid).stdout)[0]
    assert info["Config"]["Labels"]["lab"] == "observability"
    image = json.loads(d.docker("image", "inspect", info["Image"]).stdout)[0]
    assert image["Config"]["Labels"]["lab"] == "observability"
    mounts = [m for m in info["Mounts"] if m["Destination"] == "/data"]
    assert mounts and mounts[0]["Type"] == "volume"
    vol = json.loads(d.docker("volume", "inspect", mounts[0]["Name"]).stdout)[0]
    assert vol["Labels"]["lab"] == "observability"


def test_grafana_contact_point_targets_the_webhook(stack):
    _, points = api("/api/v1/provisioning/contact-points")
    point = next(p for p in points if p["name"] == "lab-ticket-webhook")
    assert point["type"] == "webhook"
    assert point["settings"]["url"] == "http://ticket-webhook:8088/"


def test_firing_payload_creates_a_ticket(stack):
    fp = fresh()
    code, body = d.post_json(f"{d.WEBHOOK}/", payload(fp, name="c-create", severity="warning", value=0.75))
    assert code == 200 and body["results"][0]["action"] == "created"
    [t] = for_fingerprint(fp)
    assert t["status"] == "open" and t["severity"] == "warning" and t["container"] == "c-create"
    assert t["value"] == 0.75 and t["fired_at"] == "2026-01-01T10:00:00Z"
    assert "c-create" in t["summary"] and t["last_updated"] and t["resolved_at"] is None
    code, one = d.get(f"{d.WEBHOOK}/tickets/{t['id']}")
    assert code == 200 and json.loads(one) == t


def test_repeated_notification_does_not_duplicate(stack):
    fp = fresh()
    for value in (0.6, 0.7, 0.8):
        code, _ = d.post_json(f"{d.WEBHOOK}/", payload(fp, value=value))
        assert code == 200
    [t] = for_fingerprint(fp)  # still exactly one
    assert t["notifications"] == 3 and t["value"] == 0.8 and t["status"] == "open"


def test_resolved_payload_closes_the_ticket_and_new_firing_opens_another(stack):
    fp = fresh()
    d.post_json(f"{d.WEBHOOK}/", payload(fp))
    code, body = d.post_json(f"{d.WEBHOOK}/", payload(fp, status="resolved", ends="2026-01-01T10:05:00Z"))
    assert code == 200 and body["results"][0]["action"] == "resolved"
    [t] = for_fingerprint(fp)
    assert t["status"] == "resolved" and t["resolved_at"] == "2026-01-01T10:05:00Z"
    assert fp not in {x["fingerprint"] for x in tickets("?status=open")}
    d.post_json(f"{d.WEBHOOK}/", payload(fp))  # same alert fires again: a new incident
    assert sorted(x["status"] for x in for_fingerprint(fp)) == ["open", "resolved"]


def test_resolved_without_an_open_ticket_is_ignored(stack):
    fp = fresh()
    code, body = d.post_json(f"{d.WEBHOOK}/", payload(fp, status="resolved"))
    assert code == 200 and body["results"][0]["action"] == "ignored-resolved"
    assert for_fingerprint(fp) == []


def test_bad_input_is_rejected_and_unknown_ticket_is_404(stack):
    assert d.post_json(f"{d.WEBHOOK}/", {"no": "alerts"})[0] == 400
    assert d.get(f"{d.WEBHOOK}/tickets/99999999")[0] == 404
    assert d.get(f"{d.WEBHOOK}/nope")[0] == 404


def test_cpu_burner_alert_becomes_a_ticket_end_to_end(stack):
    name = d.run_detached("sh", "-c", "while :; do :; done")

    def ticket():
        found = [t for t in tickets() if t["container"] == name and t["alertname"] == "Container CPU high"]
        return found[0] if found else None

    t = d.wait_until(ticket, timeout=180, interval=2, what=f"a CPU ticket for {name}")
    assert t["status"] == "open" and t["severity"] == "warning"
    assert t["value"] > 0.5 and name in t["summary"]
    # Remove the burner: Grafana should send a resolved notification and the ticket should close.
    d.docker("rm", "-f", name)
    closed = d.wait_until(lambda: (lambda x: x if x and x["status"] == "resolved" else None)(ticket()),
                          timeout=180, interval=2, what=f"ticket for {name} to resolve")
    assert closed["resolved_at"] and closed["id"] == t["id"]
