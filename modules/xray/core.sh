#!/usr/bin/env bash
# =============================================================================
# JUST1KNODE - Модуль Xray Core (modules/xray/core.sh)
# =============================================================================

XRAY_VERSION_PINNED="${XRAY_VERSION_PINNED:-26.12.22}"
XRAY_SHA256_64="70d9c5eaee8950b117c1a00ee118ae1e65d3bfd4217c7447a4b37b0cb9d7d34e"
XRAY_SHA256_ARM64="8285bb6947cd549abdee391ec022860bdf1230a410b4fc57bd2ecbedbe9c4bd6"

XRAY_BIN="${XRAY_BIN:-/usr/local/bin/xray}"
XRAY_CONFIG_DIR="${XRAY_CONFIG_DIR:-/usr/local/etc/xray}"
XRAY_CONFIG="${XRAY_CONFIG:-${XRAY_CONFIG_DIR}/config.json}"
XRAY_SHARE_DIR="${XRAY_SHARE_DIR:-/usr/local/share/xray}"
SYSTEMD_SYSTEM_DIR="${SYSTEMD_SYSTEM_DIR:-/etc/systemd/system}"

download_and_verify_xray() {
    local target_zip="$1"
    local arch
    arch="$(get_arch)"
    local url="https://github.com/XTLS/Xray-core/releases/download/v${XRAY_VERSION_PINNED}/Xray-linux-${arch}.zip"
    local expected_hash="$XRAY_SHA256_64"
    if [[ "$arch" == "arm64-v8a" ]]; then
        expected_hash="$XRAY_SHA256_ARM64"
    fi

    log "Скачивание Xray-core v${XRAY_VERSION_PINNED} (${arch})..."
    if ! curl -fsSL --connect-timeout 15 --max-time 120 "$url" -o "$target_zip"; then
        error "Не удалось скачать Xray-core по адресу: $url"
    fi

    log "Проверка контрольной суммы SHA-256..."
    local actual_hash
    actual_hash="$(sha256sum "$target_zip" | awk '{print $1}')"
    if [[ "$actual_hash" != "$expected_hash" ]]; then
        rm -f "$target_zip"
        error "Контрольная сумма SHA-256 не совпадает! Ожидалось: $expected_hash, получено: $actual_hash"
    fi
    log "Верификация SHA-256 успешно пройдена."
}

install_xray_binaries() {
    local tmp_zip
    tmp_zip="$(mktemp /tmp/xray_install.XXXXXX.zip 2>/dev/null || mktemp)"
    download_and_verify_xray "$tmp_zip"

    mkdir -p "$XRAY_CONFIG_DIR" "$XRAY_SHARE_DIR" "$(dirname "$XRAY_BIN")"
    unzip -q -o "$tmp_zip" xray -d "$(dirname "$XRAY_BIN")"
    local _cur_role=""
    if declare -F get_state_val >/dev/null 2>&1; then
        _cur_role="$(get_state_val "role" "unconfigured" 2>/dev/null || echo "unconfigured")"
    fi
    if [[ "$_cur_role" == "ru_hub" || "$_cur_role" == "unconfigured" ]]; then
        if [[ ! -f "${XRAY_SHARE_DIR}/geoip.dat" || ! -f "${XRAY_SHARE_DIR}/geosite.dat" ]]; then
            unzip -q -o "$tmp_zip" geoip.dat geosite.dat -d "$XRAY_SHARE_DIR/" || true
        fi
    fi
    rm -f "$tmp_zip"
    chmod +x "$XRAY_BIN"
}

deploy_xray_systemd_service() {
    mkdir -p "${SYSTEMD_SYSTEM_DIR}"
    local mem_mb=1024 gomem_mb=512 mem_high_mb=700 mem_max_mb=820
    if [[ -r /proc/meminfo ]]; then
        local mem_kb=""
        mem_kb="$(awk '/^MemTotal:/ {print $2; exit}' /proc/meminfo 2>/dev/null || true)"
        if [[ "$mem_kb" =~ ^[0-9]+$ ]] && (( mem_kb > 0 )); then
            mem_mb=$(( mem_kb / 1024 ))
        fi
    fi
    gomem_mb=$(( mem_mb * 45 / 100 ))
    (( gomem_mb < 320 )) && gomem_mb=320
    (( gomem_mb > 1536 )) && gomem_mb=1536
    mem_high_mb=$(( mem_mb * 55 / 100 ))
    (( mem_high_mb < 400 )) && mem_high_mb=400
    (( mem_high_mb < gomem_mb + 64 )) && mem_high_mb=$(( gomem_mb + 64 ))
    mem_max_mb=$(( mem_mb * 65 / 100 ))
    (( mem_max_mb < 512 )) && mem_max_mb=512
    (( mem_max_mb < mem_high_mb + 96 )) && mem_max_mb=$(( mem_high_mb + 96 ))

    cat > "${SYSTEMD_SYSTEM_DIR}/xray.service" <<EOF
[Unit]
Description=Xray Service
Documentation=https://github.com/xtls
After=network.target nss-lookup.target

[Service]
User=root
CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_BIND_SERVICE
AmbientCapabilities=CAP_NET_ADMIN CAP_NET_BIND_SERVICE
NoNewPrivileges=true
Environment=GOMEMLIMIT=${gomem_mb}MiB
ExecStart=${XRAY_BIN} run -config ${XRAY_CONFIG}
Restart=on-failure
LimitNPROC=10000
LimitNOFILE=1000000
MemoryHigh=${mem_high_mb}M
MemoryMax=${mem_max_mb}M

[Install]
WantedBy=multi-user.target
EOF

    systemctl daemon-reload
    systemctl enable xray
}

