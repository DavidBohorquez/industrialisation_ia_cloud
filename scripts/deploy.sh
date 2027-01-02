#!/usr/bin/env bash
# Blue/green deployment of docker-compose.prod.yml (ADR-0017).
#
#   scripts/deploy.sh deploy <APP_VERSION> <MODEL_VERSION>
#   scripts/deploy.sh rollback        deploy the previous pair of versions, with the same checks
#   scripts/deploy.sh status
#
#   start the idle colour ─> check it directly ─> switch nginx ─> check through nginx ─> stop the old
#            └─ failure: stop it, the live colour never stopped serving ─┘ failure: switch back first
#
# Exit code 0 only if the requested versions are live. Needs docker compose 2.24+ and curl.
# Settings: ENV_FILE (default .env.prod); API_IMAGE and COMPOSE_PROJECT_NAME, read by compose.
# State, in deploy/state/ (git-ignored, on the host's disk, so it survives any restart):
#   live.conf      the colour nginx sends the traffic to
#   versions.env   the versions of each colour, and the previous live ones (for rollback)
set -euo pipefail
cd "$(dirname "$0")/.."

ENV_FILE=${ENV_FILE:-.env.prod}
STATE=deploy/state
VERSIONS=$STATE/versions.env
LIVE=$STATE/live.conf

START_TIMEOUT=60 # seconds for the new colour to become healthy
DRAIN_TIMEOUT=35 # seconds for requests in progress to end (proxy_read_timeout is 30)

# These come from versions.env only: a variable left in the shell would win over the file.
unset BLUE_APP_VERSION BLUE_MODEL_VERSION GREEN_APP_VERSION GREEN_MODEL_VERSION

log() { printf '%s deploy: %s\n' "$(date +%H:%M:%S)" "$*" >&2; }
die() { log "ERROR: $*"; exit 1; }
usage() { sed -n '2,6s/^# \{0,1\}//p' "$0" >&2; exit 2; }

compose() {
    docker compose -f docker-compose.prod.yml --env-file "$ENV_FILE" --env-file "$VERSIONS" "$@"
}

live_colour() { # blue, green, or nothing before the first deployment
    [ ! -f "$LIVE" ] || sed -n 's/^set \$live_colour \([a-z]*\);$/\1/p' "$LIVE"
}

version_of() { sed -n "s/^$1=//p" "$VERSIONS"; } # version_of BLUE_APP_VERSION

upper() { printf '%s' "$1" | tr '[:lower:]' '[:upper:]'; }

write_versions() { # colour, its versions, then the previous live versions
    local other key
    if [ "$1" = blue ]; then other=GREEN; else other=BLUE; fi
    key=$(upper "$1")
    {
        echo "${key}_APP_VERSION=$2"
        echo "${key}_MODEL_VERSION=$3"
        echo "${other}_APP_VERSION=$(version_of "${other}_APP_VERSION")"
        echo "${other}_MODEL_VERSION=$(version_of "${other}_MODEL_VERSION")"
        echo "PREVIOUS_APP_VERSION=$4"
        echo "PREVIOUS_MODEL_VERSION=$5"
    } >"$VERSIONS.new"
    mv "$VERSIONS.new" "$VERSIONS"
}

# mv replaces the file in one step: nginx never reads half of it. A graceful reload lets the old
# nginx workers finish their requests while new ones take the new connections.
switch_to() {
    echo "set \$live_colour $1;" >"$LIVE.new"
    chmod 644 "$LIVE.new" # nginx runs as another user
    mv "$LIVE.new" "$LIVE"
    compose exec -T proxy nginx -t -q </dev/null && compose exec -T proxy nginx -s reload </dev/null
}

