"""Stage 1: the stack comes up healthy, Prometheus scrapes cAdvisor, and a labelled test
container shows up per container in the metrics (with its name and label)."""
import json

from tests import dockerlab as d

SERVICES = ["cadvisor", "prometheus", "grafana", "ticket-webhook"]  # stage 4 added ticket-webhook


def test_all_services_healthy(stack):
    for service in SERVICES:
        status = d.wait_until(lambda s=service: d.service_health(s) == "healthy" and "healthy",
                              timeout=60, what=f"{service} healthy")
        assert status == "healthy"


def test_every_resource_carries_the_lab_label(stack):
    containers = d.docker("ps", "-q", "--filter", f"label={d.LABEL}",
                          "--filter", f"label=com.docker.compose.project={d.PROJECT}").stdout.split()
    assert len(containers) == len(SERVICES)
    nets = d.docker("network", "ls", "-q", "--filter", f"label={d.LABEL}").stdout.split()
    vols = d.docker("volume", "ls", "-q", "--filter", f"label={d.LABEL}").stdout.split()
    assert nets and len(vols) == 3  # prometheus, grafana, ticket-data (was 2 before stage 4)


def test_published_ports_are_localhost_only(stack):
    for service in SERVICES:
        cid = d.compose("ps", "-q", service).stdout.strip()
        ports = json.loads(d.docker("inspect", cid).stdout)[0]["NetworkSettings"]["Ports"]
        bindings = [b for bs in ports.values() if bs for b in bs]
        assert bindings, f"{service} publishes nothing"
        assert {b["HostIp"] for b in bindings} == {"127.0.0.1"}


def test_grafana_is_up(stack):
    status, body = d.get(f"{d.GRAFANA}/api/health")
    assert status == 200
    assert json.loads(body)["database"] == "ok"


def test_prometheus_targets_are_up(stack):
    def targets_up():
        status, body = d.get(f"{d.PROMETHEUS}/api/v1/targets")
        active = json.loads(body)["data"]["activeTargets"]
        jobs = {t["labels"]["job"]: t["health"] for t in active}
        return jobs if jobs.get("cadvisor") == "up" and jobs.get("prometheus") == "up" else None

    jobs = d.wait_until(targets_up, timeout=60, what="cadvisor and prometheus targets up")
    assert set(jobs) == {"cadvisor", "prometheus"}


def test_labelled_container_visible_in_metrics(stack):
    name = d.run_detached("sh", "-c", "while :; do :; done", flags=("--memory", "64m"))

    def series(metric):
        return d.wait_until(
            lambda: d.prom_query(f'{metric}{{name="{name}",container_label_lab="observability"}}'),
            timeout=60, what=f"{metric} for {name}")

    cpu = series("container_cpu_usage_seconds_total")
    mem = series("container_memory_working_set_bytes")
    limit = series("container_spec_memory_limit_bytes")
    started = series("container_start_time_seconds")

    assert float(mem[0]["value"][1]) > 0
    assert float(limit[0]["value"][1]) == 64 * 1024 * 1024
    assert float(started[0]["value"][1]) > 1.6e9
    assert cpu[0]["metric"]["name"] == name

    # The burner loop should show up as CPU use, not just a series that exists.
    rate = d.wait_until(
        lambda: [r for r in d.prom_query(f'rate(container_cpu_usage_seconds_total{{name="{name}"}}[15s])')
                 if float(r["value"][1]) > 0.1],
        timeout=60, what="non-zero cpu rate")
    assert rate


def test_restart_shows_as_a_new_series(stack):
    """cAdvisor has no restart counter, and changes() on the start time does not work:
    each restart arrives as a NEW series (its restartcount label changes). So a restart
    is counted as the number of distinct series for one container name in a window."""
    name = d.run_detached("sh", "-c", "sleep 8; exit 1", flags=("--restart", "on-failure"))
    expr = f'count(last_over_time(container_start_time_seconds{{name="{name}"}}[2m]))'
    d.wait_until(lambda: [r for r in d.prom_query(expr) if float(r["value"][1]) >= 2],
                 timeout=120, interval=3, what="two series for one restarting container")
