# Production Support Lab

A small app made of several services that I run, monitor, break on purpose, and support like a production system.

## Status (Dec 30, 2026)

The path from a running app to a ServiceNow ticket works, I've run a fault test by hand and written it up, and the tests run in CI. I'm wrapping the project up here. What's left is listed under Known gaps.

| Piece | State |
|---|---|
| FastAPI orders API, background worker, Postgres and a load generator in Docker Compose | Working |
| [4 SLOs](docs/slos.md), Prometheus metrics and a Grafana dashboard | Working |
| 6 alert rules in Prometheus, routed by Alertmanager | Working |
| JSON logs in Loki (shipped by Alloy), with emails and card numbers masked | Working |
| Python bridge that opens a ServiceNow incident for each firing alert, on a developer instance | Working |
| Shared token between Alertmanager and the bridge | Working |
| Tests for the bridge and the log masking | 37 passing, run by [CI](.github/workflows/ci.yml) on GitHub, which also checks the alert rules with `promtool` |
| [Runbooks](docs/runbooks/) | 1 so far (worker down) |
| Fault injection | One test so far, by hand: [stopped the database for 5 minutes](devlog/2026-12-02-first-fault-injection.md). No scripts yet |
| [Postmortems](docs/postmortems/) | 1 written, for the database test |

## Known gaps

* The database still stores card numbers and emails in plain text. Only the logs are masked.
* A resolved alert doesn't close its incident. A person does that.
* Nothing alerts me when the bridge can't reach ServiceNow. On Nov 24 it logged [3,201 failed calls](devlog/evidence/2026-11-24-timeout-and-failures.txt) and I only found out from the log.
* I still don't know what ServiceNow sent back during those failures. The bridge now logs the status and type of an unreadable reply (only the title for a web page), but so far I've only tested that against fake replies.
* The bridge gives ServiceNow 5 seconds. Once a create timed out after the ticket had already been made. The lookup before every create stopped a second one.
* The bridge's ServiceNow user still has [more roles than its two jobs seem to need](devlog/evidence/2026-11-26-role-test.txt). Swapping `itil` for `sn_incident_write` took it from 47 to 28.
* Nothing alerts on a database outage or on the API's `/health` check. In the first fault test only the failing orders were noticed, [6 minutes in](devlog/evidence/2026-12-02-database-stop.txt).
* One outage opened two tickets (OrdersErrorRate and OrdersSlow), and neither mentions the database.
* Failed order requests wait about 3.9 seconds before failing, [because looking up the name `db` takes that long when the container is stopped](devlog/2026-12-30-why-failed-orders-wait-5-seconds.md). I haven't found out why the lookup is slow, and a connect timeout doesn't help.
* Traffic between the containers is plain HTTP.

## How it fits together

* The load generator sends orders to the API. The API saves them in Postgres and the worker processes them.
* Prometheus collects metrics and Grafana shows them. Alloy ships the app logs to Loki.
* Prometheus checks the alert rules, Alertmanager sends alerts to the bridge, and the bridge calls ServiceNow. It looks for an open incident for that alert before it creates one.

## Run it

You need Docker with Compose, and Python for the token and the tests.

1. Copy `.env.example` to `.env` and change the passwords.
2. Create the webhook token with the command written in `.env.example`.
3. Run `docker compose up -d --build`.
4. Open Grafana at http://localhost:3000. Prometheus is on port 9090, Alertmanager on 9093 and the API on 8000.

ServiceNow is optional. Leave the `SERVICENOW_*` settings empty and the bridge only logs alerts. To open real incidents, I use a separate user on a developer instance with `sn_incident_write` and `snc_basic_auth_api_access`.

Tests: `python -m pytest` (needs `pytest`).

## Why

My first project, [SupportOps Insight](https://github.com/darshanpushpan/SupportOps-Insight-dashboard), parsed simulated log files. This one produces real metrics and logs from a running system, so I can practise the whole support loop: detect, ticket, troubleshoot, resolve, write it up.

## Next

* An alert on the API health check, so a database outage is named (see the [postmortem](docs/postmortems/001-database-stopped.md) actions)
* An inhibit rule so one outage opens one ticket
* More fault tests, each with my prediction written down first

## Devlog

Progress notes are in [`devlog/`](devlog/), with log excerpts in [`devlog/evidence/`](devlog/evidence/).
