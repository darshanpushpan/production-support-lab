"""Receives Alertmanager webhooks and opens a ServiceNow incident for each firing alert.

If the SERVICENOW_* settings are missing, it only logs the alerts, so the stack
still starts on a machine with no ServiceNow instance.

If ALERT_WEBHOOK_TOKEN_FILE is set, every request must carry that token as a
bearer token, otherwise anything that can reach port 5001 could open tickets.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

MAX_BODY = 1_000_000  # don't read arbitrarily large requests
SHORT_DESCRIPTION_MAX = 160  # ServiceNow's limit for incident.short_description
REQUEST_TIMEOUT = 5  # seconds per ServiceNow call
REPLY_PREVIEW = 80  # characters of an unreadable reply to put in the log

# ServiceNow uses 1 = high, 2 = medium, 3 = low for both urgency and impact.
# Priority is worked out by ServiceNow from those two, so we don't set it.
SEVERITY_TO_LEVEL = {"critical": 1, "warning": 2}
DEFAULT_LEVEL = 3


def config_from_env():
    """Read the ServiceNow settings from the environment, or None if any is missing."""
    instance = os.environ.get("SERVICENOW_INSTANCE", "").strip()
    user = os.environ.get("SERVICENOW_USER", "").strip()
    password = os.environ.get("SERVICENOW_PASSWORD", "")
    if not (instance and user and password):
        return None
    return {
        "base_url": f"https://{instance}.service-now.com",
        "user": user,
        "password": password,
    }


def webhook_token_from_env():
    """Read the shared webhook token from the file named in the environment.

    Returns None when no file is configured (no check). If a file is configured
    but missing or empty, stop instead of quietly accepting everything.
    """
    path = os.environ.get("ALERT_WEBHOOK_TOKEN_FILE", "").strip()
    if not path:
        return None
    with open(path, encoding="utf-8") as handle:
        token = handle.read().strip()
    if not token:
        raise SystemExit(f"{path} is empty, refusing to start without a webhook token")
    return token


def correlation_id(alert):
    """A stable id for one alert, so the same alert never opens two incidents.

    Alertmanager gives every alert a fingerprint made from its labels. If it is
    ever missing, build one from the labels the same way.
    """
    fingerprint = alert.get("fingerprint")
    if fingerprint:
        return f"alertmanager-{fingerprint}"
    labels = json.dumps(alert.get("labels", {}), sort_keys=True)
    return "alertmanager-" + hashlib.sha1(labels.encode()).hexdigest()[:16]


def build_incident(alert):
    """Turn one Alertmanager alert into the fields for a ServiceNow incident."""
    labels = alert.get("labels", {})
    annotations = alert.get("annotations", {})
    alertname = labels.get("alertname", "UnknownAlert")
    severity = labels.get("severity", "unknown")
    level = SEVERITY_TO_LEVEL.get(severity, DEFAULT_LEVEL)

    short = f"{alertname}: {annotations.get('summary', 'no summary')}"
    lines = [
        f"Alert: {alertname} ({severity})",
        f"Summary: {annotations.get('summary', '')}",
        f"Started: {alert.get('startsAt', '')}",
    ]
    if annotations.get("runbook"):
        lines.append(f"Runbook: {annotations['runbook']}")
    other_labels = {k: v for k, v in labels.items() if k not in ("alertname", "severity")}
    if other_labels:
        lines.append("Labels: " + ", ".join(f"{k}={v}" for k, v in sorted(other_labels.items())))
    lines.append("Opened automatically by the Production Support Lab alert bridge.")

    return {
        "short_description": short[:SHORT_DESCRIPTION_MAX],
        "description": "\n".join(lines),
        "urgency": str(level),
        "impact": str(level),
        "correlation_id": correlation_id(alert),
    }


def servicenow_request(config, method, path, body=None):
    """Call the ServiceNow table API and return the parsed JSON, or raise."""
    token = base64.b64encode(f"{config['user']}:{config['password']}".encode()).decode()
    request = urllib.request.Request(
        config["base_url"] + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        raw = response.read()
        try:
            return json.loads(raw)
        except ValueError:
            content_type = response.headers.get("Content-Type", "no content type")
            raise UnreadableReply(describe_reply(response.status, content_type, raw)) from None


class UnreadableReply(ValueError):
    """ServiceNow answered with a success code, but the body wasn't JSON."""


