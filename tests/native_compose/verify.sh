#!/usr/bin/env bash
set -euo pipefail
umask 077

wheel=$(realpath "$1")
out=$(realpath -m "$2")
sha=$(git rev-parse HEAD)
project="gateway-browser-$(python -c 'import secrets; print(secrets.token_hex(6))')"
work=$(mktemp -d)
headless="$project:headless"
ui=gateway-ci:ui
browser=mcr.microsoft.com/playwright:v1.66.0@sha256:b12142793c89073ba625e38174cb5b5b3229b67ab03748cba8e304acf352029b
compose=(docker compose --project-name "$project" --env-file /dev/null -f "$work/source/docker-compose.yml" -f "$work/override.yml" --profile ui --profile admin)
cleanup() {
  code=$?
  trap - EXIT
  docker rm -f "$project-probe" >/dev/null 2>&1 || :
  if [[ -f "$work/override.yml" ]]; then
    "${compose[@]}" down --remove-orphans >/dev/null || code=1
    [[ -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")" ]] || code=1
    [[ -z "$(docker network ls -q --filter "label=com.docker.compose.project=$project")" ]] || code=1
  fi
  docker image rm "$headless" >/dev/null 2>&1 || :
  if [[ -d "$work" && "$work" != / ]]; then rm -rf -- "$work"; fi
  exit "$code"
}
trap cleanup EXIT

mkdir -m 700 "$work/source" "$work/backend-state" "$work/admin-state"
mkdir -m 755 "$work/browser"
# Only public tracked files go into the build context. Keep their Git read bits
# for the container's non-root user while all synthetic state keeps umask 077.
git -c tar.umask=0022 archive --format=tar "$sha" | (umask 022; tar -xf - -C "$work/source")
test ! -e "$work/source/vendor/gateway-ui"
install -m 644 "$work/source/tests/runtime_mock.py" "$work/model-fixture.py"
docker build --target runtime-headless --build-arg "SOURCE_REVISION=$sha" -t "$headless" "$work/source"
headless_id=$(docker image inspect -f '{{.Id}}' "$headless")
ui_id=$(docker image inspect -f '{{.Id}}' "$ui")
for image in "$headless" "$ui"; do
  test "$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")" = "$sha"
done
docker run --rm --network none --entrypoint python "$headless" \
  -c 'import gateway, importlib.util; assert importlib.util.find_spec("streamlit") is None'

# Microsoft publishes matching pinned browser image + PyPI wheel. No package install hooks.
driver="$work/playwright.whl"
curl --fail --silent --show-error --max-time 120 \
  https://files.pythonhosted.org/packages/ac/30/4b038b65230a3a1775469c45b8329fff12edd1732b31a3af5af4a38ca6ab/playwright-1.66.0-py3-none-manylinux1_x86_64.whl \
  -o "$driver"
echo "1c761e39d5b665e38d99abf939781ea41d4d23a18c161683816c353d9726a143  $driver" | sha256sum -c -
unzip -q "$driver" 'playwright/driver/package/*' -d "$work/browser"
install -m 644 "$work/source/tests/native_compose/probe.cjs" "$work/browser/probe.cjs"
chmod -R a+rX "$work/browser"
docker pull --platform linux/amd64 "$browser"

export GATEWAY_UID="$(id -u)" GATEWAY_GID="$(id -g)"
export GATEWAY_PRIVATE_DIR="$work/backend-state" GATEWAY_ADMIN_UI_DIR="$work/admin-state"
test "$GATEWAY_UID" -ne 0
cat > "$work/override.yml" <<EOF
services:
  backend:
    build: !reset null
    image: $headless
    ports: !reset []
    restart: 'no'
    environment:
      # Avoid accessing a private image home under an arbitrary runner UID.
      HOME: /tmp
  chat-ui:
    build: !reset null
    image: $ui
    ports: !reset []
    cpus: 2
  admin-ui:
    build: !reset null
    image: $ui
    ports: !reset []
    cpus: 2
  model-fixture:
    image: $headless
    entrypoint: [python, /fixture.py]
    user: '10001:10001'
    read_only: true
    cap_drop: [ALL]
    security_opt: ['no-new-privileges:true']
    pids_limit: 32
    mem_limit: 128m
    cpus: 1
    healthcheck:
      test: [CMD, python, -c, "import socket; socket.create_connection(('127.0.0.1', 11434), timeout=2).close()"]
      interval: 1s
      timeout: 2s
      retries: 10
    volumes:
      - type: bind
        source: $work/model-fixture.py
        target: /fixture.py
        read_only: true
        bind:
          create_host_path: false
