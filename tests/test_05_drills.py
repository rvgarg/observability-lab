"""Stage 5: each chaos drill end to end. The alert fires, a ticket opens with the right severity,
and after the chaos container is removed the same ticket resolves. Waits are bounded."""
import json

import pytest

from chaos import drill
from tests import dockerlab as d


def chaos_containers():
    return d.docker("ps", "-aq", "--filter", "name=obs-chaos-").stdout.split()


@pytest.mark.parametrize("kind", list(drill.DRILLS))
def test_chaos_container_is_labelled_and_limited(stack, kind):
    name = drill.start(kind)
    try:
        info = json.loads(d.docker("inspect", name).stdout)[0]
        assert info["Config"]["Labels"]["lab"] == "observability"
        assert info["HostConfig"]["Memory"] > 0 and info["HostConfig"]["NanoCpus"] > 0
        assert info["HostConfig"]["NetworkMode"] == "none"
        image = json.loads(d.docker("image", "inspect", info["Image"]).stdout)[0]
        assert image["Config"]["Labels"]["lab"] == "observability"
    finally:
        drill.stop(name)
    assert name not in d.docker("ps", "-a", "--format", "{{.Names}}").stdout.split()


@pytest.mark.parametrize("kind", ["cpu", "memory", "crash"])
def test_drill_alert_to_ticket_to_resolve(stack, kind):
    result = drill.run(kind, fire_timeout=300, resolve_timeout=480, say=lambda *_: None)
    spec = drill.DRILLS[kind]
    t, closed = result["ticket"], result["closed"]
    assert t["alertname"] == spec["rule"] and t["severity"] == spec["severity"]
    assert t["container"] == result["container"] and t["status"] == "open"
    assert closed["id"] == t["id"] and closed["status"] == "resolved" and closed["resolved_at"]
    assert result["stopped_s"] >= result["ticket_opened_s"]
    assert result["ticket_resolved_s"] > result["stopped_s"]
    # the drill removed its own container
    assert result["container"] not in d.docker("ps", "-a", "--format", "{{.Names}}").stdout.split()
    if kind == "memory":
        assert 0.8 < t["value"] < 1.0
    if kind == "cpu":
        assert t["value"] > 0.5
    if kind == "crash":
        assert t["value"] >= 1
