#!/usr/bin/env bash
# =============================================================================
# JUST1KNODE v2 - Базовый жизненный цикл ролей и применение обновлений
# =============================================================================

ensure_xray_stub_config() {
    local cfg="${XRAY_CONFIG:-/usr/local/etc/xray/config.json}"
    local cfg_dir
    cfg_dir="$(dirname "$cfg")"
    mkdir -p "$cfg_dir"
    if [[ ! -f "$cfg" || ! -s "$cfg" ]]; then
        cat > "$cfg" <<'EOF'
{
  "log": {
    "loglevel": "warning"
  },
  "stats": {},
  "api": {
    "tag": "api",
    "services": [
      "HandlerService",
      "StatsService"
    ]
  },
  "policy": {
    "levels": {
      "0": {
        "statsUserUplink": true,
        "statsUserDownlink": true
      }
    },
    "system": {
      "statsInboundUplink": true,
      "statsInboundDownlink": true
    }
  },
  "inbounds": [
    {
      "tag": "just1k-wl-api-grpc",
      "listen": "127.0.0.1",
      "port": 10085,
      "protocol": "dokodemo-door",
      "settings": {
        "rewriteAddress": "127.0.0.1"
      }
    }
  ],
  "outbounds": [
    {
      "tag": "just1k-wl-block",
      "protocol": "freedom",
      "settings": {
        "firewall": [
          {
            "action": "block",
            "delay": 0,
            "logLevel": "none"
          }
        ]
      }
    }
  ],
  "routing": {
    "rules": [
      {
        "type": "field",
        "inboundTag": [
          "just1k-wl-api-grpc"
        ],
        "outboundTag": "api"
      }
    ]
  }
}
EOF
    fi
    ensure_xray_config_permissions "$cfg"
}

ensure_api_ssl_cert() {
    local domain cert_path key_path
    domain="$(get_state_val "domain" "")"

    if [[ -n "$domain" && "$domain" != "-" ]]; then
        local le_cert="${LETSENCRYPT_DIR:-/etc/letsencrypt}/live/${domain}/fullchain.pem"
        local le_key="${LETSENCRYPT_DIR:-/etc/letsencrypt}/live/${domain}/privkey.pem"
        if [[ -f "$le_cert" && -f "$le_key" ]]; then
            echo "${le_cert}|${le_key}"
            return 0
        fi
    fi

    local ssl_dir="${NGINX_CONF_DIR:-/etc/nginx}/fallback_ssl"
    cert_path="${ssl_dir}/api_selfsigned.crt"
    key_path="${ssl_dir}/api_selfsigned.key"
    mkdir -p "$ssl_dir"
    if [[ ! -f "$cert_path" || ! -f "$key_path" ]]; then
        openssl req -x509 -nodes -newkey rsa:2048 -days 3650 \
            -keyout "$key_path" -out "$cert_path" \
            -subj "/CN=just1knode-api" >/dev/null 2>&1 || return 1
        chmod 644 "$cert_path" 2>/dev/null || true
        chmod 600 "$key_path" 2>/dev/null || true
    fi
    echo "${cert_path}|${key_path}"
    return 0
}

setup_base_api_nginx() {
    install_nginx_if_missing
    local nginx_dir="${NGINX_CONF_DIR:-/etc/nginx}"
    local avail="${nginx_dir}/sites-available/just1k-vless-api.conf"
    local enabled="${nginx_dir}/sites-enabled/just1k-vless-api.conf"
    mkdir -p "${nginx_dir}/sites-available" "${nginx_dir}/sites-enabled"

    local ssl_pair cert_path key_path
    ssl_pair="$(ensure_api_ssl_cert)" || return 1
    cert_path="${ssl_pair%%|*}"
    key_path="${ssl_pair#*|}"

    local server_name="_"
    local domain
    domain="$(get_state_val "domain" "")"
    if [[ -n "$domain" && "$domain" != "-" ]]; then
        if validate_fqdn "$domain"; then
            server_name="${domain} _"
        else
            warn "Nginx API: некорректный FQDN '${domain}' в state.json — используется server_name _."
        fi
    fi

    local tmp_conf
    tmp_conf="$(mktemp "${avail}.XXXXXX" 2>/dev/null || mktemp)"
    cat > "$tmp_conf" <<EOF
server {
    listen 8444 ssl;
    server_name ${server_name};

    ssl_certificate ${cert_path};
    ssl_certificate_key ${key_path};
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305;
    server_tokens off;
    access_log off;

    location / {
        proxy_pass http://127.0.0.1:5001;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 60s;
    }
}
EOF
    chmod 644 "$tmp_conf" 2>/dev/null || true
    mv -f "$tmp_conf" "$avail"
    ln -sf "$avail" "$enabled"

    if ! nginx -t >/dev/null 2>&1; then
        warn "Nginx: синтаксическая ошибка при настройке API (порт 8444)."
        return 1
    fi
    systemctl enable nginx >/dev/null 2>&1 || true
    if [[ "${JUST1KNODE_DEFER_XRAY_RESTART:-0}" != "1" ]]; then
        systemctl reload nginx 2>/dev/null || systemctl restart nginx 2>/dev/null || true
    fi
    return 0
}