update_xray_core() {
    title "ОБНОВЛЕНИЕ ЯДРА XRAY-CORE"
    check_root
    init_state_dir

    local current_ver
    current_ver="$($XRAY_BIN version 2>/dev/null | awk 'NR==1 {print $2}' || true)"
    log "Текущая версия Xray: ${current_ver:-не установлена}"

    local force_update=0
    if [[ "${1:-}" == "--force" || "${1:-}" == "-f" || "${FORCE:-}" == "1" ]]; then
        force_update=1
    fi

    if [[ $force_update -eq 0 && -n "$current_ver" && "$current_ver" == "$XRAY_VERSION_PINNED" ]]; then
        log "Ядро Xray уже обновлено до версии ${current_ver}. Обновление не требуется."
        return 0
    fi

    local tmp_dir
    tmp_dir="$(mktemp -d /tmp/xray_update.XXXXXX 2>/dev/null || mktemp -d)"
    local tmp_zip="${tmp_dir}/xray.zip"
    local tmp_extract="${tmp_dir}/extract"
    mkdir -p "$tmp_extract"
    download_and_verify_xray "$tmp_zip"

    unzip -q -o "$tmp_zip" xray -d "${tmp_extract}/"
    unzip -q -o "$tmp_zip" geoip.dat geosite.dat -d "${tmp_extract}/" 2>/dev/null || true
    chmod +x "${tmp_extract}/xray"

    log "Проверка текущей конфигурации новым бинарником..."
    if "${tmp_extract}/xray" run -test -config "$XRAY_CONFIG"; then
        log "Тест пройден успешно. Создание резервной копии старого бинарника..."
        create_backup "$XRAY_BIN"
        local backup_bin="${LAST_BACKUP_PATH:-}"

        log "Применение обновления..."
        install -m 755 "${tmp_extract}/xray" "$XRAY_BIN"
        local xray_asset_dir="${XRAY_SHARE_DIR:-/usr/local/share/xray}"
        mkdir -p "$xray_asset_dir"
        local _cur_role=""
        if declare -F get_state_val >/dev/null 2>&1; then
            _cur_role="$(get_state_val "role" "unconfigured" 2>/dev/null || echo "unconfigured")"
        fi
        for dat_f in geoip.dat geosite.dat; do
            if [[ -f "${tmp_extract}/${dat_f}" ]] && [[ "$_cur_role" != "ru_hub" || ! -f "${xray_asset_dir}/${dat_f}" ]]; then
                install -m 644 "${tmp_extract}/${dat_f}" "${xray_asset_dir}/${dat_f}" 2>/dev/null || true
            fi
        done
        set +e
        systemctl restart xray
        local restart_rc=$?
        set -e

        if [[ $restart_rc -eq 0 ]] && systemctl is-active --quiet xray; then
            if [[ -f "$XRAY_CONFIG" ]] && declare -F _write_applied_xray_hash >/dev/null 2>&1; then
                local _xray_cfg_hash=""
                _xray_cfg_hash="$(sha256sum "$XRAY_CONFIG" 2>/dev/null | awk '{print $1}' || true)"
                [[ -n "$_xray_cfg_hash" ]] && _write_applied_xray_hash "$_xray_cfg_hash"
            fi
            if ! ensure_xray_api_healthy; then
                warn "Внимание: служба xray-api не смогла запуститься после перезапуска Xray!"
            fi
            ping_xray_api_health
            log "Обновление завершено успешно! Версия: $($XRAY_BIN version | head -n 1)"
        else
            warn "Xray не запустился после обновления! Выполняем откат на предыдущую версию..."
            local xray_rb_ok=false
            if [[ -f "$backup_bin" ]]; then
                install -m 755 "$backup_bin" "$XRAY_BIN"
                if systemctl restart xray 2>/dev/null && systemctl is-active --quiet xray 2>/dev/null; then
                    xray_rb_ok=true
                    log "Откат на предыдущую версию успешно выполнен и подтвержден."
                fi
            fi
            if [[ "$xray_rb_ok" != "true" ]]; then
                warn "Служба Xray не смогла перезапуститься после отката на резервную копию!"
            fi
            rm -rf "$tmp_dir"
            error "Обновление прервано из-за сбоя запуска службы."
        fi
    else
        rm -rf "$tmp_dir"
        error "Тест новой версии провалился. Обновление отменено."
    fi
    rm -rf "$tmp_dir"
}

update_xray_geodata() {
    local quiet=0
    if [[ "${1:-}" == "--quiet" || "${1:-}" == "-q" ]]; then
        quiet=1
    fi
    check_root

    local xray_bin="${XRAY_BIN:-/usr/local/bin/xray}"
    local xray_cfg="${XRAY_CONFIG:-/usr/local/etc/xray/config.json}"
    local asset_dir="${XRAY_SHARE_DIR:-/usr/local/share/xray}"
    local base_url="${XRAY_GEODATA_BASE_URL:-https://github.com/XTLS/Xray-rules-dat/releases/latest/download}"

    [[ -x "$xray_bin" ]] || return 0
    mkdir -p "$asset_dir"

    local tmp_dir
    tmp_dir="$(mktemp -d /tmp/xray_geodata.XXXXXX 2>/dev/null || mktemp -d)"
    local updated=0
    local failed=0
    local spec src_name dest_name expected_hash current_hash new_hash

    for spec in "geoip-lite.dat:geoip.dat" "geosite.dat:geosite.dat"; do
        src_name="${spec%%:*}"
        dest_name="${spec#*:}"
        expected_hash="$(curl -fsSL --connect-timeout 10 --max-time 30 "${base_url}/${src_name}.sha256sum" 2>/dev/null | awk 'NR==1 {print $1}' | tr -cd '0-9a-fA-F' || true)"
        if [[ ! "$expected_hash" =~ ^[0-9a-fA-F]{64}$ ]]; then
            failed=$((failed + 1))
            [[ $quiet -eq 0 ]] && warn "Не удалось получить SHA-256 для ${src_name}; обновление ${dest_name} пропущено."
            continue
        fi

        if [[ -f "${asset_dir}/${dest_name}" ]]; then
            current_hash="$(sha256sum "${asset_dir}/${dest_name}" 2>/dev/null | awk '{print $1}' || true)"
            if [[ "${current_hash,,}" == "${expected_hash,,}" ]]; then
                cp -f "${asset_dir}/${dest_name}" "${tmp_dir}/${dest_name}" 2>/dev/null || true
                continue
            fi
        fi

        if ! curl -fsSL --connect-timeout 15 --max-time 120 "${base_url}/${src_name}" -o "${tmp_dir}/${dest_name}" 2>/dev/null; then
            failed=$((failed + 1))
            [[ $quiet -eq 0 ]] && warn "Не удалось скачать ${src_name}; используется текущая версия ${dest_name}."
            rm -f "${tmp_dir}/${dest_name}"
            continue
        fi

        new_hash="$(sha256sum "${tmp_dir}/${dest_name}" 2>/dev/null | awk '{print $1}' || true)"
        if [[ "${new_hash,,}" != "${expected_hash,,}" ]]; then
            failed=$((failed + 1))
            warn "Контрольная сумма SHA-256 для ${dest_name} не совпадает! Файл отклонён."
            rm -f "${tmp_dir}/${dest_name}"
            continue
        fi
        updated=1
    done

    if [[ $updated -eq 0 ]]; then
        rm -rf "$tmp_dir" 2>/dev/null || true
        if [[ $failed -gt 0 ]]; then
            [[ $quiet -eq 0 ]] && warn "Не удалось проверить/скачать обновления гео-баз (ошибок: ${failed}); используются локальные файлы."
            return 1
        fi
        [[ $quiet -eq 0 ]] && log "Гео-базы geoip.dat / geosite.dat уже актуальны."
        return 0
    fi

    # Дополняем временный каталог отсутствующим вторым файлом для корректного xray run -test
    for dest_name in geoip.dat geosite.dat; do
        if [[ ! -f "${tmp_dir}/${dest_name}" && -f "${asset_dir}/${dest_name}" ]]; then
            cp -f "${asset_dir}/${dest_name}" "${tmp_dir}/${dest_name}" 2>/dev/null || true
        fi
    done

    if [[ -f "$xray_cfg" ]]; then
        if ! XRAY_LOCATION_ASSET="$tmp_dir" "$xray_bin" run -test -format json -config "$xray_cfg" >/dev/null 2>&1; then
            rm -rf "$tmp_dir" 2>/dev/null || true
            warn "Тест конфигурации Xray с новыми гео-базами не прошёл; откат к текущим файлам."
            return 1
        fi
    fi

    local bak_dir="${tmp_dir}/bak"
    mkdir -p "$bak_dir"
    local install_failed=0
    for dest_name in geoip.dat geosite.dat; do
        [[ -f "${asset_dir}/${dest_name}" ]] && cp -f "${asset_dir}/${dest_name}" "${bak_dir}/${dest_name}" 2>/dev/null || true
        if [[ -f "${tmp_dir}/${dest_name}" ]]; then
            if ! install -m 644 "${tmp_dir}/${dest_name}" "${asset_dir}/${dest_name}" 2>/dev/null; then
                install_failed=1
                break
            fi
        fi
    done

    if [[ $install_failed -ne 0 ]]; then
        for dest_name in geoip.dat geosite.dat; do
            [[ -f "${bak_dir}/${dest_name}" ]] && install -m 644 "${bak_dir}/${dest_name}" "${asset_dir}/${dest_name}" 2>/dev/null || true
        done
        rm -rf "$tmp_dir" 2>/dev/null || true
        warn "Не удалось установить обновлённые гео-базы в ${asset_dir}; выполнен откат."
        return 1
    fi

    if [[ "${JUST1KNODE_DEFER_XRAY_RESTART:-0}" != "1" ]] && command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet xray 2>/dev/null; then
        if ! systemctl restart xray 2>/dev/null || ! systemctl is-active --quiet xray 2>/dev/null; then
            for dest_name in geoip.dat geosite.dat; do
                [[ -f "${bak_dir}/${dest_name}" ]] && install -m 644 "${bak_dir}/${dest_name}" "${asset_dir}/${dest_name}" 2>/dev/null || true
            done
            systemctl restart xray 2>/dev/null || true
            if declare -F ensure_xray_api_healthy >/dev/null 2>&1; then
                ensure_xray_api_healthy 1 || true
            fi
            if declare -F ping_xray_api_health >/dev/null 2>&1; then
                ping_xray_api_health || true
            fi
            rm -rf "$tmp_dir" 2>/dev/null || true
            warn "Сбой перезапуска Xray после обновления гео-баз; выполнен откат."
            return 1
        fi
        if declare -F ensure_xray_api_healthy >/dev/null 2>&1; then
            ensure_xray_api_healthy 1 || true
        fi
        if declare -F ping_xray_api_health >/dev/null 2>&1; then
            ping_xray_api_health || true
        fi
    fi

    rm -rf "$tmp_dir" 2>/dev/null || true
    log "Гео-базы geoip.dat / geosite.dat успешно обновлены."
    return 0
}

