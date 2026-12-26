#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

fail() { echo "$*" >&2; exit 1; }
[[ $EUID == 0 ]] || fail "Run with sudo on the deployment VM."
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
state=/etc/tomato
env_file=$state/production.env
current=$state/current-release
backup_dir=/var/backups/tomato
action=${1:-}
tag=${2:-}
usage="Usage: release.sh {init-env|deploy|rollback|refresh-gateway|backup|status|verify} [TAG]"
[[ -n $action ]] || fail "$usage"

install -d -m 0700 "$state"
exec 9>/run/lock/tomato-release.lock
flock 9
temp=
deployment_stage=
migration_started=false
previous_tag=
application_services=(edge refund-agent eval-worker trace-worker gateway control)
mcp_mode=disabled
legacy_mcp=
trap 'on_exit "$?"' EXIT

on_exit() {
    local status=$1
    trap - EXIT
    if [[ -n $temp ]]; then
        rm -f -- "$temp" || echo "Could not remove an incomplete root-only file." >&2
    fi
    if ((status != 0)) && [[ -n $deployment_stage ]]; then
        if $migration_started; then
            echo "Deployment failed during $deployment_stage after migration began." >&2
        else
            echo "Deployment failed during $deployment_stage before migrations." >&2
        fi
        recover_application || true
    fi
    exit "$status"
}

if [[ $action == init-env ]]; then
    if [[ ! -e $env_file ]]; then
        temp=$(mktemp "$state/.production.XXXXXX")
        while IFS= read -r line; do
            if [[ $line == *=@GENERATED@ ]]; then
                generated=$(openssl rand -hex 32)
                printf '%s=%s\n' "${line%%=*}" "$generated"
            else
                printf '%s\n' "$line"
            fi
        done <"$root/deploy/.env.production.example" >"$temp"
        mv -- "$temp" "$env_file"
    fi
    [[ $(stat -c '%u:%a' "$env_file") == 0:600 ]] ||
        fail "The production environment must be owned by root with mode 0600."
    printf 'Production environment is ready at %s\n' "$env_file"
    exit 0
fi

[[ -f $env_file && $(stat -c '%u:%a' "$env_file") == 0:600 ]] ||
    fail "Run release.sh init-env to create a root-only environment file."
for secret in POSTGRES_PASSWORD API_KEY_PEPPER ADMIN_TOKEN EVALUATION_TOKEN \
    REFUND_ASHA_TOKEN REFUND_KABIR_TOKEN; do
    grep -Eq "^${secret}=[0-9a-f]{64}$" "$env_file" ||
        fail "Missing generated production secret: $secret"
done
grep -Eq '^REFUND_TEAM_API_KEY=(tmt_[0-9a-f]{12}\.[A-Za-z0-9_-]{43})?$' "$env_file" ||
    fail "Set a valid REFUND_TEAM_API_KEY or leave its template entry empty for bootstrap."
if [[ $action == deploy ]] && grep -q '^COPILOT_TEAM_API_KEY=' "$env_file"; then
    [[ $(grep -c '^COPILOT_TEAM_API_KEY=' "$env_file") == 1 ]] &&
        grep -Eq '^COPILOT_TEAM_API_KEY=(tmt_[0-9a-f]{12}\.[A-Za-z0-9_-]{43})?$' "$env_file" ||
        fail "Use one COPILOT_TEAM_API_KEY entry with a valid key or leave its value empty."
fi
tag_pattern='^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}$'
if [[ -f $current ]]; then
    read -r previous_tag <"$current" && [[ $previous_tag =~ $tag_pattern ]] ||
        fail "The last successful release marker is invalid. Check it before continuing."
fi
tag=${tag:-$previous_tag}
if [[ $action == verify && -z $tag ]]; then
    fail "There is no recorded release to verify. Complete the first deployment."
fi
[[ $tag =~ $tag_pattern ]] || fail "Supply a valid immutable release tag."

