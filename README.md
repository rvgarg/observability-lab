# observability-lab

A local Docker Compose stack for practising container monitoring and alerting. cAdvisor and
Prometheus collect container metrics, Grafana shows them and raises alerts from rules defined as
files, and a small webhook turns each alert into a ticket-style record. A `chaos` image creates
deliberate faults (CPU burn, memory climb, crash loop) so the whole path can be exercised on
demand: fault, metric, alert rule, notification, ticket, and back to resolved.

Everything runs locally and needs only Docker. All workloads are synthetic. Published ports
bind to `127.0.0.1` only. The alert path is Grafana-managed rules with Prometheus as the data
source and a webhook contact point (no Alertmanager).

## Status

| Stage | What | State |
|---|---|---|
| 1 | Compose stack: Prometheus, cAdvisor, Grafana placeholder, healthchecks, tests | done, tested |
| 2 | Grafana provisioning: Prometheus data source and a container dashboard (CPU, memory vs limit, restarts), as files | done, tested |
| 3 | Three Grafana-managed alert rules (CPU, memory near limit, restarts), placeholder contact point (replaced in stage 4) | done, tested |
| 4 | `ticket-webhook`: Grafana alert notification to ticket record (sqlite), dedupe, resolve, `GET /tickets` | done, tested |
| 5 | `chaos` drills (CPU, memory, crash loop), end-to-end drill tests, final README, cleanup check | done, tested |

## Running it

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

To bring the stack up by hand:

```
docker compose up -d --wait     # or: make up
```

| Service | URL |
|---|---|
| Prometheus | http://127.0.0.1:9090 |
| cAdvisor | http://127.0.0.1:8081 |
| Grafana | http://127.0.0.1:3000 (admin / `lab-only-admin`, a throwaway lab value); dashboard "Container health" |
| ticket-webhook | http://127.0.0.1:8088/tickets (tickets as JSON), `/tickets/<id>` |

Override the host ports with `OBS_PROMETHEUS_PORT`, `OBS_CADVISOR_PORT`, `OBS_GRAFANA_PORT`, `OBS_WEBHOOK_PORT`.

## Drills

Each drill starts a labelled, resource-limited container from `chaos/`, waits for Grafana to
fire the alert and for the webhook to open a ticket, removes the container, then waits for the
ticket to resolve. It prints a timeline and always removes the container, including on Ctrl-C.

```
make drill-cpu      # or drill-memory, drill-crash
make drills         # all three, one after another
```

| Drill | What the container does | Rule it trips | Ticket severity | Typical time to ticket |
|---|---|---|---|---|
| `cpu` | burns one core (limit 1 CPU, 64 MB) | Container CPU high (> 0.5 cores for 20s) | warning | about 50s |
| `memory` | climbs to 88% of a 96 MB limit and holds | Container memory near limit (> 80% for 20s) | critical | about 45s |
| `crash` | exits 1 after 4s, restart policy `on-failure` | Container restarting (> 0 restarts in 2m for 10s) | critical | see `docs/05-drills/NOTES.md` |

Times are from runs on one machine, see the notes for the captured timelines. The ticket
resolves after the container is removed; the restart rule is the slowest because it looks back
over a 2 minute window.

## Cleanup

Containers, networks and volumes created here carry the label `lab=observability`. The tests
remove the labelled resources at the end of a run. By hand:

```
docker compose down -v
```

The third-party images (Prometheus, cAdvisor, Grafana) are pulled, not built, so they carry no
lab label. The `ticket-webhook` and `chaos` images are built here and are labelled.

## Notes

Per-stage write-ups, in first person with captured output, are in `docs/`:

- `docs/01-stack/NOTES.md`: whether cAdvisor works on Docker Desktop for Mac, and the restart
  metric fallback.
- `docs/02-grafana/NOTES.md`: data source and dashboard as provisioned files, and what broke
  getting there.
- `docs/03-alerts/NOTES.md`: alert rules as provisioned YAML, how each fired, and what broke.

- `docs/04-webhook/NOTES.md`: the real Grafana webhook payload, ticket dedupe and resolve, and
  what broke.
- `docs/05-drills/NOTES.md`: the three drills with captured alert-to-ticket timelines, and what
  surprised me.

Written against Docker Desktop 29.10 on an Apple Silicon Mac. cAdvisor needs v0.61 or newer
there; see the notes for why.

## Limitations

- Docker Desktop for Mac only. Containers run inside a VM, and cAdvisor needs v0.61 or newer
  there to label containers. I did not run any of this on Linux, so I make no claim about it.
- The webhook has no authentication. It accepts any POST on `127.0.0.1` and on the lab network.
- What happens when the webhook is down (Grafana's notification retries) was not tested.
- The Grafana admin password (`lab-only-admin`) is a throwaway value in `compose.yaml`. Do not
  reuse it.
- The alert `for` durations (10-20s) and thresholds are tuned so tests finish quickly. They
  would be far too twitchy for real use.
- Workloads are synthetic. The drills show the plumbing works, not how real services behave.
- No ticket retention: tickets live in sqlite on a named volume until `docker compose down -v`.
