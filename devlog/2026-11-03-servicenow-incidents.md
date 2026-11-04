# Title: A firing alert now opens a ServiceNow incident on its own
Date: 2026-11-03

## What I did
- The alert bridge (bridge/receiver.py) used to only print alerts. Now every firing alert also creates an incident in my ServiceNow developer instance through the Table API. It uses the standard library only, no new packages.
- The instance name, user and password come from SERVICENOW_INSTANCE, SERVICENOW_USER and SERVICENOW_PASSWORD in my gitignored .env. If any of them is missing the bridge still starts and just logs, so the stack works on a machine with no ServiceNow.
- Each incident gets a short description (alert name and summary), a description with the start time, runbook path and labels, and urgency and impact from the alert severity (critical is 1, warning is 2, anything else is 3).
- The alert's fingerprint goes into the incident's correlation_id. Before creating anything the bridge looks for an open incident with that same correlation_id, so a repeat notification doesn't make a second ticket.
- If ServiceNow can't be reached the bridge answers 502, so Alertmanager sends the same notification again later.
- Resolved alerts are only logged. They don't touch ServiceNow.
- 13 new pytest tests against a small fake ServiceNow that runs inside the test. 20 tests pass in total with the 7 redaction ones.
- Real run: stopped the worker, WorkerDown fired, the bridge created INC0010001.

## What broke or surprised me
1. I never set the priority, but the incident shows 1 Critical. ServiceNow works it out from impact and urgency, which is why I only send those two.
2. The incident has no caller, even though Caller has a red star in the form. The API accepted it anyway, so the form rules and the API rules are not the same thing. Assignment group, service and configuration item are empty too, and category defaulted to Inquiry.
3. The times don't match at first glance. The bridge log says 00:12:24 (UTC), the incident says Opened 2026-11-03 16:12:26, and the description says Started 2026-11-04T00:12:09Z. It is the same moment, ServiceNow just shows the instance's own time zone. The bridge made the incident about 15 seconds after the alert started firing.
4. The alert resolved at 00:13:24 and the incident is still State New. That is what the code does, but it looks odd in the list, a critical incident for something that has already recovered.

## What I tried (including what didn't work)
- My first version logged only the exception class name when ServiceNow failed. That tells you nothing for a DNS or certificate problem, so it now logs the reason too. A test makes sure the password never ends up in that line.
- Broke the duplicate check on purpose (made the lookup never find anything) and the "same alert twice" test failed with 2 incidents instead of 1. Put it back after.
- Wanted to see the duplicate check work for real, but the worker came back before Alertmanager sent the alert again, so I never got a "servicenow exists" line in the live run. Only the fake ServiceNow has proven that part so far.

## Decision and why
- Look up before create, instead of trusting Alertmanager to never repeat itself. It repeats every hour while an alert is firing, and it retries after a 502, so the same alert will reach the bridge more than once.
- Return 502 on a ServiceNow failure rather than swallowing it. A swallowed error means the page is silently lost. A 502 means it gets tried again.
- Don't close incidents on resolve yet. Closing needs a close code and notes, and an alert that flaps would open and close tickets over and over. For now a person decides when it is really over.
- Using the admin account of my developer instance for this first run, because it was fastest. That is not how it should stay.

## Evidence
- devlog/evidence/2026-11-03-servicenow-bridge.txt (bridge log from the WorkerDown run, pytest output)
- devlog/screenshots/servicenow-incident-list.png (INC0010001 at the top of the incident list)
- devlog/screenshots/servicenow-incident.png (the incident with the runbook line in the description)
- bridge/receiver.py, tests/test_bridge.py, docker-compose.yml, .env.example

## Not sure yet
- The incident list shows it as updated by system at 2026-11-04 04:12:27, 12 hours after it was opened, and I didn't change it. I haven't looked at the audit history to see what touched it.
- The live duplicate check. I want to stop the worker again while INC0010001 is still open and see "servicenow exists" in the log.
- What should happen on resolve: add a work note, or close it, or leave it to a person.
- The admin account has to go. A dedicated user that can only create and read incidents is the next post, along with where the password lives and whether the bridge itself should require a token.
