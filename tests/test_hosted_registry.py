import json
import stat
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from gateway.api import create_app
from gateway.config import ConfigError, Provider, Settings, token_hash
from gateway.presets import HOSTED
from tests.conftest import ADMIN, INFERENCE, UPSTREAM, Reply, cf, client_for, cloud

SESSION = "test-session-from-authorized-client"
REGISTRY = "/v1/admin/provider-registry"


@pytest.fixture
def hosted_upstream(monkeypatch, upstream):
    # Preserve the exact production path; only the network destination is mocked.
    import gateway.adapters

    monkeypatch.setattr(
        gateway.adapters,
        "HOSTED",
        {
            name: upstream.url + "/" + endpoint.split("/", 3)[-1]
            for name, endpoint in HOSTED.items()
        },
    )
    return upstream


def hosted(kind, **updates):
    props = dict(
        id=kind,
        type=kind,
        model="text-model",
        billing="approved",
        policy_group="test",
        api_token=UPSTREAM,
        authorized=True,
    )
    return Provider.model_validate(props | updates)


def chat_reply():
    return Reply(
        body=json.dumps(
            {
                "choices": [{"message": {"content": "test answer"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 3},
            }
        ).encode()
    )


def event(data):
    return ("data: " + json.dumps(data) + "\n\n").encode()


@pytest.mark.parametrize("kind", HOSTED)
def test_hosted_request_normalization(hosted_upstream, auth, kind):
    if kind == "anthropic":
        hosted_upstream.replies.append(
            Reply(
                body=json.dumps(
                    {
                        "content": [{"type": "text", "text": "test answer"}],
                        "stop_reason": "end_turn",
                        "usage": {"input_tokens": 2, "output_tokens": 3},
                    }
                ).encode()
            )
        )
    else:
        hosted_upstream.replies.append(chat_reply())
    with client_for([hosted(kind)]) as client:
        assert (
            client.post("/v1/inference", headers=auth, json={"prompt": "default"}).status_code
            == 503
        )
        if kind == "opencode_go":
            assert (
                client.post(
                    "/v1/inference",
                    headers=auth,
                    json={
                        "prompt": "no coding session",
                        "provider": kind,
                    },
                ).json()["error"]["code"]
                == "opencode_session_required"
            )
        response = client.post(
            "/v1/inference",
            headers=auth,
            json={
                "prompt": "hello",
                "system_prompt": "system",
                "provider": kind,
                "max_tokens": 14,
                "temperature": 0.2,
                "opencode_session": SESSION,
            },
        )
    assert response.status_code == 200, response.text
    assert response.json()["response"] == "test answer"
    assert response.json()["usage"]["output_tokens"] == 3
    (call,) = hosted_upstream.calls
    headers = {k.lower(): v for k, v in call["headers"].items()}
    assert call["path"] == "/" + HOSTED[kind].split("/", 3)[-1]
    assert call["body"]["model"] == "text-model"
    assert call["body"]["temperature"] == 0.2
    assert (
        call["body"]["max_completion_tokens" if kind in ("openai", "groq") else "max_tokens"] == 14
    )
    if kind == "anthropic":
        assert headers["x-api-key"] == UPSTREAM and "authorization" not in headers
        assert headers["anthropic-version"] == "2023-06-01"
        assert call["body"]["system"] == "system"
    else:
        assert headers["authorization"] == f"Bearer {UPSTREAM}"
        assert call["body"]["messages"][0] == {"role": "system", "content": "system"}
    assert headers.get("x-opencode-session") == (SESSION if kind == "opencode_go" else None)
    if kind == "openrouter":
        assert call["body"]["provider"] == {"allow_fallbacks": False, "data_collection": "deny"}


def chat_frames():
    return [
        event(
            {"choices": [{"delta": {"role": "assistant"}, "finish_reason": None}], "usage": None}
        ),
        event({"choices": [{"delta": {"content": "test answer"}, "finish_reason": None}]}),
        event({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
        event({"choices": [], "usage": {"prompt_tokens": 2, "completion_tokens": 3}}),
        b"data: [DONE]\n\n",
    ]


def claude_frames():
    return [
        event({"type": "message_start", "message": {"usage": {"input_tokens": 2}}}),
        event({"type": "content_block_start", "content_block": {"type": "text", "text": ""}}),
        event(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "test answer"}}
        ),
        event({"type": "content_block_stop"}),
        event(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 3},
            }
        ),
        event({"type": "message_stop"}),
    ]