deploy_v2_fallback80_nginx() {
    install_nginx_if_missing
    local nginx_dir="${NGINX_CONF_DIR:-/etc/nginx}"
    local avail="${nginx_dir}/sites-available/just1k-fallback80.conf"
    local enabled="${nginx_dir}/sites-enabled/just1k-fallback80.conf"
    mkdir -p "${nginx_dir}/sites-available" "${nginx_dir}/sites-enabled"

    if [[ -L "${nginx_dir}/sites-enabled/default" || -f "${nginx_dir}/sites-enabled/default" ]]; then
        if [[ -f "${nginx_dir}/sites-available/default" && ! -f "${nginx_dir}/sites-available/default.user.bak" ]]; then
            cp -a "${nginx_dir}/sites-available/default" "${nginx_dir}/sites-available/default.user.bak" 2>/dev/null || true
        fi
        rm -f "${nginx_dir}/sites-enabled/default" 2>/dev/null || true
    fi

    local h2_listen="    listen 127.0.0.1:81 http2 default_server;"
    if command -v nginx >/dev/null 2>&1; then
        local ngx_ver=""
        ngx_ver="$(nginx -v 2>&1 | sed -nE 's/.*nginx\/([0-9]+\.[0-9]+\.[0-9]+).*/\1/p' | head -n1 || true)"
        if [[ -n "$ngx_ver" ]] && python3 -c 'import sys; p=[int(x) for x in sys.argv[1].split(".")]; sys.exit(0 if tuple(p[:3]) >= (1, 25, 1) else 1)' "$ngx_ver" 2>/dev/null; then
            h2_listen=$'    listen 127.0.0.1:81 default_server;\n    http2 on;'
        fi
    fi

    cat > "$avail" <<EOF
server {
    listen 127.0.0.1:80 default_server;
    server_name _;
    server_tokens off;
    access_log off;

    location / {
        return 404;
    }
}

server {
${h2_listen}
    server_name _;
    server_tokens off;
    access_log off;

    location / {
        return 404;
    }
}
EOF
    chmod 644 "$avail" 2>/dev/null || true
    ln -sf "$avail" "$enabled"
    return 0
}

_sync_all_role_certs() {
    local domain
    domain="$(get_state_val "domain" "")"
    if [[ -n "$domain" && "$domain" != "-" ]]; then
        sync_xray_tls_cert_files "$domain" 2>/dev/null || true
    fi
    deploy_certbot_renewal_hook 2>/dev/null || true
}

_write_applied_xray_hash() {
    local hash_val="${1:-}"
    [[ -n "$hash_val" ]] || return 0
    local state_dir="${STATE_DIR:-/etc/just1knode}"
    local applied_hash_file="${state_dir}/.applied_xray_hash"
    mkdir -p "$state_dir" 2>/dev/null || true
    if [[ -L "$applied_hash_file" ]]; then
        warn "Обнаружен неожиданный symlink ${applied_hash_file} — удаление."
        rm -f "$applied_hash_file" 2>/dev/null || true
    fi
    local tmp_hash
    tmp_hash="$(mktemp "${state_dir}/.applied_xray_hash.XXXXXX" 2>/dev/null || true)"
    if [[ -n "$tmp_hash" ]]; then
        printf '%s\n' "$hash_val" > "$tmp_hash" 2>/dev/null || true
        chmod 644 "$tmp_hash" 2>/dev/null || true
        mv -f "$tmp_hash" "$applied_hash_file" 2>/dev/null || rm -f "$tmp_hash" 2>/dev/null || true
    fi
}

_DEFERRED_NGX_DIR=""
_DEFERRED_NGX_HUB_BAK=""
_DEFERRED_NGX_UP_BAK=""
_DEFERRED_NGX_FB_BAK=""
_DEFERRED_NGX_API_BAK=""
_DEFERRED_HAD_NGX_HUB="false"
_DEFERRED_HAD_NGX_UP="false"
_DEFERRED_HAD_NGX_FB="false"
JUST1KNODE_DEFERRED_NGINX_RELOAD=0
JUST1KNODE_DEFERRED_NGINX_RESTART=0