networks:
  default:
    internal: true
EOF
"${compose[@]}" config --format json | python -c '
import json, re, sys
from decimal import Decimal

def byte_limit(value):
    m = re.fullmatch(r"(\d+)([bkmg]?)", str(value).lower())
    assert m, "Unrecognized Compose memory limit"
    return int(m[1]) * {"": 1, "b": 1, "k": 1024, "m": 1048576, "g": 1073741824}[m[2]]

c = json.load(sys.stdin)
assert set(c["services"]) == {"backend", "chat-ui", "admin-ui", "model-fixture"}
assert set(c["networks"]) == {"default"} and c["networks"]["default"]["internal"]
for name, s in c["services"].items():
    assert s["image"] == (sys.argv[1] if name in {"backend", "model-fixture"} else sys.argv[2])
    assert not s.get("ports") and not s.get("build") and not s.get("privileged")
    assert s.get("restart", "no") == "no" and s["read_only"] and s["cap_drop"] == ["ALL"]
    assert s["security_opt"] == ["no-new-privileges:true"]
    assert 0 < int(s["pids_limit"]) <= 128 and 0 < byte_limit(s["mem_limit"]) <= 1073741824
    assert 0 < Decimal(str(s["cpus"])) <= 2
    assert set(s["networks"]) == {"default"}
    expected = {"backend": sys.argv[3] + "/backend-state", "admin-ui": sys.argv[3] + "/admin-state",
                "model-fixture": sys.argv[3] + "/model-fixture.py"}.get(name)
    mounts = s.get("volumes", [])
    assert len(mounts) == bool(expected)
    assert all(m["read_only"] and m["type"] == "bind" and m["source"] == expected for m in mounts)
' "$headless" "$ui" "$work"

# Read the fixture address only after the safe resolved config has been validated.
"${compose[@]}" up --no-build --pull never --wait --wait-timeout 30 model-fixture >&2
model_id=$("${compose[@]}" ps -q model-fixture)
model_ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$model_id")

