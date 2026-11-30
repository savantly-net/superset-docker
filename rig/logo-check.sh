#!/usr/bin/env bash
# The S5.15 check on the rig (NFR-20): the image writes nothing below the superset package at
# runtime, and the brand logo shows in BI.
#
# Usage: rig/logo-check.sh            (KEEP=1 leaves the rig up afterwards)
# Needs Docker, curl and python3. RIG_SKIP_BUILD=1 checks the image already tagged
# franops-bi-rig/superset:local.
#
# 1. An empty rig with compose.logo.yml: APP_ICON points at rig-logo, which serves
#    rig/logo/brand-logo.png.
# 2. The runtime code of the image runs: the init task (/app/franops-init.sh), the start of the
#    web process, and requests to /health, /login/ and the logo route.
# 3. The login page names the logo route in the default and the dark theme. The route answers
#    200 with the bytes of the fixture and an image type.
# 4. scripts/package_manifest.py reads both copies of the superset package in the running
#    container and in a new container of the same image. scripts/compare_manifests.py finds no
#    change.
# 5. The seeded fault: a file written below /app/superset/ in the running container. The
#    compare must fail, or the check cannot see a runtime write.
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE=franops-bi-rig/superset:local
URL="http://127.0.0.1:${RIG_SUPERSET_PORT:-18388}"
FIXTURE=rig/logo/brand-logo.png
logo() { docker compose -f rig/compose.yml -f rig/compose.logo.yml "$@"; }
work="$(mktemp -d)"

cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then logo logs --tail 40 rig-superset >&2 2>&1 || true; fi
  rm -rf "$work"
  if [ "${KEEP:-0}" != "1" ]; then logo down --volumes --remove-orphans >/dev/null 2>&1 || true; fi
  exit "$status"
}
trap cleanup EXIT

pass() { echo "ok   $1"; }
fail() { echo "FAIL: $1" >&2; exit 1; }

# The manifest of the image as built: a new container, no network, nothing of Superset runs.
image_manifest() {
  local workdir
  workdir="$(docker image inspect --format '{{.Config.WorkingDir}}' "$IMAGE")"
  docker run --rm -i --network none --user 0 --workdir / --entrypoint python \
    "$IMAGE" -I - "${workdir:-/}" < scripts/package_manifest.py > "$1"
}
# The manifest of the running rig-superset. Only this script runs as root in the container:
# it imports no superset code, so it writes no bytecode into the package.
running_manifest() {
  local workdir
  workdir="$(docker image inspect --format '{{.Config.WorkingDir}}' "$IMAGE")"
  logo exec -T --user 0 --workdir / rig-superset python -I - "${workdir:-/}" \
    < scripts/package_manifest.py > "$1"
}

echo "== 1. an empty rig with APP_ICON set"
logo down --volumes --remove-orphans >/dev/null 2>&1 || true
if [ "${RIG_SKIP_BUILD:-0}" != "1" ]; then logo build rig-superset; fi
if ! logo up --detach --wait --wait-timeout "${RIG_TIMEOUT:-420}" rig-superset; then
  logo logs --tail 80 rig-init rig-superset >&2 || true
  fail "the rig did not start"
fi

echo "== 2. the runtime code of the image runs"
logo exec -T rig-superset /app/franops-init.sh > "$work/init.log" 2>&1 \
  || { cat "$work/init.log" >&2; fail "franops-init.sh failed"; }
pass "the init task ran in rig-superset"
code="$(curl -s -o /dev/null -w '%{http_code}' "$URL/health")"
[ "$code" = "200" ] || fail "/health answered $code"
pass "/health is 200"

echo "== 3. the brand logo shows in BI"
curl -s -f -o "$work/login.html" "$URL/login/" || fail "/login/ did not answer 200"
route="$(python3 - "$work/login.html" <<'PY'
import html, json, re, sys
page = open(sys.argv[1], encoding="utf-8").read()
match = re.search(r'data-bootstrap="([^"]*)"', page)
if not match:
    sys.exit("the login page has no bootstrap data")
theme = json.loads(html.unescape(match.group(1)))["common"]["theme"]
urls = {mode: (theme.get(mode) or {}).get("token", {}).get("brandLogoUrl") for mode in ("default", "dark")}
if len(set(urls.values())) != 1 or not urls["default"]:
    sys.exit(f"the themes name different logos: {urls}")
print(urls["default"])
PY
)" || fail "cannot read the logo of the login page"
[ "$route" = "/franops/brand-logo" ] || fail "the login page names the logo $route, not /franops/brand-logo"
pass "the login page names $route in the default and the dark theme"
type="$(curl -s -f -o "$work/logo.bin" -w '%{content_type}' "$URL$route")" || fail "$route did not answer 200"
cmp -s "$work/logo.bin" "$FIXTURE" || fail "$route did not send the bytes of $FIXTURE"
[ "$type" = "image/png" ] || fail "$route sent the type $type, not image/png"
pass "$route answers 200 with the fixture logo (image/png), with no login"
curl -s -f -o /dev/null -D "$work/logo.headers" "$URL$route" || fail "$route did not answer 200"
grep -qi '^x-content-type-options: *nosniff' "$work/logo.headers" || fail "$route sent no nosniff header"
grep -qi '^content-security-policy:' "$work/logo.headers" || fail "$route sent no CSP"
if grep -i '^content-security-policy:' "$work/logo.headers" | grep -qi "script-src[^;]*'unsafe-inline'"; then
  fail "the CSP of $route allows an inline script"
fi
pass "$route sends nosniff, and a CSP that blocks an inline script"

echo "== 4. the superset package is unchanged after the start"
image_manifest "$work/image.json" || fail "cannot read the package manifest of $IMAGE"
running_manifest "$work/running.json" || fail "cannot read the package manifest of rig-superset"
python3 scripts/compare_manifests.py "$work/image.json" "$work/running.json" \
  "$IMAGE (as built)" "rig-superset (after the start)" \
  || fail "the running container changed the superset package"
pass "no write below the superset package at runtime"

echo "== 5. the seeded fault: a runtime write below /app/superset/"
logo exec -T --user 0 rig-superset sh -c 'echo fault > /app/superset/static/assets/images/rig-fault.png'
running_manifest "$work/fault.json" || fail "cannot read the package manifest after the fault"
set +e
python3 scripts/compare_manifests.py "$work/image.json" "$work/fault.json" \
  "$IMAGE (as built)" "rig-superset (seeded fault)" > "$work/fault.log"
fault_status=$?
set -e
[ "$fault_status" -eq 1 ] || { cat "$work/fault.log" >&2; fail "the compare did not fail on the seeded write (exit $fault_status)"; }
grep -q "added    static/assets/images/rig-fault.png" "$work/fault.log" \
  || { cat "$work/fault.log" >&2; fail "the compare did not name the seeded file"; }
pass "the compare fails on the seeded write and names the file"

echo "logo-check: OK"