_restore_deferred_ngx_backups() {
    local d="$_DEFERRED_NGX_DIR"
    [[ -n "$d" ]] || return 0
    if [[ -n "$_DEFERRED_NGX_HUB_BAK" && -f "$_DEFERRED_NGX_HUB_BAK" ]]; then
        cp -f "$_DEFERRED_NGX_HUB_BAK" "${d}/sites-available/just1k-ru-hub.conf" 2>/dev/null || true
    fi
    if [[ "$_DEFERRED_HAD_NGX_HUB" == "true" && -f "${d}/sites-available/just1k-ru-hub.conf" ]]; then
        ln -sf "${d}/sites-available/just1k-ru-hub.conf" "${d}/sites-enabled/just1k-ru-hub.conf" 2>/dev/null || true
    elif [[ "$_DEFERRED_HAD_NGX_HUB" == "false" ]]; then
        rm -f "${d}/sites-enabled/just1k-ru-hub.conf" 2>/dev/null || true
    fi
    if [[ -n "$_DEFERRED_NGX_UP_BAK" && -f "$_DEFERRED_NGX_UP_BAK" ]]; then
        cp -f "$_DEFERRED_NGX_UP_BAK" "${d}/conf.d/just1k-xhttp-upstreams.conf" 2>/dev/null || true
    elif [[ "$_DEFERRED_HAD_NGX_UP" == "false" ]]; then
        rm -f "${d}/conf.d/just1k-xhttp-upstreams.conf" 2>/dev/null || true
    fi
    if [[ -n "$_DEFERRED_NGX_FB_BAK" && -f "$_DEFERRED_NGX_FB_BAK" ]]; then
        cp -f "$_DEFERRED_NGX_FB_BAK" "${d}/sites-available/just1k-fallback80.conf" 2>/dev/null || true
    fi
    if [[ "$_DEFERRED_HAD_NGX_FB" == "true" && -f "${d}/sites-available/just1k-fallback80.conf" ]]; then
        ln -sf "${d}/sites-available/just1k-fallback80.conf" "${d}/sites-enabled/just1k-fallback80.conf" 2>/dev/null || true
    elif [[ "$_DEFERRED_HAD_NGX_FB" == "false" ]]; then
        rm -f "${d}/sites-enabled/just1k-fallback80.conf" 2>/dev/null || true
    fi
    if [[ -n "$_DEFERRED_NGX_API_BAK" && -f "$_DEFERRED_NGX_API_BAK" ]]; then
        cp -f "$_DEFERRED_NGX_API_BAK" "${d}/sites-available/just1k-vless-api.conf" 2>/dev/null || true
    fi
}

_cleanup_deferred_ngx_backups() {
    rm -f "$_DEFERRED_NGX_HUB_BAK" "$_DEFERRED_NGX_UP_BAK" "$_DEFERRED_NGX_FB_BAK" "$_DEFERRED_NGX_API_BAK" 2>/dev/null || true
    _DEFERRED_NGX_DIR=""
    _DEFERRED_NGX_HUB_BAK=""
    _DEFERRED_NGX_UP_BAK=""
    _DEFERRED_NGX_FB_BAK=""
    _DEFERRED_NGX_API_BAK=""
    _DEFERRED_HAD_NGX_HUB="false"
    _DEFERRED_HAD_NGX_UP="false"
    _DEFERRED_HAD_NGX_FB="false"
    JUST1KNODE_DEFERRED_NGINX_RELOAD=0
    JUST1KNODE_DEFERRED_NGINX_RESTART=0
}

