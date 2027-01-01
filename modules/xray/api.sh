#!/usr/bin/env bash
# =============================================================================
# JUST1KNODE - Модуль Xray API Агента (modules/xray/api.sh)
# =============================================================================

XRAY_API_DIR="${XRAY_API_DIR:-/opt/xray-api}"
XRAY_API_ETC="${XRAY_API_ETC:-/etc/xray-api}"
XRAY_API_LIB="${XRAY_API_LIB:-/var/lib/xray-api}"
XRAY_API_CONFIG_ENV="${XRAY_API_CONFIG_ENV:-${XRAY_API_ETC}/config.env}"
SYSTEMD_SYSTEM_DIR="${SYSTEMD_SYSTEM_DIR:-/etc/systemd/system}"
STATE_DIR="${STATE_DIR:-/etc/just1knode}"
API_STATE_DIR="${API_STATE_DIR:-${STATE_DIR}/api}"
STATE_FILE="${STATE_FILE:-${STATE_DIR}/state.json}"
CLIENTS_FILE="${CLIENTS_FILE:-${API_STATE_DIR}/clients.json}"

JUST1KNODE_REPO_URL="${JUST1KNODE_REPO_URL:-https://github.com/justik13/just1knode}"
JUST1KNODE_REF="${JUST1KNODE_REF:-${JUST1KNODE_BRANCH:-}}"
if [[ -z "$JUST1KNODE_REF" && -d "${INSTALL_DIR:-/opt/just1knode}/.git" ]] && command -v git >/dev/null 2>&1; then
    JUST1KNODE_REF="$(git -C "${INSTALL_DIR:-/opt/just1knode}" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "")"
    [[ "$JUST1KNODE_REF" == "HEAD" ]] && JUST1KNODE_REF=""
fi
if [[ -z "$JUST1KNODE_REF" ]] && declare -F get_state_val >/dev/null 2>&1; then
    JUST1KNODE_REF="$(get_state_val "repo_ref" "")"
elif [[ -z "$JUST1KNODE_REF" && -f "${STATE_FILE}" ]] && command -v python3 >/dev/null 2>&1; then
    JUST1KNODE_REF="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("repo_ref") or "")' "${STATE_FILE}" 2>/dev/null || true)"
fi
JUST1KNODE_REF="${JUST1KNODE_REF:-main}"

ensure_xrayapi_user() {
    if ! getent group xrayapi >/dev/null 2>&1; then
        groupadd -r xrayapi 2>/dev/null || true
    fi
    if ! id -u xrayapi >/dev/null 2>&1; then
        if getent group xrayapi >/dev/null 2>&1; then
            useradd -r -g xrayapi -s /usr/sbin/nologin -d "${XRAY_API_DIR}" -M xrayapi 2>/dev/null || useradd -r -s /usr/sbin/nologin -d "${XRAY_API_DIR}" -M xrayapi
        else
            useradd -r -s /usr/sbin/nologin -d "${XRAY_API_DIR}" -M xrayapi
        fi
    fi
    if ! id -u xrayapi >/dev/null 2>&1; then
        warn "Не удалось создать системного пользователя xrayapi"
        return 1
    fi
}