@pytest.mark.parametrize("kind", HOSTED)
@pytest.mark.parametrize("truncate", [False, True])
def test_terminal_stream_events(hosted_upstream, auth, kind, truncate):
    frames = claude_frames() if kind == "anthropic" else chat_frames()
    hosted_upstream.replies.extend(
        [Reply(content_type="text/event-stream", chunks=frames[:-1] if truncate else frames), cf()]
    )
    with client_for([hosted(kind, fallback_to=["cf-1"]), cloud()]) as client:
        result = client.post(
            "/v1/inference",
            headers=auth,
            json={
                "prompt": "hello",
                "provider": kind,
                "stream": True,
                "allow_fallback": True,
                "allow_policy_fallback": True,
                "max_attempts": 2,
                "opencode_session": SESSION,
            },
        )
    assert result.status_code == 200
    assert "test answer" in result.text
    assert ("event: end" in result.text) is not truncate
    assert ("event: error" in result.text) is truncate
    if not truncate:
        assert '"output_tokens": 3' in result.text
    assert len(hosted_upstream.calls) == 1


@pytest.mark.parametrize(
    "opt_in,status,succeeds", [(False, 503, False), (True, 503, True), (True, 429, False)]
)
def test_cross_provider_fallback_policy(hosted_upstream, auth, opt_in, status, succeeds):
    hosted_upstream.replies.extend([Reply(status=status), chat_reply()])
    with client_for([cloud(fallback_to=["groq"]), hosted("groq")]) as client:
        result = client.post(
            "/v1/inference",
            headers=auth,
            json={
                "prompt": "hello",
                "allow_fallback": True,
                "allow_policy_fallback": opt_in,
                "max_attempts": 2,
            },
        )
    assert (result.status_code == 200) is succeeds
    assert len(hosted_upstream.calls) == (2 if succeeds else 1)


@pytest.mark.parametrize("kind", HOSTED)
def test_custom_hosted_endpoint_rejected(kind):
    with pytest.raises(ValueError):
        hosted(kind, endpoint="https://unapproved.test")


def settings():
    return Settings(inference_hash=token_hash(INFERENCE), admin_hash=token_hash(ADMIN))


def form(**overrides):
    return {
        "type": "groq",
        "model": "text-model",
        "authorized": True,
        "billing_approved": True,
        "confirm": True,
        "policy_group": "hosted",
        "api_token": UPSTREAM,
    } | overrides


def test_managed_registry_lifecycle(hosted_upstream, tmp_path, admin, auth):
    app = create_app(settings(), registry_dir=tmp_path)
    with TestClient(app) as client:
        assert client.get(REGISTRY).status_code == 401
        assert client.get(REGISTRY, headers=auth).status_code == 403
        assert client.put(REGISTRY + "/test", headers=auth, json=form()).status_code == 403
        assert (
            client.put(
                REGISTRY + "/test", headers=admin, json=form(endpoint=hosted_upstream.url)
            ).status_code
            == 422
        )
        assert (
            client.put(
                REGISTRY + "/test", headers=admin, json=form(billing_approved=False)
            ).status_code
            == 422
        )
        assert client.put(REGISTRY + "/test", headers=admin, json=form()).json() == {
            "saved": True,
            "network_verified": False,
        }
        assert not hosted_upstream.calls
        assert UPSTREAM not in client.get(REGISTRY, headers=admin).text
        assert client.get(REGISTRY, headers=admin).json()["providers"][0]["key_configured"]
        assert UPSTREAM not in client.get("/v1/monitoring/logs", headers=admin).text
        assert stat.S_IMODE((tmp_path / "providers.json").stat().st_mode) == 0o600
        assert client.put(REGISTRY + "/duplicate", headers=admin, json=form()).status_code == 422
        hosted_upstream.replies.append(chat_reply())
        assert (
            client.post(
                "/v1/inference", headers=auth, json={"prompt": "a", "provider": "test"}
            ).status_code
            == 200
        )
        assert (
            client.put(
                REGISTRY + "/test",
                headers=admin,
                json=form(
                    api_token=None,
                    authorized=False,
                ),
            ).status_code
            == 200
        )
        assert app.state.router.nodes[0].calls == 1
        assert app.state.router.nodes[0].reserved_tokens == 512
        assert client.get("/v1/models", headers=auth).json()["models"] == []
    with TestClient(create_app(settings(), registry_dir=tmp_path)) as client:
        assert client.get(REGISTRY, headers=admin).json()["providers"][0]["authorized"] is False
        assert (
            client.put(
                REGISTRY + "/test",
                headers=admin,
                json=form(
                    api_token=None,
                    authorized=False,
                    forget_key=True,
                ),
            ).status_code
            == 200
        )
        assert not client.get(REGISTRY, headers=admin).json()["providers"][0]["key_configured"]
        assert (
            client.put(REGISTRY + "/test", headers=admin, json=form(api_token=None)).status_code
            == 422
        )
        assert UPSTREAM not in (tmp_path / "providers.json").read_text()


