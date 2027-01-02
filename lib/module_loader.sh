#!/usr/bin/env bash
# =============================================================================
# JUST1KNODE v2 - Загрузчик 4 фиксированных транспортных модулей
# =============================================================================

TRANSPORT_MODULE_IDS=("vless_tls" "vless_xhttp" "cdn_yandex" "cdn_turboflare")
LOADED_TRANSPORT_MODULES=()
BROKEN_MODULE_IDS=()
BROKEN_MODULE_REASONS=()

_modules_transports_dir() {
    if [[ -n "${MODULES_TRANSPORTS_DIR:-}" ]]; then
        echo "$MODULES_TRANSPORTS_DIR"
        return 0
    fi
    local root_dir="${SCRIPT_DIR:-${INSTALL_DIR:-/opt/just1knode}}"
    echo "${root_dir%/}/modules/transports"
}

is_module_broken() {
    local target="$1" m
    for m in "${BROKEN_MODULE_IDS[@]}"; do
        [[ "$m" == "$target" ]] && return 0
    done
    return 1
}

get_broken_module_reason() {
    local target="$1" idx
    for ((idx = 0; idx < ${#BROKEN_MODULE_IDS[@]}; idx++)); do
        if [[ "${BROKEN_MODULE_IDS[$idx]}" == "$target" ]]; then
            echo "${BROKEN_MODULE_REASONS[$idx]}"
            return 0
        fi
    done
    return 1
}

_persist_module_errors_json() {
    local err_file="${MODULE_ERRORS_PATH:-${STATE_DIR:-/etc/just1knode}/module_errors.json}"
    local err_dir
    err_dir="$(dirname "$err_file")"
    if [[ $EUID -ne 0 ]] || [[ ! -d "$err_dir" ]]; then
        return 0
    fi
    local pairs=() idx
    for ((idx = 0; idx < ${#BROKEN_MODULE_IDS[@]}; idx++)); do
        pairs+=("${BROKEN_MODULE_IDS[$idx]}" "${BROKEN_MODULE_REASONS[$idx]}")
    done
    python3 - "$err_file" "${pairs[@]}" <<'PYEOF' 2>/dev/null || true
import json, os, sys, tempfile
dst = sys.argv[1]
items = sys.argv[2:]
payload = {items[i]: items[i + 1] for i in range(0, len(items) - 1, 2)}
tmp_dir = os.path.dirname(dst) or "."
fd, tmp_path = tempfile.mkstemp(prefix=".module_errors.", dir=tmp_dir)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    try:
        import grp
        os.chown(tmp_path, -1, grp.getgrnam("xrayapi").gr_gid)
        os.chmod(tmp_path, 0o640)
    except (ImportError, KeyError, PermissionError, OSError):
        os.chmod(tmp_path, 0o644)
    os.replace(tmp_path, dst)
except Exception:
    try:
        os.unlink(tmp_path)
    except OSError:
        pass
    raise
PYEOF
}

load_all_transport_modules() {
    LOADED_TRANSPORT_MODULES=()
    BROKEN_MODULE_IDS=()
    BROKEN_MODULE_REASONS=()

    local t_dir mod_id mod_file spec_raw
    t_dir="$(_modules_transports_dir)"
    for mod_id in "${TRANSPORT_MODULE_IDS[@]}"; do
        mod_file="${t_dir}/${mod_id}.sh"
        if [[ ! -f "$mod_file" ]]; then
            BROKEN_MODULE_IDS+=("$mod_id")
            BROKEN_MODULE_REASONS+=("Файл модуля не найден: ${mod_file}")
            continue
        fi
        # shellcheck source=/dev/null
        if ! source "$mod_file"; then
            BROKEN_MODULE_IDS+=("$mod_id")
            BROKEN_MODULE_REASONS+=("Ошибка загрузки (source)")
            continue
        fi
        if [[ "$mod_id" == cdn_* ]]; then
            if ! declare -F "${mod_id}_spec" >/dev/null 2>&1; then
                BROKEN_MODULE_IDS+=("$mod_id")
                BROKEN_MODULE_REASONS+=("Отсутствует функция ${mod_id}_spec")
                continue
            fi
            spec_raw="$("${mod_id}_spec" 2>/dev/null || true)"
            if [[ -z "$spec_raw" ]] || ! python3 -c 'import json, sys; d = json.loads(sys.argv[1]); sys.exit(0 if isinstance(d, dict) and bool(d) else 1)' "$spec_raw" 2>/dev/null; then
                BROKEN_MODULE_IDS+=("$mod_id")
                BROKEN_MODULE_REASONS+=("Невалидный JSON из ${mod_id}_spec")
                continue
            fi
        fi
        LOADED_TRANSPORT_MODULES+=("$mod_id")
    done
    _persist_module_errors_json
    return 0
}

get_module_meta_field() {
    local mod_id="$1" field="$2" default_val="${3:-}"
    case "${mod_id}:${field}" in
        vless_tls:id) echo "vless_tls" ;;
        vless_tls:kind) echo "transport" ;;
        vless_tls:parent) echo "" ;;
        vless_tls:label) echo "VLESS TLS" ;;
        vless_tls:roles) echo "ru_hub" ;;
        vless_tls:order) echo "10" ;;
        vless_xhttp:id) echo "vless_xhttp" ;;
        vless_xhttp:kind) echo "transport" ;;
        vless_xhttp:parent) echo "" ;;
        vless_xhttp:label) echo "VLESS XHTTP (Базовый)" ;;
        vless_xhttp:roles) echo "ru_hub" ;;
        vless_xhttp:order) echo "20" ;;
        cdn_yandex:id) echo "cdn_yandex" ;;
        cdn_yandex:kind) echo "cdn" ;;
        cdn_yandex:parent) echo "vless_xhttp" ;;
        cdn_yandex:label) echo "Yandex CDN" ;;
        cdn_yandex:roles) echo "ru_hub" ;;
        cdn_yandex:order) echo "21" ;;
        cdn_turboflare:id) echo "cdn_turboflare" ;;
        cdn_turboflare:kind) echo "cdn" ;;
        cdn_turboflare:parent) echo "vless_xhttp" ;;
        cdn_turboflare:label) echo "TurboFlare" ;;
        cdn_turboflare:roles) echo "ru_hub" ;;
        cdn_turboflare:order) echo "22" ;;
        *) echo "$default_val" ;;
    esac
}

