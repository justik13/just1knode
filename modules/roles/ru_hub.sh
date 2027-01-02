#!/usr/bin/env bash
# =============================================================================
# JUST1KNODE v2 - Роль 1: 🇷🇺 РУ ХАБ (входной шлюз + независимые модули)
# =============================================================================

_ru_hub_manage_bridges() {
    while true; do
        clear
        title "СВЯЗИ С ЗАРУБЕЖНЫМИ ХАБАМИ (links.json)"
        local my_ip
        my_ip="$(get_public_ipv4 2>/dev/null || echo "<IP_РУ_ХАБА>")"
        echo -e "  ${DIM:-}Связи настраиваются автоматически через админку бота (PUT /v1/node/links).${NC}"
        echo -e "  ${DIM:-}IP этого РУ ХАБа для белого списка на Зарубежном ХАБе:${NC} ${CYAN}${my_ip}${NC}\n"

        PYTHONPATH="${JUST1KNODE_LIB_DIR:-${SCRIPT_DIR:-/opt/just1knode}/lib}${PYTHONPATH:+:${PYTHONPATH}}" python3 - "${LINKS_FILE:-${API_STATE_DIR:-${STATE_DIR:-/etc/just1knode}/api}/links.json}" <<'PYEOF'
import sys
from safe_json import load_safe_json_dict
lk = load_safe_json_dict(sys.argv[1])

std = (lk.get("standard") or {}).get("bridges") or []
bi = (lk.get("bi") or {}).get("bridges") or []

print("  [Админка links.json — Стандарт (VLESS TLS)]:")
if std:
    for i, p in enumerate(std, 1):
        mark = " ★ default" if p.get("is_default") else ""
        if str(p.get("direction") or "").strip().lower() == "reverse":
            print(f"    {i}. [{p.get('code', '-')}] {p.get('ip', '-')} (SNI: {p.get('sni', '-')}) ⇐ reverse :443{mark}")
        else:
            print(f"    {i}. [{p.get('code', '-')}] {p.get('ip', '-')}:{p.get('port', 443)} (SNI: {p.get('sni', '-')}){mark}")
else:
    print("    ⚪ Не задано")

print("  [Админка links.json — Белый Интернет (XHTTP + CDN)]:")
if bi:
    for i, p in enumerate(bi, 1):
        mark = " ★ default" if p.get("is_default") else ""
        if str(p.get("direction") or "").strip().lower() == "reverse":
            print(f"    {i}. [{p.get('code', '-')}] {p.get('ip', '-')} (SNI: {p.get('sni', '-')}) ⇐ reverse :443{mark}")
        else:
            print(f"    {i}. [{p.get('code', '-')}] {p.get('ip', '-')}:{p.get('port', 443)} (SNI: {p.get('sni', '-')}){mark}")
else:
    print("    ⚪ Не задано")

if not std and not bi:
    print("\n  ⚠ Активных мостов нет: зарубежный трафик блокируется (block), работает только Рунет (direct).")
PYEOF
        echo ""
        echo -e "  ${BOLD}[1]${NC} 🔄 Сбросить связи links.json и переприменить"
        echo -e "  ${BOLD}[0]${NC} ⬅️  Назад"
        echo ""
        local b_choice=""
        read -rp "Выберите действие [0-1]: " b_choice || true
        case "$b_choice" in
            1)
                local confirm_reset=""
                read -rp "Сбросить links.json и очистить все связи узла? [y/N]: " confirm_reset || true
                if [[ ! "$confirm_reset" =~ ^[Yy]$ ]]; then
                    warn "Сброс отменён."
                    sleep 1
                    continue
                fi
                save_links_json "{}"
                apply_v2_hub_configuration || true
                log "✔ Синхронизированные связи очищены."
                read -rp "Нажмите Enter..." || true
                ;;
            0|"") return 0 ;;
            *) warn "Неверный выбор."; sleep 1 ;;
        esac
    done
}

