#!/usr/bin/env bash
# Test one platform image of a Pond build: it is that platform, GET /version answers
# pond <version> protocol 5, GET /health reports the database up, and no layer holds a
# file that must not ship.
#
#   scripts/test-image.sh <local image> <amd64|arm64> <version>
#
# Runs the image with no network and a placeholder Telegram token (the HTTP API
# answers while Telegram polling fails; the token never leaves the container), then
# removes the container and the saved archive.
set -euo pipefail

img="$1" arch="$2" version="$3"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

got="$(docker image inspect "$img" --format '{{.Os}}/{{.Architecture}}')"
[[ "$got" == "linux/$arch" ]] || { echo "test-image: $img is $got, not linux/$arch" >&2; exit 1; }

name="pondreltest-$arch-$$-$RANDOM"
tmp="$(mktemp -d)"
cleanup() { docker rm -f "$name" >/dev/null 2>&1 || true; rm -rf "$tmp"; }
trap cleanup EXIT

# No --rm: a container that stops at start keeps its log for the message below, and the
# EXIT trap removes it either way.
docker run -d --name "$name" --platform "linux/$arch" --network none \
  -e TELEGRAM_BOT_TOKEN=0:release-check -e MAILBOX_OWNER_ID=1 "$img" >/dev/null

# Wait for HTTP before minting the single-use test invite. The probe runs inside
# this disposable container and prints only the authenticated version response.
serving=""
for _ in $(seq 1 60); do
  [[ "$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null)" == true ]] || break
  if docker exec "$name" python3 -c 'import socket; socket.create_connection(("127.0.0.1",8790),1).close()' 2>/dev/null; then
    serving=1; break
  fi
  sleep 2
done
if [[ -z "$serving" ]]; then
  echo "test-image: linux/$arch container stopped or never served HTTP; its log:" >&2
  { docker logs "$name" 2>&1 | tail -n 40 >&2; } || true
  exit 1
fi
body="$(docker exec -i -e MAILBOX_PUBLIC_ORIGIN=https://pond.example "$name" python3 - <<'PYTHON'
import hashlib
import json
import secrets
import subprocess
import sys
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

base = "http://127.0.0.1:8790"
link = subprocess.check_output([sys.executable, "-m", "mailbox.admin", "admission", "invite", "--first"], text=True)
key = secrets.token_urlsafe(32)
claim = {"invite": urlsplit(link.strip()).fragment, "kind": "device", "label": "Release check",
         "keyHash": hashlib.sha256(key.encode()).hexdigest()}
with urlopen(Request(base + "/admission/claim", data=json.dumps(claim).encode(),
                     headers={"Content-Type": "application/json"}), timeout=5) as response:
    assert response.status == 201
with urlopen(Request(base + "/version", headers={"Authorization": "Bearer " + key}), timeout=5) as response:
    print(response.read().decode())
PYTHON
)"
echo "test-image: linux/$arch /version: ${body:-<no answer>}"
jq -e --arg v "$version" '.service == "pond" and .version == $v and .protocol == 5' <<<"$body" >/dev/null \
  || { echo "test-image: linux/$arch /version is not pond $version protocol 5" >&2; { docker logs "$name" 2>&1 | tail -n 20 >&2; } || true; exit 1; }

# /health: with no network Telegram never answers, so it is 503 with telegram_ok false; the
# rest of the report must still be there, with the database up.
health="$(docker exec "$name" python3 -c '
import urllib.request, urllib.error
try:
    print(urllib.request.urlopen("http://127.0.0.1:8790/health", timeout=5).read().decode())
except urllib.error.HTTPError as err:
    print(err.read().decode())
' 2>/dev/null || true)"
echo "test-image: linux/$arch /health: ${health:-<no answer>}"
jq -e '.db_ok == true and (.telegram_ok | type) == "boolean" and has("ok")' <<<"$health" >/dev/null \
  || { echo "test-image: linux/$arch /health is not a health report with db_ok true" >&2; exit 1; }

# Gate the published management feature on a real default startup of this image.
docker run --rm -i --platform "linux/$arch" --network none "$img" python3 - "$version" < "$here/test-managed-image.py"

docker save "$img" -o "$tmp/image.tar"
python3 "$here/check-image-files.py" "$tmp/image.tar" --dockerfile "$here/../mailbox/Dockerfile"
