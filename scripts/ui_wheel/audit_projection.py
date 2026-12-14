"""Generate a scanner projection; production install always uses the separately pinned wheel."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from verify import ROOT, demand, read_manifest, sha


def clean(s: str) -> str:
    return "\n".join(line for line in s.splitlines() if not line.startswith("#"))


def split(text: str, expr: str) -> tuple[str, str]:
    p = re.compile(r"^" + expr + r" \\\n(?:[ \t]+--hash=sha256:[a-f0-9]{64}(?: \\)?\n)+", re.M)
    match = list(p.finditer(text))
    demand(len(match) == 1, "expected exactly one pinned Streamlit requirement")
    return p.sub("", text), match[0].group()


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--root", type=Path, default=ROOT.parents[1])
    p.add_argument("--dev-export", type=Path)
    p.add_argument("--dev-out", type=Path)
    ns = p.parse_args()
    m = read_manifest()
    r = ns.root
    official = r / "requirements-ui.vendor-baseline.txt"
    demand(
        sha(official) == m["upstream_audit_requirements_sha256"], "official audit baseline changed"
    )
    raw = official.read_text()
    unaffected, old = split(raw, r"streamlit==1\.66\.1")
    fork = "./vendor/gateway-ui/" + m["wheel"]["filename"]
    ui_other, updated = split((r / "requirements-ui.txt").read_text(), re.escape(fork))
    require_exact = fork + " \\\n    --hash=sha256:" + m["wheel"]["sha256"] + "\n"
    demand(
        updated == require_exact and (r / "requirements-ui.wheel.txt").read_text() == require_exact,
        "fork wheel lock/expected hash mismatch",
    )
    demand(
        clean(unaffected)
        == clean(ui_other)
        == clean((r / "requirements-ui.registry.txt").read_text()),
        "one or more unrelated runtime requirement pins changed",
    )
    if ns.dev_export is not None or ns.dev_out is not None:
        demand(ns.dev_export is not None and ns.dev_out is not None, "need both development paths")
        source = ns.dev_export.read_text()
        _, installed = split(source, re.escape(fork))
        demand(installed == require_exact, "development export does not use exact fork wheel")
        with ns.dev_out.open("x") as f:
            f.write(source.replace(installed, old, 1))
    print(
        "validated exact fork hash and unchanged runtime pins; audit uses official Streamlit baseline"
    )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as exc:
        raise SystemExit(f"advisory input failed closed: {exc}") from exc
