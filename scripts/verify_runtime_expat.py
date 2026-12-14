"""Verify the dynamically loaded Expat in the final AL2023 image."""

import json
import os
import pyexpat
import subprocess
from pathlib import Path

EXPECTED_RPM = "expat-2.11.0-1.amzn2023.0.1.x86_64"
RPM_QUERY_FORMAT = "%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}"


def loaded_expat_path(maps: str) -> Path:
    paths = set()
    for line in maps.splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) != 6 or not fields[5].startswith("/"):
            continue
        path = Path(fields[5])
        if path.name.startswith("libexpat.so"):
            paths.add(path)
    if len(paths) != 1:
        raise RuntimeError("Expected one mapped shared libexpat")
    (path,) = paths
    return path.resolve(strict=True)


def main() -> None:
    if (os.getuid(), os.getgid()) != (10001, 10001):
        raise RuntimeError("Probe must run as the final image user")
    if pyexpat.version_info != (2, 11, 0):
        raise RuntimeError(f"Unexpected runtime Expat release: {pyexpat.EXPAT_VERSION}")

    # Force a successful ordinary parse before inspecting the same process's mappings.
    pyexpat.ParserCreate().Parse("<root/>", True)
    path = loaded_expat_path(Path("/proc/self/maps").read_text())
    rpm = subprocess.check_output(
        ["rpm", "-qf", "--qf", RPM_QUERY_FORMAT, str(path)], text=True
    ).strip()
    if rpm != EXPECTED_RPM:
        raise RuntimeError(f"Unexpected Expat library RPM: {rpm}")
    print(
        json.dumps(
            {
                "rpm": rpm,
                "library": str(path),
                "runtime_version": pyexpat.EXPAT_VERSION,
                "uid": os.getuid(),
                "gid": os.getgid(),
            }
        )
    )


if __name__ == "__main__":
    main()
