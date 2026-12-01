#!/usr/bin/env bash
# =============================================================================
# JUST1KNODE - Библиотека резервного копирования (lib/backup.sh)
# =============================================================================

BACKUP_DIR="${BACKUP_DIR:-/var/backups/just1knode}"
BACKUP_RETENTION_COUNT="${BACKUP_RETENTION_COUNT:-10}"
LAST_BACKUP_PATH=""

_resolve_backup_retention() {
    local raw="${BACKUP_RETENTION_COUNT:-10}"
    if [[ "$raw" =~ ^[1-9][0-9]*$ ]]; then
        echo "$raw"
    else
        warn "Некорректное значение BACKUP_RETENTION_COUNT='${raw}' (ожидается целое >= 1); используется 10."
        echo "10"
    fi
}

if ! declare -f log >/dev/null 2>&1; then
    _lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
    if [[ -f "${_lib_dir}/common.sh" ]]; then
        # shellcheck source=lib/common.sh
        source "${_lib_dir}/common.sh"
    fi
    unset _lib_dir
fi

if ! declare -f ensure_xray_config_permissions >/dev/null 2>&1; then
    _lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
    if [[ -f "${_lib_dir}/state.sh" ]]; then
        # shellcheck source=lib/state.sh
        source "${_lib_dir}/state.sh"
    fi
    unset _lib_dir
fi

create_backup() {
    local target="$1"
    LAST_BACKUP_PATH=""
    if [[ -f "$target" ]]; then
        mkdir -p "$BACKUP_DIR"
        chmod 700 "$BACKUP_DIR" 2>/dev/null || true
        local bkp
        bkp="${BACKUP_DIR}/$(basename "$target")_$(date +%Y%m%d_%H%M%S).bak"
        cp -p "$target" "$bkp"
        chmod 600 "$bkp" 2>/dev/null || true
        LAST_BACKUP_PATH="$bkp"
        log "Создан защитный бэкап: $bkp"

        # Ограничение накопления резервных копий (Retention Policy)
        local base_name
        base_name="$(basename "$target")"
        local retention
        retention="$(_resolve_backup_retention)"
        local old_backups
        old_backups="$(find "$BACKUP_DIR" -maxdepth 1 -name "${base_name}_*.bak" -type f 2>/dev/null | sort -r | tail -n +$((retention + 1)) || true)"
        if [[ -n "$old_backups" ]]; then
            while IFS= read -r f; do
                [[ -n "$f" ]] && rm -f "$f" 2>/dev/null || true
            done <<< "$old_backups"
        fi
    fi
}