apply_v2_hub_configuration() {
    local role
    role="$(get_state_val "role" "unconfigured")"
    [[ "$role" == "ru_hub" || "$role" == "eu_hub" || "$role" == "exit_node" ]] || return 1

    local state_dir="${STATE_DIR:-/etc/just1knode}"
    local xray_cfg="${XRAY_CONFIG:-/usr/local/etc/xray/config.json}"
    local applied_hash_file="${state_dir}/.applied_xray_hash"
    local applied_hash=""
    local xray_cfg_hash_before=""
    LAST_APPLY_ERROR=""
    if [[ -f "$applied_hash_file" && ! -L "$applied_hash_file" ]]; then
        applied_hash="$(tr -d '[:space:]' < "$applied_hash_file" 2>/dev/null || true)"
    fi
    if [[ -f "$xray_cfg" && ! -L "$xray_cfg" ]]; then
        xray_cfg_hash_before="$(sha256sum "$xray_cfg" 2>/dev/null | awk '{print $1}')"
    fi

    _nginx_config_fingerprint() {
        local d="$1"
        local items=(
            "file:${d}/nginx.conf"
            "file:${d}/sites-available/just1k-ru-hub.conf"
            "file:${d}/conf.d/just1k-xhttp-upstreams.conf"
            "file:${d}/sites-available/just1k-fallback80.conf"
            "file:${d}/sites-available/just1k-vless-api.conf"
            "link:${d}/sites-enabled/just1k-ru-hub.conf"
            "link:${d}/sites-enabled/just1k-fallback80.conf"
            "link:${d}/sites-enabled/just1k-vless-api.conf"
            "link:${d}/sites-enabled/default"
        )
        local item kind path h
        {
            for item in "${items[@]}"; do
                kind="${item%%:*}"
                path="${item#*:}"
                if [[ "$kind" == "file" ]]; then
                    if [[ -f "$path" ]]; then
                        h="$(sha256sum "$path" 2>/dev/null | awk '{print $1}')"
                        printf '%s=%s\n' "$path" "$h"
                    else
                        printf '%s=MISSING\n' "$path"
                    fi
                else
                    if [[ -L "$path" ]]; then
                        printf '%s=LINK:%s\n' "$path" "$(readlink "$path" 2>/dev/null || true)"
                    elif [[ -e "$path" ]]; then
                        printf '%s=EXISTS\n' "$path"
                    else
                        printf '%s=ABSENT\n' "$path"
                    fi
                fi
            done
        } | sha256sum 2>/dev/null | awk '{print $1}'
    }

    local prev_xray_cfg_bak=""
    if [[ -f "$xray_cfg" && ! -L "$xray_cfg" ]]; then
        prev_xray_cfg_bak="$(mktemp /tmp/xray_role_cfg_bak.XXXXXX 2>/dev/null || true)"
        if [[ -n "$prev_xray_cfg_bak" ]]; then
            cp -f "$xray_cfg" "$prev_xray_cfg_bak" 2>/dev/null || { rm -f "$prev_xray_cfg_bak" 2>/dev/null || true; prev_xray_cfg_bak=""; }
        fi
    fi
    local nginx_dir="${NGINX_CONF_DIR:-/etc/nginx}"
    local prev_ngx_hub_bak=""
    if [[ -f "${nginx_dir}/sites-available/just1k-ru-hub.conf" && ! -L "${nginx_dir}/sites-available/just1k-ru-hub.conf" ]]; then
        prev_ngx_hub_bak="$(mktemp /tmp/just1k_ngx_hub_bak.XXXXXX 2>/dev/null || true)"
        if [[ -n "$prev_ngx_hub_bak" ]]; then
            cp -f "${nginx_dir}/sites-available/just1k-ru-hub.conf" "$prev_ngx_hub_bak" 2>/dev/null || { rm -f "$prev_ngx_hub_bak" 2>/dev/null || true; prev_ngx_hub_bak=""; }
        fi
    fi
    local prev_ngx_up_bak=""
    if [[ -f "${nginx_dir}/conf.d/just1k-xhttp-upstreams.conf" && ! -L "${nginx_dir}/conf.d/just1k-xhttp-upstreams.conf" ]]; then
        prev_ngx_up_bak="$(mktemp /tmp/just1k_ngx_up_bak.XXXXXX 2>/dev/null || true)"
        if [[ -n "$prev_ngx_up_bak" ]]; then
            cp -f "${nginx_dir}/conf.d/just1k-xhttp-upstreams.conf" "$prev_ngx_up_bak" 2>/dev/null || { rm -f "$prev_ngx_up_bak" 2>/dev/null || true; prev_ngx_up_bak=""; }
        fi
    fi
    local prev_ngx_fb_bak=""
    if [[ -f "${nginx_dir}/sites-available/just1k-fallback80.conf" && ! -L "${nginx_dir}/sites-available/just1k-fallback80.conf" ]]; then
        prev_ngx_fb_bak="$(mktemp /tmp/just1k_ngx_fb_bak.XXXXXX 2>/dev/null || true)"
        if [[ -n "$prev_ngx_fb_bak" ]]; then
            cp -f "${nginx_dir}/sites-available/just1k-fallback80.conf" "$prev_ngx_fb_bak" 2>/dev/null || { rm -f "$prev_ngx_fb_bak" 2>/dev/null || true; prev_ngx_fb_bak=""; }
        fi
    fi
    local prev_ngx_api_bak=""
    if [[ -f "${nginx_dir}/sites-available/just1k-vless-api.conf" && ! -L "${nginx_dir}/sites-available/just1k-vless-api.conf" ]]; then
        prev_ngx_api_bak="$(mktemp /tmp/just1k_ngx_api_bak.XXXXXX 2>/dev/null || true)"
        if [[ -n "$prev_ngx_api_bak" ]]; then
            cp -f "${nginx_dir}/sites-available/just1k-vless-api.conf" "$prev_ngx_api_bak" 2>/dev/null || { rm -f "$prev_ngx_api_bak" 2>/dev/null || true; prev_ngx_api_bak=""; }
        fi
    fi
    local had_ngx_hub_enabled="false"
    [[ -e "${nginx_dir}/sites-enabled/just1k-ru-hub.conf" || -L "${nginx_dir}/sites-enabled/just1k-ru-hub.conf" ]] && had_ngx_hub_enabled="true"
    local had_ngx_up_conf="false"
    [[ -e "${nginx_dir}/conf.d/just1k-xhttp-upstreams.conf" || -L "${nginx_dir}/conf.d/just1k-xhttp-upstreams.conf" ]] && had_ngx_up_conf="true"
    local had_ngx_fb_enabled="false"
    [[ -e "${nginx_dir}/sites-enabled/just1k-fallback80.conf" || -L "${nginx_dir}/sites-enabled/just1k-fallback80.conf" ]] && had_ngx_fb_enabled="true"

    _restore_apply_backups() {
        if [[ -n "$prev_xray_cfg_bak" && -f "$prev_xray_cfg_bak" ]]; then
            cp -f "$prev_xray_cfg_bak" "$xray_cfg" 2>/dev/null || true
            if declare -F ensure_xray_config_permissions >/dev/null 2>&1; then
                ensure_xray_config_permissions "$xray_cfg"
            fi
        fi
        if [[ -n "$prev_ngx_hub_bak" && -f "$prev_ngx_hub_bak" ]]; then
            cp -f "$prev_ngx_hub_bak" "${nginx_dir}/sites-available/just1k-ru-hub.conf" 2>/dev/null || true
        fi
        if [[ "$had_ngx_hub_enabled" == "true" && -f "${nginx_dir}/sites-available/just1k-ru-hub.conf" ]]; then
            ln -sf "${nginx_dir}/sites-available/just1k-ru-hub.conf" "${nginx_dir}/sites-enabled/just1k-ru-hub.conf" 2>/dev/null || true
        elif [[ "$had_ngx_hub_enabled" == "false" ]]; then
            rm -f "${nginx_dir}/sites-enabled/just1k-ru-hub.conf" 2>/dev/null || true
        fi
        if [[ -n "$prev_ngx_up_bak" && -f "$prev_ngx_up_bak" ]]; then
            cp -f "$prev_ngx_up_bak" "${nginx_dir}/conf.d/just1k-xhttp-upstreams.conf" 2>/dev/null || true
        elif [[ "$had_ngx_up_conf" == "false" ]]; then
            rm -f "${nginx_dir}/conf.d/just1k-xhttp-upstreams.conf" 2>/dev/null || true
        fi
        if [[ -n "$prev_ngx_fb_bak" && -f "$prev_ngx_fb_bak" ]]; then
            cp -f "$prev_ngx_fb_bak" "${nginx_dir}/sites-available/just1k-fallback80.conf" 2>/dev/null || true
        fi
        if [[ "$had_ngx_fb_enabled" == "true" && -f "${nginx_dir}/sites-available/just1k-fallback80.conf" ]]; then
            ln -sf "${nginx_dir}/sites-available/just1k-fallback80.conf" "${nginx_dir}/sites-enabled/just1k-fallback80.conf" 2>/dev/null || true
        elif [[ "$had_ngx_fb_enabled" == "false" ]]; then
            rm -f "${nginx_dir}/sites-enabled/just1k-fallback80.conf" 2>/dev/null || true
        fi
        if [[ -n "$prev_ngx_api_bak" && -f "$prev_ngx_api_bak" ]]; then
            cp -f "$prev_ngx_api_bak" "${nginx_dir}/sites-available/just1k-vless-api.conf" 2>/dev/null || true
        fi
    }

    _cleanup_apply_backups() {
        rm -f "$prev_xray_cfg_bak" "$prev_ngx_hub_bak" "$prev_ngx_up_bak" "$prev_ngx_fb_bak" "$prev_ngx_api_bak" 2>/dev/null || true
    }

    local nginx_cfg_hash_before=""
    nginx_cfg_hash_before="$(_nginx_config_fingerprint "$nginx_dir")"

    apply_node_sysctl_hardening
    _sync_all_role_certs
    if ! assemble_v2_hub_config; then
        LAST_APPLY_ERROR="assemble_v2_hub_config_failed"
        _cleanup_apply_backups
        return 1
    fi

    local xray_cfg_hash_after=""
    if [[ -f "$xray_cfg" ]]; then
        xray_cfg_hash_after="$(sha256sum "$xray_cfg" 2>/dev/null | awk '{print $1}')"
    fi
    local nginx_cfg_hash_after=""
    nginx_cfg_hash_after="$(_nginx_config_fingerprint "$nginx_dir")"

    if ! nginx -t >/dev/null 2>&1; then
        nginx -t || true
        _restore_apply_backups
        _cleanup_apply_backups
        LAST_APPLY_ERROR="nginx_test_failed"
        warn "Ошибка синтаксиса Nginx при применении конфигурации роли ${role}."
        return 1
    fi

    if declare -F ensure_nginx_nofile_limits >/dev/null 2>&1; then
        ensure_nginx_nofile_limits
    fi
    deploy_xray_systemd_service

    local effective_applied_hash="${applied_hash:-$xray_cfg_hash_before}"
    local xray_changed_or_stopped=0
    local xray_restart_deferred=0
    if [[ -z "$effective_applied_hash" || -z "$xray_cfg_hash_after" || "$effective_applied_hash" != "$xray_cfg_hash_after" ]] || ! systemctl is-active --quiet xray; then
        xray_changed_or_stopped=1
    fi
    if [[ $xray_changed_or_stopped -eq 1 ]]; then
        if [[ "${JUST1KNODE_DEFER_XRAY_RESTART:-0}" == "1" ]] && systemctl is-active --quiet xray 2>/dev/null; then
            xray_restart_deferred=1
            log "Перезапуск Xray отложен до завершения обновления ядра."
        else
            if ! systemctl restart xray || ! systemctl is-active --quiet xray; then
                _restore_apply_backups
                systemctl reload nginx 2>/dev/null || systemctl restart nginx 2>/dev/null || true
                systemctl restart xray 2>/dev/null || true
                _cleanup_apply_backups
                LAST_APPLY_ERROR="xray_restart_failed"
                warn "Не удалось перезапустить службу Xray с новой конфигурацией!"
                return 1
            fi
            _write_applied_xray_hash "$xray_cfg_hash_after"
        fi
    elif [[ -z "$applied_hash" ]]; then
        _write_applied_xray_hash "$xray_cfg_hash_after"
    fi

    local nginx_needs_reload=0
    if [[ "${NGINX_NEEDS_NOFILE_RESTART:-0}" == "1" ]] || [[ -z "$nginx_cfg_hash_before" || "$nginx_cfg_hash_before" != "$nginx_cfg_hash_after" ]] || ! systemctl is-active --quiet nginx; then
        nginx_needs_reload=1
    fi

    if [[ $xray_restart_deferred -eq 1 ]]; then
        _cleanup_deferred_ngx_backups
        _DEFERRED_NGX_DIR="$nginx_dir"
        _DEFERRED_NGX_HUB_BAK="$prev_ngx_hub_bak"
        _DEFERRED_NGX_UP_BAK="$prev_ngx_up_bak"
        _DEFERRED_NGX_FB_BAK="$prev_ngx_fb_bak"
        _DEFERRED_NGX_API_BAK="$prev_ngx_api_bak"
        _DEFERRED_HAD_NGX_HUB="$had_ngx_hub_enabled"
        _DEFERRED_HAD_NGX_UP="$had_ngx_up_conf"
        _DEFERRED_HAD_NGX_FB="$had_ngx_fb_enabled"
        JUST1KNODE_DEFERRED_NGINX_RELOAD="$nginx_needs_reload"
        JUST1KNODE_DEFERRED_NGINX_RESTART="${NGINX_NEEDS_NOFILE_RESTART:-0}"
        rm -f "$prev_xray_cfg_bak" 2>/dev/null || true
        log "Перезагрузка Nginx отложена до завершения обновления ядра Xray."
    else
        if [[ "${NGINX_NEEDS_NOFILE_RESTART:-0}" == "1" ]]; then
            systemctl restart nginx 2>/dev/null || systemctl reload nginx 2>/dev/null || true
        elif [[ $nginx_needs_reload -eq 1 ]]; then
            systemctl reload nginx 2>/dev/null || systemctl restart nginx 2>/dev/null || true
        fi
        ensure_xray_api_healthy 1 || warn "Служба xray-api не ответила вовремя."
        ping_xray_api_health
        _cleanup_apply_backups
    fi

    if declare -F deploy_geodata_update_timer >/dev/null 2>&1; then
        deploy_geodata_update_timer "$role" || true
    fi

    heal_node_firewall_and_stealth

    if [[ "$role" == "exit_node" || "$role" == "ru_hub" || "$(get_state_val "abuse_protection" "disabled")" == "enabled" ]]; then
        apply_antiabuse_protection >/dev/null 2>&1 || warn "Не удалось применить правила anti-abuse."
    fi
    return 0
}

