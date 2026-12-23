"""Optional, admin-only Streamlit dashboard."""

import os
import secrets
from collections import Counter
from typing import Any

import httpx

from gateway.config import ConfigError, load_settings, token_hash, valid_token


def node_admin(client: httpx.Client, url: str, headers: dict[str, str]) -> None:
    import streamlit as st

    response = client.get(url + "/v1/admin/provider-registry", headers=headers)
    if response.status_code != 200:
        return
    data = response.json()
    st.subheader("Hosted provider nodes")
    if not data["enabled"]:
        st.caption(
            "Registry editing is off. Enable the private Docker registry mount to manage keys here."
        )
        return
    notice = st.session_state.pop("hosted_notice", None)
    if notice:
        success, message = notice
        (st.success if success else st.error)(message)
    epoch: int = st.session_state.get("hosted_epoch", 0)
    key_widget = f"hosted-provider-key-{epoch}"
    nodes = {p["id"]: p for p in data["providers"]}
    selection = st.selectbox(
        "Node to manage", [None, *nodes], format_func=lambda item: item or "Add a node"
    )
    current = nodes.get(selection, {})
    with st.form(f"hosted-node-{selection}", clear_on_submit=True):
        node_id = selection or st.text_input("Node ID (letters, digits, hyphen, underscore)")
        kind = current.get("type") or st.selectbox("Provider", data["presets"])
        if current:
            st.caption(
                f"Provider: {kind} · Key: "
                + ("configured" if current["key_configured"] else "not set")
            )
        model = st.text_input("Exact upstream model ID", value=current.get("model", ""))
        key = st.text_input(
            "API key (blank keeps current key)",
            type="password",
            max_chars=2048,
            autocomplete="off",
            key=key_widget,
        )
        enabled = st.checkbox(
            "Enable node for explicit inference routing", value=current.get("authorized", False)
        )
        forget = st.checkbox(
            "Forget stored API key (requires disabling node)", disabled=not current
        )
        policy = st.text_input("Privacy policy group", value=current.get("policy_group", "hosted"))
        targets = st.text_input(
            "Approved fallback node IDs, comma-separated",
            value=", ".join(current.get("fallback_to", [])),
        )
        concurrent = st.number_input(
            "Concurrent calls", 1, 32, value=current.get("max_concurrent", 1)
        )
        calls = st.number_input(
            "Calls per process lifetime", 1, 1_000_000, value=current.get("call_limit", 100)
        )
        tokens = st.number_input(
            "Reserved output tokens per process lifetime",
            1,
            100_000_000,
            value=current.get("token_limit", 100000),
        )
        approved = st.checkbox(
            "I approve billing and data transfer for this configured provider and model"
        )
        saved = st.form_submit_button("Save node (no test request)")
    if not saved:
        return
    # Streamlit's clear_on_submit is primarily a browser behavior. Remove the
    # submitted key from server-side widget state too, and remount the input
    # before sending another render, on both successful and failed writes.
    st.session_state.pop(key_widget, None)
    st.session_state["hosted_epoch"] = epoch + 1

    def finish(success: bool, message: str) -> None:
        st.session_state["hosted_notice"] = (success, message)
        st.rerun()

    if not node_id or not node_id.isascii() or not all(c.isalnum() or c in "_-" for c in node_id):
        finish(False, "Use a valid node ID.")
        return
    try:
        changed = client.put(
            url + f"/v1/admin/provider-registry/{node_id}",
            headers=headers,
            json={
                "type": kind,
                "model": model,
                "api_token": key or None,
                "authorized": enabled,
                "policy_group": policy,
                "fallback_to": [t.strip() for t in targets.split(",") if t.strip()],
                "max_concurrent": concurrent,
                "call_limit": calls,
                "token_limit": tokens,
                "billing_approved": approved,
                "confirm": True,
                "forget_key": forget,
            },
        )
    except httpx.HTTPError:
        finish(False, "Gateway connection failed.")
        return
    if changed.status_code == 200:
        finish(True, "Saved. No provider request was sent.")
    elif changed.status_code == 409:
        finish(False, "Requests are still active. Retry once they have finished.")
    else:
        finish(False, "Could not save. Check the node ID, model, approval and key.")


