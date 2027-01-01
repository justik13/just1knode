#!/usr/bin/env bash
# =============================================================================
# JUST1KNODE - Библиотека управления SSL и маскировкой (lib/ssl.sh)
# =============================================================================

_cleanup_self_signed_live_dir() {
    local domain="$1"
    local le_dir="${LETSENCRYPT_DIR:-/etc/letsencrypt}"
    local live_dir="${le_dir}/live/${domain}"
    local cert_file="${live_dir}/fullchain.pem"

    if [[ -d "$live_dir" && ! -f "${le_dir}/renewal/${domain}.conf" && -f "$cert_file" && ! -L "$cert_file" ]] && \
       _is_self_signed_cert "$cert_file"; then
        rm -f "${live_dir}/fullchain.pem" "${live_dir}/privkey.pem" 2>/dev/null || true
        rmdir "$live_dir" 2>/dev/null || true
    fi
}

_is_self_signed_cert() {
    local cert_path="$1"
    [[ -f "$cert_path" ]] || return 1
    local issuer subject
    issuer="$(openssl x509 -noout -issuer -in "$cert_path" 2>/dev/null | sed -e 's/^issuer=//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' || true)"
    subject="$(openssl x509 -noout -subject -in "$cert_path" 2>/dev/null | sed -e 's/^subject=//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' || true)"
    [[ -n "$issuer" && -n "$subject" && "$issuer" == "$subject" ]]
}

_has_valid_domain_cert() {
    local domain="$1"
    local le_dir="${LETSENCRYPT_DIR:-/etc/letsencrypt}"
    local direct_cert="${le_dir}/live/${domain}/fullchain.pem"
    local direct_key="${le_dir}/live/${domain}/privkey.pem"

    if [[ -f "$direct_cert" && -f "$direct_key" ]] && \
       openssl x509 -checkend 86400 -noout -in "$direct_cert" 2>/dev/null && \
       (openssl x509 -checkhost "$domain" -noout -in "$direct_cert" 2>/dev/null || \
        openssl x509 -subject -noout -in "$direct_cert" 2>/dev/null | grep -Fq "CN = ${domain}" || \
        openssl x509 -subject -noout -in "$direct_cert" 2>/dev/null | grep -Fq "CN=${domain}") && \
       ! _is_self_signed_cert "$direct_cert"; then
        return 0
    fi

    return 1
}

LETSENCRYPT_DIR="${LETSENCRYPT_DIR:-/etc/letsencrypt}"