heal_v2_role_config() {
    local role
    role="$(get_state_val "role" "unconfigured")"
    if [[ "$role" != "ru_hub" && "$role" != "eu_hub" && "$role" != "exit_node" ]]; then
        return 0
    fi
    if ! apply_v2_hub_configuration; then
        warn "Авто-восстановление конфигурации для роли ${role} завершилось с предупреждением."
        return 1
    fi
    return 0
}

apply_pending_node_updates() {
    check_root
    init_state_dir
    if declare -F acquire_just1knode_lock >/dev/null 2>&1; then
        acquire_just1knode_lock
    fi

    local state_dir="${STATE_DIR:-/etc/just1knode}"
    local api_state_dir="${API_STATE_DIR:-${state_dir}/api}"
    local pending_file="${APPLY_PENDING_PATH:-${api_state_dir}/.apply_pending}"
    local running_file="${state_dir}/.apply_running"
    local result_file="${state_dir}/last_apply.json"

    local rc=0
    local role="unconfigured"
    local max_passes=3
    local pass=0

    # shellcheck disable=SC2329
    _cleanup_aborted_apply() {
        trap - EXIT TERM INT
        rm -f "$running_file" 2>/dev/null || true
        python3 - "$result_file" "1" "${role:-unconfigured}" "${LAST_APPLY_ERROR:-apply_aborted_or_timeout}" <<'PYEOF' 2>/dev/null || true
import json, os, sys, tempfile, time
out_path, rc_str, role_val, err_msg = sys.argv[1:5]
d = os.path.dirname(os.path.abspath(out_path))
os.makedirs(d, exist_ok=True)
fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
payload = {"ok": False, "rc": int(rc_str), "role": role_val, "ts": int(time.time()), "error": err_msg}
with os.fdopen(fd, "w", encoding="utf-8") as f:
    json.dump(payload, f, indent=2)
    f.flush()
os.chmod(tmp, 0o644)
os.replace(tmp, out_path)
PYEOF
    }
    # shellcheck disable=SC2329
    _on_abort_signal() {
        _cleanup_aborted_apply
        if declare -F release_just1knode_lock >/dev/null 2>&1; then
            release_just1knode_lock 2>/dev/null || true
        fi
        exit 130
    }
    trap _cleanup_aborted_apply EXIT
    trap _on_abort_signal TERM INT

    while [[ $pass -lt $max_passes ]]; do
        pass=$((pass + 1))
        if [[ -L "$pending_file" ]]; then
            warn "Обнаружен symlink ${pending_file} — удаление."
            rm -f "$pending_file" 2>/dev/null || true
        elif [[ -f "$pending_file" ]]; then
            if [[ -L "$running_file" ]]; then
                rm -f "$running_file" 2>/dev/null || true
            fi
            mv -f "$pending_file" "$running_file" 2>/dev/null || true
            if [[ -f "$running_file" && ! -L "$running_file" ]]; then
                chown -h root:xrayapi "$running_file" 2>/dev/null || true
                chmod 644 "$running_file" 2>/dev/null || true
                touch -h "$running_file" 2>/dev/null || touch "$running_file" 2>/dev/null || true
            fi
        fi

        rc=0
        LAST_APPLY_ERROR=""
        role="$(get_state_val "role" "unconfigured")"
        if [[ "$role" == "ru_hub" || "$role" == "eu_hub" || "$role" == "exit_node" ]]; then
            apply_v2_hub_configuration || rc=$?
        else
            _sync_all_role_certs
            setup_base_api_nginx || rc=$?
            [[ "$rc" -ne 0 ]] && LAST_APPLY_ERROR="setup_base_api_nginx_failed"
            heal_node_firewall_and_stealth || true
        fi

        rm -f "$running_file" 2>/dev/null || true
        [[ "$rc" -eq 0 && -f "$pending_file" ]] || break
    done

    trap - EXIT TERM INT
    if declare -F release_just1knode_lock >/dev/null 2>&1; then
        release_just1knode_lock 2>/dev/null || true
    fi

    python3 - "$result_file" "$rc" "$role" "${LAST_APPLY_ERROR:-}" <<'PYEOF' 2>/dev/null || true
import json, os, sys, tempfile, time
out_path, rc_str, role, err_msg = sys.argv[1:5]
d = os.path.dirname(os.path.abspath(out_path))
os.makedirs(d, exist_ok=True)
fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
payload = {"ok": rc_str == "0", "rc": int(rc_str), "role": role, "ts": int(time.time())}
if err_msg and rc_str != "0":
    payload["error"] = err_msg
with os.fdopen(fd, "w", encoding="utf-8") as f:
    json.dump(payload, f, indent=2)
    f.flush()
os.chmod(tmp, 0o644)
os.replace(tmp, out_path)
PYEOF
    return "$rc"
}