deploy_geodata_update_timer() {
    local role="${1:-unconfigured}"
    local systemd_dir="${SYSTEMD_SYSTEM_DIR:-/etc/systemd/system}"
    local global_bin="${JUST1KNODE_GLOBAL_BIN:-/usr/local/bin/just1knode}"
    local svc_file="${systemd_dir}/just1knode-geodata.service"
    local tmr_file="${systemd_dir}/just1knode-geodata.timer"

    if [[ "$role" != "ru_hub" ]]; then
        local had_units=0
        [[ -f "$svc_file" || -f "$tmr_file" ]] && had_units=1
        if command -v systemctl >/dev/null 2>&1; then
            systemctl stop just1knode-geodata.timer 2>/dev/null || true
            systemctl disable just1knode-geodata.timer 2>/dev/null || true
        fi
        rm -f "$svc_file" "$tmr_file" 2>/dev/null || true
        if [[ $had_units -eq 1 ]] && command -v systemctl >/dev/null 2>&1; then
            systemctl daemon-reload 2>/dev/null || true
        fi
        return 0
    fi

    mkdir -p "$systemd_dir" 2>/dev/null || return 0
    cat > "$svc_file" <<EOF
[Unit]
Description=Just1kNode Xray GeoData Weekly Update
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=${global_bin} update geodata --quiet
EOF
    cat > "$tmr_file" <<EOF
[Unit]
Description=Weekly Xray GeoData Update Timer

[Timer]
OnCalendar=weekly
RandomizedDelaySec=6h
Persistent=true

[Install]
WantedBy=timers.target
EOF
    chmod 644 "$svc_file" "$tmr_file" 2>/dev/null || true
    if command -v systemctl >/dev/null 2>&1; then
        systemctl daemon-reload 2>/dev/null || true
        systemctl enable --now just1knode-geodata.timer >/dev/null 2>&1 || true
    fi
}

# Запуск CLI-команды `just1knode update` как transient-юнита systemd: обрыв SSH
# убивает только просмотр лога, а само обновление доходит до конца.
# Внутри юнита (INVOCATION_ID задан systemd) и без systemd-run — обычный запуск.
update_node_detached() {
    local target="${1:-all}"
    shift 2>/dev/null || true
    if [[ -n "${INVOCATION_ID:-}" ]] || [[ ! -d /run/systemd/system ]] || ! command -v systemd-run >/dev/null 2>&1; then
        update_node "$target" "$@"
        return
    fi
    check_root

    local unit="just1knode-update"
    local log_file="/var/log/just1knode-update.log"
    local bin_path="${INSTALL_DIR:-/opt/just1knode}/just1knode.sh"
    [[ -x "$bin_path" ]] || bin_path="/usr/local/bin/just1knode"

    if systemctl is-active --quiet "${unit}.service"; then
        error "Обновление уже выполняется. Лог: tail -f ${log_file}"
        return 1
    fi

    touch "$log_file" && chmod 600 "$log_file"
    : > "$log_file"
    info "Обновление запущено как служба ${unit} (переживёт обрыв SSH). Лог: ${log_file}"

    # systemd-юнит не наследует окружение: пробрасываем переопределения путей, веток, версий и прокси
    local -a env_args=()
    local env_name
    while IFS= read -r env_name; do
        env_args+=(-E "$env_name")
    done < <(compgen -e | grep -E '^(JUST1KNODE_|XRAY_|FORCE$|INSTALL_DIR$|STATE_DIR$|STATE_FILE$|CLIENTS_FILE$|LINKS_FILE$|BACKUP_DIR$|BACKUP_RETENTION_COUNT$|LETSENCRYPT_DIR$|NGINX_CONF_DIR$|SYSTEMD_SYSTEM_DIR$|HTTP_PROXY$|HTTPS_PROXY$|http_proxy$|https_proxy$|NO_PROXY$|no_proxy$)' | grep -vx 'JUST1KNODE_INTERACTIVE' || true)

    tail -n 0 -F "$log_file" 2>/dev/null &
    local tail_pid=$!
    trap 'kill "$tail_pid" 2>/dev/null || true; wait "$tail_pid" 2>/dev/null || true; trap - INT TERM; return 130' INT
    trap 'kill "$tail_pid" 2>/dev/null || true; wait "$tail_pid" 2>/dev/null || true; trap - INT TERM; return 143' TERM
    local rc=0
    # shellcheck disable=SC2016
    systemd-run --quiet --wait --collect --unit="$unit" "${env_args[@]}" \
        -p StandardOutput="append:${log_file}" -p StandardError="append:${log_file}" \
        -- /bin/bash -c 'bin="$1" && shift && exec "$bin" update "$@"' _ "$bin_path" "$target" "$@" || rc=$?
    sleep 1
    kill "$tail_pid" 2>/dev/null || true
    wait "$tail_pid" 2>/dev/null || true
    trap - INT TERM
    return "$rc"
}