ru_hub_show_connection_details() {
    title "ДАННЫЕ ПОДКЛЮЧЕНИЯ (РУ ХАБ)"
    local my_ip domain cdn_dom secret_path api_url api_key
    my_ip="$(get_public_ipv4 2>/dev/null || echo "-")"
    domain="$(get_state_val "domain" "-")"
    cdn_dom="$(get_state_val "cdn_domain" "-")"
    secret_path="$(get_state_val "secret_base_path" "-")"
    api_url="$(get_state_val "api_url" "")"
    if [[ -z "$api_url" || "$api_url" == "-" ]]; then
        api_url="https://${domain}:8444"
    fi
    api_key="$(get_state_val "api_key" "-")"

    echo -e "  🌐 IP / Домен:        ${CYAN}${my_ip} / ${domain}${NC}"
    echo -e "  🔗 API URL для бота:  ${CYAN}${api_url}${NC}"
    echo -e "  🔑 API Токен:         ${YELLOW}${api_key}${NC}"
    echo -e "  ☁️  CDN Домен:        ${CYAN}${cdn_dom}${NC}"
    echo -e "  🛡️  Секретный префикс: ${MAGENTA}${secret_path}${NC}"
    echo ""
}

_ru_hub_toggle_module() {
    local mod_id="$1"
    if is_module_broken "$mod_id"; then
        local reason
        reason="$(get_broken_module_reason "$mod_id" 2>/dev/null || echo "ошибка синтаксиса/контракта")"
        warn "Модуль '${mod_id}' изолирован из-за ошибки: ${reason}"
        read -rp "Нажмите Enter..." || true
        return 1
    fi
    local label
    label="$(get_module_meta_field "$mod_id" "label" "$mod_id")"
    local parent
    parent="$(get_module_meta_field "$mod_id" "parent" "")"
    if [[ -n "$parent" ]] && ! is_module_enabled "$parent"; then
        warn "Сначала установите родительский модуль '${parent}'!"
        sleep 1
        return 1
    fi

    if is_module_enabled "$mod_id"; then
        echo ""
        echo "  [1] Пересобрать / обновить настройки '${label}'"
        echo "  [2] Удалить модуль '${label}'"
        echo "  [0] Отмена"
        local sub=""
        read -rp "Выбор [0-2]: " sub || true
        case "$sub" in
            1) "${mod_id}_install" || true; read -rp "Нажмите Enter..." || true ;;
            2) "${mod_id}_uninstall" || true; read -rp "Нажмите Enter..." || true ;;
        esac
    else
        "${mod_id}_install" || true
        read -rp "Нажмите Enter..." || true
    fi
}