role_display_name() {
    local r="${1:-unconfigured}"
    case "$r" in
        ru_hub) echo "🇷🇺 РУ ХАБ" ;;
        eu_hub) echo "🌍 Зарубежный ХАБ" ;;
        exit_node) echo "🚀 Выходная НОДА" ;;
        *) echo "⚪ Не выбрана" ;;
    esac
}

_reset_eu_bridge_state_vals() {
    set_state_val "relay_port" "443"
    set_state_val "bridge_transport" "vision"
    set_state_val "bridge_fp" "hellochrome_155"
    set_state_val "bridge_xhttp_path" ""
}

change_role_guarded() {
    check_root
    init_state_dir
    local mod_cnt
    mod_cnt="$(count_enabled_modules)"
    if [[ "${mod_cnt:-0}" -gt 0 ]]; then
        warn "Смена роли запрещена: установлено модулей — ${mod_cnt}."
        echo -e "  ${YELLOW}Удалите все модули перед сменой роли.${NC}"
        return 1
    fi

    local cur_role
    cur_role="$(get_state_val "role" "unconfigured")"
    if [[ "$cur_role" == "unconfigured" ]]; then
        select_role_wizard
        return $?
    fi

    local confirm=""
    read -rp "Сбросить текущую роль '$(role_display_name "$cur_role")' и выбрать новую? [y/N]: " confirm || true
    if [[ ! "$confirm" =~ ^[Yy]$ ]]; then
        info "Смена роли отменена."
        return 0
    fi

    set_state_val "role" "unconfigured"
    _reset_eu_bridge_state_vals
    save_links_json "{}"
    rm -f "${NGINX_CONF_DIR:-/etc/nginx}/sites-enabled/just1k-ru-hub.conf" \
          "${NGINX_CONF_DIR:-/etc/nginx}/sites-available/just1k-ru-hub.conf" \
          "${NGINX_CONF_DIR:-/etc/nginx}/sites-enabled/just1k-origin.conf" \
          "${NGINX_CONF_DIR:-/etc/nginx}/sites-available/just1k-origin.conf" \
          "${NGINX_CONF_DIR:-/etc/nginx}/sites-enabled/just1k-fallback80.conf" \
          "${NGINX_CONF_DIR:-/etc/nginx}/conf.d/xhttp-map.conf" \
          "${NGINX_CONF_DIR:-/etc/nginx}/conf.d/just1k-xhttp-upstreams.conf" \
          "${NGINX_CONF_DIR:-/etc/nginx}/just1k-stream443.conf" 2>/dev/null || true
    rm -f "${XRAY_CONFIG:-/usr/local/etc/xray/config.json}" 2>/dev/null || true
    if declare -F deploy_geodata_update_timer >/dev/null 2>&1; then
        deploy_geodata_update_timer "unconfigured" || true
    fi
    ensure_xray_stub_config
    if command -v systemctl >/dev/null 2>&1; then
        systemctl reload nginx 2>/dev/null || true
        systemctl restart xray 2>/dev/null || true
        systemctl try-restart xray-api 2>/dev/null || true
    fi
    heal_node_firewall_and_stealth
    log "✔ Роль сброшена. Выберите новую роль сервера."
    select_role_wizard
    return $?
}