update_node() {
    local target="${1:-all}"
    shift 2>/dev/null || true

    if [[ "$target" == "core" || "$target" == "xray" ]]; then
        check_root
        init_state_dir
        acquire_just1knode_lock
        trap release_just1knode_lock RETURN EXIT
        update_xray_core "$@"
        local core_rc=$?
        release_just1knode_lock
        trap - RETURN EXIT
        return "$core_rc"
    fi

    if [[ "$target" == "geo" || "$target" == "geodata" ]]; then
        check_root
        init_state_dir
        acquire_just1knode_lock
        trap release_just1knode_lock RETURN EXIT
        update_xray_geodata "$@"
        local geo_rc=$?
        release_just1knode_lock
        trap - RETURN EXIT
        return "$geo_rc"
    fi

    title "КОМПЛЕКСНОЕ ОБНОВЛЕНИЕ УТИЛИТЫ И КОНФИГУРАЦИИ УЗЛА"
    check_root
    init_state_dir
    acquire_just1knode_lock
    trap release_just1knode_lock RETURN EXIT

    info "1/4. Загрузка исходных модулей из репозитория GitHub..."
    local repo_url="${JUST1KNODE_REPO_URL:-https://github.com/justik13/just1knode}"
    local node_dir="${INSTALL_DIR:-/opt/just1knode}"
    local ref="${JUST1KNODE_REF:-${JUST1KNODE_BRANCH:-}}"
    if [[ -z "$ref" && -d "${node_dir}/.git" ]] && command -v git >/dev/null 2>&1; then
        ref="$(git -C "$node_dir" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "")"
        [[ "$ref" == "HEAD" ]] && ref=""
    fi
    ref="${ref:-$(get_state_val "repo_ref" "main")}"
    if [[ ! "$ref" =~ ^[A-Za-z0-9._/-]+$ || "$ref" == *".."* || "$ref" == -* || "$ref" == /* ]]; then
        error "Небезопасный repo_ref '${ref}'. Обновление прервано."
        return 1
    fi
    local tmp_tar
    tmp_tar="$(mktemp /tmp/just1knode_update.XXXXXX.tar.gz 2>/dev/null || mktemp)"
    local tmp_dir
    tmp_dir="$(mktemp -d /tmp/just1knode_update_dir.XXXXXX 2>/dev/null || mktemp -d)"

    local archive_urls=()
    if [[ "$ref" =~ ^[0-9a-fA-F]{7,40}$ ]]; then
        archive_urls+=("${repo_url}/archive/${ref}.tar.gz")
    else
        archive_urls+=(
            "${repo_url}/archive/${ref}.tar.gz"
            "${repo_url}/archive/refs/tags/${ref}.tar.gz"
            "${repo_url}/archive/refs/heads/${ref}.tar.gz"
        )
    fi

    local download_ok=0
    for archive_url in "${archive_urls[@]}"; do
        if curl -fsSL --connect-timeout 15 --max-time 120 "$archive_url" -o "$tmp_tar" 2>/dev/null || wget -q --timeout=120 --tries=2 -O "$tmp_tar" "$archive_url" 2>/dev/null; then
            download_ok=1
            break
        fi
    done

    if [[ $download_ok -eq 1 ]]; then
        info "2/4. Распаковка и проверка целостности архива..."
        local tar_entries tar_verbose
        if ! tar_entries="$(tar -tzf "$tmp_tar" 2>/dev/null)" \
            || [[ -z "$tar_entries" ]] \
            || printf '%s\n' "$tar_entries" | grep -Eq '(^/|^\.\./|/\.\./|/\.\.$|^\.\.$)' \
            || ! tar_verbose="$(tar -tvzf "$tmp_tar" 2>/dev/null)" \
            || printf '%s\n' "$tar_verbose" | grep -Eq '^[lhbcp]'; then
            rm -rf "$tmp_tar" "$tmp_dir"
            error "Ошибка безопасности архива: обнаружены небезопасные пути/ссылки (path traversal / symlink) или архив поврежден. Обновление прервано."
            return 1
        fi
        if ! tar -xzf "$tmp_tar" -C "$tmp_dir" --strip-components=1 --no-same-owner 2>/dev/null; then
            rm -rf "$tmp_tar" "$tmp_dir"
            error "Ошибка целостности архива: распаковка не удалась. Обновление прервано."
            return 1
        fi

        local node_src_dir=""
        if [[ -d "${tmp_dir}/just1knode" ]]; then
            node_src_dir="${tmp_dir}/just1knode"
        elif [[ -f "${tmp_dir}/just1knode.sh" ]]; then
            node_src_dir="${tmp_dir}"
        fi

        # Валидация синтаксиса shell-скриптов перед установкой (с изоляцией независимых модулей transports/)
        local broken_transport_names=()
        if [[ -n "$node_src_dir" ]]; then
            local syntax_err=0
            while IFS= read -r -d '' sh_file; do
                if [[ "$sh_file" == *"/modules/transports/"* ]]; then
                    if ! bash -n "$sh_file"; then
                        local b_name
                        b_name="$(basename "$sh_file")"
                        broken_transport_names+=("$b_name")
                        warn "Модуль '${b_name}' содержит синтаксическую ошибку и изолирован от обновления (остальные компоненты обновятся)."
                    fi
                else
                    if ! bash -n "$sh_file"; then
                        warn "Критическая синтаксическая ошибка в ядре обновления: $sh_file"
                        syntax_err=1
                    fi
                fi
            done < <(find "$node_src_dir" -maxdepth 4 -type f -name "*.sh" -print0 2>/dev/null)

            if [[ $syntax_err -ne 0 ]]; then
                rm -rf "$tmp_tar" "$tmp_dir"
                error "Обновление прервано: обнаружены синтаксические ошибки в базовых файлах релиза."
                return 1
            fi
        fi

        # Обновление модулей утилиты и/или API
        if [[ -n "$node_src_dir" || -d "${tmp_dir}/scripts/xray_api" ]]; then
            info "3/4. Синхронизация модулей и сервисов узла..."
            # Подготовка безопасного каталога для резервных копий
            local backup_root=""
            local node_backup=""
            local code_backup=""
            local venv_backup=""
            local node_dir="${INSTALL_DIR:-/opt/just1knode}"
            local api_dir="${XRAY_API_DIR:-/opt/xray-api}"
            local api_was_active=false

            mkdir -p "${BACKUP_DIR:-/var/backups/just1knode}"
            chmod 700 "${BACKUP_DIR:-/var/backups/just1knode}" 2>/dev/null || true
            backup_root="$(mktemp -d "${BACKUP_DIR:-/var/backups/just1knode}/update_bak.XXXXXXXXXX" 2>/dev/null || mktemp -d -t just1knode_update_bak.XXXXXXXXXX)"
            chmod 700 "$backup_root" 2>/dev/null || true

            # 1. Резервная копия just1knode
            if [[ -n "$node_src_dir" && -d "$node_dir" ]]; then
                node_backup="${backup_root}/just1knode"
                mkdir -p "$node_backup"
                if ! cp -a "${node_dir}/." "$node_backup/" 2>/dev/null; then
                    rm -rf "$backup_root" "$tmp_tar" "$tmp_dir"
                    error "Не удалось создать резервную копию ${node_dir}. Обновление отменено."
                    return 1
                fi
            fi

            # 2. Резервная копия xray-api, venv и метаданных state/config/unit
            local api_meta_backup=""
            local state_dir_rb="${STATE_DIR:-/etc/just1knode}"
            local api_state_dir_rb="${API_STATE_DIR:-${state_dir_rb}/api}"
            local api_env_rb="${XRAY_API_CONFIG_ENV:-/etc/xray-api/config.env}"
            local api_unit_rb="${SYSTEMD_SYSTEM_DIR:-/etc/systemd/system}/xray-api.service"
            local apply_path_rb="${SYSTEMD_SYSTEM_DIR:-/etc/systemd/system}/just1knode-apply.path"
            local apply_svc_rb="${SYSTEMD_SYSTEM_DIR:-/etc/systemd/system}/just1knode-apply.service"
            if [[ -d "${tmp_dir}/scripts/xray_api" && -d "$api_dir" ]]; then
                if systemctl is-active --quiet xray-api 2>/dev/null; then
                    api_was_active=true
                fi
                code_backup="${backup_root}/xray_api"
                mkdir -p "$code_backup"
                if ! cp -a "${api_dir}/." "$code_backup/" 2>/dev/null; then
                    rm -rf "$backup_root" "$tmp_tar" "$tmp_dir"
                    error "Не удалось создать резервную копию исходных файлов ${api_dir}. Обновление отменено."
                    return 1
                fi
                rm -rf "$code_backup"/venv*

                if [[ -d "${api_dir}/venv" ]]; then
                    venv_backup="${api_dir}/venv_bak_$$"
                    if ! cp -a "${api_dir}/venv" "$venv_backup" 2>/dev/null; then
                        rm -rf "$backup_root" "$venv_backup" "$tmp_tar" "$tmp_dir"
                        error "Не удалось создать резервную копию venv для ${api_dir}. Обновление отменено."
                        return 1
                    fi
                fi

                api_meta_backup="${backup_root}/api_meta"
                mkdir -p "$api_meta_backup"
                [[ -f "$api_env_rb" ]] && cp -a "$api_env_rb" "${api_meta_backup}/config.env" 2>/dev/null || true
                [[ -f "$api_unit_rb" ]] && cp -a "$api_unit_rb" "${api_meta_backup}/xray-api.service" 2>/dev/null || true
                [[ -f "$apply_path_rb" ]] && cp -a "$apply_path_rb" "${api_meta_backup}/just1knode-apply.path" 2>/dev/null || true
                [[ -f "$apply_svc_rb" ]] && cp -a "$apply_svc_rb" "${api_meta_backup}/just1knode-apply.service" 2>/dev/null || true
                local idemp_rel=""
                if [[ -d "$state_dir_rb" && ! -L "$state_dir_rb" ]]; then
                    mkdir -p "${api_meta_backup}/state_dir"
                    tar -C "$state_dir_rb" \
                        --exclude='./idempotency.db' \
                        --exclude='./idempotency.db-wal' \
                        --exclude='./idempotency.db-shm' \
                        --exclude='./api/idempotency.db' \
                        --exclude='./api/idempotency.db-wal' \
                        --exclude='./api/idempotency.db-shm' \
                        -cf - . 2>/dev/null | tar -C "${api_meta_backup}/state_dir" -xpf - 2>/dev/null
                    local -a _tar_rc=( "${PIPESTATUS[@]}" )
                    if [[ "${_tar_rc[0]:-1}" -ne 0 || "${_tar_rc[1]:-1}" -ne 0 ]]; then
                        rm -rf "${api_meta_backup}/state_dir" 2>/dev/null || true
                        warn "Не удалось создать снимок ${state_dir_rb} (tar rc=${_tar_rc[*]})."
                    else
                        chmod --reference="$state_dir_rb" "${api_meta_backup}/state_dir" 2>/dev/null || true
                        local _idemp_src="${api_state_dir_rb}/idempotency.db"
                        if [[ -f "$_idemp_src" && ! -L "$_idemp_src" && "$_idemp_src" == "${state_dir_rb}/"* ]]; then
                            idemp_rel="${_idemp_src#"${state_dir_rb}/"}"
                            local _idemp_dst="${api_meta_backup}/state_dir/${idemp_rel}"
                            mkdir -p "$(dirname "$_idemp_dst")" 2>/dev/null || true
                            if ! python3 - "$_idemp_src" "$_idemp_dst" <<'PYEOF' 2>/dev/null
import os, sqlite3, sys
src_path, dst_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(src_path, timeout=10.0)
try:
    dst = sqlite3.connect(dst_path, timeout=10.0)
    try:
        src.backup(dst)
    finally:
        dst.close()
finally:
    src.close()
os.chmod(dst_path, 0o660)
PYEOF
                            then
                                rm -f "$_idemp_dst" "${_idemp_dst}-wal" "${_idemp_dst}-shm" 2>/dev/null || true
                                warn "Не удалось создать консистентный снимок SQLite ${_idemp_src}; обновление продолжено без бэкапа idempotency.db."
                            else
                                chown --reference="$_idemp_src" "$_idemp_dst" 2>/dev/null || true
                            fi
                        fi
                    fi
                fi
            fi

            # Функция транзакционного отката компонентов узла
            rollback_node_components() {
                warn "Сбой обновления компонентов узла! Запуск транзакционного отката..."
                local rb_ok=true

                # Откат just1knode
                if [[ -n "$node_backup" && -d "$node_backup" ]]; then
                    find "$node_dir" -mindepth 1 -maxdepth 1 ! -name '.git' -exec rm -rf {} + 2>/dev/null || true
                    if ! cp -a "$node_backup"/. "${node_dir}/" 2>/dev/null; then
                        warn "Критическая ошибка: не удалось восстановить файлы ${node_dir} из бэкапа!"
                        rb_ok=false
                    else
                        if [[ -f "${node_dir}/just1knode.sh" ]]; then
                            chmod +x "${node_dir}/just1knode.sh" 2>/dev/null || true
                            ln -sf "${node_dir}/just1knode.sh" /usr/local/bin/just1knode 2>/dev/null || true
                        fi
                        log "Модули ${node_dir} успешно восстановлены из резервной копии."
                    fi
                fi

                # Откат xray-api
                if [[ -n "$code_backup" && -d "$code_backup" ]]; then
                    systemctl stop xray-api 2>/dev/null || true
                    find "$api_dir" -mindepth 1 -maxdepth 1 ! -name 'venv*' -exec rm -rf {} + 2>/dev/null || true
                    if ! cp -a "$code_backup"/. "${api_dir}/" 2>/dev/null; then
                        warn "Критическая ошибка: не удалось восстановить файлы ${api_dir} из бэкапа!"
                        rb_ok=false
                    fi
                    if [[ -n "$venv_backup" && -d "$venv_backup" ]]; then
                        rm -rf "${api_dir}/venv"
                        if ! mv "$venv_backup" "${api_dir}/venv" 2>/dev/null; then
                            warn "Критическая ошибка: не удалось восстановить venv для ${api_dir}!"
                            rb_ok=false
                        fi
                        venv_backup=""
                    fi
                    if [[ -n "$api_meta_backup" && -d "$api_meta_backup" ]]; then
                        local need_daemon_reload=0
                        local apply_path_restored=0
                        if [[ -f "${api_meta_backup}/config.env" ]]; then
                            if ! cp -a "${api_meta_backup}/config.env" "$api_env_rb" 2>/dev/null; then
                                warn "Не удалось восстановить ${api_env_rb} из бэкапа!"
                                rb_ok=false
                            fi
                        fi
                        if [[ -f "${api_meta_backup}/xray-api.service" ]]; then
                            if ! cp -a "${api_meta_backup}/xray-api.service" "$api_unit_rb" 2>/dev/null; then
                                warn "Не удалось восстановить ${api_unit_rb} из бэкапа!"
                                rb_ok=false
                            else
                                need_daemon_reload=1
                            fi
                        fi
                        if [[ -f "${api_meta_backup}/just1knode-apply.path" ]]; then
                            if ! cp -a "${api_meta_backup}/just1knode-apply.path" "$apply_path_rb" 2>/dev/null; then
                                warn "Не удалось восстановить ${apply_path_rb} из бэкапа!"
                                rb_ok=false
                            else
                                need_daemon_reload=1
                                apply_path_restored=1
                            fi
                        fi
                        if [[ -f "${api_meta_backup}/just1knode-apply.service" ]]; then
                            if ! cp -a "${api_meta_backup}/just1knode-apply.service" "$apply_svc_rb" 2>/dev/null; then
                                warn "Не удалось восстановить ${apply_svc_rb} из бэкапа!"
                                rb_ok=false
                            else
                                need_daemon_reload=1
                            fi
                        fi
                        if [[ $need_daemon_reload -eq 1 ]]; then
                            systemctl daemon-reload 2>/dev/null || true
                        fi
                        if [[ -d "${api_meta_backup}/state_dir" && -d "$state_dir_rb" && ! -L "$state_dir_rb" ]]; then
                            if [[ ! -d "${api_meta_backup}/state_dir/api" && -d "$api_state_dir_rb" ]]; then
                                rm -rf "$api_state_dir_rb" 2>/dev/null || true
                            elif [[ -n "${idemp_rel:-}" && -d "$api_state_dir_rb" && ! -L "$api_state_dir_rb" && -f "${api_meta_backup}/state_dir/${idemp_rel}" ]]; then
                                rm -f "${api_state_dir_rb}/idempotency.db" "${api_state_dir_rb}/idempotency.db-wal" "${api_state_dir_rb}/idempotency.db-shm" 2>/dev/null || true
                            fi
                            if ! cp -a "${api_meta_backup}/state_dir/." "${state_dir_rb}/" 2>/dev/null; then
                                warn "Не удалось восстановить состояние ${state_dir_rb} из бэкапа!"
                                rb_ok=false
                            else
                                chmod --reference="${api_meta_backup}/state_dir" "$state_dir_rb" 2>/dev/null || true
                            fi
                        fi
                        if [[ $apply_path_restored -eq 1 ]]; then
                            systemctl restart just1knode-apply.path 2>/dev/null || true
                        fi
                    fi
                    ensure_xrayapi_user
                    chown -R root:xrayapi "$api_dir" 2>/dev/null || true
                    chmod -R 750 "$api_dir" 2>/dev/null || true
                    if [[ "$api_was_active" == "true" ]]; then
                        if ! systemctl restart xray-api 2>/dev/null && ! systemctl start xray-api 2>/dev/null; then
                            warn "Служба xray-api не смогла перезапуститься после отката."
                            rb_ok=false
                        elif ! systemctl is-active --quiet xray-api 2>/dev/null; then
                            warn "Служба xray-api не активна после отката."
                            rb_ok=false
                        else
                            log "Служба xray-api успешно восстановлена и перезапущена на исходной версии."
                        fi
                    fi
                fi

                if [[ "$rb_ok" == "true" ]]; then
                    log "Транзакционный откат компонентов узла успешно завершен и подтвержден."
                    rm -rf "$backup_root"
                    return 0
                else
                    warn "ВНИМАНИЕ: Откат завершился с ошибками! Резервная копия сохранена в: ${backup_root}"
                    warn "Используйте данную директорию для ручного восстановления узла."
                    return 1
                fi
            }

            # 3. Установка обновлений just1knode
            if [[ -n "$node_src_dir" ]]; then
                mkdir -p "$node_dir"
                find "$node_dir" -mindepth 1 -maxdepth 1 ! -name 'scripts' ! -name '.git' -exec rm -rf {} + 2>/dev/null || true
                local copy_ok=1
                if [[ "$node_src_dir" == "${tmp_dir}/just1knode" ]]; then
                    cp -a "${node_src_dir}/." "${node_dir}/" 2>/dev/null || copy_ok=0
                else
                    cp -a "${node_src_dir}/just1knode.sh" "${node_dir}/" 2>/dev/null || copy_ok=0
                    cp -a "${node_src_dir}/VERSION" "${node_dir}/" 2>/dev/null || true
                    cp -a "${node_src_dir}/lib" "${node_dir}/" 2>/dev/null || copy_ok=0
                    cp -a "${node_src_dir}/modules" "${node_dir}/" 2>/dev/null || copy_ok=0
                    if [[ -f "${node_src_dir}/scripts/config_builder.py" ]]; then
                        mkdir -p "${node_dir}/scripts"
                        cp -a "${node_src_dir}/scripts/config_builder.py" "${node_dir}/scripts/" 2>/dev/null || copy_ok=0
                    fi
                fi
                if [[ $copy_ok -ne 1 ]]; then
                    rollback_node_components || true
                    rm -rf "$tmp_tar" "$tmp_dir"
                    error "Не удалось скопировать модули в ${node_dir}. Обновление прервано."
                    return 1
                fi
                # Изоляция повреждённых транспортных модулей: не ломаем работающий узел, откатываем только проблемный модуль
                if [[ ${#broken_transport_names[@]} -gt 0 ]]; then
                    local bn
                    for bn in "${broken_transport_names[@]}"; do
                        rm -f "${node_dir}/modules/transports/${bn}" 2>/dev/null || true
                        if [[ -n "$node_backup" && -f "${node_backup}/modules/transports/${bn}" ]] && bash -n "${node_backup}/modules/transports/${bn}" 2>/dev/null; then
                            cp -a "${node_backup}/modules/transports/${bn}" "${node_dir}/modules/transports/${bn}" 2>/dev/null || true
                            warn "Модуль '${bn}': оставлена предыдущая рабочая версия."
                        fi
                    done
                fi
                if [[ -d "${node_src_dir}/scripts/systemd" ]]; then
                    mkdir -p "${node_dir}/scripts/systemd"
                    cp -a "${node_src_dir}/scripts/systemd/." "${node_dir}/scripts/systemd/" 2>/dev/null || true
                fi
                local fetched_sha=""
                if command -v git >/dev/null 2>&1 && command -v timeout >/dev/null 2>&1; then
                    fetched_sha="$(timeout 15s git ls-remote "$repo_url" "refs/heads/${ref}" 2>/dev/null | awk '{print $1}' || true)"
                    if [[ ! "$fetched_sha" =~ ^[0-9a-f]{40}$ ]]; then
                        fetched_sha="$(timeout 15s git ls-remote "$repo_url" "$ref" 2>/dev/null | awk '{print $1}' || true)"
                    fi
                fi
                if [[ ! "$fetched_sha" =~ ^[0-9a-f]{40}$ && "$ref" =~ ^[0-9a-fA-F]{40}$ ]]; then
                    fetched_sha="$ref"
                fi
                if [[ "$fetched_sha" =~ ^[0-9a-f]{40}$ ]]; then
                    printf '%s\n' "$fetched_sha" > "${node_dir}/COMMIT" 2>/dev/null || true
                fi
                if [[ -f "${node_dir}/just1knode.sh" ]]; then
                    chmod +x "${node_dir}/just1knode.sh" 2>/dev/null || true
                    ln -sf "${node_dir}/just1knode.sh" /usr/local/bin/just1knode 2>/dev/null || true
                fi
                if [[ -f "${tmp_dir}/scripts/xray_api/app.py" && \
                      -f "${tmp_dir}/scripts/xray_api/requirements.txt" && \
                      -f "${tmp_dir}/scripts/xray_api/xray-api.service" ]]; then
                    local xray_cache_staging="${node_dir}/scripts/.xray_api_stage_$$"
                    local xray_cache_dest="${node_dir}/scripts/xray_api"
                    rm -rf "$xray_cache_staging"
                    mkdir -p "$xray_cache_staging"
                    if cp -a "${tmp_dir}/scripts/xray_api/." "$xray_cache_staging/" 2>/dev/null; then
                        if [[ -f "${xray_cache_staging}/app.py" && \
                              -f "${xray_cache_staging}/requirements.txt" && \
                              -f "${xray_cache_staging}/xray-api.service" ]]; then
                            rm -rf "${xray_cache_dest}.old"
                            [[ -d "$xray_cache_dest" ]] && mv "$xray_cache_dest" "${xray_cache_dest}.old" 2>/dev/null || true
                            mv "$xray_cache_staging" "$xray_cache_dest" 2>/dev/null || true
                            rm -rf "${xray_cache_dest}.old"
                        fi
                    fi
                    rm -rf "$xray_cache_staging"
                fi
                log "Модули ${node_dir} успешно обновлены и проверены."
            fi

            # 4. Установка обновлений xray-api (единый вызов deploy_xray_api_service без двойного cp/pip)
            if [[ -d "${tmp_dir}/scripts/xray_api" && -d "$api_dir" ]]; then
                if [[ -f "${node_dir}/modules/xray/api.sh" ]]; then
                    # Перезагружаем api.sh с диска, чтобы deploy_xray_api_service применил обновлённую логику и unit-шаблон
                    # shellcheck source=/dev/null
                    source "${node_dir}/modules/xray/api.sh"
                fi
                if declare -F deploy_xray_api_service >/dev/null 2>&1; then
                    if ! SCRIPT_DIR="$node_dir" deploy_xray_api_service; then
                        rollback_node_components || true
                        rm -rf "$tmp_tar" "$tmp_dir"
                        error "Не удалось обновить исходники, зависимости и unit службы xray-api. Обновление прервано."
                        return 1
                    fi
                else
                    if ! cp -a "${tmp_dir}/scripts/xray_api/." "${api_dir}/" 2>/dev/null; then
                        rollback_node_components || true
                        rm -rf "$tmp_tar" "$tmp_dir"
                        error "Не удалось скопировать исходные файлы ${api_dir}. Обновление прервано."
                        return 1
                    fi
                    if [[ -f "${api_dir}/xray-api.service" ]]; then
                        cp "${api_dir}/xray-api.service" "${SYSTEMD_SYSTEM_DIR:-/etc/systemd/system}/xray-api.service" 2>/dev/null || true
                        systemctl daemon-reload 2>/dev/null || true
                    fi
                fi
                if [[ "$api_was_active" == "true" ]]; then
                    systemctl reset-failed xray-api 2>/dev/null || true
                    if ! systemctl restart xray-api 2>/dev/null || ! systemctl is-active --quiet xray-api 2>/dev/null; then
                        rollback_node_components || true
                        rm -rf "$tmp_tar" "$tmp_dir"
                        error "Служба xray-api не смогла перезапуститься после обновления."
                        return 1
                    fi
                fi
                log "Компоненты ${api_dir} успешно обновлены с синхронизацией Python-зависимостей и перезапуском службы."
            fi

            # Полный успех обновления компонентов узла - очистка бэкапов
            rm -rf "$backup_root"
            [[ -n "$venv_backup" && -d "$venv_backup" ]] && rm -rf "$venv_backup"
        fi

        rm -rf "$tmp_tar" "$tmp_dir"
    else
        warn "Не удалось загрузить архив с GitHub. Используем текущие установленные модули для самовосстановления."
        rm -rf "$tmp_tar" "$tmp_dir"
    fi

    # Если модули утилиты были обновлены на диске, перезапускаем второй этап из новой версии,
    # чтобы гарантированно исключить выполнение устаревших функций из памяти Bash
    local node_dir="${INSTALL_DIR:-/opt/just1knode}"
    local bin_path="${node_dir}/just1knode.sh"
    [[ -x "$bin_path" ]] || bin_path="/usr/local/bin/just1knode"
    if [[ -x "$bin_path" ]]; then
        release_just1knode_lock 2>/dev/null || true
        trap - RETURN EXIT
        exec "$bin_path" update-post "$target"
    fi

    # Защитный fallback (если exec недоступен): повторная загрузка модулей с диска
    if [[ -d "$node_dir" ]]; then
        source "${node_dir}/lib/common.sh" 2>/dev/null || true
        source "${node_dir}/lib/module_loader.sh" 2>/dev/null || true
        source "${node_dir}/lib/builder.sh" 2>/dev/null || true
        source "${node_dir}/modules/xray/core.sh" 2>/dev/null || true
        source "${node_dir}/modules/xray/api.sh" 2>/dev/null || true
        source "${node_dir}/modules/roles/base.sh" 2>/dev/null || true
        source "${node_dir}/modules/roles/ru_hub.sh" 2>/dev/null || true
        source "${node_dir}/modules/roles/eu_hub.sh" 2>/dev/null || true
        source "${node_dir}/modules/roles/exit_node.sh" 2>/dev/null || true
        if declare -F load_all_transport_modules >/dev/null 2>&1; then
            load_all_transport_modules || true
        fi
    fi

    update_node_post "$target"
}

update_node_post() {
    local target="${1:-all}"

    check_root
    acquire_just1knode_lock
    trap release_just1knode_lock RETURN EXIT
    init_state_dir

    info "4/4. Самодиагностика, авто-конфигурация и проверка сетевых политик..."
    if declare -F load_all_transport_modules >/dev/null 2>&1; then
        load_all_transport_modules || true
    fi
    heal_node_firewall_and_stealth

    local role
    role="$(get_state_val "role" "unconfigured")"

    local has_xray="0"
    if [[ "$role" == "ru_hub" || "$role" == "eu_hub" || "$role" == "exit_node" ]] || [[ -x "${XRAY_BIN:-/usr/local/bin/xray}" && -f "${XRAY_CONFIG:-/usr/local/etc/xray/config.json}" ]]; then
        has_xray="1"
    fi

    local defer_xray_restart="0"
    if [[ "$target" == "all" && "$has_xray" == "1" && -x "${XRAY_BIN:-/usr/local/bin/xray}" ]]; then
        local cur_xray_ver=""
        cur_xray_ver="$("${XRAY_BIN:-/usr/local/bin/xray}" version 2>/dev/null | awk 'NR==1 {print $2}' || true)"
        if [[ -n "$cur_xray_ver" && "$cur_xray_ver" != "$XRAY_VERSION_PINNED" ]] && systemctl is-active --quiet xray 2>/dev/null; then
            defer_xray_restart="1"
        fi
    fi

    if [[ "$role" == "ru_hub" || "$role" == "eu_hub" || "$role" == "exit_node" ]]; then
        if declare -F heal_v2_role_config >/dev/null 2>&1; then
            JUST1KNODE_DEFER_XRAY_RESTART="$defer_xray_restart" heal_v2_role_config
        fi
    else
        if declare -F setup_base_api_nginx >/dev/null 2>&1 && [[ -f "${XRAY_API_CONFIG_ENV:-/etc/xray-api/config.env}" ]]; then
            setup_base_api_nginx || true
        fi
        warn "Узел не настроен (роль не определена). Автоматическая оптимизация Xray пропущена."
    fi

    # Обновляем systemd trigger (just1knode-apply.path / service) при наличии xray-api
    if [[ -f "${SYSTEMD_SYSTEM_DIR:-/etc/systemd/system}/xray-api.service" ]] && declare -F deploy_apply_trigger_units >/dev/null 2>&1; then
        deploy_apply_trigger_units || true
    fi

    # Применяем актуальную политику прав доступа из новой версии кода (после exec update-post)
    if declare -F harden_node_permissions >/dev/null 2>&1; then
        harden_node_permissions || true
    fi

    if [[ "$target" == "all" && "$has_xray" == "1" ]]; then
        if [[ "$defer_xray_restart" == "1" ]]; then
            if [[ "$role" == "ru_hub" ]]; then
                JUST1KNODE_DEFER_XRAY_RESTART="1" update_xray_geodata --quiet || true
            fi
            local core_ok=0
            if ( update_xray_core ); then
                core_ok=1
            fi
            if [[ $core_ok -eq 1 ]]; then
                if [[ "${JUST1KNODE_DEFERRED_NGINX_RESTART:-0}" == "1" ]]; then
                    systemctl restart nginx 2>/dev/null || systemctl reload nginx 2>/dev/null || true
                elif [[ "${JUST1KNODE_DEFERRED_NGINX_RELOAD:-0}" == "1" ]]; then
                    systemctl reload nginx 2>/dev/null || systemctl restart nginx 2>/dev/null || true
                fi
                if declare -F _cleanup_deferred_ngx_backups >/dev/null 2>&1; then
                    _cleanup_deferred_ngx_backups
                fi
                if declare -F ensure_xray_api_healthy >/dev/null 2>&1; then
                    ensure_xray_api_healthy 1 || warn "Служба xray-api не ответила вовремя."
                fi
                if declare -F ping_xray_api_health >/dev/null 2>&1; then
                    ping_xray_api_health
                fi
            else
                if declare -F _restore_deferred_ngx_backups >/dev/null 2>&1; then
                    _restore_deferred_ngx_backups
                fi
                if declare -F _cleanup_deferred_ngx_backups >/dev/null 2>&1; then
                    _cleanup_deferred_ngx_backups
                fi
                error "Обновление ядра Xray завершилось сбоем; отложенная конфигурация Nginx восстановлена."
                return 1
            fi
        else
            update_xray_core
            if [[ "$role" == "ru_hub" ]]; then
                update_xray_geodata --quiet || true
            fi
        fi
    elif declare -F _cleanup_deferred_ngx_backups >/dev/null 2>&1; then
        _cleanup_deferred_ngx_backups
    fi
    deploy_geodata_update_timer "${role:-unconfigured}" || true

    title "ОБНОВЛЕНИЕ И АВТО-КОНФИГУРАЦИЯ УЗЛА УСПЕШНО ЗАВЕРШЕНЫ!"
    echo -e "${GREEN}✔ Модули just1knode, сетевые политики и конфигурация роли (${role:-unconfigured}) приведены к эталону.${NC}\n"

    release_just1knode_lock
    trap - RETURN EXIT
}

