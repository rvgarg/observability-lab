# observability-lab

A local Docker Compose stack for practising container monitoring and alerting: cAdvisor and
Prometheus collect container metrics, Grafana shows them and raises alerts, and a small webhook
turns an alert into a ticket-style record. Deliberate faults (CPU burn, memory climb, crash
loop) exercise the whole path.

Everything runs locally and needs only Docker. All workloads are synthetic. Published ports
bind to `127.0.0.1` only.

## Status

| Stage | What | State |
|---|---|---|
| 1 | Compose stack: Prometheus, cAdvisor, Grafana placeholder, healthchecks, tests | done, tested |
| 2 | Grafana provisioning: Prometheus data source and a container dashboard (CPU, memory vs limit, restarts), as files | done, tested |
| 3 | Three Grafana-managed alert rules (CPU, memory near limit, restarts), placeholder contact point (replaced in stage 4) | done, tested |
| 4 | `ticket-webhook`: Grafana alert notification to ticket record (sqlite), dedupe, resolve, `GET /tickets` | done, tested |
| 5 | `chaos` drills, final README, cleanup check | planned |

## Running it

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

To bring the stack up by hand:

```
docker compose up -d --wait
```

| Service | URL |
|---|---|
| Prometheus | http://127.0.0.1:9090 |
| cAdvisor | http://127.0.0.1:8081 |
| Grafana | http://127.0.0.1:3000 (admin / `lab-only-admin`, a throwaway lab value); dashboard "Container health" |
| ticket-webhook | http://127.0.0.1:8088/tickets (tickets as JSON), `/tickets/<id>` |

Override the host ports with `OBS_PROMETHEUS_PORT`, `OBS_CADVISOR_PORT`, `OBS_GRAFANA_PORT`, `OBS_WEBHOOK_PORT`.

## Cleanup

Containers, networks and volumes created here carry the label `lab=observability`. The tests
remove the labelled resources at the end of a run. By hand:

```
docker compose down -v
```

The third-party images (Prometheus, cAdvisor, Grafana) are pulled, not built, so they carry no
lab label. The `ticket-webhook` image is built here and is labelled.

## Notes

Per-stage write-ups, in first person with captured output, are in `docs/`:

- `docs/01-stack/NOTES.md`: whether cAdvisor works on Docker Desktop for Mac, and the restart
  metric fallback.
- `docs/02-grafana/NOTES.md`: data source and dashboard as provisioned files, and what broke
  getting there.
- `docs/03-alerts/NOTES.md`: alert rules as provisioned YAML, how each fired, and what broke.

- `docs/04-webhook/NOTES.md`: the real Grafana webhook payload, ticket dedupe and resolve, and
  what broke.

Written against Docker Desktop 29.10 on an Apple Silicon Mac. cAdvisor needs v0.61 or newer
there; see the notes for why.
