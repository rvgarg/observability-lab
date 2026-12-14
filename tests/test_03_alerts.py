"""Stage 3: the three Grafana-managed alert rules are provisioned, and each one really fires for
a labelled container that misbehaves in the matching way."""
import json

from tests import dockerlab as d
from tests.test_02_grafana import api

FOLDER = "Observability lab"
GROUP = "container-health"
RULES = {  # title -> (severity, uid)
    "Container CPU high": ("warning", "obs-cpu-high"),
    "Container memory near limit": ("critical", "obs-memory-near-limit"),
    "Container restarting": ("critical", "obs-container-restarts"),
}
STATES_API = "/api/prometheus/grafana/api/v1/rules"


def alert_states(title):
    """{container name: [states seen]} -> current state per container for one rule, from Grafana."""
    code, body = api(STATES_API)
    assert code == 200, body
    out = {}
    for group in body["data"]["groups"]:
        for rule in group["rules"]:
            if rule["name"] == title:
                for alert in rule.get("alerts", []):
                    out[alert["labels"].get("name")] = (alert["state"], alert["annotations"])
    return out


def wait_for_state(title, name, wanted, timeout):
    """Poll until the rule's alert for container `name` is in `wanted`; record states seen on the way."""
    seen = []

    def check():
        state = alert_states(title).get(name)
        if state and (not seen or seen[-1] != state[0]):
            seen.append(state[0])
        return state if state and state[0] == wanted else None

    result = d.wait_until(check, timeout=timeout, interval=1.0,
                          what=f"{title!r} for {name} to reach {wanted}")
    return result, seen


def test_rules_are_provisioned_with_labels_and_folder(stack):
    def loaded():
        code, rules = api("/api/v1/provisioning/alert-rules")
        return rules if code == 200 and len(rules) >= 3 else None

    rules = {r["title"]: r for r in d.wait_until(loaded, timeout=60, what="alert rules loaded")}
    assert set(RULES) <= set(rules)
    _, folders = api("/api/folders")
    folder_uids = {f["uid"]: f["title"] for f in folders}
    for title, (severity, uid) in RULES.items():
        rule = rules[title]
        assert rule["uid"] == uid and rule["ruleGroup"] == GROUP
        assert folder_uids[rule["folderUID"]] == FOLDER
        assert rule["labels"]["severity"] == severity
        assert rule["labels"]["service"] == "containers"
        assert rule["provenance"] == "file"
        assert "{{ $labels.name }}" in rule["annotations"]["summary"] or "$labels.name" in rule["annotations"]["summary"]
        assert rule["data"][0]["datasourceUid"] == "prometheus"
        assert rule["for"] in ("10s", "20s")  # short enough for tests


def test_contact_point_and_policy(stack):
    # Stage 4 replaced the stage 3 placeholder (lab-placeholder) with the ticket-webhook contact point.
    _, points = api("/api/v1/provisioning/contact-points")
    assert "lab-ticket-webhook" in {p["name"] for p in points}
    _, policy = api("/api/v1/provisioning/policies")
    assert policy["receiver"] == "lab-ticket-webhook"


def test_alerting_dir_is_mounted_read_only(stack):
    cid = d.compose("ps", "-q", "grafana").stdout.strip()
    mounts = json.loads(d.docker("inspect", cid).stdout)[0]["Mounts"]
    by_dest = {m["Destination"]: m for m in mounts}
    # The whole provisioning tree (which holds alerting/) is one read-only mount.
    assert by_dest["/etc/grafana/provisioning"]["RW"] is False
    out = d.docker("exec", cid, "ls", "/etc/grafana/provisioning/alerting").stdout
    assert "rules.yml" in out


def test_cpu_rule_goes_pending_then_firing(stack):
    name = d.run_detached("sh", "-c", "while :; do :; done", flags=("--memory", "64m"))
    wait_for_state("Container CPU high", name, "Pending", timeout=120)
    (state, annotations), _ = wait_for_state("Container CPU high", name, "Alerting", timeout=120)
    assert name in annotations["summary"] and "cores" in annotations["summary"]


def test_memory_rule_fires_near_the_limit(stack):
    # 55 MB of tmpfs in a 64 MB container is about 86% of the limit, over the 80% threshold.
    name = d.run_detached("sh", "-c",
                          "head -c 55m /dev/zero | tr '\\0' a > /dev/shm/fill; sleep 600",
                          flags=("--memory", "64m"))
    (state, annotations), _ = wait_for_state("Container memory near limit", name, "Alerting", timeout=150)
    assert name in annotations["summary"] and "of its limit" in annotations["summary"]


def test_memory_rule_ignores_containers_without_a_limit(stack):
    # Same fill, no limit: the ratio has no denominator, so no alert instance may appear for it.
    name = d.run_detached("sh", "-c",
                          "head -c 55m /dev/zero | tr '\\0' a > /dev/shm/fill; sleep 600")
    d.wait_until(lambda: d.prom_query(f'container_memory_working_set_bytes{{name="{name}"}}'),
                 timeout=60, what="the unlimited container in Prometheus")
    d.wait_until(lambda: alert_states("Container CPU high").get(name), timeout=60,
                 what="Grafana to evaluate the rules for the new container")
    assert name not in alert_states("Container memory near limit")


def test_restart_rule_fires_for_a_crash_loop(stack):
    name = d.run_detached("sh", "-c", "sleep 4; exit 1", flags=("--restart", "on-failure"))
    (state, annotations), _ = wait_for_state("Container restarting", name, "Alerting", timeout=150)
    assert name in annotations["summary"] and "restarted" in annotations["summary"]
