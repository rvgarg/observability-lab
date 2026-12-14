"""Stage 2: Grafana is provisioned from files. The data source is healthy, the dashboard exists
with its panels, and every panel's own query returns data for a labelled burner container."""
import base64
import json
import time

from tests import dockerlab as d

AUTH = "Basic " + base64.b64encode(b"admin:lab-only-admin").decode()
DASHBOARD_UID = "obs-containers"
PANELS = {"Container CPU", "Memory working set vs limit", "Container restarts"}


def api(path, body=None):
    """Call the Grafana API as the lab admin. Returns (status, parsed json)."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(f"{d.GRAFANA}{path}", headers={"Authorization": AUTH,
                                 "Content-Type": "application/json"})
    if body is not None:
        req.data = json.dumps(body).encode()
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode() or "null")


def test_datasource_is_provisioned_and_healthy(stack):
    status, ds = api("/api/datasources/uid/prometheus")
    assert status == 200
    assert ds["type"] == "prometheus" and ds["isDefault"] is True
    assert ds["readOnly"] is True  # provisioned from file, not created by hand

    def healthy():
        code, body = api("/api/datasources/uid/prometheus/health")
        return code == 200 and body["status"] == "OK"

    d.wait_until(healthy, timeout=60, what="data source health check OK")


def test_dashboard_exists_with_its_panels(stack):
    def loaded():
        code, body = api(f"/api/dashboards/uid/{DASHBOARD_UID}")
        return body if code == 200 else None

    body = d.wait_until(loaded, timeout=60, what="provisioned dashboard")
    assert body["meta"]["provisioned"] is True
    assert {p["title"] for p in body["dashboard"]["panels"]} == PANELS


def test_provisioning_mounts_are_read_only(stack):
    cid = d.compose("ps", "-q", "grafana").stdout.strip()
    mounts = json.loads(d.docker("inspect", cid).stdout)[0]["Mounts"]
    by_dest = {m["Destination"]: m for m in mounts}
    for dest in ("/etc/grafana/provisioning", "/etc/grafana/dashboards"):
        assert by_dest[dest]["RW"] is False, dest


def test_every_panel_query_returns_data_for_a_burner(stack):
    # One container that burns CPU for 8s, exits 1 and is restarted: it feeds all three panels.
    name = d.run_detached("sh", "-c", "timeout 8 sh -c 'while :; do :; done'; exit 1",
                          flags=("--memory", "64m", "--restart", "on-failure"))
    _, dash = api(f"/api/dashboards/uid/{DASHBOARD_UID}")

    for panel in dash["dashboard"]["panels"]:
        for target in panel["targets"]:
            # Narrow the panel's own expression to the burner; the rest is what the dashboard runs.
            expr = target["expr"].replace('name!=""', f'name="{name}"')
            assert f'name="{name}"' in expr, f"selector not narrowed in {panel['title']}"

            def has_data(expr=expr):
                now = int(time.time() * 1000)
                code, res = api("/api/ds/query", {
                    "from": str(now - 5 * 60 * 1000), "to": str(now),
                    "queries": [{"refId": "A", "datasource": target["datasource"], "expr": expr,
                                 "range": True, "intervalMs": 5000, "maxDataPoints": 100}]})
                assert code == 200, res
                frames = res["results"]["A"].get("frames", [])
                values = [v for f in frames for col in f["data"]["values"][1:] for v in col]
                return values if values else None

            values = d.wait_until(has_data, timeout=90, interval=3,
                                  what=f"data for {panel['title']}: {expr}")
            assert any(v is not None for v in values)