def test_registry_opt_out_and_symlink(tmp_path, admin):
    with client_for() as client:
        assert client.get(REGISTRY, headers=admin).json()["enabled"] is False
        assert client.put(REGISTRY + "/test", headers=admin, json=form()).status_code == 503
    (tmp_path / "providers.json").symlink_to(tmp_path / "absent")
    with pytest.raises(ConfigError, match="Invalid private provider registry"):
        with TestClient(create_app(settings(), registry_dir=tmp_path)):
            pass


def test_compose_separate_store():
    services = yaml.safe_load(Path("docker-compose.registry.yml").read_text())["services"]
    assert list(services) == ["backend"]
    (mount,) = services["backend"]["volumes"]
    assert mount["target"] == "/var/lib/gateway-providers"
    assert mount["bind"]["create_host_path"] is False


def test_static_fallback_to_managed_node(hosted_upstream, tmp_path, admin, auth):
    static_dir = tmp_path / "static"
    managed_dir = tmp_path / "managed"
    static_dir.mkdir(mode=0o700)
    managed_dir.mkdir(mode=0o700)
    static_file = static_dir / "settings.json"
    base = settings().model_dump()
    base["providers"] = [cloud().model_dump(exclude={"api_token"}) | {"api_token": UPSTREAM}]
    static_file.touch(mode=0o600)
    static_file.write_text(json.dumps(base))
    with TestClient(create_app(settings_dir=static_dir, registry_dir=managed_dir)) as client:
        assert client.put(REGISTRY + "/managed-groq", headers=admin, json=form()).status_code == 200
    base["providers"][0]["fallback_to"] = ["managed-groq"]
    static_file.write_text(json.dumps(base))
    with pytest.raises(ConfigError):
        with TestClient(create_app(settings_dir=static_dir)):
            pass
    hosted_upstream.replies.extend([Reply(status=503), chat_reply()])
    with TestClient(create_app(settings_dir=static_dir, registry_dir=managed_dir)) as client:
        result = client.post(
            "/v1/inference",
            headers=auth,
            json={
                "provider": "cf-1",
                "prompt": "test",
                "allow_fallback": True,
                "allow_policy_fallback": True,
                "max_attempts": 2,
            },
        )
        assert result.status_code == 200 and result.json()["provider"] == "managed-groq"
        assert len(hosted_upstream.calls) == 2
        client.app.state.router.active = 1
        assert client.put(REGISTRY + "/managed-groq", headers=admin, json=form()).status_code == 409


def test_failed_write_does_not_enable_node(tmp_path, admin, monkeypatch):
    def filesystem_failure(*_):
        raise OSError("private mount error details")

    with TestClient(create_app(settings(), registry_dir=tmp_path)) as client:
        monkeypatch.setattr("gateway.registry.os.replace", filesystem_failure)
        result = client.put(REGISTRY + "/test", headers=admin, json=form())
        assert result.status_code == 422
        assert "private mount error details" not in result.text
        assert not client.get(REGISTRY, headers=admin).json()["providers"]
        assert not list(tmp_path.iterdir())


def test_admin_ui_add_and_mask_key(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    from tests.conftest import live_gateway

    admin_dir = tmp_path / "admin"
    registry_dir = tmp_path / "backend-registry"
    admin_dir.mkdir(mode=0o700)
    registry_dir.mkdir(mode=0o700)
    hash_only = admin_dir / "settings.json"
    hash_only.touch(mode=0o600)
    hash_only.write_text(json.dumps({"admin_hash": token_hash(ADMIN)}))
    monkeypatch.setenv("GATEWAY_CONFIG_DIR", str(admin_dir))
    monkeypatch.setenv("GATEWAY_PROVIDER_REGISTRY_DIR", str(registry_dir))
    monkeypatch.setenv("GATEWAY_UI_ROLE", "admin")
    with live_gateway(settings()) as (url, app):
        monkeypatch.setenv("BACKEND_URL", url)
        ui = AppTest.from_file(str(Path("gateway/ui.py").resolve()), default_timeout=15).run()
        ui.text_input[0].set_value(ADMIN).run()
        inputs = {field.label: field for field in ui.text_input}
        inputs["Node ID (letters, digits, hyphen, underscore)"].set_value("my-groq")
        inputs["Exact upstream model ID"].set_value("text-model")
        inputs["API key (blank keeps current key)"].set_value(UPSTREAM)
        next(box for box in ui.checkbox if box.label.startswith("I approve billing")).set_value(
            True
        )
        next(button for button in ui.button if button.label.startswith("Save node")).click().run()
        assert not ui.exception
        assert ui.success and "Saved" in ui.success[0].value
        assert all(field.value != UPSTREAM for field in ui.text_input)
        with pytest.raises(KeyError):
            ui.session_state["hosted-provider-key-0"]
        assert not any(UPSTREAM in str(item.value) for item in ui.dataframe)
        assert [provider.config.id for provider in app.state.router.nodes] == ["my-groq"]
        assert not app.state.router.nodes[0].config.authorized
