# Title: The bridge now wants a token, and ServiceNow went down on me for days
Date: 2026-11-17

## What I did
- The bridge (bridge/receiver.py) used to accept an alert from anything that could reach port 5001. Now every request needs a bearer token, and anything else gets a 401.
- The token is a random string in secrets/webhook_token, which is gitignored. Compose hands it to both Alertmanager and the bridge as a secret. Alertmanager sends it with credentials_file, the bridge reads it from ALERT_WEBHOOK_TOKEN_FILE.
- If that file is configured but missing or empty, the bridge refuses to start instead of quietly accepting everything.
- The compare uses hmac.compare_digest, so the response time doesn't leak how much of a guess was right.
- 12 new tests, 32 pass in total.
- Checked live: from inside the Alertmanager container I posted with no token and got "HTTP/1.0 401 Unauthorized", and the bridge logged the rejection. Alertmanager loaded its config with credentials_file without complaint.
- Then I stopped the worker to fire WorkerDown again, and ServiceNow was in the middle of scheduled maintenance.

## What broke or surprised me
1. My own test caught a real bug. The first version answered 401 without reading the request body, and on Windows that resets the connection, so the sender got ConnectionAbortedError instead of a 401. The test failed one run in a few. The fix is to read the body before rejecting.
2. The instance answered HTTP 500 for the whole time. The bridge turned that into a 502, and Alertmanager kept retrying. It makes about 12 attempts in a minute with growing gaps (1, 1, 1, 2, 3, 3, 6, 6, 10, 18 seconds), logs "notify retry canceled after 12 attempts", and starts over the next minute.
3. A second alert joined. OrdersLost started failing at 15:23:24 UTC, because orders had been stuck for more than 10 minutes. After 12 minutes it was 168 failed attempts for two alerts. By Wednesday evening it was 19,370, with 0 tickets created.
4. One line per attempt means one alert produces about a thousand log lines an hour.
5. Nothing tells me this is happening. There is no alert for "the bridge cannot reach ServiceNow". The only sign is the bridge log.
6. Docker Desktop exited on its own on Wednesday evening, so the retrying stopped when the stack did.

## What I tried (including what didn't work)
- Broke the token check on purpose (made it always allow) and 6 of the new tests failed. Put it back after.
- Planned to finish the least privilege ServiceNow user the same day. Couldn't, because the instance was down.

## Decision and why
- The token lives in a file, not in .env or in alertmanager.yml. Alertmanager can't read environment variables in its config, and I don't want the token in a file I commit.
- Fail closed: a configured but empty token file stops the bridge.
- The bridge does not do its own retrying. It answers 502 right away and Alertmanager owns the timing, so there is one place to look.

## Evidence
- devlog/evidence/2026-11-17-servicenow-outage.txt (bridge and Alertmanager lines from the first minutes, with counts)
- bridge/receiver.py, tests/test_bridge.py, docker-compose.yml, observability/alertmanager/alertmanager.yml, .env.example

## Not sure yet
- What happens when ServiceNow comes back: does the next retry create the ticket, or find INC0010001 and say "exists"?
- Whether a user with only the itil role can both create and read incidents. If it can create but not read, the duplicate check would quietly stop working.
- Should there be an alert for "the bridge is failing to reach the ticketing system", and where should it go if the ticketing system is the thing that is down?
- Is a thousand log lines an hour per alert acceptable, or should the bridge log the first failure and then a count?
