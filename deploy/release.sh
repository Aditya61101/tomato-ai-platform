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
usage="Usage: release.sh {init-env|deploy|rollback|refresh-gateway|backup|status} [TAG]"
[[ -n $action ]] || fail "$usage"

install -d -m 0700 "$state"
exec 9>/run/lock/tomato-release.lock
flock 9
temp=
trap 'if [[ -n $temp ]]; then rm -f -- "$temp"; fi' EXIT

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
if [[ -z $tag && -f $current ]]; then
    read -r tag <"$current"
fi
[[ $tag =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}$ ]] || fail "Supply a valid immutable release tag."

backend=tomato-platform:$tag
edge=tomato-edge:$tag
docker_local() { docker --host unix:///var/run/docker.sock "$@"; }
compose() {
    env -i PATH="$PATH" TOMATO_BACKEND_IMAGE="$backend" TOMATO_EDGE_IMAGE="$edge" \
        TOMATO_EDGE_PORT=8088 TOMATO_CONTAINER_REDIS_URL=redis://redis:6379/0 \
        TOMATO_CONTAINER_EVALUATION_GATEWAY_URL=http://gateway:8000 \
        docker --host unix:///var/run/docker.sock compose \
        --project-directory "$root" -p tomato-production --env-file "$env_file" \
        -f "$root/compose.yaml" -f "$root/deploy/compose.release.yaml" "$@"
}
compose config --quiet 2>/dev/null || fail "Invalid production environment or Compose configuration."

check_gateway_settings() {
    compose run --rm --no-deps -T gateway python -c \
        'from tomato.gateway.providers.config import GatewaySettings; GatewaySettings()' \
        >/dev/null 2>&1 || fail "Gateway settings preflight failed."
}

stop_application() {
    compose stop -t 110 edge refund-agent eval-worker trace-worker gateway control
}

backup_database() {
    local archive
    install -d -m 0700 "$backup_dir"
    temp=$(mktemp "$backup_dir/.pg.XXXXXX")
    compose exec -T db pg_dump -U tomato -d tomato -Fc --no-owner --no-privileges >"$temp"
    compose exec -T db pg_restore --list <"$temp" >/dev/null
    archive="$backup_dir/tomato-$(date -u +%Y%m%dT%H%M%SZ)-${temp##*.}.dump"
    mv -- "$temp" "$archive"
    temp=
    printf 'PostgreSQL archive written to %s\n' "$archive"
}

start_application() {
    compose up -d --no-build --pull never --wait --wait-timeout 240
    curl --noproxy '*' --fail --silent --show-error --max-time 10 \
        http://127.0.0.1:8088/healthz >/dev/null
    temp=$(mktemp "$state/.release.XXXXXX")
    printf '%s\n' "$tag" >"$temp"
    mv -- "$temp" "$current"
    temp=
    printf 'Release %s is ready on the loopback edge.\n' "$tag"
}

case $action in
    deploy)
        if ! docker_local image inspect "$backend" >/dev/null 2>&1; then
            compose build gateway
        fi
        if ! docker_local image inspect "$edge" >/dev/null 2>&1; then
            compose build edge
        fi
        check_gateway_settings
        compose run --rm --no-deps -T control python -c \
            'from tomato.control.app import ControlSettings; ControlSettings()' \
            >/dev/null 2>&1 || fail "Control-plane settings preflight failed."
        compose up -d --wait --wait-timeout 120 db redis
        stop_application
        backup_database
        compose run --rm --no-deps -T migrate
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
        start_application
        ;;
    rollback)
        docker_local image inspect "$backend" "$edge" >/dev/null 2>&1 ||
            fail "The requested backend and edge images must exist locally."
        compose up -d --wait --wait-timeout 120 db redis
        # Check schema compatibility with the retained image before stopping the running app.
        compose run --rm --no-deps -T migrate alembic current --check-heads ||
            fail "Schema differs from the requested release. See the restore runbook."
        stop_application
        start_application
        ;;
    refresh-gateway)
        [[ -f $current && $(cat "$current") == "$tag" ]] ||
            fail "Only the current recorded release can refresh its gateway configuration."
        check_gateway_settings
        compose up -d --no-deps --no-build --pull never --wait --wait-timeout 120 gateway
        ;;
    backup)
        backup_database
        ;;
    status)
        compose ps
        ;;
    *)
        fail "$usage"
        ;;
esac
