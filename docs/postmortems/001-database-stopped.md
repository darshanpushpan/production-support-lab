# Postmortem 001: database stopped, orders failed, alerts were late

This was a planned test, not a real outage. I stopped the database on purpose to see what my monitoring would say. I treat it like an incident so I can practise the write up.

Date: 2026-12-02 (UTC 23:56 to 00:08, which was 6:56 PM to 7:08 PM local)
Written: 2026-12-30
Status: closed, with open actions below

## Summary

I stopped the Postgres container for 5 minutes while the load generator kept sending about 30 orders a minute. Every order that arrived failed with HTTP 500. The first alert fired 6 minutes 3 seconds after the stop, which was 1 minute after the database was already back. A second alert fired 15 seconds later. Each alert opened its own ServiceNow ticket, and neither ticket says the database was the problem.

## Impact

- Orders sent during the 5 minutes failed. When the first alert fired, 75.93% of order requests in the 5 minute window were failing.
- The API's health check failed and Docker marked the API unhealthy for about 4 minutes.
- No real customer was affected. All the data is fake.

## Timeline (UTC)

| Time | What happened |
|---|---|
| 23:56:21 | Database stopped |
| 23:57:10 | Error rate first shows in the metrics (3%) |
| 23:57:39 | Docker marks the API unhealthy (no alert watches this) |
| 00:01:23 | Database started again |
| 00:02:24 | OrdersErrorRate fires (75.93% failing) |
| 00:02:26 | ServiceNow ticket INC0010005 created |
| 00:02:39 | OrdersSlow fires (only 30.91% of orders under 500 ms) |
| 00:02:40 | ServiceNow ticket INC0010006 created |
| 00:06:39 | OrdersSlow resolves |
| 00:07:24 | OrdersErrorRate resolves |

Raw lines are in [devlog/evidence/2026-12-02-database-stop.txt](../../devlog/evidence/2026-12-02-database-stop.txt).

## What detected it

Only the order metrics noticed. WorkerDown and ApiDown stayed quiet because both processes kept running: the worker catches the database error and retries every 5 seconds, and the API's metrics page still answers without the database. Nothing in my setup says "database".

## Why it was slow to detect

- OrdersErrorRate has `for: 5m`, so the problem has to last 5 minutes before the alert fires. The failures also took about 50 seconds to show up in the metrics.
- The error rate is measured over 5 minutes, so it stays high for a while after the fix. That is why the alert fired after the database was already back.

## Why failed orders were slow

A failed order took about 3.9 seconds, not the "almost 5" I first wrote. The time is spent looking up the name `db`: with the container stopped, the lookup waits about 3.85 seconds and then fails with "Name or service not known". A database connect timeout does not help, because the connection is never tried. Details: [devlog/2026-12-30-why-failed-orders-wait-5-seconds.md](../../devlog/2026-12-30-why-failed-orders-wait-5-seconds.md).

My Dec 2 note said the p95 was 4.88 seconds. That number is an artifact of my latency buckets (the top two are 2.5 and 5 seconds), so it overstated the wait.

## What went well

- The worker never crashed.
- The alert bridge created tickets, and it did not create duplicates.
- I wrote my predictions down before the test, so I could see which ones were wrong.

## What went badly

- One outage opened two tickets, and neither mentions the database.
- The alert fired after the problem was fixed.
- Nothing alerts on the health check, which failed for about 4 minutes.
- The `orders_pending` number disappeared while the database was down, and nothing alerted on that either.
- Resolved alerts do not close their tickets.

## Actions

| Action | State |
|---|---|
| Alert on the API health check, so a database outage is named | Not done |
| Stop OrdersSlow from opening a second ticket when OrdersErrorRate is already firing (inhibit rule) | Not done |
| Make the metrics page report "database unreachable" instead of reporting nothing | Not done |
| Ask why the name lookup takes about 3.85 seconds before failing | Not done |
| Decide whether a 5 minute window is acceptable for the error rate alert | Open question |
| Close the four test tickets in ServiceNow | Not done |

I'm wrapping this project up, so the actions above are the honest list of what is left, not a promise.
