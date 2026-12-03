# Title: First fault injection, stopping the database
Date: 2026-12-02

## Prediction (written at 6:50 PM on Dec 2, before I ran anything)
I'm going to stop the Postgres container for about 5 minutes while the load generator keeps sending orders. I worked out what I expect by reading the alert rules, the API code and the worker code.

What each alert watches, and whether a stopped database touches it:
- WorkerDown watches whether the worker's metrics page is up. The worker catches the database error and retries every 5 seconds, so the process stays alive. I expect it not to fire.
- ApiDown watches whether the API's metrics page is up. The metrics page still answers when the database is gone, because the queue collector catches the error and reports nothing. I expect it not to fire.
- OrdersBacklog and OrdersLost watch the age of the oldest pending order, which comes from the database. The number should disappear, and a missing number is not "greater than 30", so I expect neither to fire.
- OrdersSlow watches how many order requests finish under 500 ms. A failed connection fails fast, so I expect it not to fire.
- OrdersErrorRate watches the share of order requests that return a 5xx. POST /orders can't connect, the error isn't caught, and FastAPI returns a 500. This is the only one I expect to fire.

My three answers:
1. First alert: OrdersErrorRate.
2. Time until it fires: about 5.5 minutes after the database stops. The rule needs 5 full minutes (for: 5m), plus up to 15 seconds for Prometheus to check and 10 seconds for Alertmanager to group.
3. A ServiceNow ticket opens, a warning with urgency 2, a few seconds after the alert fires, if the instance answers.

Two more guesses:
- The error rate is measured over 5 minutes, so it should stay above the limit for about 5 minutes after the database comes back. The alert might fire after the problem is already fixed.
- Nothing will say "database down". The API's /health check will fail, but no alert watches it.

What I'm not sure about: if the worker gets a database error that it doesn't catch, it would crash and WorkerDown would fire first.

## What I did
- Started the stack and found 57,188 orders still pending from the days it had been off. The worker clears about 5 a second, so that was about 3 hours of waiting. I marked every pending order older than 1 hour as failed (56,322 of them) to start with an empty queue. It is fake test data, and failed is one of the statuses my SLO 4 allows.
- Stopped the Postgres container at 6:56 PM and started it again exactly 5 minutes later, with the load generator still sending about 30 orders a minute.
- Watched Prometheus and Docker every 15 seconds with a small script, then read the bridge log.

## What broke or surprised me
What I got right:
1. WorkerDown and ApiDown never fired. Both processes stayed up. The worker kept retrying every 5 seconds and never crashed, so my worry about an uncaught error was for nothing.
2. The first alert was OrdersErrorRate, and it fired after the database was already back. The database started again at 00:01:23 UTC. The alert fired at 00:02:24 and said 75.93% of order requests were failing. It resolved at 00:07:24.
3. Nothing said "database". The API's /health check failed and Docker marked the API unhealthy from about a minute and a half after the stop until the database came back, and no alert watches it.

What I got wrong:
4. I said OrdersSlow would not fire because a failed connection fails fast. It fired at 00:02:39. The p95 for POST /orders went from 0.09 seconds to about 4.9 seconds, so every failed order waited almost 5 seconds before it failed.
5. I said 5.5 minutes until the first alert. It was 6 minutes 3 seconds, because the failures only showed up in the metrics a bit under a minute after the stop and the rule then waits 5 minutes.

Also:
6. One cause, two tickets. INC0010005 (OrdersErrorRate) and INC0010006 (OrdersSlow) were created 2 and 1 seconds after their alerts fired. Neither mentions the database.
7. The orders_pending number disappeared while the database was down, as I designed it. Nothing alerted on that either.
8. Resolved alerts did not close either ticket, which I already knew.

## What I tried (including what didn't work)
- I wanted to start the test straight away. The backlog meant the old OrdersLost and OrdersBacklog alerts would still have been firing, which would have hidden which alert came first.
- My first version of the watching script cut Docker's status text at the first word. I fixed it before the test.

## Decision and why
- I cleared the old backlog by marking it failed, instead of waiting 3 hours or running with it, so the test started from a quiet baseline.
- I wrote my predictions into this file before running anything. Without that I would have remembered being right about OrdersSlow.
- I am not changing any alert yet.

## Evidence
- devlog/evidence/2026-12-02-database-stop.txt (bridge log, latency, and the state every 15 seconds)
- Tickets INC0010005 and INC0010006 in the ServiceNow developer instance

## Not sure yet
- Why a failed request takes almost 5 seconds. Maybe the stopped container's name stops resolving, or a connection timeout. I have not checked.
- Whether to alert on the /health check, on the "database unreachable" log line, or on something else.
- Whether OrdersSlow should be held back during an outage, the way OrdersBacklog is held back, so one problem makes one ticket.
- The 5 minute window means the error rate alert can fire after the problem is fixed. Is that acceptable, or too late to be useful?
