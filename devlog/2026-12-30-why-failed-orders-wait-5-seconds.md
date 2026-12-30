# Title: Why does a failed order wait almost 5 seconds?
Date: 2026-12-30

## Guess (written before I ran anything)
On Dec 2 the p95 for POST /orders went from 0.09 seconds to about 4.9 seconds while the database was stopped. I never checked why.

What I know from reading the code: `get_conn()` in api/main.py calls `psycopg.connect(DATABASE_URL)` with no connect_timeout. Only the metrics collector sets one (3 seconds).

My guess: the 5 seconds is the API trying to look up the name `db`. When the container is stopped, Docker's DNS can't answer for that name, so the lookup waits before it gives up. If that's right, the delay happens before any connection is tried, and a connect_timeout would not shorten it.

The other possibility: the name still resolves, and the connection attempt itself hangs until something gives up. In that case a connect_timeout would cap it.

## What I'll do
1. Start only the database and the API, so nothing else is sending orders.
2. Time 3 orders with the database up, as a baseline.
3. Stop the database, then time 3 orders and copy the exact error line from the API log.
4. From inside the API container, time the name lookup for `db` and a raw connection separately.
5. Start the database again.

## What I found
- Orders with the database up: 0.01 to 0.05 seconds.
- Orders with the database stopped: HTTP 500 after 4.02, 3.87 and 3.86 seconds. The API log line each time is `psycopg.OperationalError: [Errno -2] Name or service not known`.
- From inside the API container, looking up the name `db` took 3.85 seconds and then failed. `psycopg.connect` took 3.84 seconds. Adding `connect_timeout=2` changed nothing (3.83 seconds).
- So my guess was right: the wait is the name lookup, before any connection is tried. A connect timeout can't shorten it.

## What I got wrong on Dec 2
I wrote that failed orders waited "almost 5 seconds". The real wait is about 3.9 seconds. The 4.88 came from the p95 query: my latency buckets end with 2.5 and 5, and when every request lands in that bucket, Prometheus guesses a point inside it (2.5 + 0.95 x 2.5 = 4.875). Nobody waited 4.88 seconds. The alert still fired, because 3.9 seconds is far over the 500 ms limit.

## What I did not find
- Why the lookup takes about 3.85 seconds before it gives up. I only measured it. I haven't looked at how Docker's DNS handles a stopped container's name.

## Decision and why
- I'm not changing the code. A connect timeout is still a good idea, but it would not have helped here.
- The better fix is to alert on the health check, which already fails during this outage and has no alert. That's listed as a known gap in the README rather than built, because I'm wrapping the project up.

## Evidence
- devlog/evidence/2026-12-30-failed-order-wait.txt
