"""Host-side driver for the chaos drills (stdlib only).

    python -m chaos.drill cpu|memory|crash|all

Starts a labelled, resource-limited chaos container, waits for Grafana to raise the alert and
the webhook to open a ticket, removes the container, waits for the ticket to resolve, and prints
a timeline. The container is always removed, even on Ctrl-C or a timeout.
"""
import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
IMAGE = "obslab-chaos:local"
WEBHOOK = f"http://127.0.0.1:{os.environ.get('OBS_WEBHOOK_PORT', '8088')}"
GRAFANA = f"http://127.0.0.1:{os.environ.get('OBS_GRAFANA_PORT', '3000')}"
GRAFANA_AUTH = base64.b64encode(b"admin:lab-only-admin").decode()  # lab-only throwaway password

# kind -> alert rule it should trip, expected severity, docker run flags
DRILLS = {
    "cpu": {"rule": "Container CPU high", "severity": "warning",
            "flags": ["--cpus", "1", "--memory", "64m"]},
    "memory": {"rule": "Container memory near limit", "severity": "critical",
               "flags": ["--cpus", "1", "--memory", "96m", "--memory-swap", "96m"]},
    "crash": {"rule": "Container restarting", "severity": "critical",
              "flags": ["--cpus", "1", "--memory", "64m", "--restart", "on-failure"]},
}


def docker(*args, timeout=180):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)


def fetch(url, auth=False):
    req = urllib.request.Request(url)
    if auth:
        req.add_header("Authorization", f"Basic {GRAFANA_AUTH}")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode())


def build_image():
    result = docker("build", "-q", "-t", IMAGE, str(HERE), timeout=300)
    assert result.returncode == 0, result.stderr


def start(kind):
    """Start the chaos container and return its name."""
    build_image()
    name = f"obs-chaos-{kind}-{uuid.uuid4().hex[:6]}"
    result = docker("run", "-d", "--name", name, "--label", "lab=observability",
                    "--network", "none", *DRILLS[kind]["flags"], IMAGE, kind)
    assert result.returncode == 0, result.stderr
    return name


def stop(name):
    docker("rm", "-f", name)


def ticket_for(name, rule):
    try:
        tickets = fetch(f"{WEBHOOK}/tickets")["tickets"]
    except (urllib.error.URLError, OSError, ValueError):
        return None
    found = [t for t in tickets if t["container"] == name and t["alertname"] == rule]
    return found[0] if found else None


def grafana_state(name, rule):
    """Current Grafana alert state for this container and rule, or None."""
    try:
        data = fetch(f"{GRAFANA}/api/prometheus/grafana/api/v1/rules", auth=True)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    for group in data["data"]["groups"]:
        for r in group["rules"]:
            if r["name"] == rule:
                for a in r.get("alerts", []):
                    if a["labels"].get("name") == name:
                        return a["state"]
    return None


def poll(check, timeout, interval=1.0, what="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(interval)
    raise TimeoutError(f"timed out after {timeout}s waiting for {what}")


def run(kind, fire_timeout=240, resolve_timeout=420, say=print):
    """Run one drill end to end. Returns a dict with the timeline (seconds since start)."""
    spec = DRILLS[kind]
    name = start(kind)
    t0 = time.monotonic()
    marks = {}
    say(f"[{kind}] started {name}")

    def elapsed():
        return round(time.monotonic() - t0, 1)

    try:
        seen = []

        def firing_ticket():
            state = grafana_state(name, spec["rule"])
            if state and (not seen or seen[-1][1] != state):
                seen.append((elapsed(), state))
                say(f"[{kind}] +{elapsed()}s grafana state {state}")
            return ticket_for(name, spec["rule"])

        ticket = poll(firing_ticket, fire_timeout, 1.0, f"a ticket for {name}")
        marks["ticket_opened_s"] = elapsed()
        say(f"[{kind}] +{elapsed()}s ticket #{ticket['id']} {ticket['status']} "
            f"severity={ticket['severity']} value={ticket['value']} fired_at={ticket['fired_at']}")
        stop(name)
        marks["stopped_s"] = elapsed()
        say(f"[{kind}] +{elapsed()}s container removed")

        def resolved():
            t = ticket_for(name, spec["rule"])
            return t if t and t["status"] == "resolved" else None

        closed = poll(resolved, resolve_timeout, 2.0, f"ticket for {name} to resolve")
        marks["ticket_resolved_s"] = elapsed()
        say(f"[{kind}] +{elapsed()}s ticket #{closed['id']} resolved resolved_at={closed['resolved_at']}")
        return {"kind": kind, "container": name, "ticket": ticket, "closed": closed,
                "grafana_states": seen, **marks}
    finally:
        stop(name)  # no-op if already gone


def main(argv):
    kinds = list(DRILLS) if argv[1:] == ["all"] else argv[1:]
    if not kinds or any(k not in DRILLS for k in kinds):
        sys.exit(f"usage: python -m chaos.drill {'|'.join(DRILLS)}|all")
    try:
        urllib.request.urlopen(f"{WEBHOOK}/healthz", timeout=3)
    except (urllib.error.URLError, OSError):
        sys.exit("stack is not up: run `docker compose up -d --wait` first")
    for kind in kinds:
        run(kind)


if __name__ == "__main__":
    main(sys.argv)