def provider_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "Node": n["id"],
            "Provider": n["type"],
            "Model": n["model"],
            "Enabled": n["authorized"],
            "Available": n["available"],
            "Circuit": n["circuit"],
            "Cooldown (s)": n["cooldown_seconds"],
            "Calls / limit": f'{n["calls"]:,} / {n["call_limit"]:,}',
            "Reserved output / limit": f'{n["reserved_tokens"]:,} / {n["token_limit"]:,}',
            "Active / limit": f'{n["in_flight"]:,} / {n["concurrency_limit"]:,}',
            "Failed attempts": n["failures"],
            "Last error": n["last_error"] or "None",
        }
        for n in data["providers"]
    ]


def chart_data(nodes: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    attempts = []
    latency = []
    calls = []
    tokens = []
    circuit_status = Counter[str]()
    for node in nodes:
        identity = {"Node": node["id"]}
        attempts.append(
            identity
            | {
                "Attempts": node["calls"],
                "Succeeded": node["successes"],
                "Failed": node["failures"],
                "Cancelled": node["cancellations"],
            }
        )
        elapsed = node.get("average_attempt_ms")
        if elapsed is not None and node.get("latency_samples", 0) > 0:
            latency.append(identity | {"Mean (ms)": elapsed})
        calls.append(
            identity
            | {
                "Spent": node["calls"],
                "Remaining": max(0, node["call_limit"] - node["calls"]),
            }
        )
        tokens.append(
            identity
            | {
                "Reserved": node["reserved_tokens"],
                "Remaining": max(0, node["token_limit"] - node["reserved_tokens"]),
            }
        )
        state = node["circuit"].replace("_", " ").title() if node["authorized"] else "Not enabled"
        circuit_status[state] += 1
    return {
        "attempts": attempts,
        "latency": latency,
        "calls": calls,
        "tokens": tokens,
        "circuits": [{"Circuit": name, "Nodes": value} for name, value in circuit_status.items()],
    }


def dashboard_charts(nodes: list[dict[str, Any]]) -> None:
    import streamlit as st

    charts = chart_data(nodes)
    st.subheader("Provider activity")
    st.caption(
        "Attempt counts include explicit retries; the overview above counts admitted requests."
    )
    volume, elapsed = st.columns(2)
    with volume:
        st.markdown("**Attempts and outcomes**")
        st.bar_chart(
            charts["attempts"],
            x="Node",
            y=["Attempts", "Succeeded", "Failed", "Cancelled"],
            color=["#6A8FEA", "#50DAD1", "#F38E9E", "#F1C879"],
            stack=False,
            height=218,
        )
    with elapsed:
        st.markdown("**Mean measured attempt latency**")
        if charts["latency"]:
            st.bar_chart(charts["latency"], x="Node", y="Mean (ms)", color="#B0AEF9", height=218)
        else:
            st.info("No attempts have finished yet.")
    st.caption(
        "Latency is elapsed time for settled attempts, including errors and cancellations. It is not time to first token."
    )
    st.subheader("Local quota reservations")
    call_quota, output_quota = st.columns(2)
    with call_quota:
        st.markdown("**Calls: spent and remaining**")
        st.bar_chart(
            charts["calls"],
            x="Node",
            y=["Spent", "Remaining"],
            color=["#50DAD1", "#35455D"],
            stack=True,
            height=200,
        )
    with output_quota:
        st.markdown("**Output tokens: reserved and remaining**")
        st.bar_chart(
            charts["tokens"],
            x="Node",
            y=["Reserved", "Remaining"],
            color=["#6A8FEA", "#35455D"],
            stack=True,
            height=200,
        )
    st.caption("Quotas are local per-process reservations, not provider bills or account balances.")
    st.subheader("Circuit state")
    st.bar_chart(charts["circuits"], x="Circuit", y="Nodes", color="#50DAD1", height=148)


def dashboard(
    client: httpx.Client, url: str, headers: dict[str, str], stats: dict[str, Any]
) -> None:
    import streamlit as st

    counts = stats["requests"]
    latency = counts["average_elapsed_ms"]
    st.subheader("Gateway overview")
    st.caption(
        "Readiness checks local configuration and circuits, not live providers. "
        "Counters and quotas reset when the gateway process restarts."
    )
    for tile, (name, value) in zip(
        st.columns(4),
        [
            ("Readiness", "Ready" if stats["configuration_ready"] else "Not ready"),
            ("Requests started", counts["started"]),
            ("Failed requests", counts["failed"]),
            ("Average elapsed", f"{latency:,.1f} ms" if latency is not None else "Not measured"),
        ],
        strict=True,
    ):
        tile.metric(name, value)
    st.caption(
        f'{counts["completed"]:,} completed · {counts["cancelled"]:,} cancelled · '
        f'{stats["active_requests"]:,} active · {stats["web_queries"]:,} web queries'
    )
    if rows := provider_rows(stats):
        dashboard_charts(stats["providers"])
        st.subheader("Node details")
        st.dataframe(rows, hide_index=True, width="stretch")
    else:
        st.info("No providers registered.")
    st.subheader("Recent events")
    logs = client.get(url + "/v1/monitoring/logs", headers=headers)
    if logs.status_code != 200:
        st.warning("Recent events are unavailable.")
    else:
        records = logs.json()["logs"]
        if records:
            st.dataframe(list(reversed(records)), hide_index=True, width="stretch")
        else:
            st.caption("No events recorded yet. Prompts, responses and API keys are never shown.")


def settings_tab(
    client: httpx.Client, url: str, headers: dict[str, str], stats: dict[str, Any]
) -> None:
    import streamlit as st

    st.subheader("Routing controls")
    st.caption("Routing changes take effect immediately and reset on gateway restart.")
    strategies = ["round_robin", "least_used", "random"]
    strategy = st.selectbox(
        "Selection strategy", strategies, index=strategies.index(stats["strategy"])
    )
    if st.button("Apply strategy"):
        changed = client.post(url + f"/v1/providers/strategy/{strategy}", headers=headers)
        if changed.status_code == 200:
            st.success("Selection strategy updated.")
        else:
            st.error("Strategy change denied.")
    confirmed = st.checkbox("Confirm circuit reset; quota reservations remain spent")
    if st.button("Reset circuits", disabled=not confirmed):
        changed = client.post(
            url + "/v1/providers/reset", headers=headers, json={"confirm": confirmed}
        )
        if changed.status_code == 200:
            st.success("Circuits reset.")
        else:
            st.error("Reset denied or requests are still active.")
    st.subheader("Runtime policy")
    st.caption("These controls are owned by the host configuration and are read-only here.")
    limits = stats["limits"]
    st.dataframe(
        [
            {"Policy": name, "Value": str(value)}
            for name, value in (
                ("Concurrent requests", limits["concurrent_requests"]),
                ("Maximum attempts", limits["max_attempts"]),
                ("Output token budget per request", limits["request_output_token_budget"]),
                ("Request deadline (seconds)", limits["deadline_seconds"]),
                ("Attempt deadline (seconds)", limits["attempt_seconds"]),
                ("Circuit cooldown (seconds)", limits["cooldown_seconds"]),
                ("Web enrichment", "Enabled" if limits["web_enrichment_enabled"] else "Disabled"),
            )
        ],
        hide_index=True,
        width="stretch",
    )


def main() -> None:
    import streamlit as st

    st.set_page_config(page_title="AI Gateway Multi-Node · Administration", layout="wide")
    st.title("AI Gateway Multi-Node")
    st.caption("Administration only · Applications use the authenticated API or CLI.")
    try:
        expected = load_settings().admin_hash
    except ConfigError:
        st.error("Admin UI disabled: invalid private configuration.")
        st.stop()
    if not expected:
        st.error("Admin UI disabled: no admin secret configured.")
        st.stop()
    token = st.text_input("Admin token", type="password", autocomplete="off")
    if (
        not token
        or not valid_token(token)
        or not secrets.compare_digest(token_hash(token), expected)
    ):
        st.info("A valid admin token is required.")
        st.stop()
    url = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000")
    try:
        with httpx.Client(trust_env=False, timeout=65, follow_redirects=False) as client:
            headers = {"Authorization": f"Bearer {token}"}
            response = client.get(url + "/v1/monitoring/stats", headers=headers)
            if response.status_code != 200:
                st.error("Backend denied administration.")
                st.stop()
            stats = response.json()
            st.button("Refresh dashboard")
            overview, providers, settings = st.tabs(["Dashboard", "Providers", "Settings"])
            with overview:
                dashboard(client, url, headers, stats)
            with providers:
                st.subheader("Registered providers")
                if rows := provider_rows(stats):
                    st.dataframe(rows, hide_index=True, width="stretch")
                st.caption(
                    "Static nodes (including Cloudflare and Ollama) are read-only here. "
                    "To edit them, update the private settings file on the host and restart."
                )
                node_admin(client, url, headers)
            with settings:
                settings_tab(client, url, headers, stats)
    except httpx.HTTPError:
        st.error("Gateway connection failed.")


if __name__ == "__main__":
    main()