backend=tomato-platform:$tag
edge=tomato-edge:$tag
docker_local() { docker --host unix:///var/run/docker.sock "$@"; }
compose() {
    env -i PATH="$PATH" TOMATO_BACKEND_IMAGE="$backend" TOMATO_EDGE_IMAGE="$edge" \
        TOMATO_EDGE_PORT=8088 TOMATO_CONTAINER_REDIS_URL=redis://redis:6379/0 \
        TOMATO_CONTAINER_EVALUATION_GATEWAY_URL=http://gateway:8000 \
        docker --host unix:///var/run/docker.sock compose \
        --project-directory "$root" -p tomato-production --env-file "$env_file" \
        -f "$root/compose.yaml" -f "$root/deploy/compose.release.yaml" --profile mcp "$@"
}
compose config --quiet 2>/dev/null || fail "Invalid production environment or Compose configuration."

check_gateway_settings() {
    compose run --rm --no-deps --pull never -T gateway python - \
        <"$root/deploy/check_gateway_settings.py"
}

check_schema() {
    compose run --rm --no-deps --pull never -T migrate alembic current --check-heads \
        >/dev/null 2>&1 || return "$?"
    if $migration_started; then
        # A failed upgrade can leave schema changes even if the recorded head matches.
        compose run --rm --no-deps --pull never -T migrate alembic check >/dev/null 2>&1
    fi
}

# Only discover the exact legacy operations service. Retain it (and its image)
# for rollback across the first consolidated release; never delete its volumes.
find_legacy_mcp() {
    local found
    found=$(docker_local ps -a --filter label=com.docker.compose.project=tomato-operations \
        --filter label=com.docker.compose.service=platform-mcp --format '{{.ID}}') || return
    [[ $found != *$'\n'* ]] || fail "Multiple legacy MCP containers found; resolve manually."
    legacy_mcp=$found
}

select_mcp_mode() {
    local status
    mcp_mode=disabled
    if ! grep -Eq '^MCP_HOST=.+$' "$env_file"; then
        # A fresh infrastructure-only deployment may intentionally omit MCP.
        # Do not silently disable an explicitly configured judge demo.
        if grep -Eq '^ADMIN_DEMO_TEAM_ID=.+$|^ADMIN_DEMO_TEAM_IDS=.+$' "$env_file" &&
            ! grep -Eq "^ADMIN_DEMO_TEAM_IDS=('?\[\]'?)$" "$env_file"; then
            fail "Configure MCP_HOST and MCP_TOKEN before enabling demo teams."
        fi
        return 0
    fi
    grep -Eq '^MCP_TOKEN=[0-9a-f]{64}$' "$env_file" ||
        fail "Configure a separate 32-byte hex MCP_TOKEN."
    if docker_local run --rm --network none --entrypoint /bin/sh "$backend" \
        -c 'test -f /app/tomato/platform_mcp/server.py'; then
        mcp_mode=managed
    else
        status=$?
        [[ $status == 1 && -n $legacy_mcp ]] || {
            echo "MCP is configured but the requested image has no managed MCP service or retained legacy container." >&2
            return 1
        }
        mcp_mode=legacy
    fi
}

check_mcp_settings() {
    [[ $mcp_mode != managed ]] || compose run --rm --no-deps --pull never -T platform-mcp \
        python -c 'from tomato.platform_mcp.server import create_app; create_app()' \
        >/dev/null 2>&1
}

stop_application() {
    compose stop -t 110 platform-mcp "${application_services[@]}" || return
    if [[ -n $legacy_mcp ]]; then
        docker_local stop -t 110 "$legacy_mcp" >/dev/null || return
    fi
}

backup_database() {
    local archive label=${1:-}
    install -d -m 0700 "$backup_dir"
    temp=$(mktemp "$backup_dir/.pg.XXXXXX")
    compose exec -T db pg_dump -U tomato -d tomato -Fc --no-owner --no-privileges >"$temp"
    compose exec -T db pg_restore --list <"$temp" >/dev/null
    if [[ $label == post-bootstrap ]]; then
        # Read the full archive without connecting pg_restore to a database.
        compose exec -T db pg_restore --exit-on-error --file=/dev/null <"$temp"
    fi
    archive="$backup_dir/tomato-${label:+$label-}$(date -u +%Y%m%dT%H%M%SZ)-${temp##*.}.dump"
    mv -- "$temp" "$archive"
    temp=
    printf 'PostgreSQL archive written to %s\n' "$archive"
}

verify_application() {
    local service liveness
    if ! liveness=$(curl --noproxy '*' --fail --silent --max-time 10 \
        http://127.0.0.1:8088/healthz) || [[ $liveness != ok ]]; then
        echo "Loopback edge liveness check failed." >&2
        return 1
    fi
    # The full release includes the refund service even when public demo sessions are disabled.
    for service in gateway control refund-agent; do
        compose exec -T "$service" python -c '
from http.client import HTTPConnection

connection = HTTPConnection("127.0.0.1", 8000, timeout=6)
try:
    connection.request("GET", "/readyz")
    raise SystemExit(connection.getresponse().status != 200)
finally:
    connection.close()
' >/dev/null 2>&1 || {
                echo "Application readiness failed for $service." >&2
                return 1
            }
    done
    if [[ $mcp_mode == managed ]]; then
        compose exec -T platform-mcp python -S -c '
from http.client import HTTPConnection
c = HTTPConnection("127.0.0.1", 8090, timeout=6)
try:
    c.request("GET", "/healthz")
    raise SystemExit(c.getresponse().status != 200)
finally:
    c.close()
' >/dev/null 2>&1 || {
            echo "Application readiness failed for platform-mcp." >&2
            return 1
        }
    elif [[ $mcp_mode == legacy ]]; then
        # Legacy image predates /healthz. Its unauthenticated MCP boundary is 401.
        local code
        code=$(curl --noproxy '*' --silent --max-time 10 --output /dev/null \
            --write-out '%{http_code}' --request POST http://127.0.0.1:8090/mcp) || return
        [[ $code == 401 ]] || return 1
    fi
}

start_application() {
    local services=("${application_services[@]}")
    if [[ $mcp_mode == managed ]]; then
        if [[ -n $legacy_mcp ]]; then
            docker_local stop -t 110 "$legacy_mcp" >/dev/null || return
        fi
        services+=(platform-mcp)
    else
        # Never start the new command in an old backend image.
        compose stop -t 110 platform-mcp || return
    fi
    if [[ $mcp_mode == legacy ]]; then
        docker_local start "$legacy_mcp" >/dev/null || return
    fi
    compose up -d --no-build --pull never --wait --wait-timeout 240 "$@" "${services[@]}" ||
        return "$?"
    verify_application
}

record_release() {
    temp=$(mktemp "$state/.release.XXXXXX")
    printf '%s\n' "$tag" >"$temp"
    mv -- "$temp" "$current"
    temp=
    deployment_stage=
    printf 'Release %s passed application readiness.\n' "$tag" || true
}

recover_application() {
    if [[ -z $previous_tag ]]; then
        echo "There is no successful release to recover." >&2
    else
        backend=tomato-platform:$previous_tag
        edge=tomato-edge:$previous_tag
        if ! docker_local image inspect "$backend" "$edge" >/dev/null 2>&1; then
            echo "Previous release $previous_tag is missing local images." >&2
        elif ! check_schema; then
            echo "Database compatibility with $previous_tag could not be verified." >&2
        elif ! check_gateway_settings; then
            echo "Production gateway settings could not be verified for $previous_tag." >&2
        elif select_mcp_mode && check_mcp_settings && start_application --no-deps; then
            echo "Recovered previous release $previous_tag. The deployment still failed." >&2
            return 0
        else
            echo "Previous release $previous_tag failed to start or pass readiness." >&2
        fi
    fi

    stop_application >/dev/null 2>&1 ||
        echo "Could not stop all application services. Check release status before reopening ingress." >&2
    if $migration_started; then
        echo "Check the current Alembic revision before choosing a forward fix or a manual restore." >&2
    else
        echo "Check storage readiness and retained images before retrying a compatible release." >&2
    fi
    printf "Run 'sudo bash deploy/release.sh status %s' and follow the deployment runbook.\n" "$tag" >&2
    echo "Any PostgreSQL restore or downgrade requires a separate operator action." >&2
}

case $action in
    deploy|rollback|verify|refresh-gateway) find_legacy_mcp ;;
