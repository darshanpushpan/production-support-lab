import base64
import json
import socket
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bridge"))

import receiver  # noqa: E402


def make_alert(status="firing", name="WorkerDown", severity="critical", fingerprint="abc123"):
    return {
        "status": status,
        "labels": {"alertname": name, "severity": severity, "job": "worker"},
        "annotations": {
            "summary": "Worker is down, orders are not being processed",
            "runbook": "docs/runbooks/worker-down.md",
        },
        "startsAt": "2026-11-03T14:02:10Z",
        "fingerprint": fingerprint,
    }


def make_fake_servicenow():
    """A tiny stand in for the ServiceNow table API that remembers what it was sent."""
    state = {"incidents": [], "calls": [], "down": False}

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            state["calls"].append(("GET", self.headers.get("Authorization")))
            if state["down"]:
                return self.reply(500, {"error": {"message": "down"}})
            query = parse_qs(urlparse(self.path).query)["sysparm_query"][0]
            wanted = query.split("^")[0].split("=", 1)[1]
            found = [
                {"number": i["number"], "sys_id": i["number"]}
                for i in state["incidents"]
                if i["correlation_id"] == wanted
            ]
            self.reply(200, {"result": found})

        def do_POST(self):
            state["calls"].append(("POST", self.headers.get("Authorization")))
            if state["down"]:
                return self.reply(500, {"error": {"message": "down"}})
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            body["number"] = f"INC{len(state['incidents']) + 1:07d}"
            state["incidents"].append(body)
            self.reply(201, {"result": {"number": body["number"]}})

        def log_message(self, *args):
            pass

    return Handler, state


def serve(handler):
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def servicenow():
    handler, state = make_fake_servicenow()
    server = serve(handler)
    state["config"] = {
        "base_url": f"http://127.0.0.1:{server.server_port}",
        "user": "svc",
        "password": "secret",
    }
    yield state
    server.shutdown()


@pytest.fixture
def start_bridge():
    """Start the real alert receiver on a free port, with or without ServiceNow settings."""
    started = []

    def start(config, token=None):
        receiver.AlertHandler.servicenow = config
        receiver.AlertHandler.webhook_token = token
        server = serve(receiver.AlertHandler)
        started.append(server)
        return f"http://127.0.0.1:{server.server_port}/alerts"

    yield start
    for server in started:
        server.shutdown()
    receiver.AlertHandler.servicenow = None
    receiver.AlertHandler.webhook_token = None


def send(url, alerts, authorization=None):
    """Post an Alertmanager style payload and return the HTTP status code."""
    headers = {"Content-Type": "application/json"}
    if authorization:
        headers["Authorization"] = authorization
    request = urllib.request.Request(
        url,
        data=json.dumps({"alerts": alerts}).encode(),
        headers=headers,
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as err:
        return err.code


def test_critical_is_urgency_1_warning_is_2_unknown_is_3():
    assert receiver.build_incident(make_alert(severity="critical"))["urgency"] == "1"
    assert receiver.build_incident(make_alert(severity="warning"))["urgency"] == "2"
    assert receiver.build_incident(make_alert(severity="info"))["urgency"] == "3"


def test_impact_matches_urgency():
    incident = receiver.build_incident(make_alert(severity="warning"))
    assert incident["impact"] == incident["urgency"] == "2"


def test_short_description_is_cut_to_servicenow_limit():
    alert = make_alert()
    alert["annotations"]["summary"] = "x" * 500
    incident = receiver.build_incident(alert)
    assert len(incident["short_description"]) == 160
    assert incident["short_description"].startswith("WorkerDown: xxx")


def test_incident_has_runbook_labels_and_correlation_id():
    incident = receiver.build_incident(make_alert())
    assert "Runbook: docs/runbooks/worker-down.md" in incident["description"]
    assert "job=worker" in incident["description"]
    assert incident["correlation_id"] == "alertmanager-abc123"


def test_missing_fingerprint_still_gives_a_stable_correlation_id():
    first = make_alert()
    del first["fingerprint"]
    second = make_alert()
    del second["fingerprint"]
    other = make_alert(name="ApiDown")
    del other["fingerprint"]
    assert receiver.correlation_id(first) == receiver.correlation_id(second)
    assert receiver.correlation_id(first) != receiver.correlation_id(other)


def test_config_is_none_unless_all_three_settings_exist(monkeypatch):
    for name in ("SERVICENOW_INSTANCE", "SERVICENOW_USER", "SERVICENOW_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    assert receiver.config_from_env() is None
    monkeypatch.setenv("SERVICENOW_INSTANCE", "dev12345")
    monkeypatch.setenv("SERVICENOW_USER", "svc")
    assert receiver.config_from_env() is None  # password still missing
    monkeypatch.setenv("SERVICENOW_PASSWORD", "secret")
    assert receiver.config_from_env()["base_url"] == "https://dev12345.service-now.com"


def test_firing_alert_creates_one_incident_with_basic_auth(servicenow, start_bridge):
    url = start_bridge(servicenow["config"])
    assert send(url, [make_alert()]) == 200
    assert len(servicenow["incidents"]) == 1
    created = servicenow["incidents"][0]
    assert created["urgency"] == "1"
    assert created["correlation_id"] == "alertmanager-abc123"
    expected = "Basic " + base64.b64encode(b"svc:secret").decode()
    assert all(auth == expected for _, auth in servicenow["calls"])


def test_same_alert_twice_does_not_make_a_second_incident(servicenow, start_bridge):
    url = start_bridge(servicenow["config"])
    send(url, [make_alert()])
    send(url, [make_alert()])  # Alertmanager repeats a firing alert every repeat_interval
    assert len(servicenow["incidents"]) == 1


def test_different_alerts_each_get_their_own_incident(servicenow, start_bridge):
    url = start_bridge(servicenow["config"])
    send(url, [make_alert(), make_alert(name="ApiDown", fingerprint="def456")])
    assert len(servicenow["incidents"]) == 2


def test_resolved_alert_does_not_call_servicenow(servicenow, start_bridge):
    url = start_bridge(servicenow["config"])
    assert send(url, [make_alert(status="resolved")]) == 200
    assert servicenow["calls"] == []


def test_servicenow_down_returns_502_and_the_retry_makes_one_incident(servicenow, start_bridge):
    url = start_bridge(servicenow["config"])
    servicenow["down"] = True
    assert send(url, [make_alert()]) == 502  # Alertmanager will send it again
    assert servicenow["incidents"] == []
    servicenow["down"] = False
    assert send(url, [make_alert()]) == 200
    assert len(servicenow["incidents"]) == 1


def test_servicenow_error_reason_is_logged(servicenow, start_bridge, capsys):
    url = start_bridge(servicenow["config"])
    servicenow["down"] = True
    assert send(url, [make_alert()]) == 502
    out = capsys.readouterr().out
    assert "servicenow failed: HTTP 500 down" in out  # the fake's error message, not just the code
    assert "secret" not in out


def reply_with(content_type, body):
    """A stand in ServiceNow that answers every request with 200 and this body."""
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.command)
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *args):
            pass

    return Handler, calls


