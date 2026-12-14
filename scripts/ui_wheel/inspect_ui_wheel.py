"""Read-only Streamlit wheel preflight; not a substitute for image probes or SBOM."""

import argparse
import hashlib
import json
import re
import zipfile
from pathlib import Path, PurePosixPath

KNOWN_BLOB_LEN = 680_899
KNOWN_BLOB_SHA256 = "8dbf15a925fb69b72031177c638dd7c70deabd5f0015d02d3773fd64880aeb85"
CAP = 25 * 1024 * 1024
MAX_TOTAL = 200 * 1024 * 1024
MAX_ENTRIES = 15000
STREAMLIT = PurePosixPath("streamlit/static")
RUNTIME_GRAPH_NAME = re.compile(
    r"(?:graph[-_ ]?viz|hpcc[-_ ]?js|expat).*(?:\.js|\.wasm|\.cjs|\.mjs)$", re.I
)
RUNTIME_GRAPH_PATHS = (
    b"@hpcc-js/wasm",
    b"d3-graphviz",
    b"gvplugin_dot_layout",
    b"graphvizlib.wasm",
)
LONG_LITERAL = re.compile(rb'(?:"([^"\r\n]{680899})"|\x27([^\x27\r\n]{680899})\x27)')
MARKER = b"Graphviz charts are unavailable in this Gateway UI build."


def review(wheel: Path) -> dict:
    findings = []
    marker_count = 0
    total = 0
    scripts = 0
    with zipfile.ZipFile(wheel) as z:
        files = z.infolist()
        if len(files) > MAX_ENTRIES:
            raise ValueError("wheel exceeds audited entry bound")
        if len({f.filename for f in files}) != len(files):
            raise ValueError("duplicate wheel paths")
        for item in files:
            if item.is_dir():
                continue
            path = PurePosixPath(item.filename)
            if path.is_absolute() or ".." in path.parts or "\\" in item.filename:
                raise ValueError("unsafe wheel path")
            if not path.is_relative_to(STREAMLIT):
                continue
            total += item.file_size
            if total > MAX_TOTAL or item.file_size > CAP:
                raise ValueError("UI asset exceeds audited input bound")
            if path.suffix.lower() not in {".js", ".mjs", ".cjs", ".wasm"}:
                continue
            scripts += 1
            b = z.read(item)
            if RUNTIME_GRAPH_NAME.search(path.name):
                findings.append([item.filename, "Graphviz, HPCC or Expat runtime asset name"])
            for key in RUNTIME_GRAPH_PATHS:
                if key in b:
                    findings.append([item.filename, "known Graphviz-linked runtime symbol"])
            if b"dot layout engine" in b and b"undefined entity" in b:
                findings.append([item.filename, "co-located Graphviz/Expat marker"])
            for m in LONG_LITERAL.finditer(b):
                sample = m[1] if m[1] is not None else m[2]
                if (
                    len(sample) == KNOWN_BLOB_LEN
                    and hashlib.sha256(sample).hexdigest() == KNOWN_BLOB_SHA256
                ):
                    findings.append([item.filename, "measured legacy wasm literal"])
            marker_count += b.count(MARKER)
    if scripts == 0:
        findings.append(["streamlit/static", "no compiled JS/WASM found"])
    if marker_count != 1:
        findings.append(["streamlit/static", "expected exactly one accessible omission notice"])
    return {
        "strategy": "complementary static wheel asset check; does not prove absence of every possible encoding or component",
        "wheel": wheel.name,
        "audited_assets": scripts,
        "signed_symbol_claim": False,
        "omission_notice_count": marker_count,
        "findings": findings,
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("wheel", type=Path)
    report = review(ap.parse_args().wheel)
    print(json.dumps(report, indent=2))
    raise SystemExit(bool(report["findings"]))
