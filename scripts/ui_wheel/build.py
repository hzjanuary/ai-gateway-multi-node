#!/usr/bin/env python3
"""Build exactly the local Gate­way Streamlit proof from sealed inputs, without network fetch."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import signal
import subprocess
import tarfile
import time
import zipfile
from pathlib import Path, PurePosixPath

from verify import ROOT, demand, read_manifest, sha, stage, verify, verify_file


def available_kib() -> int:
    with open("/proc/meminfo") as file:
        return int(next(row for row in file if row.startswith("MemAvailable:")).split()[1])


def guarded_run(
    args: list[str],
    cwd: Path,
    env: dict[str, str],
    log: Path,
    deadline: float,
    monitor_memory: bool = False,
) -> None:
    low = 0
    with log.open("xb") as out:
        proc = subprocess.Popen(
            args, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT, start_new_session=True
        )
        try:
            while proc.poll() is None:
                if monitor_memory:
                    low = low + 1 if available_kib() < 1_000_000 else 0
                if time.monotonic() > deadline or low >= 3:
                    raise RuntimeError(f"build resource bound reached at {log.name}")
                time.sleep(0.25)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(6)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
    if proc.returncode:
        raise RuntimeError(f"step {log.name} failed (exit {proc.returncode}); see private log")


def build(ns: argparse.Namespace) -> dict:
    os.umask(0o077)
    manifest = read_manifest()
    builder = manifest["builder"]
    demand(available_kib() > 4_500_000, "less than 4.3 GiB available memory")
    demand(Path("/proc").is_dir(), "Linux worker required")
    for name, spec in manifest["tracked_inputs"].items():
        verify_file(ROOT / name, spec)
    # Both forms are exact hashes of the already reviewed source. GitHub's
    # currently served gzip uses a different compressor but the tar is identical.
    source = manifest["source"]
    verify_file(ns.archive, source["tar"] if ns.archive.suffix == ".tar" else source)
    demand(not ns.prime_cache or ns.stage is None, "cache seeding cannot stage a wheel")
    executables = {}
    for k in ("node", "python", "yarn_js", "uv"):
        p = getattr(ns, k).resolve(strict=True)
        verify_file(p, builder[k])
        executables[k] = p
    for k, spec in manifest["wheels_native_inputs"].items():
        p = (ns.inputs / k).resolve(strict=True)
        verify_file(p, spec)
    work = ns.work.absolute()
    demand(work.parent.resolve(strict=True) == work.parent, "noncanonical work parent")
    work.mkdir(mode=0o700, exist_ok=False)
    for name in ("src", "bin", "home", "logs", "tmp", "dist", "cache", "native"):
        (work / name).mkdir()
    src, logs, pyvenv = work / "src", work / "logs", work / "venv"
    end = time.monotonic() + ns.time_budget_seconds
    shims = work / "bin"
    yarn = str(executables["yarn_js"])
    node = str(executables["node"])
    uv = str(executables["uv"])
    shell = shims / "yarn"
    shell.write_text("#!/bin/sh\nexec " + shlex.quote(node) + " " + shlex.quote(yarn) + ' "$@"\n')
    shell.chmod(0o700)
    env = {
        "HOME": str(work / "home"),
        "USER": "builder",
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "PATH": f"{shims}:{executables['node'].parent}:/usr/local/bin:/usr/bin:/bin",
        "TMPDIR": str(work / "tmp"),
        "CI": "true",
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "SOURCE_DATE_EPOCH": str(builder["source_date_epoch"]),
        "NODE_OPTIONS": "--max-old-space-size=3584",
        "GOMAXPROCS": "2",
        "RAYON_NUM_THREADS": "2",
        "UV_CACHE_DIR": str(work / "cache"),
        "UV_NO_PROGRESS": "1",
        "UV_OFFLINE": "1",
        "COREPACK_ENABLE_NETWORK": "0",
        "YARN_CACHE_FOLDER": str(ns.yarn_cache.resolve(strict=True)),
        "YARN_ENABLE_GLOBAL_CACHE": "0",
        "YARN_ENABLE_NETWORK": "0",
        "YARN_CHECKSUM_BEHAVIOR": "throw",
        "YARN_NPM_REGISTRY_SERVER": "https://registry.npmjs.org",
        "YARN_ENABLE_SCRIPTS": "false",
        "YARN_ENABLE_TELEMETRY": "0",
    }

    def go(
        label: str,
        args: list[str],
        location: Path = src,
        mem: bool = False,
        variables: dict[str, str] | None = None,
    ) -> None:
        print(f"step: {label}", flush=True)
        guarded_run(args, location, variables or env, logs / (label + ".txt"), end, mem)

    with tarfile.open(ns.archive) as t:
        members = t.getmembers()
        demand(
            len(members) == manifest["source"]["tar_entry_count"]
            and sum(x.size for x in members) == manifest["source"]["tar_unpacked_member_bytes"],
            "unexpected source tar inventory",
        )
        root = PurePosixPath(manifest["source"]["root"])
        required = {"lib", "frontend", "proto", "README.md", "LICENSE", "NOTICES"}
        for member in members:
            p = PurePosixPath(member.name)
            demand(
                not p.is_absolute() and ".." not in p.parts and p.is_relative_to(root),
                "unsafe source tar path",
            )
            if len(p.parts) < 2 or p.parts[1] not in required:
                continue
            member.name = str(p.relative_to(root))
            t.extract(member, src, filter="data", set_attrs=True)
    frontend = src / "frontend"
    demand(
        sha(frontend / "yarn.lock") == manifest["original_yarn_lock_sha256"],
        "upstream Yarn lock drift",
    )
    go("init-private-root", ["git", "init", "--quiet"])
    go(
        "overlay-check",
        ["git", "apply", "--check", str(ROOT / "source.patch"), str(ROOT / "yarn.patch")],
    )
    go("overlay", ["git", "apply", str(ROOT / "source.patch"), str(ROOT / "yarn.patch")])
    patched = frontend / "yarn.lock"
    demand(sha(patched) == manifest["patched_yarn_lock_sha256"], "patched Yarn lock drift")
    demand(
        all(x not in patched.read_text() for x in ("@hpcc-js/wasm", "d3-graphviz")),
        "forbidden browser dependencies remain in lock",
    )
    if ns.prime_cache:
        cache = ns.yarn_cache.resolve(strict=True)
        demand(not any(cache.iterdir()), "Yarn seed cache must be empty")
        go(
            "seed-verified-cache",
            ["yarn", "install", "--immutable", "--mode=skip-build"],
            frontend,
            True,
            dict(env, YARN_ENABLE_NETWORK="1"),
        )
        demand(sha(patched) == manifest["patched_yarn_lock_sha256"], "lock changed in cache seed")
        packages = sorted(cache.glob("*.zip"))
        demand(
            packages
            and all(p.is_file() and not p.is_symlink() for p in packages)
            and set(cache.iterdir()) - set(packages) <= {cache / ".gitignore"},
            "unexpected Yarn seed cache members",
        )
        return {
            "scope": "ephemeral package cache seeded without lifecycle scripts",
            "package_archives": len(packages),
            "patched_lock_sha256": sha(patched),
        }
    go(
        "immutable-install",
        ["yarn", "install", "--immutable", "--immutable-cache", "--mode=skip-build"],
        frontend,
    )
    go(
        "js-proto",
        ["yarn", "workspace", "@streamlit/protobuf", "run", "generate-protobuf"],
        frontend,
    )
    go(
        "renderer-tests",
        [
            "yarn",
            "workspace",
            "@streamlit/lib",
            "exec",
            "vitest",
            "run",
            "src/components/core/Block/ElementNodeRenderer.test.tsx",
        ],
        frontend,
        True,
    )
    workspaces = (
        "streamlit-component-lib",
        "@streamlit/component-v2-lib",
        "@streamlit/utils",
        "@streamlit/connection",
        "@streamlit/app",
    )
    for i, project in enumerate(workspaces):
        go(f"vite-{i}", ["yarn", "workspace", project, "exec", "vite", "build"], frontend, True)
    incoming = frontend / "app/build"
    vite_manifest = incoming / ".vite/manifest.json"
    demand(not (frontend / "lib/dist").exists(), "unexpected fallback from a stale library output")
    demand(vite_manifest.is_file(), "no fresh compiled frontend manifest")
    # Compare artifact graph before packaging; the independent verifier checks all links and bytes.
    if sha(vite_manifest) != manifest["wheel"]["frontend_manifest_sha256"]:
        observed = sha(vite_manifest)
        raise ValueError(f"fresh app asset graph differs from locked wheel ({observed})")

    native = work / "native"
    with zipfile.ZipFile(ns.inputs / "protoc.zip") as z:
        protoc = native / "protoc"
        protoc.write_bytes(z.read("bin/protoc"))
        protoc.chmod(0o700)
        for name in z.namelist():
            p = PurePosixPath(name)
            if p.is_relative_to("include/google/protobuf") and p.suffix == ".proto":
                demand(".." not in p.parts, "unsafe proto include")
                out = native / p
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(z.read(name))
    for nm in ("rsync", "libpopt0"):
        go(f"extract-{nm}", ["dpkg-deb", "-x", str(ns.inputs / (nm + ".deb")), str(native)])
    owned = src / "lib"
    assets = owned / "streamlit/static"
    assets.mkdir(exist_ok=False)
    power = dict(env, LD_LIBRARY_PATH=str(native / "usr/lib/x86_64-linux-gnu"))
    go(
        "copy-fresh-static",
        [
            str(native / "usr/bin/rsync"),
            "-a",
            "--exclude=reports",
            str(incoming) + "/",
            str(assets) + "/",
        ],
        variables=power,
    )
    (assets / ".vite/manifest.json").rename(assets / "manifest.json")
    (assets / ".vite").rmdir()
    for nm in ("README.md", "LICENSE", "NOTICES"):
        shutil.copyfile(src / nm, owned / nm)
    shutil.copyfile(ROOT / "GATEWAY-MODIFICATIONS", owned / "GATEWAY-MODIFICATIONS")
    pyproject = owned / "pyproject.toml"
    contents = pyproject.read_text()
    original = 'version = "1.66.1"'
    license_tag = 'license = "Apache-2.0"'
    demand(contents.count(original) == contents.count(license_tag) == 1, "upstream metadata drift")
    contents = contents.replace(original, 'version = "' + manifest["wheel"]["version"] + '"', 1)
    contents = contents.replace(
        license_tag,
        license_tag + '\nlicense-files = ["LICENSE", "NOTICES", "GATEWAY-MODIFICATIONS"]',
        1,
    )
    pyproject.write_text(contents)
    go("python-env", [uv, "--offline", "venv", "--python", str(executables["python"]), str(pyvenv)])
    wheels = [
        str(ns.inputs / n) for n in sorted(manifest["wheels_native_inputs"]) if n.endswith(".whl")
    ]
    go(
        "python-build-tools",
        [
            uv,
            "--offline",
            "pip",
            "install",
            "--no-index",
            "--no-deps",
            "--python",
            str(pyvenv / "bin/python"),
            *wheels,
        ],
    )
    proto = src / "proto"
    command = [
        str(protoc),
        "--proto_path=" + str(proto),
        "--proto_path=" + str(native / "include"),
        "--python_out=" + str(owned),
        "--mypy_out=" + str(owned),
        *map(str, sorted(proto.glob("streamlit/proto/*.proto"))),
    ]
    go("python-proto", command, variables=dict(env, PATH=f"{pyvenv}/bin:{env['PATH']}"))
    # Package inputs are public program/data files (not secrets). The surrounding
    # builder tree remains 0700, but root installs in the image must leave module
    # and static files readable to the unprivileged runtime.
    for path in sorted(owned.rglob("*")):
        demand(not path.is_symlink(), "unexpected symbolic link in package inputs")
        if path.is_dir():
            path.chmod(0o755)
        else:
            demand(path.is_file(), "unexpected package input type")
            path.chmod(0o644)
    go(
        "python-wheel",
        [
            str(pyvenv / "bin/python"),
            "-c",
            "import os,sys; os.umask(0o022); import setuptools.build_meta as b; print(b.build_wheel(sys.argv[1]))",
            str(work / "dist"),
        ],
        owned,
        True,
    )
    wheel = work / "dist" / manifest["wheel"]["filename"]
    demand(wheel.is_file(), "wheel output missing")
    observed = {
        "expected": manifest["wheel"]["sha256"],
        "actual": sha(wheel),
        "bytes": wheel.stat().st_size,
        "builder_input_manifest_sha256": sha(ROOT / "inputs.json"),
    }
    (work / "candidate-digests.json").write_text(json.dumps(observed, indent=2) + "\n")
    proof = verify(wheel)
    return stage(wheel, ns.stage.absolute()) if ns.stage is not None else proof


def main() -> None:
    ap = argparse.ArgumentParser()
    for name in ("archive", "inputs", "node", "python", "uv", "yarn-js", "yarn-cache", "work"):
        ap.add_argument("--" + name, type=Path, required=True)
    ap.add_argument(
        "--time-budget-seconds", type=int, choices=range(60, 721), default=420, metavar="60..720"
    )
    ap.add_argument("--stage", type=Path)
    ap.add_argument("--prime-cache", action="store_true")
    ns = ap.parse_args()
    try:
        print(json.dumps(build(ns), ensure_ascii=True, indent=2))
    except (OSError, ValueError, RuntimeError, tarfile.TarError, zipfile.BadZipFile) as exc:
        raise SystemExit(f"local verified wheel build failed closed: {exc}") from exc


if __name__ == "__main__":
    main()
