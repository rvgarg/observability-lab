# 05: chaos drills

**Stage 5 of 5.** Three deliberate faults, each meant to trip one of the stage 3 rules and end as
a ticket from the stage 4 webhook. Same Docker Desktop for Mac setup as the earlier stages.

## What I built

- `chaos/chaos.py` and `chaos/Dockerfile`: the fault itself, stdlib Python in `python:3.13-alpine`,
  run as `nobody`, image labelled `lab=observability`. `cpu` spins one core. `memory` reads
  `memory.max` and `memory.current` from the cgroup and allocates 1 MB chunks until it is at 88% of
  the limit, then holds. `crash` sleeps 4s and exits 1. Each also stops on its own after 900s, so a
  forgotten container does not burn CPU forever.
- `chaos/drill.py`: the host side (`python -m chaos.drill cpu|memory|crash|all`). It builds the
  image, runs it with `--label lab=observability`, `--network none` and memory and CPU limits
  (`--restart on-failure` for crash), polls Grafana's state API and the webhook's `/tickets`,
  removes the container, then waits for the ticket to resolve. The removal is in a `finally`.
- `Makefile`: `make drill-cpu`, `drill-memory`, `drill-crash`, `drills`. Each runs `make up` first.
- `tests/test_05_drills.py`.

I did not add a `chaos` service to `compose.yaml`. The restart drill needs a restart policy, and
`docker compose run` does not keep that, so plain `docker run` was simpler. It also keeps the
stack's own container count (four) unchanged for the stage 1 label test.

## How I ran them

With the stack up (`make up`, 26s), one drill at a time. Times are seconds since the container
started. "ticket" is when the drill saw the ticket in `/tickets`; `fired_at` and `resolved_at` are
the webhook's own timestamps (UTC).

### CPU burn

```
$ make drill-cpu
[cpu] started obs-chaos-cpu-d39934
[cpu] +19.6s grafana state Pending
[cpu] +39.1s grafana state Alerting
[cpu] +48.3s ticket #1 open severity=warning value=0.9888897303449483 fired_at=2026-12-14T06:48:10Z
[cpu] +48.5s container removed
[cpu] +78.7s ticket #1 resolved resolved_at=2026-12-14T06:48:40Z
```

Rule: Container CPU high, `for: 20s`. Pending took 20s to show up (the rule runs every 10s and
the rate needs a few samples), Alerting 20s later, and the ticket about 9s after that.

### Memory climb

```
$ make drill-memory
[memory] started obs-chaos-memory-068d67
[memory] +14.6s grafana state Normal
[memory] +25.0s grafana state Pending
[memory] +44.7s grafana state Alerting
[memory] +44.7s ticket #2 open severity=critical value=0.8785400390625 fired_at=2026-12-14T06:49:40Z
[memory] +44.9s container removed
[memory] +65.1s ticket #2 resolved resolved_at=2026-12-14T06:50:00Z
```

Rule: Container memory near limit. The value is 0.879, so the 88% target is landing on the
working set that cAdvisor reports, with the 96 MB limit. The container is never killed: it stops
allocating at the target. The ticket shows up in the same poll as Alerting here because the poll
runs once a second and the notification had already gone out by then.

### Crash loop

```
$ make drill-crash
[crash] started obs-chaos-crash-025c2d
[crash] +8.3s grafana state Normal
[crash] +18.6s grafana state Pending
[crash] +27.9s grafana state Alerting
[crash] +33.0s ticket #3 open severity=critical value=2.0 fired_at=2026-12-14T06:50:40Z
[crash] +33.1s container removed
[crash] +154.1s ticket #3 resolved resolved_at=2026-12-14T06:52:40Z
```

Rule: Container restarting. The ticket summary was "restarted 2 time(s) in the last 2m" and
`notifications` was 2 (firing, then resolved). Resolve took the longest, 2 minutes after I removed
the container, because the rule counts start-time series over a 2 minute window and those series
only age out of it after that.

## What surprised me

- Time to ticket is not the `for` duration. CPU needed about 48s for a 20s `for`. The rest is the
  rule interval, the rate window and Grafana's notification grouping.
- The memory value was 0.879, close to my 0.88 target, so reading the cgroup is accurate enough
  to aim at a threshold.
- Removing the container is not what resolves the restart alert. The 2 minute window is. CPU and
  memory resolved in 20-30s, crash in 2 minutes.
- I mistakenly ran the crash drill's output through `grep`, which buffers, so I saw nothing for a
  few minutes and thought it had hung. It had not. The drill prints each line as it happens.

## What failed first time

The drills themselves worked on the first run, all three, so there is no fix to report there. What
did go wrong:

- My first full-suite run failed one test from stage 2,
  `test_every_panel_query_returns_data_for_a_burner`: it timed out after 90s waiting for CPU panel
  data for its burner container. I did not touch that test or the dashboard. The next two full runs
  passed it. My guess is a slow first scrape on a freshly started stack (the stack had just been
  rebuilt from scratch), but I did not reproduce it, so that is a guess. It is a real flake in the
  stage 2 test, not something I fixed.
- A watcher I wrote with `pgrep -f chaos.drill` matched itself and never finished. I killed it and
  waited on the process id instead.

## Tests

`tests/test_05_drills.py`:

- for each drill kind, the chaos container carries `lab=observability`, has memory and CPU limits,
  uses `--network none`, its image is labelled, and it is gone after `drill.stop`
- for each drill, `drill.run(...)` end to end: the alert fires, a ticket opens with the expected
  alertname and severity (cpu warning, memory and crash critical), the value makes sense (CPU above
  0.5, memory between 0.8 and 1.0, crash at least 1), the container is removed, and the same ticket
  becomes `resolved`. Fire wait is bounded at 300s and resolve at 480s.

No existing test was changed. The stage 1 label test counts four containers and three volumes; I
kept the chaos image out of `compose.yaml`, so those numbers still hold.

## Full suite

```
$ .venv/bin/python -m pytest -q          # run 1
1 failed, 32 passed in 667.89s (0:11:07)
$ .venv/bin/python -m pytest -q          # run 2
33 passed in 620.70s (0:10:20)
$ .venv/bin/python -m pytest -q          # run 3
33 passed in 620.53s (0:10:20)
```

Run 1's failure is the stage 2 flake above. I ran a third time to have two clean runs in a row.

## Cleanup check

After the last run and `docker compose down -v`:

```
$ docker ps -a --filter label=lab=observability       # empty
$ docker network ls --filter label=lab=observability  # empty
$ docker volume ls --filter label=lab=observability   # empty
$ docker image ls --filter label=lab=observability
obslab-chaos:local            2f0dda9d66d1         74MB         17.4MB
obslab-ticket-webhook:local   96a87f612285         74MB         17.4MB
```

The two labelled images stay (they are build output, and keep the next run quick). Remove them
with `docker image rm obslab-chaos:local obslab-ticket-webhook:local`.

## What this does not cover

- Only one run of each drill is captured in the timelines above. Times vary a few seconds.
- The drills fire one fault at a time. I did not run two at once.
- The OOM kill path is not exercised: the memory drill stops short of the limit on purpose.
- Docker Desktop for Mac only. cgroup v2 paths in `chaos.py` are what this VM exposes; I did not
  try Linux or cgroup v1.