@pytest.mark.parametrize(
    "content_type, body, expected",
    [
        (
            "text/html;charset=UTF-8",
            b"<html><head><title>\n  Instance Hibernating page </title></head>"
            b"<body><script>var g_ck = 'session-token-123';</script></body></html>",
            "HTTP 200 text/html, page title: 'Instance Hibernating page'",
        ),
        (
            "text/html",
            b"<html><body>session-token-123</body></html>",
            "HTTP 200 text/html, a web page with no title, 43 bytes",
        ),
        ("application/json", b"", "HTTP 200 application/json, empty body"),
        ("text/plain", b"upstream\n  not ready " + b"x" * 500, "starts with: 'upstream not ready xxx"),
    ],
)
def test_reply_that_is_not_json_is_described_in_the_log(start_bridge, capsys, content_type, body, expected):
    handler, calls = reply_with(content_type, body)
    server = serve(handler)
    config = {"base_url": f"http://127.0.0.1:{server.server_port}", "user": "svc", "password": "secret"}
    url = start_bridge(config)
    try:
        assert send(url, [make_alert()]) == 502
    finally:
        server.shutdown()
    out = capsys.readouterr().out
    assert "servicenow failed: UnreadableReply" in out
    assert expected in out
    assert calls == ["GET"]  # the lookup failed, so nothing was created
    assert "session-token-123" not in out  # nothing from inside a web page is logged
    assert "x" * 100 not in out  # long replies are cut short
    assert "secret" not in out


def test_servicenow_unreachable_returns_502(start_bridge, capsys):
    # grab a free port and close it again, so nothing is listening there
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    closed_port = probe.getsockname()[1]
    probe.close()
    config = {"base_url": f"http://127.0.0.1:{closed_port}", "user": "svc", "password": "secret"}
    url = start_bridge(config)
    assert send(url, [make_alert()]) == 502
    out = capsys.readouterr().out
    assert "servicenow failed: URLError" in out
    assert "secret" not in out  # the password never reaches the logs


def test_without_settings_alerts_are_only_logged(start_bridge):
    url = start_bridge(None)
    assert send(url, [make_alert()]) == 200


@pytest.mark.parametrize(
    "authorization",
    [None, "Bearer wrong", "Bearer s3cre", "Bearer s3cret2", "s3cret", "Basic s3cret"],
)
def test_request_without_the_right_token_is_rejected(servicenow, start_bridge, authorization, capsys):
    url = start_bridge(servicenow["config"], token="s3cret")
    assert send(url, [make_alert()], authorization) == 401
    assert servicenow["calls"] == []  # nothing reached ServiceNow
    assert "s3cret" not in capsys.readouterr().out  # the token never reaches the logs


def test_request_with_the_right_token_opens_the_incident(servicenow, start_bridge):
    url = start_bridge(servicenow["config"], token="s3cret")
    assert send(url, [make_alert()], "Bearer s3cret") == 200
    assert len(servicenow["incidents"]) == 1


def test_no_token_configured_means_no_check(servicenow, start_bridge):
    url = start_bridge(servicenow["config"], token=None)
    assert send(url, [make_alert()]) == 200


def test_token_is_read_from_the_file_without_the_trailing_newline(tmp_path, monkeypatch):
    token_file = tmp_path / "webhook_token"
    token_file.write_text("s3cret\n")
    monkeypatch.setenv("ALERT_WEBHOOK_TOKEN_FILE", str(token_file))
    assert receiver.webhook_token_from_env() == "s3cret"


def test_no_token_file_configured_means_none(monkeypatch):
    monkeypatch.delenv("ALERT_WEBHOOK_TOKEN_FILE", raising=False)
    assert receiver.webhook_token_from_env() is None


def test_empty_token_file_refuses_to_start(tmp_path, monkeypatch):
    token_file = tmp_path / "webhook_token"
    token_file.write_text("\n")
    monkeypatch.setenv("ALERT_WEBHOOK_TOKEN_FILE", str(token_file))
    with pytest.raises(SystemExit):
        receiver.webhook_token_from_env()


def test_missing_token_file_refuses_to_start(tmp_path, monkeypatch):
    monkeypatch.setenv("ALERT_WEBHOOK_TOKEN_FILE", str(tmp_path / "nope"))
    with pytest.raises(FileNotFoundError):
        receiver.webhook_token_from_env()
