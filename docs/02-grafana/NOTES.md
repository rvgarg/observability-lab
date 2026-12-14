# 02: Grafana provisioned from files

**Stage 2 of 5.** Grafana gets its Prometheus data source and one dashboard from files in the
repo. I never open the UI to set anything up, so a fresh `docker compose up` gives the same
Grafana every time.

## What I built

- `grafana/provisioning/datasources/prometheus.yml`: one data source, uid `prometheus`,
  pointing at `http://prometheus:9090` (the compose service name), default, not editable.
- `grafana/provisioning/dashboards/dashboards.yml`: a file provider that reads
  `/etc/grafana/dashboards`.
- `grafana/dashboards/containers.json`: the dashboard, uid `obs-containers`, three panels.
- `compose.yaml`: the two directories are mounted into Grafana with `:ro`.

The panels, all filtered to `container_label_lab="observability"` so only lab containers show:

| Panel | Query |
|---|---|
| Container CPU | `sum by (name) (rate(container_cpu_usage_seconds_total{...,name!=""}[1m]))` |
| Memory working set vs limit | working set, and `container_spec_memory_limit_bytes > 0` as a second query |
| Container restarts | `count by (name) (last_over_time(container_start_time_seconds{...}[2m])) - 1` |

The restart panel uses the series-count idea from stage 1 (`changes()` gave 0 there). The
`last_over_time` window matters: stage 1 showed instant queries for a crash-looping container
flip to empty, and a 2m window smooths that. The `- 1` is there because a container that never
restarted has one series, so zero restarts reads as 0. I added the `> 0` on the limit so
containers with no limit (limit 0) do not draw a flat line at zero.

## Checking it by hand

```
$ docker compose -p obslab-test up -d --wait
 Container obslab-test-cadvisor-1 Healthy
 Container obslab-test-prometheus-1 Healthy
 Container obslab-test-grafana-1 Healthy
$ curl -s -u admin:lab-only-admin 127.0.0.1:3000/api/datasources/uid/prometheus/health
{"details":{"application":"Prometheus","features":{"rulerApiEnabled":false}},"message":"Successfully queried the Prometheus API.","status":"OK"}
```

Data source fields from the API:

```
{'name': 'Prometheus', 'type': 'prometheus', 'url': 'http://prometheus:9090', 'isDefault': True, 'readOnly': True}
```

`readOnly: True` is how Grafana tells me it came from a file. The dashboard says the same
thing in its metadata, with the file name as the external id:

```
provisioned=True  externalId=containers.json  ['Container CPU', 'Memory working set vs limit', 'Container restarts']
```

## What did not work first time

- **My `sed` did nothing.** I first mounted the dashboards at `/var/lib/grafana/dashboards`,
  which sits inside the `grafana-data` volume mount. I wanted to move it to `/etc/grafana/dashboards`,
  ran `sed -i` the Linux way, and macOS `sed` rejected it with
  `command c expects \ followed by text`. The mounts were still the old path when I ran the
  tests, so the read-only mount test failed with a `KeyError` on the new path. Using
  `sed -i ''` fixed it. A mount nested inside a named volume would have worked, but I
  prefer the config outside the data volume.
- **My test crashed on an empty frame.** Grafana's `/api/ds/query` returns a frame with only a
  time column before Prometheus has data for the burner. I indexed the value column and got
  `IndexError: list index out of range`. The test now reads every column after the first and
  keeps polling until one has a value.

## The tests

`tests/test_02_grafana.py`:

- the data source is provisioned (read-only, default) and its health check returns OK
- the dashboard exists, is marked provisioned, and has exactly the three panels
- the Grafana container mounts both directories read-only
- for each query in each panel, I start one labelled burner (64 MB limit, burns CPU for 8
  seconds, exits 1, `--restart on-failure`), narrow the panel's own expression to its name,
  send it through Grafana's `/api/ds/query`, and poll until a value comes back

The last test runs the expressions stored in the dashboard JSON, not copies I typed, so it
fails if someone edits a panel into something that returns nothing. The one thing it does
change is the selector: `name!=""` becomes `name="<burner>"`. It checks the narrowed
expression still contains the burner name, so a panel that stops using `name!=""` fails loudly.

## Full suite

```
$ .venv/bin/python -m pytest -q
...........                                                              [100%]
11 passed in 72.25s (0:01:12)
$ .venv/bin/python -m pytest -q
...........                                                              [100%]
11 passed in 67.99s (0:01:07)
```

Afterwards no labelled containers or volumes were left. I also renamed one stage 1 test
(`test_grafana_placeholder_is_up` to `test_grafana_is_up`) since Grafana is no longer a placeholder.

## What this does not cover

- It proves the queries return data, not that the graphs look right. I did not open the
  dashboard in a browser.
- The restart panel counts restarts seen inside the last 2 minutes, not total restarts.
  A container that restarted an hour ago reads 0 again.
- Admin login is `admin` / `lab-only-admin`, a throwaway value from the compose file.
- Grafana 12.1.0 only, on this Mac.
