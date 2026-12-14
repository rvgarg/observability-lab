# 01: the stack, and whether cAdvisor works on Docker Desktop for Mac

**Stage 1 of 5.** Compose stack with Prometheus and cAdvisor up and healthy, Grafana as an
empty placeholder. Before building anything I wanted to know one thing: does cAdvisor on Docker
Desktop for Mac give me per-container CPU, memory and restart data for *my* containers? Every
later stage (dashboard, alert rules, chaos drills) depends on it.

## What I expected

On Linux the usual cAdvisor recipe works. Docker Desktop runs containers in a Linux VM, so I
guessed the cgroup data would be there but the container names and labels might not be.

## First try: the standard recipe, cAdvisor v0.52.1

I started a CPU burner with a 64 MB limit and cAdvisor v0.52.1 with the usual mounts (the whole
`/var/run` directory, not the socket file itself).

```
$ docker run -d --name obs-probe-target --label lab=observability --memory 64m alpine sh -c 'while :; do :; done'
$ curl -s 127.0.0.1:18080/metrics | grep '^container_cpu_usage_seconds_total' | grep 0e3a87d0
container_cpu_usage_seconds_total{cpu="total",id="/docker/0e3a87d04dddab282979e3febc55f8bb33c613b00a9da60cd6a38fa4a22d9a87"} 13.81
```

CPU, working set, memory limit and start time were all there. But only as a bare cgroup `id`. No
`name`, no `image`, no `container_label_lab`. I could not tell which container was mine without
looking up the ID by hand. The log said why:

```
Registration of the docker container factory failed: failed to validate Docker info: ...
Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?
```

## Second try: mount the socket file itself

I mounted `/var/run/docker.sock` directly. The docker factory registered this time, and then
every real container failed:

```
Failed to process watch event {EventType:0 Name:/docker/3b1e0ed1...}: failed to identify the
read-write layer ID for container "3b1e0ed1...". - open /rootfs/var/lib/docker/image/overlayfs/
layerdb/mounts/3b1e0ed1.../mount-id: no such file or directory
```

Worse than before: now the container series disappeared completely (zero lines for my burner).
My reading, not confirmed beyond this log: this Docker uses the containerd image store, so the
`layerdb/.../mount-id` file cAdvisor 0.52 looks for does not exist.

## Third try: a newer cAdvisor

I checked the releases (v0.61.1 is the latest) and pulled it from `ghcr.io/google/cadvisor`.
The old `gcr.io` path has no tag past what I tried. With only the docker socket it logged
`unable to create containerd client`, so it wants the containerd socket too. I mounted
`/run/containerd/containerd.sock` as well. This worked:

```
Registration of the docker container factory successfully
Registration of the containerd container factory successfully
```

```
container_cpu_usage_seconds_total{container_label_lab="observability",cpu="total",id="/docker/0e3a87d0...",image="alpine",name="obs-probe-target"} 153.47
container_memory_working_set_bytes{container_label_lab="observability",id="/docker/0e3a87d0...",image="alpine",name="obs-probe-target"} 602112
container_spec_memory_limit_bytes{container_label_lab="observability",id="/docker/0e3a87d0...",image="alpine",name="obs-probe-target"} 6.7108864e+07
container_start_time_seconds{container_label_lab="observability",id="/docker/0e3a87d0...",image="alpine",name="obs-probe-target"} 1.797176635e+09
```

(I cut the empty `container_label_io_*` labels out of the lines above. cAdvisor adds a few of
them to every series.)

So on this machine: CPU, memory working set, memory limit, start time, a `name` label, and the
container's own `lab=observability` label (as `container_label_lab`) all work. That is the
version and the mounts that went into `compose.yaml`. The 64 MB limit shows up as 67108864,
which is what I set.

## Restarts: there is no restart counter

I grepped the metric names. The only restart-ish ones are `container_oom_events_total` and
nothing else with "restart" in the name. So my first idea, `changes(container_start_time_seconds[2m])`,
should have counted restarts. I started a container that exits after 8 seconds with
`--restart on-failure` and tried it:

```
changes(container_start_time_seconds{name="obs-t-dbg"}[2m])  ->  value "0"
```

Zero, while `docker inspect` said `RestartCount=9`. I listed the raw series for that name:

```
{'container_label_restartcount': '1', 'name': 'obs-t-dbg'} 2 samples
{'container_label_restartcount': '2', 'name': 'obs-t-dbg'} 1 samples
{'container_label_restartcount': '3', 'name': 'obs-t-dbg'} 2 samples
...
{'container_label_restartcount': '8', 'name': 'obs-t-dbg'} 2 samples
```

That explains it. Docker puts a `restartcount` label on the container, cAdvisor turns it into
a label, and each restart gets a **new series** with a different value for it. Each series has
only one start time, so `changes()` never sees a change. The label is a string on a gauge, not
a counter.

The signal that does work is the number of distinct series for one container name in a window:

```
count(last_over_time(container_start_time_seconds{name="obs-t-dbg"}[2m]))
```

A container that has not restarted gives 1, and each restart adds one for as long as the
window covers it. The first series (restartcount 0) has no `restartcount` label at all, so
`count by (container_label_restartcount)` would miscount it. I will use the series count in
stage 3 for the restart alert, and say so there.

A caveat I saw but did not chase: series for a restarting container vanish between runs, so
the instant value flips between present and absent (`[]`) when I query it. Range-window
functions smooth that out, plain instant queries do not.

## The stack

`compose.yaml` runs cAdvisor, then Prometheus once cAdvisor is healthy, then Grafana once
Prometheus is healthy (`depends_on` with `condition: service_healthy`). All three have
healthchecks using `wget` (present in all three images, I checked). Ports are on `127.0.0.1`
only. Prometheus scrapes every 5 seconds so tests do not wait long.

```
$ docker compose -f compose.yaml -p obslab-test up -d --wait
$ docker compose -f compose.yaml -p obslab-test ps --format '{{.Service}} {{.Status}}'
```

The tests cover:

- all three services reach `healthy`
- every container, the network and both volumes carry `lab=observability`
- every published port is bound to `127.0.0.1`
- the Grafana placeholder answers `/api/health`
- Prometheus targets `cadvisor` and `prometheus` are `up`
- a labelled burner container shows CPU, memory, limit and start time under its own name
  and label, and its CPU rate is above zero
- a restarting container shows up as two or more series (the fallback above)

First full run: one failure, the `changes()` test above. After I changed it to the series
count it passed.

```
$ .venv/bin/python -m pytest -q
.......                                                                  [100%]
7 passed in 42.69s
$ .venv/bin/python -m pytest -q
.......                                                                  [100%]
7 passed in 39.50s
```

After both runs, no labelled containers, networks or volumes were left.

## What this does not cover

- Only tested on this Mac (Docker Desktop 29.10, Apple Silicon, containerd image store). A
  different Docker Desktop version or the classic image store might behave differently.
- cAdvisor runs `privileged` and mounts the Docker and containerd sockets read-only. That is
  a lot of access for a metrics agent. It is fine for a local lab, not something I would copy
  anywhere real without thinking about it.
- The images I pull (Prometheus, cAdvisor, Grafana) are third-party and not labelled
  `lab=observability`, since I cannot label an image I did not build. Containers, networks and
  volumes are labelled.
- Host ports 8081, 9090 and 3000 must be free. They can be changed with `OBS_CADVISOR_PORT`,
  `OBS_PROMETHEUS_PORT` and `OBS_GRAFANA_PORT`.
