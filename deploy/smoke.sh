#!/usr/bin/env bash
# Checks a running system from the outside: bash deploy/smoke.sh http://localhost:8088
set -euo pipefail
url="${1:?Give the address, for example http://localhost:8088}"
code() { curl -s -o /dev/null -m 10 -w '%{http_code}' "$@"; }
check() { # name, expected status, curl arguments
  local got; got="$(code "${@:3}")"
  if [ "$got" = "$2" ]; then echo "ok    $1"; else echo "FAIL  $1: expected $2, got $got"; failed=1; fi
}
failed=0
check "the app loads"                        200 "$url/"
check "the API is alive"                     200 "$url/health"
check "data needs a sign-in"                 401 "$url/api/v1/conversations"
check "a wrong password is refused"          401 -X POST -H 'Content-Type: application/json' \
  -d '{"tenant_slug":"none","email":"nobody@example.com","password":"wrong-password"}' "$url/api/v1/auth/login"
check "metrics are not public"               404 "$url/metrics"
check "readiness details are not public"     404 "$url/ready"
curl -s -m 10 -D - -o /dev/null "$url/" | grep -qi '^content-security-policy' \
  && echo "ok    security headers" || { echo "FAIL  security headers"; failed=1; }
exit $failed