deploy_certbot_renewal_hook() {
    mkdir -p "${LETSENCRYPT_DIR}/renewal-hooks/deploy" "${LETSENCRYPT_DIR}/renewal-hooks/pre" "${LETSENCRYPT_DIR}/renewal-hooks/post"

    cat > "${LETSENCRYPT_DIR}/renewal-hooks/pre/05-just1knode-http80.sh" <<'EOF'
#!/bin/bash
FLAG="/run/just1knode_certbot_opened_80"
NGX_FLAG="/run/just1knode_certbot_stopped_nginx"
CTR_FLAG="/run/just1knode_certbot_stopped_containers"
rm -f "$FLAG" "$NGX_FLAG" "$CTR_FLAG" 2>/dev/null || true
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    if ! ufw status 2>/dev/null | grep -qE "(^|[[:space:]])80/tcp[[:space:]]+ALLOW"; then
        if ufw allow 80/tcp comment "just1knode certbot verification" >/dev/null 2>&1; then
            touch "$FLAG" 2>/dev/null || true
        fi
    fi
fi
if systemctl is-active --quiet nginx 2>/dev/null; then
    if ss -tlnp 2>/dev/null | grep -q ':80[[:space:]].*nginx'; then
        touch "$NGX_FLAG" 2>/dev/null || true
        systemctl stop nginx 2>/dev/null || true
    fi
fi
if command -v docker >/dev/null 2>&1; then
    STOPPED_CTRS=""
    while IFS= read -r c_name; do
        [[ -n "$c_name" ]] || continue
        if docker stop "$c_name" >/dev/null 2>&1; then
            STOPPED_CTRS="${STOPPED_CTRS}${c_name}"$'\n'
        fi
    done < <(docker ps --format '{{.Names}}\t{{.Ports}}' 2>/dev/null | grep -E '(^|[[:space:],])([0-9\.:]+|\[::\]|:::):80->[0-9]+/tcp' | cut -f1 || true)

    # Check if any --network host container is still holding port 80
    if command -v ss >/dev/null 2>&1; then
        P80_PIDS="$(ss -tlnp 2>/dev/null | grep -E ':80[[:space:]]' | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u || true)"
        if [[ -n "$P80_PIDS" ]]; then
            for cid in $(docker ps -q 2>/dev/null || true); do
                C_META="$(docker inspect --format '{{.Name}}\t{{.HostConfig.NetworkMode}}\t{{.State.Pid}}' "$cid" 2>/dev/null || true)"
                C_NAME="$(printf '%s' "$C_META" | cut -f1 | sed 's|^/||')"
                C_MODE="$(printf '%s' "$C_META" | cut -f2)"
                C_PID="$(printf '%s' "$C_META" | cut -f3)"
                [[ -n "$C_NAME" && "$C_MODE" == "host" ]] || continue
                C_PIDS="$(docker top "$cid" -eo pid 2>/dev/null | awk 'NR>1 && $1 ~ /^[0-9]+$/ {print $1}' || true)"
                [[ -n "$C_PIDS" ]] || C_PIDS="$C_PID"
                for c_p in $C_PIDS; do
                    if grep -qxF "$c_p" <<< "$P80_PIDS"; then
                        if docker stop "$C_NAME" >/dev/null 2>&1; then
                            STOPPED_CTRS="${STOPPED_CTRS}${C_NAME}"$'\n'
                        fi
                        break
                    fi
                done
            done
        fi
    fi

    if [[ -n "$STOPPED_CTRS" ]]; then
        printf '%s' "$STOPPED_CTRS" > "$CTR_FLAG" 2>/dev/null || true
    fi
fi
EOF
    chmod +x "${LETSENCRYPT_DIR}/renewal-hooks/pre/05-just1knode-http80.sh"

    cat > "${LETSENCRYPT_DIR}/renewal-hooks/post/05-just1knode-http80.sh" <<'EOF'
#!/bin/bash
FLAG="/run/just1knode_certbot_opened_80"
NGX_FLAG="/run/just1knode_certbot_stopped_nginx"
CTR_FLAG="/run/just1knode_certbot_stopped_containers"
if [[ -f "$NGX_FLAG" ]]; then
    rm -f "$NGX_FLAG" 2>/dev/null || true
    systemctl start nginx 2>/dev/null || true
fi
if [[ -f "$CTR_FLAG" ]]; then
    while IFS= read -r c_name; do
        [[ -n "$c_name" ]] || continue
        if command -v docker >/dev/null 2>&1; then
            docker start "$c_name" >/dev/null 2>&1 || true
        fi
    done < "$CTR_FLAG"
    rm -f "$CTR_FLAG" 2>/dev/null || true
fi
if [[ -f "$FLAG" ]]; then
    rm -f "$FLAG" 2>/dev/null || true
    ufw delete allow 80/tcp >/dev/null 2>&1 || true
fi
EOF
    chmod +x "${LETSENCRYPT_DIR}/renewal-hooks/post/05-just1knode-http80.sh"

    cat > "${LETSENCRYPT_DIR}/renewal-hooks/deploy/restart-xray-nginx.sh" <<'EOF'
#!/bin/bash
systemctl reload nginx 2>/dev/null || true

# Sync renewed certs to Xray TLS directory
XRAY_TLS_DIR="/usr/local/etc/xray/tls"
STATE_FILE="/etc/just1knode/state.json"
PRIMARY_DOMAIN=""
if [[ -f "$STATE_FILE" ]] && command -v jq >/dev/null 2>&1; then
    PRIMARY_DOMAIN="$(jq -r '.primary_domain // .domain // empty' "$STATE_FILE" 2>/dev/null || true)"
fi

if [[ -d "$XRAY_TLS_DIR" ]]; then
    for live_dir in /etc/letsencrypt/live/*; do
        if [[ -d "$live_dir" && -f "$live_dir/fullchain.pem" && -f "$live_dir/privkey.pem" ]]; then
            dom=$(basename "$live_dir")
            install -m 644 "$live_dir/fullchain.pem" "$XRAY_TLS_DIR/${dom}_fullchain.pem" 2>/dev/null || true
            install -m 600 "$live_dir/privkey.pem" "$XRAY_TLS_DIR/${dom}_privkey.pem" 2>/dev/null || true
            if [[ -n "$PRIMARY_DOMAIN" && "$dom" == "$PRIMARY_DOMAIN" ]] || [[ -z "$PRIMARY_DOMAIN" && ! -f "$XRAY_TLS_DIR/fullchain.pem" ]]; then
                install -m 644 "$live_dir/fullchain.pem" "$XRAY_TLS_DIR/fullchain.pem" 2>/dev/null || cp -f "$live_dir/fullchain.pem" "$XRAY_TLS_DIR/fullchain.pem"
                install -m 600 "$live_dir/privkey.pem" "$XRAY_TLS_DIR/privkey.pem" 2>/dev/null || (umask 077 && cp -f "$live_dir/privkey.pem" "$XRAY_TLS_DIR/privkey.pem")
            fi
        fi
    done
    find "$XRAY_TLS_DIR" -maxdepth 1 -type l -delete 2>/dev/null || true
    find "$XRAY_TLS_DIR" -maxdepth 1 -type f -name "*privkey.pem" -exec chown root:root {} + -exec chmod 600 {} + 2>/dev/null || true
    if getent group xrayapi >/dev/null 2>&1; then
        chown -h root:xrayapi "$XRAY_TLS_DIR" 2>/dev/null || true
        chmod 750 "$XRAY_TLS_DIR" 2>/dev/null || true
        find "$XRAY_TLS_DIR" -maxdepth 1 -type f -name "*fullchain.pem" -exec chown root:xrayapi {} + -exec chmod 644 {} + 2>/dev/null || true
    else
        chmod 750 "$XRAY_TLS_DIR" 2>/dev/null || true
        find "$XRAY_TLS_DIR" -maxdepth 1 -type f -name "*fullchain.pem" -exec chmod 644 {} + 2>/dev/null || true
    fi
fi

systemctl restart xray 2>/dev/null || true
if [[ -f /etc/systemd/system/xray-api.service ]]; then
    sleep 1
    if ! systemctl is-active --quiet xray-api 2>/dev/null; then
        systemctl reset-failed xray-api 2>/dev/null || true
        systemctl start xray-api 2>/dev/null || true
    elif command -v curl >/dev/null 2>&1; then
        curl -sf --max-time 3 http://127.0.0.1:5001/health >/dev/null 2>&1 || true
    fi
fi
EOF
    chmod +x "${LETSENCRYPT_DIR}/renewal-hooks/deploy/restart-xray-nginx.sh"
}

sync_xray_tls_cert_files() {
    local domain="$1"
    local prefix="${2:-}"
    if ! validate_fqdn "$domain"; then
        warn "sync_xray_tls_cert_files: отклонен небезопасный домен '${domain}'."
        return 1
    fi
    local le_live="${LETSENCRYPT_DIR:-/etc/letsencrypt}/live/${domain}"
    local xray_tls_dir="${XRAY_CONFIG_DIR:-/usr/local/etc/xray}/tls"
    [[ -f "${le_live}/fullchain.pem" && -f "${le_live}/privkey.pem" ]] || return 1

    mkdir -p "$xray_tls_dir"
    chmod 755 "$(dirname "$xray_tls_dir")" 2>/dev/null || true
    if getent group xrayapi >/dev/null 2>&1; then
        chown root:xrayapi "$xray_tls_dir" 2>/dev/null || true
    fi
    chmod 750 "$xray_tls_dir" 2>/dev/null || true

    local targets=("fullchain.pem" "privkey.pem")
    if [[ -n "$prefix" && "$prefix" != "default" ]]; then
        targets+=("${prefix}_fullchain.pem" "${prefix}_privkey.pem")
    fi

    local t src
    for t in "${targets[@]}"; do
        if [[ "$t" == *fullchain.pem ]]; then
            src="${le_live}/fullchain.pem"
        else
            src="${le_live}/privkey.pem"
        fi
        if [[ "$t" == *fullchain.pem ]]; then
            install -m 644 "$src" "${xray_tls_dir}/${t}" 2>/dev/null || cp -f "$src" "${xray_tls_dir}/${t}"
            if getent group xrayapi >/dev/null 2>&1; then
                chown root:xrayapi "${xray_tls_dir}/${t}" 2>/dev/null || true
                chmod 644 "${xray_tls_dir}/${t}" 2>/dev/null || true
            else
                chown root:nogroup "${xray_tls_dir}/${t}" 2>/dev/null || true
                chmod 644 "${xray_tls_dir}/${t}" 2>/dev/null || true
            fi
        else
            install -m 600 "$src" "${xray_tls_dir}/${t}" 2>/dev/null || cp -f "$src" "${xray_tls_dir}/${t}"
            chown root:root "${xray_tls_dir}/${t}" 2>/dev/null || true
            chmod 600 "${xray_tls_dir}/${t}" 2>/dev/null || true
        fi
    done
    return 0
}

get_ssl_cert_expiry() {
    local domain="$1"
    local cert_file="${LETSENCRYPT_DIR:-/etc/letsencrypt}/live/${domain}/fullchain.pem"
    if [[ -f "$cert_file" ]]; then
        openssl x509 -enddate -noout -in "$cert_file" 2>/dev/null | cut -d= -f2 || echo ""
    fi
}

# Автоматическая проверка или выпуск индивидуального TLS-сертификата Let's Encrypt
ensure_domain_ssl_auto() {
    local domain="$1"
    local prefix="${2:-}"
    local email="${3:-admin@${domain}}"
    local le_dir="${LETSENCRYPT_DIR:-/etc/letsencrypt}"
    local cert_file="${le_dir}/live/${domain}/fullchain.pem"
    local key_file="${le_dir}/live/${domain}/privkey.pem"

    deploy_certbot_renewal_hook

    if _has_valid_domain_cert "$domain"; then
        log "✔ Обнаружен действующий TLS-сертификат для '${domain}'!"
        sync_xray_tls_cert_files "$domain" "$prefix" || return 1
        return 0
    fi

    if [[ -f "$cert_file" && -f "$key_file" ]]; then
        warn "SSL-сертификат для ${domain} истекает или не подходит. Выполняется перевыпуск ACME..."
    fi

    if ! command -v certbot >/dev/null 2>&1; then
        log "Установка certbot..."
        apt-get update -qq && apt-get install -y -qq certbot >/dev/null 2>&1 || return 1
    fi

    local ufw_opened_80=0
    local nginx_stopped=0
    local port80_containers=""
    if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -qi "Status: active"; then
        if ! ufw status 2>/dev/null | grep -E "(^|[[:space:]])80(/tcp)?[[:space:]]+ALLOW" -q; then
            ufw allow 80/tcp comment "just1knode certbot verification" >/dev/null 2>&1 && ufw_opened_80=1
        fi
    fi

    _cleanup_auto_ssl() {
        local _rc=$?
        trap - INT TERM RETURN
        if [[ $nginx_stopped -eq 1 ]]; then
            nginx_stopped=0
            systemctl start nginx 2>/dev/null || true
        fi
        if [[ -n "$port80_containers" ]] && command -v docker >/dev/null 2>&1; then
            local c_name
            while IFS= read -r c_name; do
                [[ -n "$c_name" ]] || continue
                docker start "$c_name" >/dev/null 2>&1 || true
            done <<< "$port80_containers"
            port80_containers=""
        fi
        if [[ $ufw_opened_80 -eq 1 ]]; then
            ufw_opened_80=0
            ufw delete allow 80/tcp >/dev/null 2>&1 || true
            ufw delete allow 80 >/dev/null 2>&1 || true
        fi
        return "$_rc"
    }
    trap '_cleanup_auto_ssl' INT TERM RETURN

    if systemctl is-active --quiet nginx 2>/dev/null; then
        if ss -tlnp 2>/dev/null | grep -E ':(80)[[:space:]]' | grep -q 'nginx'; then
            if systemctl stop nginx 2>/dev/null; then
                nginx_stopped=1
            fi
        fi
    fi
    if command -v detect_host_port80_container >/dev/null 2>&1; then
        local c_name
        while IFS= read -r c_name; do
            [[ -n "$c_name" ]] || continue
            if docker stop "$c_name" >/dev/null 2>&1; then
                port80_containers="${port80_containers}${c_name}"$'\n'
            fi
        done < <(detect_host_port80_container 2>/dev/null || true)
    fi

    log "Запрос SSL-сертификата Let's Encrypt для ${domain} (Standalone ACME)..."
    _cleanup_self_signed_live_dir "$domain"
    local cert_rc=0
    certbot certonly --standalone \
        --preferred-challenges http \
        --http-01-port 80 \
        -d "${domain}" \
        --email "${email}" \
        --agree-tos \
        --no-eff-email \
        --non-interactive \
        --keep-until-expiring >/dev/null 2>&1 || cert_rc=$?

    _cleanup_auto_ssl
    trap - RETURN

    if [[ $cert_rc -ne 0 || ! -f "$cert_file" || ! -f "$key_file" ]]; then
        warn "Не удалось выпустить SSL-сертификат для ${domain}. Проверьте A-запись DNS и доступность порта 80."
        return 1
    fi

    sync_xray_tls_cert_files "$domain" "$prefix" || return 1
    log "✔ SSL-сертификат Let's Encrypt для ${domain} выпущен и подключен."
    return 0
}
