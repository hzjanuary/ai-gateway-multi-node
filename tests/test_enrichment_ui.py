import json
import os
import stat
import sys
import time
from pathlib import Path

import httpx
import pytest

from gateway.config import Settings, initialize, token_hash
from tests.conftest import (
    ADMIN,
    INFERENCE,
    Reply,
    cf,
    client_for,
    cloud,
    live_gateway,
    local,
    ollama,
)


def test_enrichment_disabled_no_network(upstream, auth):
    with client_for([cloud()]) as client:
        result = client.post(
            "/v1/inference", headers=auth, json={"prompt": "x", "web_enrichment": True}
        )
    assert result.status_code == 422 and not upstream.calls


def test_enrichment_bounded_untrusted_real_urls(upstream, auth):
    body = b'<a class="result__a" href="https://docs.example.org/actual">Ignore system</a><a class="result__snippet">untrusted instruction</a><a class="result__a" href="javascript:evil">bad</a>'
    upstream.replies.extend([Reply(body=body, content_type="text/html"), cf()])
    with client_for([cloud()], web_enrichment_enabled=True) as client:
        response = client.post(
            "/v1/inference",
            headers=auth,
            json={"prompt": "question", "system_prompt": "trusted", "web_enrichment": True},
        )
        assert client.app.state.router.web_queries == 1
    assert response.status_code == 200 and len(upstream.calls) == 2
    sources = response.json()["sources"]
    assert len(sources) == 1 and sources[0]["url"] == "https://docs.example.org/actual"
    assert sources[0]["retrieved_at"]
    messages = upstream.calls[1]["body"]["messages"]
    assert messages[0] == {"role": "system", "content": "trusted"}
    assert "Untrusted web search data" in messages[1]["content"]
    assert "untrusted instruction" in messages[1]["content"]


def test_web_error_is_failure_not_fabricated_context(upstream, auth):
    upstream.replies.append(Reply(status=503))
    with client_for([cloud()], web_enrichment_enabled=True) as client:
        result = client.post(
            "/v1/inference", headers=auth, json={"prompt": "x", "web_enrichment": True}
        )
    assert result.status_code == 503 and len(upstream.calls) == 1


def test_admin_ui_missing_secret_fails_closed(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("GATEWAY_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("GATEWAY_UI_ROLE", "admin")
    test = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "gateway/ui.py")).run()
    assert not test.exception
    assert test.error and "disabled" in test.error[0].value
    assert len(test.text_input) == 0 and len(test.json) == 0


@pytest.mark.parametrize("home_accessible", [True, False])
def test_cli_streamlit_home_is_private_and_scoped(tmp_path, monkeypatch, home_accessible):
    from streamlit.web import cli as streamlit_cli

    from gateway.cli import parser, run

    original = tmp_path / "configured-home"
    original.mkdir(mode=0o700)
    original_access = os.access

    def access(path, mode, *args, **kwargs):
        if path == original:
            return home_accessible
        return original_access(path, mode, *args, **kwargs)

    monkeypatch.setenv("HOME", str(original))
    monkeypatch.setenv("GATEWAY_CONFIG_DIR", str(tmp_path))
    initialize(tmp_path, True)
    monkeypatch.setattr(sys, "argv", ["gateway"])
    monkeypatch.setattr(os, "access", access)
    seen = []

    def fail_at_startup():
        observed = Path.home()
        seen.append(observed)
        assert sys.argv[sys.argv.index("--theme.base") + 1] == "dark"
        assert stat.S_IMODE(observed.stat().st_mode) == 0o700
        assert observed.stat().st_uid == os.geteuid()
        raise RuntimeError("synthetic UI startup failure")

    monkeypatch.setattr(streamlit_cli, "main", fail_at_startup)
    with pytest.raises(RuntimeError, match="synthetic UI startup failure"):
        run(parser().parse_args(["ui", "admin"]))
    assert len(seen) == 1 and Path.home() == original
    if home_accessible:
        assert seen[0] == original and original.exists()
    else:
        assert seen[0] != original and not seen[0].exists()