esac

case $action in
    deploy)
        if ! docker_local image inspect "$backend" >/dev/null 2>&1; then
            compose build gateway
        fi
        if ! docker_local image inspect "$edge" >/dev/null 2>&1; then
            compose build edge
        fi
        check_gateway_settings
        select_mcp_mode
        check_mcp_settings || fail "MCP settings preflight failed."
        compose run --rm --no-deps -T control python -c \
            'from tomato.control.app import ControlSettings; ControlSettings()' \
            >/dev/null 2>&1 || fail "Control-plane settings preflight failed."
        compose up -d --wait --wait-timeout 120 db redis
        deployment_stage="application stop"
        stop_application
        deployment_stage="pre-migration backup"
        backup_database
        deployment_stage="migration"
        migration_started=true
        compose run --rm --no-deps -T migrate
        deployment_stage="private control-plane startup and refund bootstrap"
        compose up -d --no-build --pull never --wait --wait-timeout 120 control
        if grep -qx 'REFUND_TEAM_API_KEY=' "$env_file"; then
            refund_key=$(compose exec -T control python - "${3:-25}" "${4:-100000}" "${5:-12}" \
                <"$root/deploy/provision-refund.py")
            [[ $refund_key =~ ^tmt_[0-9a-f]{12}\.[A-Za-z0-9_-]{43}$ ]] ||
                fail "Private refund bootstrap did not return a valid team key."
            temp=$(mktemp "$state/.production.XXXXXX")
            awk '$0 !~ /^REFUND_TEAM_API_KEY=/' "$env_file" >"$temp"
            printf 'REFUND_TEAM_API_KEY=%s\n' "$refund_key" >>"$temp"
            unset refund_key
            mv -- "$temp" "$env_file"
            temp=
        fi
        deployment_stage="private Copilot bootstrap"
        if ! grep -q '^COPILOT_TEAM_API_KEY=.' "$env_file"; then
            copilot_key=$(compose exec -T control python - 20 100000 30 copilot \
                <"$root/deploy/provision-refund.py")
            [[ $copilot_key =~ ^tmt_[0-9a-f]{12}\.[A-Za-z0-9_-]{43}$ ]] ||
                fail "Private Copilot bootstrap did not return a valid team key."
            temp=$(mktemp "$state/.production.XXXXXX")
            awk '$0 !~ /^COPILOT_TEAM_API_KEY=/' "$env_file" >"$temp"
            printf 'COPILOT_TEAM_API_KEY=%s\n' "$copilot_key" >>"$temp"
            unset copilot_key
            mv -- "$temp" "$env_file"
            temp=
        fi
        if [[ -z $previous_tag ]]; then
            deployment_stage="post-bootstrap backup"
            backup_database post-bootstrap
        fi
        deployment_stage="application startup and readiness"
        start_application
        deployment_stage="release recording"
        record_release
        ;;
    rollback)
        docker_local image inspect "$backend" "$edge" >/dev/null 2>&1 ||
            fail "The requested backend and edge images must exist locally."
        check_gateway_settings
        select_mcp_mode
        check_mcp_settings || fail "MCP settings preflight failed."
        compose up -d --wait --wait-timeout 120 db redis
        # Check schema compatibility with the retained image before stopping the running app.
        check_schema ||
            fail "Schema differs from the requested release. See the restore runbook."
        deployment_stage="application stop for rollback"
        stop_application
        deployment_stage="rollback startup and readiness"
        start_application
        deployment_stage="release recording"
        record_release
        ;;
    refresh-gateway)
        [[ -f $current && $(cat "$current") == "$tag" ]] ||
            fail "Only the current recorded release can refresh its gateway configuration."
        check_gateway_settings
        select_mcp_mode
        compose up -d --no-deps --no-build --pull never --wait --wait-timeout 120 gateway
        verify_application
        ;;
    backup)
        backup_database
        ;;
    status)
        compose ps
        ;;
    verify)
        select_mcp_mode
        verify_application
        echo "Application readiness passed."
        ;;
    *)
        fail "$usage"
        ;;
esac