get_child_modules_for() {
    local parent_id="$1" m
    for m in "${LOADED_TRANSPORT_MODULES[@]}"; do
        [[ "$(get_module_meta_field "$m" "parent" "")" == "$parent_id" ]] && echo "$m"
    done
}

is_any_child_module_enabled() {
    local parent_id="$1"
    [[ "$parent_id" == "vless_xhttp" ]] || return 1
    local state_file="${STATE_FILE:-/etc/just1knode/state.json}"
    [[ -f "$state_file" ]] || return 1
    PYTHONPATH="${JUST1KNODE_LIB_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)}${PYTHONPATH:+:${PYTHONPATH}}" python3 -c '
import sys
from safe_json import load_safe_json_dict
mods = load_safe_json_dict(sys.argv[1]).get("modules", {})
if isinstance(mods, dict):
    for k, v in mods.items():
        if str(k).startswith("cdn_") and isinstance(v, dict) and v.get("enabled") is True:
            sys.exit(0)
sys.exit(1)
' "$state_file" 2>/dev/null
}

export_loaded_cdn_specs_json() {
    local pairs=() m spec_json
    for m in "${LOADED_TRANSPORT_MODULES[@]}"; do
        if [[ "$(get_module_meta_field "$m" "kind" "transport")" == "cdn" ]] && declare -F "${m}_spec" >/dev/null 2>&1; then
            spec_json="$("${m}_spec" 2>/dev/null || true)"
            [[ -n "$spec_json" ]] && pairs+=("$m" "$spec_json")
        fi
    done
    python3 - "${pairs[@]}" <<'PYEOF'
import json, sys
items = sys.argv[1:]
specs = {}
for i in range(0, len(items) - 1, 2):
    try:
        specs[items[i]] = json.loads(items[i + 1])
    except Exception:
        continue
print(json.dumps(specs, ensure_ascii=False))
PYEOF
}

_get_module_raw_json() {
    local mod_key="$1"
    python3 -c '
import json, sys
try:
    with open(sys.argv[1], "r", encoding="utf-8") as f:
        print(json.dumps(json.load(f).get("modules", {}).get(sys.argv[2], {})))
except Exception:
    print("{}")
' "$STATE_FILE" "$mod_key" 2>/dev/null || echo "{}"
}

# Общие обработчики жизненного цикла CDN-модулей (параметризованные через <id>_spec)
cdn_module_status_label() {
    local mod_key="$1"
    if is_module_broken "$mod_key"; then
        echo -e "${RED}🔴 Ошибка модуля (изолирован)${NC}"
        return 0
    fi
    if is_module_enabled "$mod_key"; then
        local c_dom
        c_dom="$(get_module_val "$mod_key" "cdn_domain" "")"
        [[ -n "$c_dom" ]] && echo -e "${GREEN}🟢 Активен (${c_dom})${NC}" || echo -e "${GREEN}🟢 Активен${NC}"
    else
        echo -e "${YELLOW}⚪ Не установлен${NC}"
    fi
}