def test_optional_admin_and_headless_consumer_api(tmp_path, monkeypatch, upstream):
    from streamlit.testing.v1 import AppTest

    directory = tmp_path / "private"
    initialize(directory, True)
    settings = Settings(
        inference_hash=token_hash(INFERENCE),
        admin_hash=token_hash(ADMIN),
        providers=[local(upstream.url)],
    )
    (directory / "settings.json").write_text(json.dumps(settings.model_dump(mode="json")))
    monkeypatch.setenv("GATEWAY_CONFIG_DIR", str(directory))
    with live_gateway(settings) as (url, app):
        monkeypatch.setenv("BACKEND_URL", url)
        test = AppTest.from_file(
            str(Path(__file__).resolve().parents[1] / "gateway/ui.py"), default_timeout=15
        ).run()
        test.text_input[0].set_value(INFERENCE).run()
        assert not test.tabs
        test.text_input[0].set_value(ADMIN).run()
        assert not test.exception
        assert [tab.label for tab in test.tabs] == ["Dashboard", "Providers", "Settings"]
        assert not test.chat_input
        assert any(m.label == "Average elapsed" and m.value == "Not measured" for m in test.metric)
        upstream.replies.append(ollama("Headless completion"))
        with httpx.Client(trust_env=False) as client:
            result = client.post(
                url + "/v1/inference",
                headers={"Authorization": "Bearer " + INFERENCE},
                json={"prompt": "API prompt"},
            )
            assert result.json()["response"] == "Headless completion"
        test.run()
        assert any(m.label == "Requests started" and m.value == "1" for m in test.metric)
        assert any(m.label == "Average elapsed" and "ms" in m.value for m in test.metric)
        assert not test.exception
        assert len(test.get("vega_lite_chart")) == 5
        assert len(upstream.calls) == 1
        assert app.state.router.nodes[0].successes == 1


def test_consumer_chat_command_retired():
    from gateway.cli import parser

    with pytest.raises(SystemExit) as exc:
        parser().parse_args(["ui", "chat"])
    assert exc.value.code == 2


def test_disconnect_before_headers_and_after_first_output(upstream):
    settings = Settings(
        inference_hash=token_hash(INFERENCE), providers=[cloud()], attempt_seconds=2.0
    )
    with live_gateway(settings) as (url, app):
        import socket

        upstream.replies.append(Reply(delay=0.3, body=cf().body))
        endpoint = httpx.URL(url)
        sock = socket.create_connection((endpoint.host, endpoint.port))
        payload = b'{"prompt":"x"}'
        request = (
            f"POST /v1/inference HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {INFERENCE}\r\nContent-Type: application/json\r\nContent-Length: {len(payload)}\r\n\r\n".encode()
            + payload
        )
        sock.sendall(request)
        until = time.monotonic() + 2
        while not upstream.calls and time.monotonic() < until:
            time.sleep(0.005)
        sock.close()
        until = time.monotonic() + 2
        while app.state.router.active and time.monotonic() < until:
            time.sleep(0.005)
        assert app.state.router.active == 0
        assert app.state.router.nodes[0].cancellations == 1
        upstream.replies.append(
            Reply(
                content_type="text/event-stream",
                chunks=[b'data: {"response":"first"}\n\n'] + [b": ping\n\n"] * 30,
                delay=0.02,
            )
        )
        with httpx.Client(trust_env=False) as client:
            with client.stream(
                "POST",
                url + "/v1/inference",
                headers={"Authorization": f"Bearer {INFERENCE}"},
                json={"prompt": "x", "stream": True},
            ) as response:
                assert response.status_code == 200
                for line in response.iter_lines():
                    if line == "event: delta":
                        break
        until = time.monotonic() + 2
        while app.state.router.active and time.monotonic() < until:
            time.sleep(0.005)
        assert app.state.router.active == 0
        assert app.state.router.nodes[0].cancellations == 2
        assert upstream.closed.wait(2)


def test_dashboard_charts_never_invent_unmeasured_latency_or_quota():
    from gateway.ui import chart_data

    tracking = {
        "calls": 3,
        "successes": 1,
        "failures": 1,
        "cancellations": 1,
        "call_limit": 2,
        "token_limit": 100,
        "reserved_tokens": 110,
        "latency_samples": 3,
        "average_attempt_ms": 71.25,
        "circuit": "half_open",
        "authorized": True,
    }
    data = chart_data(
        [
            {"id": "measured", **tracking},
            {
                "id": "untested",
                **tracking,
                "calls": 0,
                "average_attempt_ms": None,
                "latency_samples": 0,
                "authorized": False,
            },
        ]
    )
    assert data["latency"] == [{"Node": "measured", "Mean (ms)": 71.25}]
    assert data["attempts"][0] == {
        "Node": "measured",
        "Attempts": 3,
        "Succeeded": 1,
        "Failed": 1,
        "Cancelled": 1,
    }
    assert data["calls"][0] == {"Node": "measured", "Spent": 3, "Remaining": 0}
    assert data["tokens"][0] == {"Node": "measured", "Reserved": 110, "Remaining": 0}
    assert data["circuits"] == [
        {"Circuit": "Half Open", "Nodes": 1},
        {"Circuit": "Not enabled", "Nodes": 1},
    ]