def describe_reply(status, content_type, raw):
    """One short line saying what came back instead of JSON.

    For a web page only the title is kept, because the rest of a page can carry
    session tokens that don't belong in a log.
    """
    text = raw.decode("utf-8", errors="replace").strip()
    start = f"HTTP {status} {content_type.split(';')[0].strip()}"
    if not text:
        return f"{start}, empty body"
    if "html" in content_type.lower() or text.startswith("<"):
        title = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
        if title:
            return f"{start}, page title: {' '.join(title.group(1).split())[:REPLY_PREVIEW]!r}"
        return f"{start}, a web page with no title, {len(raw)} bytes"
    return f"{start}, starts with: {' '.join(text.split())[:REPLY_PREVIEW]!r}"


def error_reason(err):
    """The short reason ServiceNow gave for an HTTP error, or an empty string."""
    try:
        error = json.loads(err.read()).get("error", {})
        reason = ": ".join(part for part in (error.get("message"), error.get("detail")) if part)
        return reason[:200]
    except (ValueError, AttributeError, OSError):
        return ""


def find_open_incident(config, correlation):
    """Return the open incident already linked to this alert, or None."""
    query = urllib.parse.urlencode(
        {
            "sysparm_query": f"correlation_id={correlation}^active=true",
            "sysparm_fields": "number,sys_id",
            "sysparm_limit": "1",
        }
    )
    found = servicenow_request(config, "GET", f"/api/now/table/incident?{query}")
    results = found.get("result", [])
    return results[0] if results else None


def open_incident(config, alert):
    """Create an incident for this alert unless one is already open.

    Returns (outcome, incident_number) where outcome is "created" or "exists".
    Looking up the correlation id first means a retry or a repeat notification
    from Alertmanager can't create a second ticket for the same alert.
    """
    incident = build_incident(alert)
    existing = find_open_incident(config, incident["correlation_id"])
    if existing:
        return "exists", existing.get("number", "?")
    created = servicenow_request(config, "POST", "/api/now/table/incident", incident)
    return "created", created.get("result", {}).get("number", "?")


class AlertHandler(BaseHTTPRequestHandler):
    servicenow = None  # set at startup from the environment
    webhook_token = None  # set at startup, None means no check

    def authorized(self):
        if self.webhook_token is None:
            return True
        given = self.headers.get("Authorization", "")
        # constant time compare, so the response time doesn't leak how much matched
        return hmac.compare_digest(given.encode(), f"Bearer {self.webhook_token}".encode())

    def do_POST(self):
        if self.path != "/alerts":
            self.send_error(404)
            return
        if not self.authorized():
            print("rejected a request with a missing or wrong webhook token", flush=True)
            # Read the body first. Replying with data still unread makes the
            # connection reset, and the sender sees an error instead of the 401.
            length = int(self.headers.get("Content-Length", 0))
            if 0 < length <= MAX_BODY:
                self.rfile.read(length)
            self.send_error(401)
            return
        length = int(self.headers.get("Content-Length", 0))
        if length <= 0 or length > MAX_BODY:
            self.send_error(400)
            return
        try:
            payload = json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            self.send_error(400)
            return

        now = datetime.now(timezone.utc).strftime("%H:%M:%S")
        failed = False
        for alert in payload.get("alerts", []):
            labels = alert.get("labels", {})
            status = alert.get("status", "?")
            print(
                f"{now} {status.upper():8} "
                f"{labels.get('alertname', '?'):16} {labels.get('severity', '?'):8} "
                f"{alert.get('annotations', {}).get('summary', '')}",
                flush=True,
            )
            if status != "firing" or self.servicenow is None:
                continue
            try:
                outcome, number = open_incident(self.servicenow, alert)
                print(f"{'':9} servicenow {outcome} {number}", flush=True)
            except urllib.error.HTTPError as err:
                failed = True
                print(f"{'':9} servicenow failed: HTTP {err.code} {error_reason(err)}".rstrip(), flush=True)
            except (urllib.error.URLError, OSError, ValueError) as err:
                failed = True
                # the reason names the real problem (name not found, certificate, timeout)
                reason = getattr(err, "reason", err)
                print(f"{'':9} servicenow failed: {type(err).__name__} {reason}", flush=True)

        # A 5xx makes Alertmanager send the same notification again later.
        # That is what we want if ServiceNow was down, because the lookup above
        # keeps the retry from creating duplicates.
        self.send_response(502 if failed else 200)
        self.end_headers()

    def log_message(self, *args):
        pass  # skip the default access log, the alert lines are enough


if __name__ == "__main__":
    AlertHandler.servicenow = config_from_env()
    AlertHandler.webhook_token = webhook_token_from_env()
    mode = "opening ServiceNow incidents" if AlertHandler.servicenow else "logging only, no ServiceNow settings"
    auth = "webhook token required" if AlertHandler.webhook_token else "no webhook token, anyone on the network can post"
    print(f"alert receiver listening on :5001, {mode}, {auth}", flush=True)
    HTTPServer(("0.0.0.0", 5001), AlertHandler).serve_forever()
