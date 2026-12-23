"""Bounded JSON, SSE and NDJSON inference transports."""

import json
from collections.abc import AsyncGenerator, AsyncIterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol
from urllib.parse import quote

import httpx

from gateway import __version__
from gateway.config import Provider
from gateway.models import Chunk, GatewayError, InferenceRequest, Usage
from gateway.presets import HOSTED

CLOUDFLARE_ORIGIN = "https://api.cloudflare.com"
MAX_FRAME = 65536
MAX_RESPONSE = 1048576


def obj(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GatewayError("upstream_schema")
    return value


def parse_json(value: str | bytes) -> dict[str, Any]:
    try:
        return obj(json.loads(value))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise GatewayError("upstream_schema") from exc


def count(value: Any) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise GatewayError("upstream_schema")
    return value


def usage(data: dict[str, Any], ollama: bool = False) -> Usage:
    u = data if ollama else obj(data.get("usage", {}))
    inp = count(u.get("prompt_eval_count" if ollama else "prompt_tokens"))
    out = count(u.get("eval_count" if ollama else "completion_tokens"))
    return Usage(
        input_tokens=inp,
        output_tokens=out,
        source="provider" if inp is not None or out is not None else "unavailable",
    )


def reject_error(data: dict[str, Any]) -> None:
    if data.get("error") or data.get("errors") or data.get("success") is False:
        # Application errors, including billing/policy/model/auth, are terminal.
        raise GatewayError("upstream_rejected")
    if data.get("refusal") or data.get("finish_reason") in ("content_filter", "refusal"):
        raise GatewayError("upstream_policy")


async def lines(response: httpx.Response) -> AsyncIterator[str]:
    """Incremental UTF-8 lines: LF, CRLF and CR, including split CRLF boundaries."""
    buffer = b""
    async for block in response.aiter_bytes():
        buffer += block
        while True:
            positions = [p for p in (buffer.find(b"\n"), buffer.find(b"\r")) if p >= 0]
            if not positions:
                if len(buffer) > MAX_FRAME:
                    raise GatewayError("upstream_frame_limit")
                break
            at = min(positions)
            if at > MAX_FRAME:
                raise GatewayError("upstream_frame_limit")
            if buffer[at:] == b"\r":
                # Hold one byte until next block to distinguish CR from CRLF.
                break
            skip = 2 if buffer[at : at + 2] == b"\r\n" else 1
            raw, buffer = buffer[:at], buffer[at + skip :]
            try:
                yield raw.decode("utf-8")
            except UnicodeError as exc:
                raise GatewayError("upstream_schema") from exc
    if buffer:
        try:
            yield buffer.removesuffix(b"\r").decode("utf-8")
        except UnicodeError as exc:
            raise GatewayError("upstream_schema") from exc


async def sse_data(response: httpx.Response) -> AsyncIterator[str]:
    data: list[str] = []
    size = 0
    first = True
    async for line in lines(response):
        if first:
            line = line.removeprefix("\ufeff")
            first = False
        if not line:
            if data:
                yield "\n".join(data)
            data, size = [], 0
        elif line.startswith("data:"):
            value = line[5:]
            if value.startswith(" "):
                value = value[1:]
            size += len(value.encode())
            if size > MAX_FRAME:
                raise GatewayError("upstream_frame_limit")
            data.append(value)
    if data:
        # A frame must be terminated by a blank line; do not salvage truncated content.
        raise GatewayError("upstream_truncated")


async def bounded_body(response: httpx.Response) -> bytes:
    body = b""
    async for block in response.aiter_bytes():
        body += block
        if len(body) > MAX_RESPONSE:
            raise GatewayError("upstream_response_limit")
    return body


async def check_status(response: httpx.Response) -> None:
    if response.headers.get("content-encoding", "identity") != "identity":
        raise GatewayError("upstream_encoding")
    status = response.status_code
    if status == 200:
        return
    # No body, URL or headers ever escape into logs/errors. JSON errors on a 5xx
    # remain terminal if they indicate application policy/auth/billing rejection.
    body = await bounded_body(response)
    terminal = False
    if body.strip() and "json" in response.headers.get("content-type", ""):
        try:
            parsed = parse_json(body)
            text = json.dumps(parsed).lower()
            terminal = any(
                word in text
                for word in (
                    "billing",
                    "payment",
                    "credit",
                    "quota",
                    "auth",
                    "permission",
                    "policy",
                    "model",
                    "schema",
                )
            )
        except GatewayError:
            terminal = True
    retry_after = 0.0
    value = response.headers.get("retry-after", "")
    try:
        retry_after = max(0.0, float(value))
    except ValueError:
        try:
            retry_after = max(
                0.0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
            )
        except (ValueError, TypeError, OverflowError):
            pass
    if not 0 <= retry_after <= 604800:
        retry_after = 604800.0
    if status == 429:
        raise GatewayError(
            "upstream_rate_limit", 503, upstream_status=status, retry_after=retry_after
        )
    retryable = 500 <= status <= 599 and not terminal
    raise GatewayError(
        "upstream_unavailable" if retryable else "upstream_rejected",
        503 if retryable else 502,
        retryable=retryable,
        upstream_status=status,
        retry_after=retry_after,
    )


def hosted_request(p: Provider, request: InferenceRequest) -> tuple[dict[str, str], dict[str, Any]]:
    assert p.api_token
    key = p.api_token.get_secret_value()
    headers = {
        "Authorization": f"Bearer {key}",
        "Accept-Encoding": "identity",
        "User-Agent": f"AI-Gateway-Multi-Node/{__version__}",
    }
    payload: dict[str, Any] = {
        "model": p.model,
        "stream": request.stream,
        "messages": [{"role": "user", "content": request.prompt}],
    }
    if p.type == "anthropic":
        del headers["Authorization"]
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        payload["max_tokens"] = request.max_tokens
        if request.system_prompt:
            payload["system"] = request.system_prompt
    else:
        limit = "max_completion_tokens" if p.type in ("openai", "groq") else "max_tokens"
        payload[limit] = request.max_tokens
        if request.system_prompt:
            payload["messages"].insert(0, {"role": "system", "content": request.system_prompt})
        if p.type == "openai" and request.stream:
            payload["stream_options"] = {"include_usage": True}
        if p.type == "openrouter":
            payload["provider"] = {"allow_fallbacks": False, "data_collection": "deny"}
        if p.type == "opencode_go":
            if not request.opencode_session:
                raise GatewayError("opencode_session_required", 422)
            headers["x-opencode-session"] = request.opencode_session
    # Some managed reasoning models reject sampling overrides. Keep the upstream
    # default unless the caller explicitly changes the gateway's default.
    if request.temperature != 0.7:
        payload["temperature"] = request.temperature
    return headers, payload


def text_value(value: Any, *, optional: bool = False) -> str:
    if value is None and optional:
        return ""
    if not isinstance(value, str):
        raise GatewayError("upstream_schema")
    return value


def choice(data: dict[str, Any]) -> dict[str, Any]:
    values = data.get("choices")
    if not isinstance(values, list) or len(values) != 1:
        raise GatewayError("upstream_schema")
    value = obj(values[0])
    reject_error(value)
    return value


def chat_text(value: dict[str, Any]) -> str:
    reject_error(value)
    if value.get("tool_calls") or value.get("function_call"):
        raise GatewayError("upstream_schema")
    return text_value(value.get("content"), optional=True)


def completion_reason(reason: Any, allowed: tuple[str, ...]) -> None:
    if reason in ("content_filter", "refusal", "safety", "SAFETY"):
        raise GatewayError("upstream_policy")
    if reason not in allowed:
        raise GatewayError("upstream_schema")


def anthropic_text(block: dict[str, Any]) -> str:
    if block.get("type") == "text":
        return text_value(block.get("text"))
    if block.get("type") in ("thinking", "redacted_thinking"):
        return ""
    raise GatewayError("upstream_schema")


def claude_usage(data: dict[str, Any], previous: Usage) -> Usage:
    tokens = obj(data.get("usage"))
    inp = count(tokens.get("input_tokens", previous.input_tokens))
    out = count(tokens.get("output_tokens", previous.output_tokens))
    return Usage(
        input_tokens=inp,
        output_tokens=out,
        source="provider" if inp is not None or out is not None else "unavailable",
    )


def hosted_completion(data: dict[str, Any], kind: str) -> Chunk:
    reject_error(data)
    if kind == "anthropic":
        completion_reason(data.get("stop_reason"), ("end_turn", "max_tokens", "stop_sequence"))
        blocks = data.get("content")
        if not isinstance(blocks, list):
            raise GatewayError("upstream_schema")
        text = "".join(anthropic_text(obj(block)) for block in blocks)
        measured = claude_usage(data, Usage())
    else:
        result = choice(data)
        completion_reason(result.get("finish_reason"), ("stop", "length"))
        text = chat_text(obj(result.get("message")))
        measured = usage(data) if data.get("usage") is not None else Usage()
    if not text:
        raise GatewayError("upstream_schema")
    return Chunk(response=text, done=True, usage=measured)


async def hosted_stream(response: httpx.Response, kind: str) -> AsyncIterator[Chunk]:
    measured = Usage()
    finished = False
    has_text = False
    claude_started = False
    async for raw in sse_data(response):
        if kind != "anthropic" and raw == "[DONE]":
            if not finished or not has_text:
                raise GatewayError("upstream_truncated")
            yield Chunk(done=True, usage=measured)
            return
        data = parse_json(raw)
        reject_error(data)
        text = ""
        if kind == "anthropic":
            event = data.get("type")
            if event == "ping":
                continue
            if event == "message_start" and not claude_started:
                claude_started = True
                measured = claude_usage(obj(data.get("message")), measured)
                continue
            if not claude_started:
                raise GatewayError("upstream_schema")
            if event == "message_stop":
                if not finished or not has_text:
                    raise GatewayError("upstream_truncated")
                yield Chunk(done=True, usage=measured)
                return
            if finished:
                raise GatewayError("upstream_schema")
            if event == "content_block_start":
                text = anthropic_text(obj(data.get("content_block")))
            elif event == "content_block_delta":
                delta = obj(data.get("delta"))
                if delta.get("type") == "text_delta":
                    text = text_value(delta.get("text"))
                elif delta.get("type") not in ("thinking_delta", "signature_delta"):
                    raise GatewayError("upstream_schema")
            elif event == "message_delta":
                completion_reason(
                    obj(data.get("delta")).get("stop_reason"),
                    ("end_turn", "max_tokens", "stop_sequence"),
                )
                measured = claude_usage(data, measured)
                finished = True
            elif event != "content_block_stop":
                raise GatewayError("upstream_schema")
        else:
            if data.get("usage") is not None:
                measured = usage(data)
            elif kind == "groq" and data.get("x_groq") is not None:
                extra = obj(data["x_groq"])
                if extra.get("usage") is not None:
                    measured = usage(extra)
            if data.get("choices") == [] and data.get("usage") is not None:
                continue
            if finished:
                raise GatewayError("upstream_schema")
            result = choice(data)
            text = chat_text(obj(result.get("delta")))
            if result.get("finish_reason") is not None:
                completion_reason(result["finish_reason"], ("stop", "length"))
                finished = True
        if text:
            has_text = True
            yield Chunk(response=text)
    raise GatewayError("upstream_truncated")


class Adapter(Protocol):
    def generate(self, request: InferenceRequest) -> AsyncGenerator[Chunk, None]: ...


class HTTPAdapter:
    def __init__(self, provider: Provider, client: httpx.AsyncClient) -> None:
        self.provider = provider
        self.client = client

    async def generate(self, request: InferenceRequest) -> AsyncGenerator[Chunk, None]:
        p = self.provider
        if p.type == "cloudflare":
            url = f"{CLOUDFLARE_ORIGIN}/client/v4/accounts/{p.account_id}/ai/run/{quote(p.model, safe='@/:-_.')}"
            headers = (
                {"Authorization": f"Bearer {p.api_token.get_secret_value()}"} if p.api_token else {}
            )
            messages = []
            if request.system_prompt:
                messages.append({"role": "system", "content": request.system_prompt})
            messages.append({"role": "user", "content": request.prompt})
            payload: dict[str, Any] = {
                "messages": messages,
                "stream": request.stream,
                "max_tokens": request.max_tokens,
                "temperature": request.temperature,
            }
        elif p.type in HOSTED:
            url = HOSTED[p.type]
            headers, payload = hosted_request(p, request)
        else:
            url = p.endpoint.rstrip("/") + "/api/generate"
            headers = {}
            payload = {
                "model": p.model,
                "prompt": request.prompt,
                "system": request.system_prompt or "",
                "stream": request.stream,
                "options": {"num_predict": request.max_tokens, "temperature": request.temperature},
            }
        try:
            async with self.client.stream("POST", url, headers=headers, json=payload) as response:
                await check_status(response)
                content_type = response.headers.get("content-type", "").split(";")[0]
                if not request.stream:
                    if content_type != "application/json":
                        raise GatewayError("upstream_schema")
                    data = parse_json(await bounded_body(response))
                    if p.type in HOSTED:
                        yield hosted_completion(data, p.type)
                        return
                    reject_error(data)
                    result = obj(data.get("result")) if p.type == "cloudflare" else data
                    reject_error(result)
                    text = result.get("response")
                    if not isinstance(text, str) or not text:
                        raise GatewayError("upstream_schema")
                    if p.type == "ollama" and (
                        result.get("done") is not True or result.get("model") != p.model
                    ):
                        raise GatewayError("upstream_schema")
                    yield Chunk(response=text, done=True, usage=usage(result, p.type == "ollama"))
                    return
                if p.type in HOSTED:
                    if content_type != "text/event-stream":
                        raise GatewayError("upstream_schema")
                    async for chunk in hosted_stream(response, p.type):
                        yield chunk
                    return
                if p.type == "cloudflare":
                    if content_type != "text/event-stream":
                        raise GatewayError("upstream_schema")
                    measured = Usage()
                    async for raw in sse_data(response):
                        if raw == "[DONE]":
                            yield Chunk(done=True, usage=measured)
                            return
                        data = parse_json(raw)
                        reject_error(data)
                        if "usage" in data:
                            measured = usage(data)
                        text = data.get("response", "")
                        if not isinstance(text, str) or not any(
                            k in data for k in ("response", "usage")
                        ):
                            raise GatewayError("upstream_schema")
                        if text:
                            yield Chunk(response=text)
                else:
                    if content_type not in ("application/x-ndjson", "application/json"):
                        raise GatewayError("upstream_schema")
                    async for raw in lines(response):
                        if not raw:
                            continue
                        data = parse_json(raw)
                        reject_error(data)
                        text = data.get("response")
                        if (
                            not isinstance(text, str)
                            or type(data.get("done")) is not bool
                            or data.get("model") != p.model
                        ):
                            raise GatewayError("upstream_schema")
                        done = data["done"]
                        if text or done:
                            yield Chunk(
                                response=text, done=done, usage=usage(data, True) if done else None
                            )
                        if done:
                            return
                raise GatewayError("upstream_truncated")
        except httpx.TimeoutException as exc:
            raise GatewayError("upstream_timeout", 504, retryable=True) from exc
        except httpx.TransportError as exc:
            raise GatewayError("upstream_connection", 503, retryable=True) from exc
