"""Optional Streamlit views. No server-side inference token is supplied to browsers."""

import os
import secrets

import httpx

from gateway.config import ConfigError, load_settings, token_hash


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


def main(role: str | None = None) -> None:
    import streamlit as st

    role = role or os.environ.get("GATEWAY_UI_ROLE", "chat")
    st.set_page_config(page_title=f"AI Gateway Multi-Node · {role}")
    st.title(
        "AI Gateway Multi-Node · Administration" if role == "admin" else "AI Gateway Multi-Node"
    )
    expected = None
    if role == "admin":
        try:
            expected = load_settings().admin_hash
        except ConfigError:
            st.error("Admin UI disabled: invalid private configuration.")
            st.stop()
        if not expected:
            st.error("Admin UI disabled: no admin secret configured.")
            st.stop()
    token = st.text_input("Admin token" if role == "admin" else "Inference token", type="password")
    if not token or (expected and not secrets.compare_digest(token_hash(token), expected)):
        st.info("A valid role token is required.")
        st.stop()
    url = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000")
    try:
        with httpx.Client(trust_env=False, timeout=65, follow_redirects=False) as client:
            headers = {"Authorization": f"Bearer {token}"}
            if role == "admin":
                response = client.get(url + "/v1/monitoring/stats", headers=headers)
                if response.status_code != 200:
                    st.error("Backend denied administration.")
                    st.stop()
                node_admin(client, url, headers)
                st.json(response.json())
                logs = client.get(url + "/v1/monitoring/logs", headers=headers)
                if logs.status_code == 200:
                    st.json(logs.json())
                strategy = st.selectbox(
                    "Selection strategy", ["round_robin", "least_used", "random"]
                )
                if st.button("Apply strategy"):
                    changed = client.post(
                        url + f"/v1/providers/strategy/{strategy}", headers=headers
                    )
                    st.write("Updated" if changed.status_code == 200 else "Denied")
                confirmed = st.checkbox("Confirm circuit reset; quota reservations remain spent")
                if st.button("Reset circuits", disabled=not confirmed):
                    changed = client.post(
                        url + "/v1/providers/reset", headers=headers, json={"confirm": confirmed}
                    )
                    st.write(
                        "Reset" if changed.status_code == 200 else "Denied or requests still active"
                    )
            else:
                response = client.get(url + "/v1/models", headers=headers)
                if response.status_code != 200:
                    st.error("Backend denied inference access.")
                    st.stop()
                # Go is restricted to authorized coding clients with real session IDs.
                choices = [m for m in response.json()["models"] if m["type"] != "opencode_go"]
                if not choices:
                    st.warning("No authorized providers. Ask the local operator to register one.")
                    st.stop()
                provider = st.selectbox("Provider", [item["provider"] for item in choices])
                enrichment = st.checkbox(
                    "Web enrichment (sends a bounded query externally)", value=False
                )
                prompt = st.chat_input("Message")
                if prompt:
                    result = client.post(
                        url + "/v1/inference",
                        headers=headers,
                        json={
                            "prompt": prompt,
                            "provider": provider,
                            "web_enrichment": enrichment,
                            "stream": False,
                        },
                    )
                    if result.status_code != 200:
                        st.error(f"Inference failed (HTTP {result.status_code}).")
                    else:
                        data = result.json()
                        st.write(data["response"])
                        st.caption(f"{data['provider']} · {data['model']}")
                        for source in data["sources"]:
                            # Plain text URLs; no provider HTML or unsafe markdown interpolation.
                            st.write(source["url"])
    except httpx.HTTPError:
        st.error("Gateway connection failed.")


if __name__ == "__main__":
    main()