ru_hub_menu() {
    check_root
    init_state_dir
    while true; do
        clear
        local domain bot_dom links_info mod_cnt
        domain="$(get_state_val "domain" "-")"
        bot_dom="$(get_state_val "bot_domain" "-")"
        mod_cnt="$(count_enabled_modules)"
        links_info="$(PYTHONPATH="${JUST1KNODE_LIB_DIR:-${SCRIPT_DIR:-/opt/just1knode}/lib}${PYTHONPATH:+:${PYTHONPATH}}" python3 - "${LINKS_FILE:-${API_STATE_DIR:-${STATE_DIR:-/etc/just1knode}/api}/links.json}" <<'PYEOF' 2>/dev/null || echo "0|0"
import sys
from safe_json import load_safe_json_dict
lk = load_safe_json_dict(sys.argv[1])
std_cnt = len((lk.get("standard") or {}).get("bridges") or [])
bi_cnt = len((lk.get("bi") or {}).get("bridges") or [])
print(f"{std_cnt}|{bi_cnt}")
PYEOF
)"
        local std_cnt="${links_info%%|*}"
        local bi_cnt="${links_info#*|}"

        echo -e "${BOLD}${BLUE}═════════════════════════════════════════════════════════════${NC}"
        echo -e "${BOLD}  🇷🇺 УПРАВЛЕНИЕ РОЛЬЮ: РУ ХАБ${NC}"
        echo -e "${BOLD}${BLUE}═════════════════════════════════════════════════════════════${NC}"
        echo -e "  Домен:    ${CYAN}${domain}${NC}   |   Бота /sub/: ${CYAN}${bot_dom}${NC}"
        echo -e "  Модули:   ${CYAN}${mod_cnt}${NC}   |   Мосты: Стандарт=${CYAN}${std_cnt}${NC}, БИ=${CYAN}${bi_cnt}${NC}"
        if [[ ${#BROKEN_MODULE_IDS[@]} -gt 0 ]]; then
            echo -e "  ${RED}⚠ Изолированы битые модули:${NC} ${BROKEN_MODULE_IDS[*]}"
        fi
        echo ""

        local tls_lbl xhttp_lbl
        tls_lbl="$(declare -F vless_tls_status_label >/dev/null && vless_tls_status_label || echo -e "${RED}🔴 Изолирован / не загружен${NC}")"
        xhttp_lbl="$(declare -F vless_xhttp_status_label >/dev/null && vless_xhttp_status_label || echo -e "${RED}🔴 Изолирован / не загружен${NC}")"
        echo -e "  ${BOLD}[1]${NC} VLESS TLS              ${tls_lbl}"
        echo -e "  ${BOLD}[2]${NC} VLESS XHTTP (Базовый)  ${xhttp_lbl}"

        local child_ids=()
        local c_id c_idx=1
        if is_module_enabled "vless_xhttp" && ! is_module_broken "vless_xhttp"; then
            while IFS= read -r c_id; do
                [[ -z "$c_id" ]] && continue
                child_ids+=("$c_id")
                local c_lbl c_st
                c_lbl="$(get_module_meta_field "$c_id" "label" "$c_id")"
                c_st="$("${c_id}_status_label" 2>/dev/null || echo -e "${RED}🔴 Ошибка${NC}")"
                printf "      \033[1m[2.%d]\033[0m %-16s %b\n" "$c_idx" "$c_lbl" "$c_st"
                c_idx=$((c_idx + 1))
            done < <(get_child_modules_for "vless_xhttp")
        fi

        echo -e "  ${BOLD}[3]${NC} Связи на Зарубежные ХАБы (Стандарт=${std_cnt}, БИ=${bi_cnt})"
        echo -e "  ${BOLD}[4]${NC} Данные для подключения и CDN"
        echo -e "  ${BOLD}[5]${NC} Переприменить конфигурацию роли"
        echo -e "  ${BOLD}[B]${NC} Сменить роль$([[ "${mod_cnt:-0}" -gt 0 ]] && echo " ${DIM:-}(сначала удалите модули)${NC}" || true)"
        echo -e "  ${BOLD}[0]${NC} Назад в главное меню"
        echo ""

        local choice=""
        read -rp "Выберите пункт: " choice || true
        case "$choice" in
            1) _ru_hub_toggle_module "vless_tls" ;;
            2) _ru_hub_toggle_module "vless_xhttp" ;;
            2.*)
                if ! is_module_enabled "vless_xhttp"; then
                    warn "Сначала установите [2] VLESS XHTTP (Базовый)."
                    sleep 1
                else
                    local sub_n="${choice#2.}"
                    if [[ "$sub_n" =~ ^[0-9]+$ ]] && [[ "$sub_n" -ge 1 && "$sub_n" -le ${#child_ids[@]} ]]; then
                        _ru_hub_toggle_module "${child_ids[$((sub_n - 1))]}"
                    else
                        warn "Неверный номер субмодуля."
                        sleep 1
                    fi
                fi
                ;;
            3) _ru_hub_manage_bridges ;;
            4) ru_hub_show_connection_details; read -rp "Нажмите Enter..." || true ;;
            5) apply_v2_hub_configuration || true; read -rp "Нажмите Enter..." || true ;;
            b|B)
                if change_role_guarded; then
                    return 0
                fi
                read -rp "Нажмите Enter..." || true
                ;;
            0|"") return 0 ;;
            *) warn "Неверный выбор."; sleep 1 ;;
        esac
    done
}
