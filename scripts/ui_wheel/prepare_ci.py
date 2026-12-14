#!/usr/bin/env python3
"""Repeated public-source build per GitHub verification job; never uploads artifacts."""

import gzip
import json
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path
from zipfile import ZipFile

from verify import ROOT, demand, read_manifest, verify_file

SYSTEM_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TZ": "UTC", "CI": "true"}


def run(argv, env, timeout):
    subprocess.run(argv, env=env, timeout=timeout, check=True)


def download(area, env, declarations):
    for name, spec in sorted(declarations.items()):
        demand(name == Path(name).name, "unsafe download name")
        out = area / name
        run(
            [
                "/usr/bin/curl",
                "-q",
                "--fail",
                "--silent",
                "--show-error",
                "--location",
                "--max-redirs",
                "2",
                "--max-time",
                "150",
                "--connect-timeout",
                "15",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--max-filesize",
                str(spec["bytes"] + 1),
                "--output",
                str(out),
                spec["url"],
            ],
            env,
            165,
        )
        verify_file(out, spec)


def canonical_source_tar(area, spec):
    out = area / "streamlit.tar"
    written = 0
    with gzip.open(area / "streamlit.tar.gz", "rb") as encoded, out.open("xb") as decoded:
        while chunk := encoded.read(1024**2):
            written += len(chunk)
            demand(written <= spec["bytes"], "extracted upstream tar exceeds locked size")
            decoded.write(chunk)
    verify_file(out, spec)
    return out


def write_member(path, src, spec, mode):
    with path.open("xb") as dst:
        shutil.copyfileobj(src, dst)
    verify_file(path, spec)
    path.chmod(mode)


def provision(area, manifest):
    tool = area / "tools"
    tool.mkdir()
    builder = manifest["builder"]
    node, py, yarn, uv = [
        tool / name for name in ("node", "python/bin/python3.12", "yarn.js", "uv")
    ]
    with tarfile.open(area / "node.tar.xz") as archive:
        file = archive.extractfile("node-v24.22.3-linux-x64/bin/node")
        demand(file is not None, "missing Node release executable")
        with file:
            write_member(node, file, builder["node"], 0o700)
    with tarfile.open(area / "python.tar.gz") as archive:
        members = archive.getmembers()
        demand(
            len(members) < 25000
            and sum(m.size for m in members) < 550 * 1024**2
            and all(Path(m.name).parts[:1] == ("python",) for m in members),
            "unexpected upstream Python archive inventory",
        )
        archive.extractall(tool, filter="data", members=members)
    verify_file(py, builder["python"])
    with tarfile.open(area / "yarn.tgz") as archive:
        file = archive.extractfile("package/bin/yarn.js")
        demand(file is not None, "missing Yarn distribution file")
        with file:
            write_member(yarn, file, builder["yarn_js"], 0o600)
    with ZipFile(area / "uv.whl") as archive:
        choices = [n for n in archive.namelist() if n.endswith(".data/scripts/uv")]
        demand(len(choices) == 1, "unexpected standalone uv wheel")
        with archive.open(choices[0]) as file:
            write_member(uv, file, builder["uv"], 0o700)
    return node, py, yarn, uv


def clean_stage_destination(root: Path) -> Path:
    # Git omits empty directories. Create a new private parent in the clean
    # checkout and reject any pre-existing path (including symlinks).
    parent = root / "vendor"
    parent.mkdir(mode=0o700)
    return parent / "gateway-ui"


def main():
    os.umask(0o077)
    demand(os.getuid() != 0 and platform.machine() == "x86_64", "amd64 nonroot worker required")
    demand(os.environ.get("GITHUB_ACTIONS") == "true", "hosted verification runner required")
    runner = Path(os.environ["RUNNER_TEMP"])
    demand(runner.is_absolute() and runner.resolve(strict=True) == runner, "invalid runner scratch")
    manifest = read_manifest()
    declarations = json.loads((ROOT / "official-sources.json").read_text())
    for name, spec in {
        "streamlit.tar.gz": manifest["source"]["codeload"],
        **manifest["wheels_native_inputs"],
    }.items():
        demand(
            all(declarations[name][k] == spec[k] for k in ("bytes", "sha256")),
            f"official input declaration drift: {name}",
        )
    with tempfile.TemporaryDirectory(prefix="gateway-ui-ci-", dir=runner) as temp:
        area = Path(temp)
        for name in ("home", "yarn-cache", "tmp"):
            (area / name).mkdir()
        env = dict(SYSTEM_ENV, HOME=str(area / "home"), TMPDIR=str(area / "tmp"))
        download(area, env, declarations)
        archive = canonical_source_tar(area, manifest["source"]["tar"])
        node, py, yarn, uv = provision(area, manifest)
        tool_args = [
            str(py),
            str(ROOT / "build.py"),
            "--archive",
            str(archive),
            "--inputs",
            str(area),
            "--node",
            str(node),
            "--python",
            str(py),
            "--yarn-js",
            str(yarn),
            "--uv",
            str(uv),
            "--yarn-cache",
            str(area / "yarn-cache"),
        ]
        run([*tool_args, "--work", str(area / "seed"), "--prime-cache"], env, 450)
        stage_dir = clean_stage_destination(ROOT.parents[1])
        work = area / "offline-build"
        ns = os.readlink("/proc/self/ns/net")
        isolated = [
            "/usr/bin/sudo",
            "--non-interactive",
            "/usr/bin/unshare",
            "--net",
            "--",
            "/usr/bin/setpriv",
            f"--reuid={os.getuid()}",
            f"--regid={os.getgid()}",
            "--clear-groups",
            "--no-new-privs",
            "/usr/bin/env",
            "-i",
            *(f"{key}={value}" for key, value in env.items()),
            "/bin/bash",
            "-ec",
            # Network namespace creation needs privilege only before the uid drop.
            'test "$(id -u)" -ne 0; test "$(readlink /proc/self/ns/net)" != "$1"; '
            'test "$(wc -l < /proc/net/dev)" -eq 3; grep -q "^ *lo:" /proc/net/dev; '
            'shift; exec "$@"',
            "network-verification",
            ns,
            *tool_args,
            "--work",
            str(work),
            "--stage",
            str(stage_dir),
        ]
        run(isolated, env, 450)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"CI source wheel preparation failed closed: {exc}") from exc
