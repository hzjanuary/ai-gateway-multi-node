"""Retired chat launcher; applications continue to use the API or CLI."""

if __name__ == "__main__":
    raise SystemExit(
        "The chat UI was removed. Use gateway request or POST /v1/inference. "
        "For administration, use gateway ui admin."
    )
