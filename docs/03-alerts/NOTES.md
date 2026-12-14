# 03: Grafana alert rules

**Stage 3 of 5.** Three Grafana-managed alert rules, provisioned from YAML, on the Prometheus
data source (uid `prometheus`). No Alertmanager. The contact point and notification policy are
placeholders; the real webhook arrives in stage 4.

## What I built

Files in `grafana/provisioning/alerting/`:

- `rules.yml`: one group `container-health` in the folder "Observability lab", evaluated every 10s.
- `contact-points.yml`: `lab-placeholder`, a webhook to `http://placeholder.invalid/alert`. Nothing listens there.
- `policies.yml`: the root policy sends everything to `lab-placeholder`.

`compose.yaml` did not change. Stage 2 already mounts the whole `./grafana/provisioning` tree
read-only, so the new `alerting/` directory is covered by the same `:ro` mount.

Each rule is query A (instant, per container `name`), reduce B (last value), threshold C.

| Rule | Expression idea | Threshold | for | severity |
|---|---|---|---|---|
| Container CPU high | `sum by (name) (rate(container_cpu_usage_seconds_total{...}[30s]))` | > 0.5 cores | 20s | warning |
| Container memory near limit | working set / `(limit > 0)`, matched on `name` | > 0.8 | 20s | critical |
| Container restarting | `count by (name) (last_over_time(container_start_time_seconds{...}[2m])) - 1` | > 0 | 10s | critical |

All carry `service=containers` and `team=platform`. The memory rule divides by
`container_spec_memory_limit_bytes > 0`, so a container with no limit has no denominator and
produces no series. The restart rule uses the windowed series count from stages 1 and 2, not
`changes()`, which read 0 on Docker Desktop. The `for` values are short on purpose so tests
finish; 10-20s is too twitchy for real use.

## Checking it by hand

Rules loaded on first start:

```
obs-cpu-high Container CPU high eg77r558fjrb4f 20s {'service': 'containers', 'severity': 'warning', 'team': 'platform'}
obs-memory-near-limit Container memory near limit eg77r558fjrb4f 20s {'service': 'containers', 'severity': 'critical', 'team': 'platform'}
obs-container-restarts Container restarting eg77r558fjrb4f 10s {'service': 'containers', 'severity': 'critical', 'team': 'platform'}
```

Then I started three labelled containers by hand (a CPU burner, one holding 55 MB of tmpfs in a
64 MB limit, one that does `sleep 4; exit 1` under `--restart on-failure`) and polled
`/api/prometheus/grafana/api/v1/rules` every 10s. Rule state over time:

```
t=10  CPU inactive   memory inactive   restarting inactive
t=20  CPU inactive   memory pending    restarting inactive
t=30  CPU pending    memory pending    restarting pending
t=40  CPU pending    memory firing     restarting firing
t=50  CPU firing     memory firing     restarting firing
```

So every rule went inactive, Pending, then firing. The CPU rule was the slowest: its 30s rate
window has to fill first.

## What did not work first time

- **The memory summary printed my template text.** I used `{{ printf "%.0f" (mul $values.B.Value 100.0) }}`.
  The alert API returned the raw string:
  `'Memory near limit on {{ $labels.name }}: {{ printf "%.0f" (mul ...) }}% of its limit (threshold 80%)'`.
  I think `mul` is not a function in Grafana's alert templates, so the whole annotation failed
  to render. The CPU and restart ones rendered fine:
  `CPU high on obs-hand-burn: 1.00 cores (threshold 0.5)` and
  `Container obs-hand-crash restarted 7 time(s) in the last 2m`.
  I switched to `humanizePercentage $values.B.Value`. The test now checks the rendered text
  contains the container name and "of its limit", so a broken template fails.
- **The `value` field is not the metric.** The rules API shows `1e+00` for every firing alert.
  That is the output of the threshold step C, not the CPU or memory number. The number I want is
  `$values.B.Value`, which is why the summaries use that.
- **Lab stack containers show up as Normal alert instances.** cadvisor, prometheus and grafana
  carry the lab label too, so each rule evaluates them (CPU and restart rules list them as
  Normal). They never fire. The memory rule has no instance for them because they have no limit.
- **A harmless log error:** Grafana logs `Failed to read plugin provisioning files ... /etc/grafana/provisioning/plugins: no such file`.
  I have no plugins directory. I left it.
- Grafana also ships a default "email receiver" contact point next to mine. I did not touch it.

## The tests

`tests/test_03_alerts.py` (all HTTP from Python with urllib, via the stage 2 `api` helper):

- rules exist with the expected titles, uids, group, folder, labels, `provenance=file`, the
  data source uid, and a `for` of 10s or 20s
- the placeholder contact point and root policy are there
- the alerting directory is inside the read-only provisioning mount and contains `rules.yml`
- CPU: a burner goes Pending, then Alerting; the summary names the container and says "cores"
- memory: a 64 MB container with 55 MB in tmpfs reaches Alerting; the summary says "of its limit"
- memory, no limit: a container with the same 55 MB and no limit never gets an alert instance
  (checked after Grafana has evaluated the CPU rule for it, so the absence means something)
- restarts: a `sleep 4; exit 1` container with `--restart on-failure` reaches Alerting

Polling is bounded: 120s for CPU, 150s for memory and restarts. All three firing rules are
tested end to end, none only as "loaded". The Pending step is only asserted for the CPU rule;
I saw it for the other two by hand but the test goes straight to Alerting for them.

## Full suite

```
$ .venv/bin/python -m pytest -q
..................                                                       [100%]
18 passed in 191.76s (0:03:11)
$ .venv/bin/python -m pytest -q
..................                                                       [100%]
18 passed in 209.52s (0:03:29)
```

## What this does not cover

- Notifications: the placeholder webhook points at nowhere, so Grafana will fail to deliver. I
  did not look at that. Stage 4 replaces it.
- Resolve: I did not test that the alerts go back to Normal after the container is removed.
- Thresholds (0.5 cores, 80%) are my picks for this lab, not tuned values.
- Grafana 12.1.0 on Docker Desktop for Mac only.
