#!/usr/bin/env python3
"""Fail-closed exact local wheel admission. Does not fetch packages."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import re
import shutil
import stat
import zipfile
from collections import Counter
from email.parser import BytesParser
from pathlib import Path, PurePosixPath

from inspect_ui_wheel import review

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "inputs.json"


def demand(ok: bool, error: str) -> None:
    if not ok:
        raise ValueError(error)


def read_manifest() -> dict:
    return json.loads(STATE.read_text())


def sha(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def verify_file(path: Path, expectation: dict) -> None:
    demand(not path.is_symlink() and path.is_file(), "missing/non-regular build input")
    if "bytes" in expectation:
        demand(path.stat().st_size == expectation["bytes"], "build input length mismatch")
    demand(sha(path) == expectation["sha256"], "build input SHA256 mismatch")


def verify(wheel: Path) -> dict:
    lock = read_manifest()
    e = lock["wheel"]
    demand(wheel.name == e["filename"], "unexpected wheel filename")
    verify_file(wheel, e)
    converted = review(wheel)
    demand(not converted["findings"], "forbidden frontend asset or missing omission notice")
    with zipfile.ZipFile(wheel) as z:
        files = z.infolist()
        demand(
            len(files) <= 3000 and sum(i.file_size for i in files) < 180 * 1024**2,
            "wheel archive exceeds audited contents bound",
        )
        record_file = f"streamlit-{e['version']}.dist-info/RECORD"
        demand(
            all(
                stat.S_IMODE(n.external_attr >> 16)
                == int(
                    e["unix_record_mode" if n.filename == record_file else "unix_regular_mode"], 8
                )
                for n in files
            ),
            "wrong runtime package file mode",
        )
        paths = [n.filename for n in files]
        for path in paths:
            p = PurePosixPath(path)
            demand(
                not p.is_absolute() and ".." not in p.parts and "\\" not in path,
                "unsafe wheel member path",
            )
        demand(max(Counter(paths).values(), default=0) == 1, "duplicate wheel member")
        base = f"streamlit-{e['version']}.dist-info"
        msg = BytesParser().parsebytes(z.read(f"{base}/METADATA"))
        demand(
            msg.get_all("Name") == ["streamlit"] and msg.get_all("Version") == [e["version"]],
            "wrong project identity",
        )
        tags = BytesParser().parsebytes(z.read(f"{base}/WHEEL"))
        demand(tags.get_all("Tag") == ["py3-none-any"], "wrong platform tag")
        rows = list(csv.reader(io.StringIO(z.read(f"{base}/RECORD").decode())))
        demand(
            len(rows) == len(paths) and {r[0] for r in rows} == set(paths),
            "RECORD/wheel member drift",
        )
        for path, digest, size in rows:
            if path == f"{base}/RECORD":
                demand(not digest and not size, "unexpected RECORD self-check")
                continue
            data = z.read(path)
            encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            demand(
                digest == "sha256=" + encoded and int(size) == len(data), "wheel RECORD mismatch"
            )
        for name, digest in e["notice_sha256"].items():
            demand(re.fullmatch(r"[A-Z-]+", name) is not None, "bad notice lock entry")
            actual = hashlib.sha256(z.read(f"{base}/licenses/{name}")).hexdigest()
            demand(actual == digest, "wheel notice is missing or changed")
        manifest = z.read("streamlit/static/manifest.json")
        demand(
            hashlib.sha256(manifest).hexdigest() == e["frontend_manifest_sha256"],
            "bundle manifest drift",
        )
        graph = json.loads(manifest)
        demand(any(s.get("isEntry") for s in graph.values()), "bundle entrypoint missing")
        for key, s in graph.items():
            name = s["file"]
            demand(
                not re.search(r"graph[-_ ]?viz|hpcc[-_ ]?js|expat", key + " " + name, re.I),
                "forbidden runtime asset link",
            )
            demand(f"streamlit/static/{name}" in paths, "manifest refers to missing file")
            demand(
                all(i in graph for i in s.get("imports", []) + s.get("dynamicImports", [])),
                "bundle dependency graph is not closed",
            )
    return {
        "wheel": wheel.name,
        "sha256": e["sha256"],
        "bytes": e["bytes"],
        "wheel_record_members": len(paths),
        "vite_manifest_nodes": len(graph),
        "audited_js_wasm_assets": converted["audited_assets"],
        "omission_notice_count": converted["omission_notice_count"],
        "notice_sha256": e["notice_sha256"],
        "finding_count": len(converted["findings"]),
        "scope": "exact approved local artifact identity only, no release authorization",
    }


def stage(wheel: Path, destination: Path) -> dict:
    proof = verify(wheel)
    # A trusted caller creates the parent in its private clean archive; neither
    # overwrite a stale target nor stage from an arbitrary symlink.
    demand(destination.parent == destination.parent.resolve(), "staging parent uses a symlink")
    destination.mkdir(mode=0o700, exist_ok=False)
    out = destination / wheel.name
    with wheel.open("rb") as original, out.open("xb") as staged:
        shutil.copyfileobj(original, staged)
    out.chmod(0o600)
    demand(verify(out) == proof, "staged copy drifted")
    demand(list(destination.iterdir()) == [out], "ambiguous wheelhouse")
    return proof


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--stage-dir", type=Path)
    ns = parser.parse_args()
    try:
        result = stage(ns.wheel, ns.stage_dir.absolute()) if ns.stage_dir else verify(ns.wheel)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        raise SystemExit(f"wheel preflight failed closed: {exc}") from exc
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