# Inside the new container, before it gets any traffic. /health is not enough: it answers 200
# without a model. The keys are read from the container's environment, never shown.
check_directly() { # colour, model version
    compose exec -T "api-$1" python - "$2" <<'PY'
import json, os, sys, urllib.error, urllib.request

from livraison_express.api.schemas import EXAMPLE_ORDER


def call(path, body=None, key=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["X-API-Key"] = key
    data = json.dumps(body).encode() if body else None
    request = urllib.request.Request("http://127.0.0.1:8000" + path, data, headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, None


status, body = call("/health/ready")
if status != 200 or body["model_version"] != sys.argv[1]:
    sys.exit(f"not ready with model {sys.argv[1]}: HTTP {status} {body or ''}")
status, _ = call("/v1/predictions", EXAMPLE_ORDER)
if status != 401:
    sys.exit(f"a prediction without API key got HTTP {status}, expected 401 (image older than API_KEYS?)")
status, _ = call("/v1/predictions", EXAMPLE_ORDER, os.environ["API_KEYS"].strip(", ").split(",")[0].strip())
if status != 200:
    sys.exit(f"a prediction with an API key got HTTP {status}, expected 200")
PY
}

# From the host, as a client: five answers in a row from the right colour and model.
check_through_proxy() { # colour, model version
    local url answer tries=0 in_a_row=0
    url="http://$(compose port proxy 8080)/health/ready" || return 1
    while [ "$tries" -lt 40 ]; do
        tries=$((tries + 1))
        answer=$(curl -sS -i --max-time 5 "$url" 2>&1 | tr -d '\r') || true
        if printf '%s' "$answer" | grep -q '^HTTP/1.1 200 ' \
            && printf '%s' "$answer" | grep -qix "x-live-colour: $1" \
            && printf '%s' "$answer" | grep -qF "\"model_version\":\"$2\""; then
            in_a_row=$((in_a_row + 1))
            [ "$in_a_row" -lt 5 ] || return 0
        else
            in_a_row=0
        fi
        sleep 0.25
    done
    log "last answer through the proxy: $answer"
    return 1
}

# Old nginx workers exit once their last request is answered.
wait_for_old_workers() {
    local end=$((SECONDS + DRAIN_TIMEOUT))
    while compose exec -T proxy ps </dev/null | grep -q 'worker process is shutting down'; do
        [ "$SECONDS" -lt "$end" ] || { log "requests still running after ${DRAIN_TIMEOUT}s"; return 0; }
        sleep 1
    done
}

# Runs on every exit, Ctrl-C included, and undoes what is not finished.
STAGE=idle NEW='' OLD=''
clean_up() {
    local code=$?
    trap - EXIT
    set +e
    if [ "$STAGE" = switched ]; then
        mv "$VERSIONS.bak" "$VERSIONS"
        if [ -n "$OLD" ]; then
            log "switching back to $OLD"
            if switch_to "$OLD" && check_through_proxy "$OLD" "$OLD_MODEL"; then
                wait_for_old_workers
            else
                log "ERROR: $OLD does not answer through the proxy, check it now"
            fi
        else
            rm -f "$LIVE"
        fi
    fi
    if [ "$STAGE" = started ] || [ "$STAGE" = switched ]; then
        [ "$STAGE" = switched ] || mv "$VERSIONS.bak" "$VERSIONS"
        log "stopping $NEW, which never became live; last lines of its log:"
        compose logs --no-log-prefix --tail 10 "api-$NEW" >&2
        compose stop "api-$NEW" >/dev/null 2>&1
        log "live: ${OLD:-nothing}"
    fi
    rm -f "$VERSIONS.bak"
    rmdir "$STATE/lock"
    exit "$code"
}

deploy() { # application version, model version
    local previous_app previous_model
    OLD=$(live_colour)
    if [ "$OLD" = blue ]; then NEW=green; else NEW=blue; fi
    OLD_APP='' OLD_MODEL=''
    if [ -n "$OLD" ]; then
        OLD_APP=$(version_of "$(upper "$OLD")_APP_VERSION")
        OLD_MODEL=$(version_of "$(upper "$OLD")_MODEL_VERSION")
    fi
    previous_app=$OLD_APP previous_model=$OLD_MODEL
    if [ "$1 $2" = "$OLD_APP $OLD_MODEL" ]; then
        # Same versions again (new API keys, new threshold): the rollback target stays.
        previous_app=$(version_of PREVIOUS_APP_VERSION)
        previous_model=$(version_of PREVIOUS_MODEL_VERSION)
    fi

    log "live: ${OLD:-nothing} (app ${OLD_APP:--}, model ${OLD_MODEL:--}); starting $NEW (app $1, model $2)"
    cp "$VERSIONS" "$VERSIONS.bak"
    STAGE=started
    write_versions "$NEW" "$1" "$2" "$previous_app" "$previous_model"
    compose up -d --no-deps --force-recreate --wait --wait-timeout "$START_TIMEOUT" "api-$NEW" \
        || die "$NEW did not become healthy"
    check_directly "$NEW" "$2" || die "$NEW failed its checks"

    compose up -d --no-deps --wait --wait-timeout "$START_TIMEOUT" proxy || die "the proxy does not start"
    log "$NEW is ready, switching the traffic"
    STAGE=switched
    switch_to "$NEW" || die "nginx refused the new configuration"
    check_through_proxy "$NEW" "$2" || die "$NEW does not answer through the proxy"
    STAGE=live

    if [ -n "$OLD" ]; then
        wait_for_old_workers
        compose stop "api-$OLD" >/dev/null 2>&1 || log "WARNING: could not stop $OLD"
    fi
    log "live: $NEW (app $1, model $2)"
}

case "${1:-}" in
    deploy) [ $# -eq 3 ] || usage ;;
    rollback | status) [ $# -eq 1 ] || usage ;;
    *) usage ;;
esac
[ -f "$ENV_FILE" ] || die "$ENV_FILE not found (copy .env.prod.example)"
mkdir -p "$STATE"
touch "$VERSIONS"

if [ "$1" = status ]; then
    echo "live: $(live_colour)"
    cat "$VERSIONS"
    compose ps --all
    exit 0
fi

# mkdir either creates the folder or fails: one deployment at a time (macOS has no flock).
mkdir "$STATE/lock" 2>/dev/null || die "another deployment is running (if not, delete $STATE/lock)"
trap clean_up EXIT
trap 'exit 130' INT TERM HUP

if [ "$1" = rollback ]; then
    app=$(version_of PREVIOUS_APP_VERSION) model=$(version_of PREVIOUS_MODEL_VERSION)
    [ -n "$app" ] && [ -n "$model" ] || die "no previous deployment to go back to"
else
    app=$2 model=$3
    # They are written into an env file: nothing else than a version may get in.
    [[ $app =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*$ ]] || die "invalid APP_VERSION: $app"
    [[ $model =~ ^[A-Za-z0-9_][A-Za-z0-9_.+-]*$ ]] || die "invalid MODEL_VERSION: $model"
fi
deploy "$app" "$model"
