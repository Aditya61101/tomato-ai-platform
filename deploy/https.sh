#!/usr/bin/env bash
set -euo pipefail

fail() { echo "$*" >&2; exit 1; }
[[ $EUID == 0 ]] || fail "Run with sudo."
deploy=$(cd -- "$(dirname -- "$0")" && pwd)
action=${1:-}
ip=${2:-}
lineage=/etc/letsencrypt/live/tomato-ip
webroot=/var/www/tomato-acme
site=/etc/nginx/conf.d/tomato.conf
certbot=/snap/bin/certbot

python3 - "$ip" <<'PY' || fail "Supply the VM's static public IPv4 address."
from ipaddress import IPv4Address
from sys import argv

try:
    ip = IPv4Address(argv[1])
except ValueError:
    raise SystemExit(1) from None
raise SystemExit(not (ip.is_global and not ip.is_multicast))
PY

install_site() {
    local template=$1 chain=${2:-} key=${3:-} candidate previous
    local default_site=/etc/nginx/sites-enabled/default
    local default_target=
    candidate=$(mktemp /etc/nginx/conf.d/.tomato-candidate.XXXXXX)
    previous=$(mktemp /etc/nginx/conf.d/.tomato-previous.XXXXXX)
    if [[ -e $site ]]; then
        cp -p -- "$site" "$previous"
    fi
    sed -e "s|@PUBLIC_IP@|$ip|g" -e "s|@CERT_FULLCHAIN@|$chain|g" \
        -e "s|@CERT_KEY@|$key|g" "$deploy/$template" >"$candidate"
    chmod 0644 "$candidate"
    if [[ -L $default_site && $(readlink -f "$default_site") == /etc/nginx/sites-available/default ]]; then
        default_target=$(readlink "$default_site")
        rm -- "$default_site"
    fi
    mv -- "$candidate" "$site"
    if ! nginx -t || ! systemctl reload-or-restart nginx; then
        if [[ -s $previous ]]; then
            mv -- "$previous" "$site"
        else
            rm -f -- "$site" "$previous"
        fi
        if [[ -n $default_target ]]; then
            ln -s -- "$default_target" "$default_site"
        fi
        nginx -t && systemctl reload-or-restart nginx
        fail "Candidate Nginx configuration failed. The prior configuration was restored."
    fi
    rm -f -- "$previous"
}

load_tls() {
    local chain=$1 key=$2
    [[ $chain =~ ^/[A-Za-z0-9_./-]+$ && $key =~ ^/[A-Za-z0-9_./-]+$ ]] ||
        fail "Use absolute certificate paths with safe filename characters."
    [[ -r $chain && -r $key ]] || fail "The certificate or private key is missing."
    openssl verify -verify_ip "$ip" -untrusted "$chain" "$chain"
    install_site nginx-host-tls.conf.template "$chain" "$key"
}

case $action in
    http)
        install_site nginx-host-http.conf.template
        ;;
    issue)
        email=${3:-}
        [[ -n $email ]] || fail "Supply an ACME account email."
        version=$("$certbot" --version)
        dpkg --compare-versions "${version#certbot }" ge 5.4.0 ||
            fail "IP webroot issuance requires Certbot 5.4.0+. Refresh the Certbot snap."
        install -D -m 0755 "$deploy/certbot-reload-nginx.sh" \
            /etc/letsencrypt/renewal-hooks/deploy/tomato-reload-nginx
        "$certbot" certonly --non-interactive --agree-tos --email "$email" \
            --keep-until-expiring --preferred-profile shortlived --webroot \
            --webroot-path "$webroot" --ip-address "$ip" --cert-name tomato-ip
        load_tls "$lineage/fullchain.pem" "$lineage/privkey.pem"
        ;;
    tls)
        load_tls "${3:-$lineage/fullchain.pem}" "${4:-$lineage/privkey.pem}"
        ;;
    check)
        chain=${3:-$lineage/fullchain.pem}
        # Verify browser-style trust, the IP SAN and the live upstream path.
        if ! liveness=$(curl --noproxy '*' --fail --silent --show-error --max-time 10 \
            --connect-to "$ip:443:127.0.0.1:443" "https://$ip/healthz") ||
            [[ $liveness != ok ]]; then
            fail "The HTTPS edge health check failed."
        fi
        expected=$(openssl x509 -in "$chain" -noout -fingerprint -sha256)
        served=$(timeout 10 openssl s_client -connect 127.0.0.1:443 </dev/null 2>/dev/null |
            openssl x509 -noout -fingerprint -sha256)
        [[ $expected == "$served" ]] || fail "Nginx is serving a different certificate."
        openssl x509 -in "$chain" -noout -dates -checkend 86400
        bash "$deploy/release.sh" verify
        ;;
    *)
        fail "Usage: https.sh {http|issue|tls|check} PUBLIC_IP [EMAIL or CERTIFICATE PATHS]"
        ;;
esac
