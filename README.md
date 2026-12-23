# AI Gateway Multi-Node

A self-hosted, headless-first FastAPI AI gateway for explicitly registered
Cloudflare Workers AI, Ollama, Groq, OpenRouter, OpenAI, Anthropic, Google Gemini,
and OpenCode Go text-generation nodes. Multi-node provider
routing and controlled fallback respect explicit privacy/billing boundaries,
with truthful JSON/SSE responses and separate inference/admin authentication.
This is a single-process source preview. No provider, model,
credential, paid call, web search or dashboard is enabled by installation.

*Route smarter. Fail over safely. Run anywhere.*

[Repository](https://github.com/hzjanuary/ai-gateway-multi-node) ·
[v0.1.0 source preview](https://github.com/hzjanuary/ai-gateway-multi-node/releases/tag/v0.1.0) ·
[v0.1.1 source-only prerelease](https://github.com/hzjanuary/ai-gateway-multi-node/releases/tag/v0.1.1) ·
[v0.1.1 verification and scope](docs/release/v0.1.1-source-preview.md) ·
[Documentation](docs/architecture.md) · [Contributing](CONTRIBUTING.md) ·
[Issues](https://github.com/hzjanuary/ai-gateway-multi-node/issues) · [Security](SECURITY.md)

## Security Notice — Review Before Self-Hosting

This is an **early open-source preview for development, experimentation and
self-hosting**. The original v0.1.0 Debian image security gate **failed**, with
**44 HIGH findings**. That evidence remains part of the historical release.
The published v0.1.1 source-only prerelease uses a newer, pinned Amazon Linux 2023 build path;
a successful scan of a candidate does not approve or publish a registry image.

Before deployment, operators must independently review security, provider data
policies, credentials, dependency updates, network exposure and their container
environment. There is **no unrestricted internet-facing production security
approval or availability SLA**.

Real Cloudflare Workers AI/Ollama inference has **not been live-verified under
GW-20**, which remains **BLOCKED**. Offline loopback integration tests do not
substitute for genuine model execution. Source, image security, and live
acceptance are separate; historical failed checks stay recorded.

Read the [security findings](docs/release/security-findings.md),
[verification report](docs/release/verification.md), [security policy](SECURITY.md)
and [source-preview owner decision](docs/release/source-preview-decision.md)
before installing. That release supplies source archives, not prebuilt images.
See [container remediation status](docs/release/al2023-image-candidate.md) for the
newer Amazon Linux candidate and its independent release requirements.

**Release decisions and measured limitations:** [verification](docs/release/verification.md).
Source readiness and image security approval are independent. No availability SLA.

## Admin-only dashboard preview

Applications use the authenticated API or CLI; there is no end-user chat UI.
The optional dark admin dashboard shows measured request outcomes and latency,
local quota reservations and circuit state. Administrators can also manage hosted
providers and runtime settings.

![Dark Gateway admin dashboard showing request outcomes and latency from local test nodes](https://raw.githubusercontent.com/hzjanuary/oss-demo-media/9cd1111cdfc53f72e4d13dab6840ffed2bc701f1/ai-gateway/admin-preview.png)

<details>
<summary>Watch the 13.3-second admin walkthrough (24 fps)</summary>

![Gateway admin walkthrough: Dashboard, Providers, Settings, and applying a routing choice](https://raw.githubusercontent.com/hzjanuary/oss-demo-media/9cd1111cdfc53f72e4d13dab6840ffed2bc701f1/ai-gateway/admin-preview.gif)

</details>

The walkthrough shows the actual dashboard from this feature branch. Metrics
come from six synthetic requests to local mock nodes: five successes and one
failure. No live provider was contacted. The displayed quotas are local
reservations, not provider account usage or billing.

## Local installation

Python 3.12 or 3.13 is recommended. The container build targets Linux amd64
and Python 3.13; no prebuilt image is supplied by the source preview.
Dependencies are version locked with hashes; `uv.lock` is authoritative.

The distribution name `oss-inference-gateway`, Python module `gateway`, CLI command
and existing configuration/Compose identifiers remain compatible. The public
project name changed; no configuration migration is needed. See
[repository identity and retained historical references](docs/repository-rebranding.md).

```sh
git clone https://github.com/hzjanuary/ai-gateway-multi-node.git
cd ai-gateway-multi-node
python -m venv .venv-headless
. .venv-headless/bin/activate
python -m pip install --require-hashes --no-deps --only-binary=:all: -r requirements.txt
python -m gateway.cli config init --admin
python -m gateway.cli doctor
python -m gateway.cli provider list
python -m gateway.cli provider test-metadata
python -m gateway.cli serve
```

`config init` explicitly generates separate inference/admin tokens into private
`inference.token` and `admin.token` files (0600) and hashes into `settings.json`.
The directory is 0700; nothing prints token values or prefixes. Repeating init
preserves every existing file. Missing config permits liveness but denies inference
and administration. `--admin` applies on first initialization only. Interrupted
initialization fails safely; inspect existing files privately rather than deleting
or automatically replacing them.

Default directory: `~/.config/inference-gateway`. Override via
`gateway --config-dir /private/path ...` or `GATEWAY_CONFIG_DIR`. There is no automatic
`.env` loading. Existing prototype secrets/logs are never migrated or removed.
See [migration and operations](docs/operations.md).

`/health` means the process is alive; `/ready` reports configuration/circuit
readiness only. Neither calls a provider or proves credentials/model access.

## Register a provider explicitly

Privately edit the initialized `settings.json`, preserving the two hashes.
The registry is static per process; restart after edits. `authorized: false` is the
default. No public API accepts endpoints, upstream headers, accounts or models.

Ollama example (merge the `providers` array from
[examples/ollama-settings.json](examples/ollama-settings.json), choose an already
installed model and set `authorized: true` only when ready):

```json
{"id":"local-ollama","type":"ollama","model":"llama3.1",
 "endpoint":"http://127.0.0.1:11434","allow_private":true,
 "authorized":true,"billing":"local","policy_group":"on-premise",
 "call_limit":20,"token_limit":10240,"max_concurrent":1}
```

Ollama requires an IP literal and explicit private-network approval. Public IPs
require HTTPS. Link-local, metadata, unspecified and multicast addresses are denied;
DNS names, redirects and ambient proxy variables are disabled. In Docker,
`127.0.0.1` is the container: register the explicitly trusted host/private IP and
firewall Ollama so other hosts cannot reach it. No automatic model pull or GPU tuning.

Cloudflare provider fields: `id`, `type: "cloudflare"`, a real `@cf/...` text model,
32-hex `account_id`, private `api_token`, `authorized: true`, `billing: "approved"`,
and an operator-chosen `policy_group`. Endpoint is fixed to
`https://api.cloudflare.com`; use a scoped Workers AI token and verify the plan,
model license, billing and privacy before authorization. Doctor validates syntax
only. Duplicate Cloudflare accounts/upstream Ollama endpoints are rejected.

## Request and streaming

The CLI reads prompts from stdin or a file and tokens from private files, keeping
credentials out of shell history/process arguments:

```sh
printf '%s' 'Explain inference gateways' | python -m gateway.cli request \
  --provider local-ollama --max-tokens 128
printf '%s' 'Explain inference gateways' | python -m gateway.cli request \
  --provider local-ollama --max-tokens 128 --stream
python -m gateway.cli metrics
python -m gateway.cli reset --confirm
```

Only `request` generates content. Doctor, list and test-metadata perform **zero
network calls**. Metrics/reset call the local gateway with the admin token.
`reset` clears circuits only; spent call/token reservations remain spent.

`POST /v1/inference` (or deprecated `/ask`) requires an inference Bearer token.
JSON contains prompt, optional system_prompt/provider, max_tokens, temperature,
stream, allow_fallback, allow_policy_fallback, max_attempts and web_enrichment. Unknown fields are rejected.
Nonstream reports actual provider ID/type, model, attempts, nullable measured usage
and request ID. The API is not an OpenAI-compatible endpoint.

SSE uses `start`, `delta`, `usage`, `end` events. A failure before first output is
non-2xx JSON; a failure after `start` emits `error` and closes without `end`.
Consumers **must require end** to accept completion. No provider switching after
start, no content stitching. See [full contract](docs/api/contract.md) and
[OpenAPI schema](docs/api/openapi.json).

Fallback requires `allow_fallback: true` **and** `max_attempts > 1`, stays within
the same explicit billing/privacy policy group by default and can occur only before
output. A cross-policy/provider target (for example Cloudflare → local Ollama) must
be listed in the source registration `fallback_to` and separately consented with
`allow_policy_fallback: true` / CLI `--allow-policy-fallback`. Both ordinary fallback
consent and the attempt/token caps still apply. No paid or policy-changing fallback
is enabled by default.
401/403, billing, policy, bad model/schema and 429 never cause fallback. 429 enters
cooldown and stops the request. 5xx/network/attempt-timeout may use another distinct
node within a shared deadline and output reservation budget. This is availability
handling for legitimately authorized endpoints, never account rotation to evade
provider limits. An upstream failure can consume provider quota even with no output.

## Limits, privacy and optional features

Default limits: 64 KiB HTTP body, 32000 prompt characters, 4000 system characters,
4096 max output tokens, four active gateway requests, three maximum distinct
attempts, 4096 reserved output tokens per request, 20 seconds per attempt and
60 seconds total. Each node also has session call/token and concurrency caps.
No refund on failed/cancelled attempts. Unknown usage remains null; reservations
are conservative ceilings, not a tokenizer or a currency/billing guarantee.
Provider misbehavior is bounded by response/frame limits and terminated explicitly.

Prompts/completions are not stored or logged by default. Admin-only diagnostics
contain safe codes, generated request IDs and registered IDs; no raw provider
errors, credentials, headers or input-validation values. Counters/circuits/reserved
quotas are **ephemeral**, resetting on restart; run one worker/replica. Provider
account limits remain authoritative. This gateway cannot guarantee a free plan,
cost-free inference, durable quota or high availability.

Cloudflare receives complete request content and follows its own
[data usage policy](https://developers.cloudflare.com/workers-ai/platform/data-usage/)
and [usage limits](https://developers.cloudflare.com/workers-ai/platform/limits/).
Local Ollama keeps inference on the registered machine; an external Ollama IP
sends content there. Model licenses and runtime telemetry remain operator concerns.

Web enrichment is disabled globally and per request. Enable
`web_enrichment_enabled: true` and send `web_enrichment: true` to make at most one
external search request (three snippets, real URLs and retrieval times). The query
is disclosed to DuckDuckGo. Result pages are never fetched. Search data is untrusted
user context, never privileged system instructions or a guarantee of correctness.
This is not persistent document RAG. Offline tests substitute a local HTTP search
response and do not perform internet searches.

### Optional admin dashboard

End users and applications use the authenticated API or CLI. There is no
end-user chat UI. The optional Streamlit dashboard is only for administrators.

Follow [the UI wheel build and admission guide](scripts/ui_wheel/BUILD-LOCAL.md)
before using the dashboard. The headless Docker image does not need a UI wheel.

```sh
uv sync --locked --extra ui
uv run gateway ui admin
```

Admin binds loopback by default and checks its separate admin token against the
backend on every rerun. The **Dashboard** shows configuration readiness, actual
request counts/elapsed time, provider outcome and measured latency charts, circuit
state, local quota reservations and safe events. The bundled admin launcher uses
a dark theme by default.
**Providers** shows static nodes and lets authorized operators manage hosted nodes
when the private registry is enabled. **Settings** applies routing choices and
shows host-owned policy. None of these views sends a provider test request.

## Docker / Compose

For hosted providers, see [Docker admin setup and provider support](docs/hosted-providers.md).
The default Compose setup remains read-only; the hosted registry is an opt-in overlay.

```sh
python -m gateway.cli --config-dir .local/private config init --admin
# Match the private file owner; do not run the services as root.
export GATEWAY_UID="$(id -u)" GATEWAY_GID="$(id -g)"
export SOURCE_REVISION="$(git rev-parse HEAD)"
docker compose build backend
docker compose up -d backend
```

Default exposure is `127.0.0.1:8000`; container listens on its internal interface
for Compose networking. No source code mount, no provider by default. Private
config is a read-only bind mount, runtime filesystem is read-only, capabilities are
dropped, privileges cannot increase, and resources are capped. Missing bind source
aborts rather than silently creating insecure files. Native `gateway serve` and
standalone image default to loopback. Production image is non-root UID 10001.

For optional `--profile admin`, create a separate 0700
`.local/admin-ui` directory and 0600 settings.json containing **only** the same
admin_hash (no raw tokens/provider credentials). Then start that profile. See
[operations](docs/operations.md) for the safe export command. UI images use a
separate dependency set and need their own scan/approval.

For any remote exposure, terminate TLS at a trusted proxy, cap request/body/idle
limits, preserve streaming with proxy buffering disabled, firewall direct ports
and add network egress policy. Proxy headers and wildcard CORS are disabled.
See [security model](docs/security-model.md).

## Development and release verification

Admit the verified UI wheel first for full quality, even when exercising the headless image. The headless Docker build itself is independent.

```sh
uv sync --locked --extra ui
mkdir -p .local/verification
./scripts/quality.sh
python scripts/release_smoke.py --image inference-gateway:local
uv run python scripts/security_gates.py --image inference-gateway:local
```

Tests exercise actual HTTP transports with loopback servers; no real provider
calls. Source/history patterns, hash exports, pytest/Ruff/Black/MyPy, clean source
archive, image/CLI restart, actual image licenses/SBOM and Python/OS vulnerability
reports are separate gates. High/critical image findings and any Python advisory
fail; scanner errors also fail. Reports stay raw under `.local/verification`.
No gate suppressions or automatic publication. Follow [release checklist](docs/release/checklist.md).

MIT licensed; see [LICENSE](LICENSE), [NOTICE](NOTICE), [CONTRIBUTING](CONTRIBUTING.md)
and [private security disclosure](SECURITY.md).