# All credentials are random synthetic values; Compose gets only hashes.
fixture() {
  python - "$work" "$wheel" "$model_ip" <<'PY'
import hashlib, ipaddress, json, secrets, sys, zipfile
from pathlib import Path
root = Path(sys.argv[1])
tokens = {role: secrets.token_urlsafe(48) for role in ("inference", "admin")}
hashes = {role + "_hash": hashlib.sha256(value.encode()).hexdigest() for role, value in tokens.items()}
config = dict(hashes, providers=[{
    "id": "offline-ollama", "type": "ollama", "model": "test-model",
    "endpoint": f"http://{ipaddress.IPv4Address(sys.argv[3])}:11434", "allow_private": True,
    "billing": "local", "authorized": True, "policy_group": "test",
}])
(root / "backend-state/settings.json").write_text(json.dumps(config))
(root / "admin-state/settings.json").write_text(json.dumps({"admin_hash": hashes["admin_hash"]}))
with zipfile.ZipFile(sys.argv[2]) as wheel:
    prefix = "streamlit/static/"
    manifest = json.loads(wheel.read(prefix + "manifest.json"))
    modules = {m["file"]: hashlib.sha256(wheel.read(prefix + m["file"])).hexdigest()
               for m in manifest.values() if m.get("isEntry") and m["file"].endswith(".js")}
assert modules
print(json.dumps({"tokens": tokens, "modules": modules}))
PY
}
compose_check() {
  # Exercise settings discovery with the exact effective Compose backend identity
  # before boot; doctor output contains role booleans and no secrets.
  if ! "${compose[@]}" run -T --rm --no-deps --pull never backend doctor </dev/null > "$work/doctor.json"; then
    printf 'Compose backend could not load verified private configuration.\n' >&2
    return 1
  fi
  python -c 'import json,sys; j=json.load(sys.stdin); assert j["inference_ready"] and j["network_calls"] == 0' < "$work/doctor.json"
  if ! "${compose[@]}" up --no-build --pull never --wait --wait-timeout 60 </dev/null >&2; then
    local target
    for target in backend chat-ui admin-ui model-fixture; do
      printf 'Compose service diagnostic for %s:\n' "$target" >&2
      "${compose[@]}" logs --no-color --tail 100 "$target" 2>&1 | python -c '
import sys
log = sys.stdin.read()
signatures = {
    "configured_error": "Gateway command failed",
    "address_in_use": "address already in use",
    "startup_exception": "Application startup failed",
    "missing_module": "ModuleNotFoundError",
    "missing_file": "FileNotFoundError",
    "permission_error": "PermissionError",
    "private_home_path": "/home/gateway",
    "private_settings_path": "/var/lib/gateway",
    "temporary_path": "/tmp",
    "uvicorn_logging": "logging.config",
    "uvicorn_startup": "uvicorn/server.py",
    "gateway_config_loader": "gateway/config.py",
    "inference_route_loader": "gateway/api.py",
    "ssl_context": "ssl.py",
    "bind_permission": "error while attempting to bind",
    "configuration_parse": "ValidationError",
    "startup_completed": "Application startup complete",
    "router_running": "Uvicorn running",
    "readonly_filesystem": "Read-only file system",
    "unknown_cli": "unrecognized arguments",
    "syntax_error": "SyntaxError",
}
print(",".join(k for k, v in signatures.items() if v in log) or "no-known-error")
' >&2
    done
    return 1
  fi
  local service actual image network
  for service in backend chat-ui admin-ui model-fixture; do
    image=$headless_id
    [[ "$service" = *-ui ]] && image=$ui_id
    actual=$("${compose[@]}" ps -q "$service")
    test "$(docker inspect -f '{{.Image}}' "$actual")" = "$image"
    test "$(docker inspect -f '{{len .NetworkSettings.Networks}}' "$actual")" = 1
    test -z "$(docker port "$actual")"
  done
  network=$(docker network ls -q --filter "label=com.docker.compose.project=$project")
  test "$(docker network inspect -f '{{.Internal}}' "$network")" = true
  timeout 100 docker run --rm -i --name "$project-probe" --network "$network" --read-only \
    --cap-drop ALL --security-opt no-new-privileges:true --user pwuser \
    --tmpfs /tmp:rw,size=256m,mode=1777 --env HOME=/tmp \
    --pids-limit 160 --memory 1g --cpus 2 --shm-size 128m \
    --mount "type=bind,src=$work/browser,dst=/fixture,readonly" \
    --entrypoint node "$browser" /fixture/probe.cjs
}
# Fixture writes complete before Compose startup; shell process substitution passes only private stdin.
input=$(fixture)
mkdir -p "$(dirname "$out")"
printf '%s' "$input" | compose_check > "$work/browser-result.json"
python -c '
import json, sys
x=json.load(sys.stdin)
assert x["chat"] and x["admin"] and x["verified_asset_digests"]
x.update(source_commit=sys.argv[1], headless_config=sys.argv[2], ui_config=sys.argv[3], browser_image=sys.argv[4])
print(json.dumps(x, indent=2))
' "$sha" "$headless_id" "$ui_id" "$browser" < "$work/browser-result.json" > "$out"
unset input
