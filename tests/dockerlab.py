"""Small helpers around the docker CLI and the stack's HTTP endpoints.

Everything the tests create carries the label lab=observability, so cleanup only ever
touches things this repo made.
"""
import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

LABEL = "lab=observability"
ROOT = Path(__file__).resolve().parent.parent
COMPOSE_FILE = ROOT / "compose.yaml"
PROJECT = "obslab-test"

PROMETHEUS = f"http://127.0.0.1:{os.environ.get('OBS_PROMETHEUS_PORT', '9090')}"
CADVISOR = f"http://127.0.0.1:{os.environ.get('OBS_CADVISOR_PORT', '8081')}"
WEBHOOK = f"http://127.0.0.1:{os.environ.get('OBS_WEBHOOK_PORT', '8088')}"
GRAFANA = f"http://127.0.0.1:{os.environ.get('OBS_GRAFANA_PORT', '3000')}"


def docker(*args, timeout=180):
    """Run a docker command and return the CompletedProcess. Never raises on a non-zero exit."""
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)


def unique_name(prefix="obs"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def run_detached(*cmd, image="alpine", name=None, flags=()):
    """docker run -d with the lab label. Returns the container name."""
    name = name or unique_name("obs-t")
    result = docker("run", "-d", "--name", name, "--label", LABEL, *flags, image, *cmd)
    assert result.returncode == 0, result.stderr
    return name


def compose(*args, timeout=300):
    return docker("compose", "-f", str(COMPOSE_FILE), "-p", PROJECT, *args, timeout=timeout)


def service_health(service):
    """Health status of a compose service's container ('healthy', 'starting', ...), or None."""
    cid = compose("ps", "-q", service).stdout.strip()
    if not cid:
        return None
    out = docker("inspect", "-f", "{{if .State.Health}}{{.State.Health.Status}}{{end}}", cid)
    return out.stdout.strip() or None


def get(url, timeout=5):
    """GET a URL and return (status, body text). Connection errors raise, HTTP errors return."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode()


def post_json(url, payload, timeout=5):
    """POST a JSON body and return (status, parsed JSON). HTTP errors return, not raise."""
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode())


def prom_query(expr):
    """Run an instant query against Prometheus and return the result list."""
    url = f"{PROMETHEUS}/api/v1/query?" + urllib.parse.urlencode({"query": expr})
    status, body = get(url)
    assert status == 200, body
    data = json.loads(body)
    assert data["status"] == "success", data
    return data["data"]["result"]


def wait_until(check, timeout=60, interval=1.0, what="condition"):
    """Poll check() until it returns something truthy; return that value or fail on timeout."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            value = check()
            if value:
                return value
        except (urllib.error.URLError, ConnectionError, TimeoutError, AssertionError, OSError) as err:
            last = err
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout}s waiting for {what} (last error: {last})")


def remove_labelled_compose_projects():
    """Take down every compose project that owns a labelled container.

    The project name comes from the com.docker.compose.project label on our containers, so a
    project that was never labelled by us is never touched.
    """
    out = docker("ps", "-a", "--filter", f"label={LABEL}", "--format",
                 '{{.Label "com.docker.compose.project"}}')
    for project in sorted(set(out.stdout.split())):
        docker("compose", "-p", project, "down", "--remove-orphans", "--volumes")


def remove_labelled_containers():
    ids = docker("ps", "-aq", "--filter", f"label={LABEL}").stdout.split()
    if ids:
        docker("rm", "-f", *ids)


def remove_labelled_networks():
    ids = docker("network", "ls", "-q", "--filter", f"label={LABEL}").stdout.split()
    if ids:
        docker("network", "rm", *ids)


def remove_labelled_volumes():
    names = docker("volume", "ls", "-q", "--filter", f"label={LABEL}").stdout.split()
    if names:
        docker("volume", "rm", *names)


def remove_everything_labelled():
    """Order matters: projects, then containers, then the networks and volumes they used."""
    remove_labelled_compose_projects()
    remove_labelled_containers()
    remove_labelled_networks()
    remove_labelled_volumes()
