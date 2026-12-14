# 04: ticket webhook

**Stage 4 of 5.** A small `ticket-webhook` container receives Grafana's webhook, turns each alert
into a ticket record, and serves the records over HTTP. Grafana's contact point now points at it.

## What I built

- `webhook/app.py`: stdlib Python only (`http.server`, `sqlite3`, `json`). No pip install in the image.
- `webhook/Dockerfile`: `python:3.13-alpine`, labelled `lab=observability`.
- `compose.yaml`: new service `ticket-webhook`, port `127.0.0.1:8088` (override `OBS_WEBHOOK_PORT`),
  a healthcheck, and a named volume `ticket-data` (labelled) mounted at `/data` for the sqlite file.
  Grafana now has `depends_on: ticket-webhook: condition: service_healthy`, so it starts after the
  webhook is healthy.
- `grafana/provisioning/alerting/contact-points.yml`: `lab-placeholder` is gone, replaced by
  `lab-ticket-webhook`, a webhook POST to `http://ticket-webhook:8088/`. `policies.yml` still routes
  the root policy to the one contact point, now the new one.

Endpoints: `POST /` (Grafana), `GET /tickets` (optional `?status=open|resolved`),
`GET /tickets/<id>`, `GET /healthz`.

A ticket has: `id`, `alertname`, `severity` (from the alert's `severity` label), `container` (the
`name` label), `summary` (the annotation), `value` (number from the reduce step B), `value_string`,
`fired_at` (Grafana's `startsAt`), `resolved_at`, `status` (`open` / `resolved`), `notifications`,
`last_updated`, and the Grafana `fingerprint`.

### Dedupe and resolve rules I chose

- The key is the alert **fingerprint** Grafana puts on every alert. It is a hash of the label set, so
  one container plus one rule is one fingerprint.
- Firing, and an open ticket with that fingerprint exists: no new ticket. I bump `notifications`,
  `last_updated`, and refresh `value` and `summary`.
- Resolved, and an open ticket exists: status becomes `resolved`, `resolved_at` is Grafana's `endsAt`.
- Resolved with no open ticket: ignored (nothing to close).
- Firing again after a resolve: a new ticket. I treat that as a new incident, not a reopen. That is
  my call; a real ticketing system might reopen instead.

## The real payload

I did not want to guess the shape, so the webhook logs every payload it receives. I started the
stack and left a CPU burner running (`docker run -d --label lab=observability alpine sh -c 'while :; do :; done'`),
then read the container log. Trimmed to the parts that matter (the full thing also has
`silenceURL`, `message`, `groupKey` and so on):

```
{
  "receiver": "lab-ticket-webhook",
  "status": "firing",
  "alerts": [{
      "status": "firing",
      "labels": {"alertname": "Container restarting", "grafana_folder": "Observability lab",
                 "name": "obslab-test-ticket-webhook-1", "service": "containers",
                 "severity": "critical", "team": "platform"},
      "annotations": {"summary": "Container obslab-test-ticket-webhook-1 restarted 1 time(s) in the last 2m"},
      "startsAt": "2026-12-14T05:32:00Z",
      "endsAt": "0001-01-01T00:00:00Z",
      "fingerprint": "5ad9472cf7dfaee1",
      "values": {"A": 1, "B": 1, "C": 1},
      "valueString": "[ var='A' labels={name=obslab-test-ticket-webhook-1} value=1 ], [ var='B' ... ]",
      "orgId": 1 }],
  "groupLabels": {"alertname": "Container restarting", "name": "obslab-test-ticket-webhook-1"},
  "commonLabels": {...}, "commonAnnotations": {...},
  "externalURL": "http://localhost:3000/", "version": "1", "truncatedAlerts": 0, "orgId": 1,
  "title": "[FIRING:1] Container restarting obslab-test-ticket-webhook-1 (Observability lab containers critical platform)",
  "state": "alerting"
}
```

Things I learned from it:

- `alerts` is a list. One notification can carry several alerts, so the handler loops over it. I
  group by `alertname, name` in the policy, so in practice it is one alert per notification here.
- `values` is a plain map of the expression refIds to numbers (`B` is my reduce step). `valueString`
  is the human text form. I store both: the number as `value`, the text as `value_string`.
- `endsAt` is `0001-01-01T00:00:00Z` while firing. That is Go's zero time, not a real date.
- `labels.name` is the container name. That came from my PromQL `by (name)`.

The resolved notification, from the same run, after I removed the CPU burner:

```
resolved  [RESOLVED] Container CPU high obs-burn-cap (Observability lab containers warning platform)
{'status': 'resolved', 'startsAt': '2026-12-14T05:32:30Z', 'endsAt': '2026-12-14T05:33:30Z',
 'fingerprint': '01792363415430ce', 'values': {'A': 0.546..., 'B': 0.546..., 'C': 1}}
```

Same fingerprint as the firing one, a real `endsAt`. The ticket for it, read back from the API:

```
$ curl -s 127.0.0.1:8088/tickets/2
{"id": 2, "alertname": "Container CPU high", "severity": "warning", "container": "obs-burn-cap",
 "summary": "CPU high on obs-burn-cap: 1.00 cores (threshold 0.5)", "value": 1.0007252019902317,
 "fired_at": "2026-12-14T05:32:30Z", "resolved_at": "2026-12-14T05:33:30Z", "status": "resolved",
 "notifications": 2, "last_updated": "2026-12-14T05:33:37Z", "fingerprint": "01792363415430ce"}
```

(I dropped `value_string` from that to keep it short.) The webhook's own log for that run:

```
{"ts": "2026-12-14T05:32:47Z", "event": "alert_processed", "ticket": 1, "action": "created"}
{"ts": "2026-12-14T05:32:47Z", "event": "alert_processed", "ticket": 2, "action": "created"}
{"ts": "2026-12-14T05:33:37Z", "event": "alert_processed", "ticket": 2, "action": "resolved"}
```

Timeline for ticket 2: the alert started at 05:32:30, the notification reached the webhook at
05:32:47 (group_wait 5s plus evaluation), I removed the burner, Grafana resolved at 05:33:30, and
the resolved notification landed at 05:33:37.

## What did not work first time

1. **The healthcheck failed and Grafana never started.** I used
   `wget -q --spider http://localhost:8088/healthz` like the other services. The container was
   running but `compose up --wait` ended with:

   ```
   Container obslab-test-ticket-webhook-1 Error dependency ticket-webhook failed to start
   dependency failed to start: container obslab-test-ticket-webhook-1 is unhealthy
   ```

   The health log said `wget: can't connect to remote host: Connection refused`. I checked inside
   the container:

   ```
   $ docker exec obslab-test-ticket-webhook-1 wget -qO- http://localhost:8088/healthz
   wget: can't connect to remote host: Connection refused
   $ docker exec obslab-test-ticket-webhook-1 wget -qO- http://127.0.0.1:8088/healthz
   {"ok": true}
   ```

   My guess (I did not dig further) is that busybox wget tries `::1` for `localhost` while my server
   only listens on IPv4 `0.0.0.0`. Using `127.0.0.1` in the healthcheck fixed it. This also showed
   that `service_healthy` ordering works: Grafana was never started while the webhook was unhealthy.

2. **A ticket I did not ask for.** After the fixed `up`, the first real notification created two
   tickets, and ticket 1 was "Container restarting" for `obslab-test-ticket-webhook-1`, the webhook
   itself. The failed first `up` had already created a container with that name, and compose recreated
   it, so cAdvisor saw two start times under one name, and the restart rule (which counts series by
   name) read that as a restart. It is the rule doing what I wrote, not a webhook bug, but it means a
   compose recreate can produce a real-looking restart ticket. I left it.

3. **Stage 3 test expectation changed.** `test_placeholder_contact_point_and_policy` asserted the
   name `lab-placeholder`. That contact point no longer exists by design, so I renamed the test to
   `test_contact_point_and_policy` and changed the expected name to `lab-ticket-webhook`. The
   assertions are the same two (contact point exists, root policy points at it). Nothing was removed
   or loosened. `test_04_webhook.py` additionally checks the contact point's type and URL.

## The tests

`tests/test_04_webhook.py`, HTTP from Python with urllib (a `post_json` helper was added to
`tests/dockerlab.py`):

Unit-style, POSTing hand-made payloads in the real shape straight to the container, each with a
fresh random fingerprint so tests cannot affect each other:

- a firing payload creates a ticket with the right severity, container, value, fired time, summary,
  and `GET /tickets/<id>` returns the same record
- three repeated firing payloads for one fingerprint leave exactly one ticket (`notifications == 3`,
  latest value kept)
- a resolved payload closes it (`resolved_at` from `endsAt`), it leaves `?status=open`, and a later
  firing for the same fingerprint opens a second ticket
- a resolved payload with no open ticket is ignored
- a payload with no `alerts` gets 400; unknown ticket id and unknown path get 404

Checks on the setup: the webhook is healthy and bound to 127.0.0.1 only, container/image/volume all
carry `lab=observability`, and Grafana's provisioned contact point is a webhook to
`http://ticket-webhook:8088/`.

End to end: a CPU burner container makes Grafana fire the CPU rule, an open `warning` ticket for that
container appears in `/tickets` with a value above 0.5, then I remove the burner and the same ticket
becomes `resolved`. Both waits are polled with a 180s bound.

## Full suite

My first two full runs each had one failure, `test_every_resource_carries_the_lab_label` in
stage 1. It asserted exactly three labelled containers and two labelled volumes. Now there are four
and three. That was an expectation about the stack's size, not a check I should have loosened, so I
updated the numbers (the `SERVICES` list now includes `ticket-webhook`, volumes `== 3`) and kept the
same label assertions.

```
$ .venv/bin/python -m pytest -q
...........................                                              [100%]
27 passed in 299.77s (0:04:59)
$ .venv/bin/python -m pytest -q
...........................                                              [100%]
27 passed in 328.73s (0:05:28)
```

## What this does not cover

- Delivery retries: if the webhook is down, Grafana retries on its own schedule; I did not test it.
- The memory and restart rules are covered end to end only up to Alerting (stage 3). Only CPU is
  tested through to a ticket and a resolve.
- Auth: the webhook accepts any POST on the lab network and on localhost. Fine for a lab, not otherwise.
- Payloads are logged in full, which is useful here because everything is synthetic.
- No ticket retention or cleanup. The sqlite file lives on the named volume until `down -v`.
- Docker Desktop for Mac and Grafana 12.1.0 only.
