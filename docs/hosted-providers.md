# Hosted providers and Docker admin

Docker starts with a read-only configuration mount, no configured model or credential,
and no provider traffic. To manage hosted provider keys from the admin UI instead of
editing files, initialize the normal gateway and admin token once, then enable
the separate registry volume:

1. Follow [the operator guide](operations.md) to initialize with `--admin` and
   create the admin UI's hash-only settings file.
2. Create `.local/provider-registry` with mode 0700 on a local filesystem and
   ownership matching the backend container UID (10001 by default). If you use your
   host UID/GID instead, set `GATEWAY_UID` and `GATEWAY_GID` to those numeric IDs
   for Compose, as in the operator guide.
3. Start the backend and the admin service with the opt-in overlay:

   ```sh
   install -d -m 0700 .local/provider-registry
   export GATEWAY_UID="$(id -u)" GATEWAY_GID="$(id -g)" # As a non-root operator
   docker compose -f docker-compose.yml -f docker-compose.registry.yml --profile admin up -d --build backend admin-ui
   ```

4. Open http://127.0.0.1:8502 and log in with the separate admin token. Add a
   stable node ID under **Providers**, choose a provider, and enter its exact model ID and API key.
   Set call/output token/concurrency limits and confirm the model's billing and
   data policy. Leave unchecked until you are ready to enable inference. Saving
   checks the registry offline; it does not validate the API key with the provider.
5. A request must explicitly name a newly supported hosted node. To use one as
   fallback, add its ID to the source node's allowlist and send both
   `allow_fallback` and `allow_policy_fallback` with `max_attempts` greater than
   one. For a static source, save the managed target first, then edit `fallback_to`
   in the static settings and restart. 429, policy, schema, auth and billing errors never fall through; started
   streams never switch providers. Existing Cloudflare and Ollama defaults are
   unchanged. There is no upstream-wide model selection or probing.

The admin UI can disable a node, rotate a key (leave blank to keep it), or forget
its key while disabled. The UI never returns the stored key. A write is rejected
while inference is active. Reservations and circuit state are not reset by config
edits; if rotating a key after an auth failure, reset the circuit separately once
the gateway is idle. One registry entry per hosted provider limits duplicate
reservations against the same upstream. Add preset support in code, not by
supplying arbitrary upstream URLs in the UI.

The backend alone mounts `.local/provider-registry` read-write. It writes provider
credentials in an owner-only 0600 file under that private volume, not in `.env`,
image layers, admin metadata, or browser storage. This is file-permission
isolation, not encryption at rest. Protect the host, daemon, volume, and any
backups; use encrypted storage if needed. Keep admin local or behind restricted
TLS on a private network; never expose the admin token or service publicly.
When removing this overlay, the mounted managed providers no longer load; keep
the 0600 file private even when offline. External edits to the managed registry
should only be made while the backend is stopped.

## Supported API paths

| Preset | Protocol | Official reference |
| --- | --- | --- |
| Groq | Chat Completions, output cap `max_completion_tokens` | [Groq endpoint](https://console.groq.com/docs/api-reference#chat-create) |
| OpenRouter | Chat Completions, no upstream retry fallback, data-collection providers denied | [OpenRouter API](https://openrouter.ai/docs/api/reference/overview) |
| OpenAI | Chat Completions, output cap `max_completion_tokens` | [OpenAI API](https://developers.openai.com/api/reference/resources/chat) |
| Anthropic | Native Messages API, developer API key | [Claude Messages streaming](https://platform.claude.com/docs/en/build-with-claude/streaming) |
| Google | Gemini Developer API's OpenAI compatibility endpoint | [Gemini documentation](https://ai.google.dev/gemini-api/docs/openai) |
| OpenCode Go | OpenAI-compatible Chat Completions using a Console API key under Go | [OpenCode Go](https://opencode.ai/docs/console/go/) · [Harness setup](https://opencode.ai/docs/console/harnesses#base-urls) |

OpenCode Go is for authorized coding-agent traffic. Use a genuine stable
conversation ID supplied by the calling coding agent as `opencode_session`, not
a generated or copied account/session credential; the gateway forwards it only
to Go as `x-opencode-session`. Use the authenticated API or CLI; there is no end-user chat surface. Review Use balance (including defaults for Teams) and workspace
budgets before enabling the node if you want to avoid account overage. The
gateway cannot enforce or verify subscription configuration or dollar budgets.

This preview normalizes text-only JSON and SSE with usage where provided. There
are no tools, images, audio, embeddings, native Gemini API or Responses API.
Usage, parameter support, free quotas and regional availability depend on the
operator's selected model and plan; Chat Completions compatibility is not a
promise that every model supports every parameter. Gateway default temperature
uses the hosted model's default sampling; nondefault values are sent explicitly.
Integration tests mock upstream responses locally; no provider credentials, live
calls, rates or billing have been checked.

To opt in without Docker, set `GATEWAY_PROVIDER_REGISTRY_DIR` to a private 0700
directory owned by the backend process. You may still configure hosted presets
in private `settings.json` using the provider type and fields documented by the
[settings schema](api/settings.schema.json). Do not register the same provider
type in both stores.