select_role_wizard() {
    check_root
    init_state_dir

    local new_role="${JUST1KNODE_ROLE:-}"
    local input_dom="${JUST1KNODE_DOMAIN:-}"
    local non_interactive=0

    if [[ -n "$new_role" && -n "$input_dom" ]]; then
        non_interactive=1
        case "$new_role" in
            ru_hub|eu_hub|exit_node) ;;
            *) warn "Недопустимая роль в JUST1KNODE_ROLE: '$new_role'. Допустимы: ru_hub, eu_hub, exit_node."; return 1 ;;
        esac
        input_dom="$(normalize_domain "$input_dom" 2>/dev/null || echo "$input_dom")"
        if ! validate_fqdn "$input_dom" 2>/dev/null; then
            warn "Некорректный домен в JUST1KNODE_DOMAIN: '$input_dom'."
            return 1
        fi
    else
        while true; do
            clear
            title "ВЫБОР РОЛИ СЕРВЕРА JUST1KNODE v2"
            echo -e "  ${BOLD}[1]${NC} 🇷🇺 ${BOLD}РУ ХАБ${NC}           — входной узел (VLESS TLS / VLESS XHTTP + CDN + мост в ЕС)"
            echo -e "  ${BOLD}[2]${NC} 🌍 ${BOLD}Зарубежный ХАБ${NC}  — чистый транзитный мост (443 от РУ ХАБов -> Выходные НОДЫ)"
            echo -e "  ${BOLD}[3]${NC} 🚀 ${BOLD}Выходная НОДА${NC}   — финальный выход (443 от хабов -> Freedom + Anti-Abuse)"
            echo ""

            local r_choice=""
            read -rp "Выберите роль [1-3]: " r_choice || true
            case "$r_choice" in
                1) new_role="ru_hub"; break ;;
                2) new_role="eu_hub"; break ;;
                3) new_role="exit_node"; break ;;
                *) warn "Выбор роли обязателен. Сервер не может функционировать без роли." ;;
            esac
        done

        local cur_dom
        cur_dom="$(get_state_val "domain" "")"
        [[ "$cur_dom" == "-" ]] && cur_dom=""
        while true; do
            if [[ -n "$cur_dom" ]]; then
                read -rp "Домен [Enter для '$cur_dom']: " input_dom || true
                input_dom="${input_dom:-$cur_dom}"
            else
                read -rp "Домен (FQDN): " input_dom || true
            fi
            input_dom="$(normalize_domain "$input_dom" 2>/dev/null || echo "$input_dom")"
            if [[ -n "$input_dom" ]] && validate_fqdn "$input_dom" 2>/dev/null; then
                break
            fi
            warn "Введите корректное доменное имя (например, assets.example.com)."
        done
    fi

    echo ""
    echo -e "  Роль:  ${CYAN}$(role_display_name "$new_role")${NC}"
    echo -e "  Домен: ${CYAN}${input_dom}${NC}"
    echo -e "  SSL:   ${DIM:-}Let's Encrypt (автоматический выпуск сертификата для домена)${NC}"
    echo ""
    if [[ $non_interactive -eq 0 ]]; then
        local confirm=""
        read -rp "Подтвердите (y/n): " confirm || true
        if [[ ! "$confirm" =~ ^[Yy]$ ]]; then
            info "Настройка роли отменена."
            return 1
        fi
    fi

    if ! ensure_domain_ssl_auto "$input_dom"; then
        warn "Не удалось подготовить TLS-сертификат для '${input_dom}'."
        return 1
    fi

    set_state_val "role" "$new_role"
    set_state_val "domain" "$input_dom"
    set_state_val "api_url" "https://${input_dom}:8444"
    set_state_json_val "modules" "{}"
    save_links_json "{}"

    if [[ "$new_role" == "eu_hub" || "$new_role" == "exit_node" ]]; then
        local t_uuid
        t_uuid="$(get_state_val "tunnel_uuid" "")"
        if [[ -z "$t_uuid" || "$t_uuid" == "-" ]]; then
            t_uuid="$(python3 -c 'import uuid; print(uuid.uuid4())')"
            set_state_val "tunnel_uuid" "$t_uuid"
        fi
    fi

    if [[ "$new_role" == "ru_hub" ]]; then
        _reset_eu_bridge_state_vals
        setup_base_api_nginx || true
        if command -v systemctl >/dev/null 2>&1; then
            systemctl try-restart xray-api 2>/dev/null || true
        fi
        heal_node_firewall_and_stealth
        log "✔ Роль 'РУ ХАБ' активирована! Выберите транспортные модули."
        ru_hub_menu
    elif [[ "$new_role" == "eu_hub" ]]; then
        _reset_eu_bridge_state_vals
        if ! apply_v2_hub_configuration; then
            warn "Ошибка активации Зарубежного ХАБа."
            return 1
        fi
        log "✔ Роль 'Зарубежный ХАБ' активирована!"
        eu_hub_menu
    elif [[ "$new_role" == "exit_node" ]]; then
        _reset_eu_bridge_state_vals
        if ! apply_v2_hub_configuration; then
            warn "Ошибка активации Выходной НОДы."
            return 1
        fi
        log "✔ Роль 'Выходная НОДА' активирована!"
        exit_node_menu
    fi
    return 0
}