cdn_module_install() {
    local mod_key="$1"
    check_root
    init_state_dir

    if is_module_broken "$mod_key"; then
        warn "Модуль '${mod_key}' изолирован из-за ошибки и не может быть установлен."
        return 1
    fi
    if ! declare -F "${mod_key}_spec" >/dev/null 2>&1; then
        warn "Спецификация CDN-модуля '${mod_key}' не загружена."
        return 1
    fi
    if ! is_module_enabled "vless_xhttp"; then
        warn "Сначала установите [2] VLESS XHTTP (Базовый)!"
        return 1
    fi

    local spec_json label port tag def_primary
    spec_json="$("${mod_key}_spec" 2>/dev/null || echo "{}")"
    IFS=$'\t' read -r label port tag def_primary < <(python3 -c '
import json, sys
s = json.loads(sys.argv[1])
print(
    str(s.get("label") or sys.argv[2]),
    int(s.get("port") or 8003),
    str(s.get("tag") or "just1k-wl-default"),
    "1" if s.get("primary_cdn_default") else "0",
    sep="\t",
)
' "$spec_json" "$mod_key" 2>/dev/null)

    local def_cdn_dom input_cdn_dom=""
    def_cdn_dom="$(get_module_val "$mod_key" "cdn_domain" "")"
    [[ -z "$def_cdn_dom" ]] && def_cdn_dom="$(get_state_val "cdn_domain" "")"
    [[ -z "$def_cdn_dom" || "$def_cdn_dom" == "-" ]] && def_cdn_dom="$(get_state_val "domain" "")"

    if [[ -t 0 ]]; then
        read -rp "CDN-домен для ${label} [по умолчанию: ${def_cdn_dom}]: " input_cdn_dom || true
        input_cdn_dom="${input_cdn_dom:-$def_cdn_dom}"
        input_cdn_dom="$(normalize_domain "$input_cdn_dom" 2>/dev/null || echo "$input_cdn_dom")"
    else
        input_cdn_dom="$def_cdn_dom"
    fi

    if [[ -z "$input_cdn_dom" ]] || ! validate_fqdn "$input_cdn_dom" 2>/dev/null; then
        warn "Укажите корректный FQDN домен для ${label}."
        return 1
    fi

    local prev_json prev_root_cdn mod_json
    prev_json="$(_get_module_raw_json "$mod_key")"
    prev_root_cdn="$(get_state_val "cdn_domain" "")"
    mod_json="$(python3 -c 'import json,sys; print(json.dumps({"enabled": True, "provider": sys.argv[1], "port": int(sys.argv[2]), "tag": sys.argv[3], "cdn_domain": sys.argv[4]}))' "$mod_key" "$port" "$tag" "$input_cdn_dom")"
    set_module_config "$mod_key" "$mod_json"

    if [[ "$def_primary" == "1" || -z "$prev_root_cdn" || "$prev_root_cdn" == "-" ]]; then
        set_state_val "cdn_domain" "$input_cdn_dom"
    fi

    if ! apply_v2_hub_configuration; then
        if [[ "$prev_json" == "{}" ]]; then
            remove_module_config "$mod_key"
        else
            set_module_config "$mod_key" "$prev_json"
        fi
        [[ -n "$prev_root_cdn" ]] && set_state_val "cdn_domain" "$prev_root_cdn"
        warn "Не удалось применить конфигурацию ${label}. Откат выполнен."
        return 1
    fi

    log "✔ Субмодуль ${label} (порт ${port}) успешно активирован."
    return 0
}

cdn_module_uninstall() {
    local mod_key="$1"
    check_root
    init_state_dir
    if ! is_module_enabled "$mod_key"; then
        info "Субмодуль ${mod_key} не установлен."
        return 0
    fi

    local prev_json prev_root_cdn next_root_cdn
    prev_json="$(_get_module_raw_json "$mod_key")"
    prev_root_cdn="$(get_state_val "cdn_domain" "")"

    remove_module_config "$mod_key"

    next_root_cdn="$(python3 -c '
import json, sys
try:
    with open(sys.argv[1], "r", encoding="utf-8") as f:
        st = json.load(f)
except Exception:
    st = {}
mods = st.get("modules") if isinstance(st.get("modules"), dict) else {}
found = ""
for k, m in mods.items():
    if str(k).startswith("cdn_") and isinstance(m, dict) and m.get("enabled"):
        d = str(m.get("cdn_domain") or m.get("domain") or "").strip()
        if d and d != "-":
            found = d
            break
print(found)
' "$STATE_FILE" 2>/dev/null || echo "")"
    set_state_val "cdn_domain" "$next_root_cdn"

    if ! apply_v2_hub_configuration; then
        set_module_config "$mod_key" "$prev_json"
        set_state_val "cdn_domain" "$prev_root_cdn"
        warn "Ошибка пересборки после удаления ${mod_key}. Откат."
        return 1
    fi

    log "✔ Субмодуль ${mod_key} успешно удален."
    return 0
}