deploy_xray_api_sources() {
    mkdir -p "${XRAY_API_DIR}"
    local project_xray_api=""
    local cand_dirs=(
        "${SCRIPT_DIR}/scripts/xray_api"
        "${SCRIPT_DIR}/../scripts/xray_api"
        "${SCRIPT_DIR}/../../scripts/xray_api"
        "${INSTALL_DIR:-/opt/just1knode}/scripts/xray_api"
        "/opt/just1knode/scripts/xray_api"
        "/app/scripts/xray_api"
    )
    for cand in "${cand_dirs[@]}"; do
        if [[ -d "$cand" && -f "$cand/app.py" ]]; then
            project_xray_api="$cand"
            break
        fi
    done

    if [[ -n "$project_xray_api" ]]; then
        log "Копирование локальных исходников агента xray-api из репозитория (с очисткой устаревших .py)..."
        if [[ -d "${XRAY_API_DIR}" ]]; then
            find "${XRAY_API_DIR}" -maxdepth 1 -type f -name '*.py' -delete 2>/dev/null || true
        fi
        cp -a "$project_xray_api"/. "${XRAY_API_DIR}/"
    elif [[ -f "${XRAY_API_DIR}/app.py" ]]; then
        log "Использование существующих исходников xray-api в ${XRAY_API_DIR}..."
    else
        if [[ ! "$JUST1KNODE_REF" =~ ^[A-Za-z0-9._/-]+$ || "$JUST1KNODE_REF" == *".."* || "$JUST1KNODE_REF" == -* || "$JUST1KNODE_REF" == /* ]]; then
            warn "Отклонён небезопасный JUST1KNODE_REF='${JUST1KNODE_REF}'."
            return 1
        fi
        log "Автономная загрузка модулей xray-api (ref: $JUST1KNODE_REF)..."
        local tmp_tar
        tmp_tar="$(mktemp /tmp/just1k_repo.XXXXXX.tar.gz 2>/dev/null || mktemp)"
        local tmp_extracted
        tmp_extracted="$(mktemp -d /tmp/just1k_extracted.XXXXXX 2>/dev/null || mktemp -d)"
        local archive_urls=()
        if [[ "$JUST1KNODE_REF" =~ ^[0-9a-fA-F]{7,40}$ ]]; then
            archive_urls+=("${JUST1KNODE_REPO_URL}/archive/${JUST1KNODE_REF}.tar.gz")
        else
            archive_urls+=(
                "${JUST1KNODE_REPO_URL}/archive/${JUST1KNODE_REF}.tar.gz"
                "${JUST1KNODE_REPO_URL}/archive/refs/tags/${JUST1KNODE_REF}.tar.gz"
                "${JUST1KNODE_REPO_URL}/archive/refs/heads/${JUST1KNODE_REF}.tar.gz"
            )
        fi
        local download_ok=0
        for archive_url in "${archive_urls[@]}"; do
            if curl -fsSL --connect-timeout 15 --max-time 120 "$archive_url" -o "$tmp_tar" 2>/dev/null; then
                download_ok=1
                break
            fi
        done
        if [[ $download_ok -ne 1 ]]; then
            rm -rf "$tmp_tar" "$tmp_extracted"
            warn "Не удалось загрузить архив репозитория для развертывания xray-api ($JUST1KNODE_REF)."
            return 1
        fi

        local tar_entries tar_verbose
        if ! tar_entries="$(tar -tzf "$tmp_tar" 2>/dev/null)" \
            || [[ -z "$tar_entries" ]] \
            || printf '%s\n' "$tar_entries" | grep -Eq '(^/|^\.\./|/\.\./|/\.\.$|^\.\.$)' \
            || ! tar_verbose="$(tar -tvzf "$tmp_tar" 2>/dev/null)" \
            || printf '%s\n' "$tar_verbose" | grep -Eq '^[lhbcp]'; then
            rm -rf "$tmp_tar" "$tmp_extracted"
            warn "Архив репозитория для xray-api поврежден или содержит небезопасные пути/ссылки."
            return 1
        fi
        if ! tar -xzf "$tmp_tar" -C "$tmp_extracted" --strip-components=1 --no-same-owner 2>/dev/null; then
            rm -rf "$tmp_tar" "$tmp_extracted"
            warn "Не удалось распаковать архив репозитория для xray-api."
            return 1
        fi
        if [[ -d "${tmp_extracted}/scripts/xray_api" ]]; then
            cp -r "${tmp_extracted}/scripts/xray_api"/* "${XRAY_API_DIR}/"
            mkdir -p "${INSTALL_DIR:-/opt/just1knode}/scripts/xray_api"
            cp -r "${tmp_extracted}/scripts/xray_api"/* "${INSTALL_DIR:-/opt/just1knode}/scripts/xray_api/" 2>/dev/null || true
        fi
        rm -rf "$tmp_tar" "$tmp_extracted"
    fi
    if [[ ! -f "${XRAY_API_DIR}/app.py" ]]; then
        warn "Исходный файл ${XRAY_API_DIR}/app.py не найден после установки xray-api."
        return 1
    fi
    chown -R root:xrayapi "${XRAY_API_DIR}" 2>/dev/null || true
    chmod -R 750 "${XRAY_API_DIR}" 2>/dev/null || true
}

setup_xray_api_venv() {
    if ! ensure_xrayapi_user; then
        return 1
    fi
    mkdir -p "${XRAY_API_DIR}"
    local venv_dir="${XRAY_API_DIR}/venv"
    local venv_py="${venv_dir}/bin/python3"
    local venv_pip="${venv_dir}/bin/pip"
    local venv_uvicorn="${venv_dir}/bin/uvicorn"

    if [[ ! -d "$venv_dir" || ! -x "$venv_py" || ! -f "$venv_uvicorn" ]]; then
        log "Создание venv в ${venv_dir}..."
        # При обнаружении поврежденного venv без python или pip выполняем полную очистку каталога
        if [[ -d "$venv_dir" && (! -x "$venv_py" || ! -x "$venv_pip") ]]; then
            rm -rf "$venv_dir" 2>/dev/null || true
        fi
        if ! python3 -m venv --clear "$venv_dir" 2>/dev/null && ! python3 -m venv "$venv_dir" 2>/dev/null; then
            warn "Попытка доустановки системных пакетов python3-venv/python3-full..."
            export DEBIAN_FRONTEND=noninteractive
            apt-get update -qq 2>/dev/null || true
            apt-get install -y -qq python3-venv python3-full python3-pip 2>/dev/null || true
            if ! python3 -m venv --clear "$venv_dir" 2>/dev/null && ! python3 -m venv "$venv_dir" 2>/dev/null; then
                warn "Не удалось создать venv для xray-api даже после установки системных пакетов."
                return 1
            fi
        fi
    fi

    # Гарантия наличия и работоспособности pip внутри venv (Ubuntu 24.04/Debian ensurepip bootstrap)
    local pip_available=0
    if [[ -x "$venv_py" ]] && "$venv_py" -m pip --version >/dev/null 2>&1; then
        pip_available=1
    elif [[ -x "$venv_pip" ]] && "$venv_pip" --version >/dev/null 2>&1; then
        pip_available=1
    fi

    if [[ $pip_available -eq 0 && -x "$venv_py" ]]; then
        log "Инициализация ensurepip внутри venv..."
        "$venv_py" -m ensurepip --default-pip >/dev/null 2>&1 || "$venv_py" -m ensurepip --upgrade >/dev/null 2>&1 || true
        if "$venv_py" -m pip --version >/dev/null 2>&1; then
            pip_available=1
        fi
    fi

    if [[ $pip_available -eq 0 ]]; then
        warn "В venv ${venv_dir} отсутствует pip. Попытка установки системных пакетов python3-venv/python3-full..."
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -qq 2>/dev/null || true
        apt-get install -y -qq python3-venv python3-full python3-pip 2>/dev/null || true
        if [[ -x "$venv_py" ]]; then
            "$venv_py" -m ensurepip --default-pip >/dev/null 2>&1 || true
            if "$venv_py" -m pip --version >/dev/null 2>&1; then
                pip_available=1
            fi
        fi
    fi

    if [[ $pip_available -eq 0 ]]; then
        warn "Не удалось инициализировать pip внутри виртуального окружения ${venv_dir}."
        return 1
    fi

    # Создание исполняемой обертки/симлинка pip, если создан только модуль python3 -m pip
    if [[ ! -x "$venv_pip" && -x "$venv_py" ]]; then
        printf '#!/bin/sh\nexec "%s" -m pip "$@"\n' "$venv_py" > "$venv_pip" 2>/dev/null || true
        chmod 755 "$venv_pip" 2>/dev/null || true
    fi

    local pip_exec=()
    if [[ -x "$venv_py" ]]; then
        pip_exec=("$venv_py" -m pip)
    elif [[ -x "$venv_pip" ]]; then
        pip_exec=("$venv_pip")
    fi

    # Обновление pip до актуальной версии
    "${pip_exec[@]}" install --no-cache-dir --upgrade pip >/dev/null 2>&1 || true

    if [[ -f "${XRAY_API_DIR}/requirements.txt" ]]; then
        log "Установка зафиксированных зависимостей xray-api..."
        if ! "${pip_exec[@]}" install --no-cache-dir -r "${XRAY_API_DIR}/requirements.txt"; then
            warn "Не удалось установить зависимости pip для xray-api."
            return 1
        fi
    else
        warn "Файл ${XRAY_API_DIR}/requirements.txt не найден, пропуск pip install."
    fi

    if [[ ! -f "$venv_uvicorn" ]]; then
        warn "Служебный бинарник uvicorn не обнаружен в ${venv_dir}/bin после установки зависимостей."
        return 1
    fi

    # Автоматическая компиляция protobuf proto-файлов для gRPC
    if [[ -f "${XRAY_API_DIR}/compile_proto.py" ]]; then
        log "Компиляция gRPC protobuf файлов..."
        "${venv_py}" "${XRAY_API_DIR}/compile_proto.py" >/dev/null 2>&1 || {
            warn "Предупреждение: ошибка компиляции proto-файлов через compile_proto.py"
            "${venv_py}" "${XRAY_API_DIR}/compile_proto.py" || true
        }
    fi

    # Гарантия прав доступа для пользователя xrayapi (защита от umask 027)
    chown -R root:xrayapi "${venv_dir}" 2>/dev/null || true
    chmod -R 755 "${venv_dir}" 2>/dev/null || true
}

deploy_apply_trigger_units() {
    local systemd_dir="${SYSTEMD_SYSTEM_DIR:-/etc/systemd/system}"
    local src_dir="${SCRIPT_DIR:-${INSTALL_DIR:-/opt/just1knode}}/scripts/systemd"
    local global_bin="${JUST1KNODE_GLOBAL_BIN:-/usr/local/bin/just1knode}"
    mkdir -p "$systemd_dir" 2>/dev/null || true

    if [[ -f "${src_dir}/just1knode-apply.path" && -f "${src_dir}/just1knode-apply.service" ]]; then
        if ! python3 - "$src_dir" "$systemd_dir" "$global_bin" "${STATE_DIR:-/etc/just1knode}" "${API_STATE_DIR:-${STATE_DIR:-/etc/just1knode}/api}" <<'PY'
import pathlib
import re
import sys

src_dir = pathlib.Path(sys.argv[1])
dst_dir = pathlib.Path(sys.argv[2])
global_bin = sys.argv[3]
state_dir = sys.argv[4]
api_state_dir = sys.argv[5]

replacements = {
    "/usr/local/bin/just1knode": global_bin,
    "/etc/just1knode/api": api_state_dir,
    "/etc/just1knode": state_dir,
}
pattern = re.compile("|".join(re.escape(k) for k in sorted(replacements, key=len, reverse=True)))

for name in ("just1knode-apply.service", "just1knode-apply.path"):
    text = (src_dir / name).read_text(encoding="utf-8")
    text = pattern.sub(lambda m: replacements[m.group(0)], text)
    (dst_dir / name).write_text(text, encoding="utf-8")
PY
        then
            warn "Не удалось сгенерировать systemd-юниты just1knode-apply через python3."
            return 1
        fi
    else
        cat > "${systemd_dir}/just1knode-apply.path" <<EOF
[Unit]
Description=Just1kNode Pending Configuration Trigger Path

[Path]
PathExists=${API_STATE_DIR}/.apply_pending
Unit=just1knode-apply.service

[Install]
WantedBy=multi-user.target
EOF
        cat > "${systemd_dir}/just1knode-apply.service" <<EOF
[Unit]
Description=Just1kNode Apply Pending Configuration Changes
After=network.target xray.service nginx.service

[Service]
Type=oneshot
ExecStart=${global_bin} apply-pending
TimeoutStartSec=90
EOF
    fi
    chmod 644 "${systemd_dir}/just1knode-apply.path" "${systemd_dir}/just1knode-apply.service" 2>/dev/null || true
    if command -v systemctl >/dev/null 2>&1; then
        systemctl daemon-reload 2>/dev/null || true
        systemctl enable --now just1knode-apply.path >/dev/null 2>&1 || true
        systemctl restart just1knode-apply.path >/dev/null 2>&1 || true
    fi
}

harden_node_permissions() {
    local force_migrate=0
    if [[ "${1:-}" == "--force-migrate" ]]; then
        force_migrate=1
    fi
    local le_dir="${LETSENCRYPT_DIR:-/etc/letsencrypt}"
    local xray_cfg_dir="${XRAY_CONFIG_DIR:-/usr/local/etc/xray}"
    local state_dir="${STATE_DIR:-/etc/just1knode}"
    local state_file="${STATE_FILE:-${state_dir}/state.json}"

    local has_xrayapi=0
    if getent group xrayapi >/dev/null 2>&1; then
        has_xrayapi=1
    elif [[ -d "${XRAY_API_DIR:-/opt/xray-api}" || -f "${SYSTEMD_SYSTEM_DIR:-/etc/systemd/system}/xray-api.service" ]]; then
        if declare -F ensure_xrayapi_user >/dev/null 2>&1 && ensure_xrayapi_user; then
            if getent group xrayapi >/dev/null 2>&1; then
                has_xrayapi=1
            fi
        fi
    fi

    # Права на чтение/синхронизацию TLS сертификатов и конфигурации Xray
    if [[ -d "${le_dir}/live" && ! -L "${le_dir}/live" ]]; then
        chmod 755 "$le_dir" 2>/dev/null || true
        if [[ $has_xrayapi -eq 1 ]]; then
            chown -h root:xrayapi "$le_dir" "${le_dir}/live" 2>/dev/null || true
        fi
        chmod 750 "${le_dir}/live" 2>/dev/null || true
    fi
    if [[ -d "${xray_cfg_dir}" && ! -L "${xray_cfg_dir}" ]]; then
        chmod 755 "$xray_cfg_dir" 2>/dev/null || true
    fi
    if [[ -d "${xray_cfg_dir}/tls" && ! -L "${xray_cfg_dir}/tls" ]]; then
        if [[ $has_xrayapi -eq 1 ]]; then
            chown -h root:xrayapi "${xray_cfg_dir}/tls" 2>/dev/null || true
        fi
        chmod 750 "${xray_cfg_dir}/tls" 2>/dev/null || true
        find "${xray_cfg_dir}/tls" -maxdepth 1 -type f -name "*privkey.pem" -exec chown root:root {} + -exec chmod 600 {} + 2>/dev/null || true
        find "${xray_cfg_dir}/tls" -maxdepth 1 -type f -name "*fullchain.pem" -exec chmod 644 {} + 2>/dev/null || true
    fi
    if [[ -L "${xray_cfg_dir}/config.json" ]]; then
        warn "Обнаружен неожиданный symlink ${xray_cfg_dir}/config.json — удаление для защиты от symlink PrivEsc."
        rm -f "${xray_cfg_dir}/config.json" 2>/dev/null || true
    elif [[ -f "${xray_cfg_dir}/config.json" ]]; then
        if [[ $has_xrayapi -eq 1 ]]; then
            chown -h root:xrayapi "${xray_cfg_dir}/config.json" 2>/dev/null || true
        fi
        chmod 640 "${xray_cfg_dir}/config.json" 2>/dev/null || true
    fi

    # Права на каталог состояния: /etc/just1knode — 750 root:xrayapi (state.json immutable для xrayapi),
    # записываемые xrayapi файлы изолированы в /etc/just1knode/api (SGID 2770).
    local api_state_dir="${API_STATE_DIR:-${state_dir}/api}"
    if [[ -d "${state_dir}" && ! -L "${state_dir}" ]]; then
        mkdir -p "${api_state_dir}" 2>/dev/null || true
        if declare -F _migrate_legacy_api_state_files >/dev/null 2>&1; then
            _migrate_legacy_api_state_files "${state_dir}" "${api_state_dir}" "${force_migrate}"
        else
            local _mig _src _dst
            for _mig in clients.json links.json .apply_pending bot_status.json idempotency.db idempotency.db-wal idempotency.db-shm; do
                _src="${state_dir}/${_mig}"
                _dst="${api_state_dir}/${_mig}"
                if [[ "$force_migrate" != "1" ]]; then
                    if [[ "$_mig" == "links.json" && "${LINKS_FILE:-}" == "$_src" ]]; then
                        continue
                    fi
                    if [[ "$_mig" == "clients.json" && "${CLIENTS_FILE:-}" == "$_src" ]]; then
                        continue
                    fi
                fi
                if [[ -L "$_src" ]]; then
                    rm -f "$_src" 2>/dev/null || true
                elif [[ -f "$_src" && ! -e "$_dst" ]]; then
                    mv -n "$_src" "$_dst" 2>/dev/null || true
                fi
            done
        fi
        if [[ $has_xrayapi -eq 1 ]]; then
            chown -h root:xrayapi "${state_dir}" "${api_state_dir}" 2>/dev/null || true
        fi
        chmod 0750 "${state_dir}" 2>/dev/null || true
        chmod g-s "${state_dir}" 2>/dev/null || true
        chmod 2770 "${api_state_dir}" 2>/dev/null || true
        local _f _m _pair
        for _pair in \
            "${state_file}:640" \
            "${state_dir}/last_apply.json:644" \
            "${state_dir}/module_errors.json:640" \
            "${state_dir}/.applied_xray_hash:644" \
            "${state_dir}/.apply_running:644" \
            "${api_state_dir}/clients.json:660" \
            "${api_state_dir}/links.json:660" \
            "${api_state_dir}/bot_status.json:640" \
            "${api_state_dir}/.apply_pending:660"; do
            _f="${_pair%:*}"
            _m="${_pair##*:}"
            if [[ -L "$_f" ]]; then
                warn "Обнаружен неожиданный symlink ${_f} — удаление для защиты от symlink PrivEsc."
                rm -f "$_f" 2>/dev/null || true
            elif [[ -f "$_f" ]]; then
                if [[ $has_xrayapi -eq 1 ]]; then
                    chown -h root:xrayapi "$_f" 2>/dev/null || true
                fi
                chmod "$_m" "$_f" 2>/dev/null || true
            fi
        done
        if [[ $has_xrayapi -eq 1 ]]; then
            find "${api_state_dir}" -maxdepth 1 -type f -name "*.lock" -exec chown -h root:xrayapi {} + 2>/dev/null || true
            find "${api_state_dir}" -maxdepth 1 -type f -name "idempotency.db*" -exec chown -h root:xrayapi {} + 2>/dev/null || true
        fi
        find "${api_state_dir}" -maxdepth 1 -type f -name "*.lock" -exec chmod 660 {} + 2>/dev/null || true
        find "${api_state_dir}" -maxdepth 1 -type f -name "idempotency.db*" -exec chmod 660 {} + 2>/dev/null || true
    fi
}

deploy_xray_api_service() {
    local api_key="${1:-}"

    if [[ -z "$api_key" && -f "${XRAY_API_CONFIG_ENV}" ]]; then
        api_key="$(grep -m1 '^XRAY_API_KEY=' "${XRAY_API_CONFIG_ENV}" 2>/dev/null | cut -d= -f2- || true)"
    fi
    if [[ -z "$api_key" ]]; then
        warn "XRAY_API_KEY не передан и отсутствует в ${XRAY_API_CONFIG_ENV}."
        return 1
    fi

    if ! ensure_xrayapi_user; then
        return 1
    fi
    mkdir -p "${XRAY_API_ETC}" "${STATE_DIR}" "${XRAY_API_LIB}"
    if ! deploy_xray_api_sources; then
        return 1
    fi
    if ! setup_xray_api_venv; then
        return 1
    fi

    (
        umask 027
        cat > "${XRAY_API_CONFIG_ENV}" <<EOF
XRAY_API_KEY=${api_key}
XRAY_GRPC_HOST=127.0.0.1
XRAY_GRPC_PORT=10085
API_STATE_DIR=${API_STATE_DIR}
CLIENTS_FILE_PATH=${API_STATE_DIR}/clients.json
LINKS_FILE_PATH=${API_STATE_DIR}/links.json
APPLY_PENDING_PATH=${API_STATE_DIR}/.apply_pending
MODULE_ERRORS_PATH=${STATE_DIR}/module_errors.json
EPOCH_FILE_PATH=${XRAY_API_LIB}/epoch.json
STATE_FILE_PATH=${STATE_FILE}
EOF
    )

    chmod 640 "${XRAY_API_CONFIG_ENV}"
    chown root:xrayapi "${XRAY_API_CONFIG_ENV}" 2>/dev/null || true
    chmod 750 "${XRAY_API_ETC}"
    chown -R xrayapi:xrayapi "${XRAY_API_LIB}" 2>/dev/null || true
    chmod 750 "${XRAY_API_LIB}"

    # Права на чтение/синхронизацию TLS сертификатов, конфигурации Xray и каталога состояния.
    # Если мигрируем legacy-файлы (включая SQLite WAL) из ${STATE_DIR} в ${API_STATE_DIR},
    # сначала чисто останавливаем xray-api, чтобы не переносить открытые WAL-файлы под живым процессом.
    local _need_legacy_mig=0
    local _chk
    for _chk in clients.json links.json .apply_pending bot_status.json idempotency.db idempotency.db-wal idempotency.db-shm; do
        if [[ -f "${STATE_DIR}/${_chk}" && ! -L "${STATE_DIR}/${_chk}" && ! -e "${API_STATE_DIR}/${_chk}" ]]; then
            _need_legacy_mig=1
            break
        fi
    done
    if [[ $_need_legacy_mig -eq 1 ]] && command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet xray-api 2>/dev/null; then
        systemctl stop xray-api 2>/dev/null || true
    fi

    local le_dir="${LETSENCRYPT_DIR:-/etc/letsencrypt}"
    local xray_cfg_dir="${XRAY_CONFIG_DIR:-/usr/local/etc/xray}"
    mkdir -p "${le_dir}/live" "${xray_cfg_dir}/tls" 2>/dev/null || true
    harden_node_permissions --force-migrate

    # Финальная синхронизация прав на каталог агента
    chown -R root:xrayapi "${XRAY_API_DIR}" 2>/dev/null || true
    chmod -R 750 "${XRAY_API_DIR}" 2>/dev/null || true
    if [[ -d "${XRAY_API_DIR}/venv" ]]; then
        chmod -R 755 "${XRAY_API_DIR}/venv" 2>/dev/null || true
    fi

    local service_tpl="${XRAY_API_DIR}/xray-api.service"
    if [[ ! -f "$service_tpl" ]]; then
        warn "Шаблон ${service_tpl} не найден."
        return 1
    fi
    if ! python3 - "$service_tpl" "${SYSTEMD_SYSTEM_DIR}/xray-api.service" \
        "${XRAY_API_DIR}" "${XRAY_API_CONFIG_ENV}" "${STATE_DIR}" "${API_STATE_DIR}" "${XRAY_API_LIB}" <<'PYEOF'
import re
import sys

src, dst, api_dir, env_file, state_dir, api_state_dir, lib_dir = sys.argv[1:8]
with open(src, "r", encoding="utf-8") as fh:
    content = fh.read()
replacements = {
    "/opt/xray-api": api_dir,
    "/etc/xray-api/config.env": env_file,
    "/etc/just1knode/api": api_state_dir,
    "/etc/just1knode": state_dir,
    "/var/lib/xray-api": lib_dir,
}
pattern = re.compile("|".join(re.escape(k) for k in sorted(replacements, key=len, reverse=True)))
content = pattern.sub(lambda m: replacements[m.group(0)], content)
with open(dst, "w", encoding="utf-8", newline="\n") as fh:
    fh.write(content)
PYEOF
    then
        warn "Не удалось сформировать ${SYSTEMD_SYSTEM_DIR}/xray-api.service из шаблона ${service_tpl}."
        return 1
    fi
    chmod 644 "${SYSTEMD_SYSTEM_DIR}/xray-api.service" 2>/dev/null || true

    systemctl daemon-reload
    systemctl enable --now xray-api
    deploy_apply_trigger_units
}
