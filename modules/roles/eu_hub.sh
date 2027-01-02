#!/usr/bin/env bash
# =============================================================================
# JUST1KNODE v2 - Роль 2: 🌍 Зарубежный ХАБ (чистый транзитный мост)
# =============================================================================

_eu_hub_get_relay_port() {
    local rp=""
    rp="$(get_state_val "relay_port" "443" 2>/dev/null || echo "443")"
    if ! [[ "$rp" =~ ^[0-9]+$ ]] || (( rp < 1 || rp > 65535 )); then
        rp="443"
    fi
    echo "$rp"
}

_eu_hub_get_bridge_transport() {
    local tr=""
    tr="$(get_state_val "bridge_transport" "vision" 2>/dev/null || echo "vision")"
    tr="${tr,,}"
    if [[ "$tr" != "xhttp" ]]; then
        tr="vision"
    fi
    echo "$tr"
}

_eu_hub_get_bridge_fp() {
    local fp=""
    fp="$(get_state_val "bridge_fp" "hellochrome_155" 2>/dev/null || echo "hellochrome_155")"
    fp="${fp,,}"
    case "$fp" in
        hellochrome_155|chrome|firefox) ;;
        *) fp="hellochrome_155" ;;
    esac
    echo "$fp"
}

_eu_hub_show_ru_whitelist() {
    clear
    local relay_port my_ip domain t_uuid cur_tr cur_fp cur_xp
    relay_port="$(_eu_hub_get_relay_port)"
    cur_tr="$(_eu_hub_get_bridge_transport)"
    cur_fp="$(_eu_hub_get_bridge_fp)"
    cur_xp="$(get_state_val "bridge_xhttp_path" "" 2>/dev/null || echo "")"
    title "ДОСТУП ОТ РУ ХАБОВ (UFW ${relay_port}, СИНХРОНИЗАЦИЯ БОТА)"
    my_ip="$(get_public_ipv4 2>/dev/null || echo "-")"
    domain="$(get_state_val "domain" "-")"
    t_uuid="$(get_state_val "tunnel_uuid" "-")"

    echo -e "  ${BOLD}Параметры этого Зарубежного ХАБа для админки / РУ ХАБа:${NC}"
    echo -e "    IP:          ${CYAN}${my_ip}${NC}"
    echo -e "    Порт:        ${CYAN}${relay_port}${NC}"
    echo -e "    SNI (FQDN):  ${CYAN}${domain}${NC}"
    echo -e "    Транспорт:   ${CYAN}${cur_tr}${NC}"
    if [[ "$cur_tr" == "xhttp" ]]; then
        echo -e "    XHTTP Path:  ${CYAN}${cur_xp:-авто-генерация}${NC}"
    fi
    echo -e "    uTLS FP:     ${CYAN}${cur_fp}${NC}"
    echo -e "    Bridge UUID: ${YELLOW}${t_uuid}${NC}\n"

    echo -e "  ${BOLD}Разрешённые IP РУ ХАБов (синхронизированы ботом в links.json):${NC}"
    PYTHONPATH="${JUST1KNODE_LIB_DIR:-${SCRIPT_DIR:-/opt/just1knode}/lib}${PYTHONPATH:+:${PYTHONPATH}}" python3 - "${LINKS_FILE:-${API_STATE_DIR:-${STATE_DIR:-/etc/just1knode}/api}/links.json}" "$relay_port" <<'PYEOF'
import sys
from safe_json import load_safe_json_dict
lk = load_safe_json_dict(sys.argv[1])
relay_port = sys.argv[2] if len(sys.argv) > 2 else "443"
ips = []
for x in (lk.get("allowed_ru_ips") or []):
    s = x.get("ip") if isinstance(x, dict) else x
    s = str(s or "").strip()
    if s and s != "-" and s not in ips:
        ips.append(s)
for arr_k in ("incoming_hubs",):
    for item in (lk.get(arr_k) or []):
        if isinstance(item, dict):
            s = str(item.get("ip") or "").strip()
            if s and s != "-" and s not in ips:
                ips.append(s)
if not ips:
    print(f"    ⚪ Нет синхронизированных IP РУ ХАБов (порт {relay_port} закрыт от мира — Fail-Closed).")
else:
    for i, ip in enumerate(ips, 1):
        print(f"    {i}. {ip}")
rev_targets = [rt for rt in (lk.get("reverse_targets") or []) if isinstance(rt, dict)]
if rev_targets:
    print("\n  Обратные мосты к РУ ХАБам (VLESS Reverse, исходящие с этого узла):")
    for i, rt in enumerate(rev_targets, 1):
        print(f"    {i}. [{rt.get('code', '-')}] -> {rt.get('ip', '-')}:{rt.get('port', 443)} (SNI: {rt.get('sni', '-')}, exit: {rt.get('exit_code', '-')})")
PYEOF
    echo ""
    echo -e "  ${DIM:-}Белый список управляется централизованно через админку бота (PUT /v1/node/links).${NC}\n"
    read -rp "Нажмите Enter для возврата..." || true
}

_eu_hub_change_relay_port() {
    local cur_port new_port=""
    cur_port="$(_eu_hub_get_relay_port)"
    echo ""
    echo -e "  Текущий порт транзитного моста: ${CYAN}${cur_port}${NC}"
    read -rp "Введите новый порт (1-65535, Enter для отмены): " new_port || true
    new_port="${new_port//[[:space:]]/}"
    if [[ -z "$new_port" ]]; then
        warn "Изменение порта отменено."
        return 0
    fi
    if ! [[ "$new_port" =~ ^[0-9]+$ ]] || (( new_port < 1 || new_port > 65535 )); then
        warn "Некорректный порт: допустим диапазон 1..65535."
        return 1
    fi
    if [[ "$new_port" == "80" || "$new_port" == "8444" ]]; then
        warn "Порт ${new_port} зарезервирован системой (HTTP fallback / API). Выберите другой порт."
        return 1
    fi
    if declare -F is_ssh_port >/dev/null 2>&1 && is_ssh_port "$new_port"; then
        warn "Порт ${new_port} используется SSH. Выберите другой порт."
        return 1
    fi
    if [[ "$new_port" == "$cur_port" ]]; then
        log "Порт моста уже равен ${cur_port}."
        return 0
    fi
    set_state_val "relay_port" "$new_port"
    if apply_v2_hub_configuration; then
        log "✔ Порт транзитного моста изменён: ${cur_port} -> ${new_port} (Xray и UFW обновлены)."
        return 0
    fi
    set_state_val "relay_port" "$cur_port"
    warn "Не удалось применить новую конфигурацию для порта ${new_port}; relay_port откатан обратно на ${cur_port}."
    return 1
}

_eu_hub_toggle_bridge_transport() {
    local cur_tr="" next_tr="" cur_path="" gen_path="" confirm_tr=""
    cur_tr="$(_eu_hub_get_bridge_transport)"
    if [[ "$cur_tr" == "xhttp" ]]; then
        next_tr="vision"
    else
        next_tr="xhttp"
    fi

    echo ""
    echo -e "  Текущий транспорт моста: ${CYAN}${cur_tr}${NC}"
    echo -e "  Переключение на:         ${CYAN}${next_tr}${NC}"
    echo -e "  ${YELLOW}Внимание:${NC} до синхронизации с РУ ХАБами (до ~60 сек) мост через этот узел будет недоступен."
    read -rp "Продолжить переключение транспорта моста? [y/N]: " confirm_tr || true
    if [[ ! "$confirm_tr" =~ ^[Yy]$ ]]; then
        warn "Переключение транспорта моста отменено."
        return 0
    fi
    if [[ "$next_tr" == "xhttp" ]]; then
        cur_path="$(get_state_val "bridge_xhttp_path" "" 2>/dev/null || echo "")"
        if [[ -z "$cur_path" || "$cur_path" == "-" ]]; then
            gen_path="$(python3 -c 'import secrets; print("/assets_" + secrets.token_hex(4))' 2>/dev/null || echo "")"
            if [[ -z "$gen_path" ]]; then
                warn "Не удалось сгенерировать путь для XHTTP."
                return 1
            fi
            set_state_val "bridge_xhttp_path" "$gen_path"
        fi
    fi

    set_state_val "bridge_transport" "$next_tr"
    if apply_v2_hub_configuration; then
        log "✔ Транспорт моста переключён: ${cur_tr} -> ${next_tr}."
        return 0
    fi
    set_state_val "bridge_transport" "$cur_tr"
    if [[ -n "$gen_path" ]]; then
        set_state_val "bridge_xhttp_path" ""
    fi
    warn "Не удалось применить транспорт ${next_tr}; bridge_transport откатан обратно на ${cur_tr}."
    return 1
}

_eu_hub_change_bridge_fp() {
    local cur_fp="" fp_choice="" next_fp=""
    cur_fp="$(_eu_hub_get_bridge_fp)"
    echo ""
    echo -e "  Текущий uTLS отпечаток моста: ${CYAN}${cur_fp}${NC}"
    echo -e "  ${BOLD}[1]${NC} hellochrome_155"
    echo -e "  ${BOLD}[2]${NC} chrome (идентичен hellochrome_155 на Xray 26.12+)"
    echo -e "  ${BOLD}[3]${NC} firefox"
    echo -e "  ${BOLD}[0]${NC} Отмена"
    read -rp "Выберите отпечаток [0-3]: " fp_choice || true
    case "$fp_choice" in
        1) next_fp="hellochrome_155" ;;
        2) next_fp="chrome" ;;
        3) next_fp="firefox" ;;
        0|"")
            warn "Смена uTLS отпечатка отменена."
            return 0
            ;;
        *)
            warn "Некорректный выбор отпечатка."
            return 1
            ;;
    esac
    if [[ "$next_fp" == "$cur_fp" ]]; then
        log "uTLS отпечаток уже равен ${cur_fp}."
        return 0
    fi
    set_state_val "bridge_fp" "$next_fp"
    if apply_v2_hub_configuration; then
        log "✔ uTLS отпечаток моста изменён: ${cur_fp} -> ${next_fp}."
        return 0
    fi
    set_state_val "bridge_fp" "$cur_fp"
    warn "Не удалось применить uTLS отпечаток ${next_fp}; bridge_fp откатан обратно на ${cur_fp}."
    return 1
}

_eu_hub_manage_exits() {
    while true; do
        clear
        title "ВЫХОДНЫЕ НОДЫ (links.json)"
        PYTHONPATH="${JUST1KNODE_LIB_DIR:-${SCRIPT_DIR:-/opt/just1knode}/lib}${PYTHONPATH:+:${PYTHONPATH}}" python3 - "${LINKS_FILE:-${API_STATE_DIR:-${STATE_DIR:-/etc/just1knode}/api}/links.json}" <<'PYEOF'
import sys
from safe_json import load_safe_json_dict
lk = load_safe_json_dict(sys.argv[1])
ex_api = lk.get("exit_nodes") or []

print("  [Админка links.json — Выходные НОДЫ]:")
if ex_api:
    for i, p in enumerate(ex_api, 1):
        mark = " ★ default" if p.get("is_default") else ""
        print(f"    {i}. [{p.get('code', '-')}] {p.get('name', p.get('code', '-'))} -> {p.get('ip', '-')}:{p.get('port', 443)} (SNI: {p.get('sni', '-')}){mark}")
else:
    print("    ⚪ Выходные НОДЫ еще не привязаны (Freedom на Зарубежном ХАБе запрещён!).")
PYEOF
        echo ""
        echo -e "  ${BOLD}[1]${NC} 🔄 Сбросить links.json и переприменить"
        echo -e "  ${BOLD}[0]${NC} ⬅️  Назад"
        echo ""
        local e_choice=""
        read -rp "Выберите действие [0-1]: " e_choice || true
        case "$e_choice" in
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
                log "✔ Связи сброшены и переприменены."
                read -rp "Нажмите Enter..." || true
                ;;
            0|"") return 0 ;;
            *) warn "Неверный выбор."; sleep 1 ;;
        esac
    done
}

eu_hub_menu() {
    check_root
    init_state_dir
    while true; do
        clear
        local domain relay_port bridge_transport bridge_fp counts exits_cnt ru_cnt rev_cnt mod_cnt
        domain="$(get_state_val "domain" "-")"
        relay_port="$(_eu_hub_get_relay_port)"
        bridge_transport="$(_eu_hub_get_bridge_transport)"
        bridge_fp="$(_eu_hub_get_bridge_fp)"
        counts="$(PYTHONPATH="${JUST1KNODE_LIB_DIR:-${SCRIPT_DIR:-/opt/just1knode}/lib}${PYTHONPATH:+:${PYTHONPATH}}" python3 - "${LINKS_FILE:-${API_STATE_DIR:-${STATE_DIR:-/etc/just1knode}/api}/links.json}" <<'PYEOF' 2>/dev/null || echo "0|0|0"
import sys
from safe_json import load_safe_json_dict
lk = load_safe_json_dict(sys.argv[1])
ru = set()
for x in (lk.get("allowed_ru_ips") or []):
    s = x.get("ip") if isinstance(x, dict) else x
    s = str(s or "").strip()
    if s and s != "-":
        ru.add(s)
for arr_k in ("incoming_hubs",):
    for item in (lk.get(arr_k) or []):
        if isinstance(item, dict):
            s = str(item.get("ip") or "").strip()
            if s and s != "-":
                ru.add(s)
ex = len(lk.get("exit_nodes") or [])
rev = len([rt for rt in (lk.get("reverse_targets") or []) if isinstance(rt, dict)])
print(f"{len(ru)}|{ex}|{rev}")
PYEOF
)"
        IFS='|' read -r ru_cnt exits_cnt rev_cnt <<< "$counts"
        mod_cnt="$(count_enabled_modules)"

        echo -e "${BOLD}${BLUE}═════════════════════════════════════════════════════════════${NC}"
        echo -e "${BOLD}  🌍 УПРАВЛЕНИЕ РОЛЬЮ: ЗАРУБЕЖНЫЙ ХАБ (ТРАНЗИТНЫЙ МОСТ)${NC}"
        echo -e "${BOLD}${BLUE}═════════════════════════════════════════════════════════════${NC}"
        echo -e "  Домен (SNI):   ${CYAN}${domain}${NC}   |   Порт: ${CYAN}${relay_port} (TLS без freedom)${NC}"
        echo -e "  Транспорт:     ${CYAN}${bridge_transport}${NC}   |   uTLS: ${CYAN}${bridge_fp}${NC}"
        echo -e "  РУ ХАБы (UFW): ${CYAN}${ru_cnt}${NC}   |   Reverse: ${CYAN}${rev_cnt:-0}${NC}   |   Выходные НОДЫ: ${CYAN}${exits_cnt}${NC}\n"

        echo -e "  ${BOLD}[1]${NC} Доступ от РУ ХАБов (Белый список UFW + данные подключения)"
        echo -e "  ${BOLD}[2]${NC} Связи с Выходными НОДАми (${exits_cnt} шт.)"
        echo -e "  ${BOLD}[3]${NC} Переприменить конфигурацию моста, SSL и UFW"
        echo -e "  ${BOLD}[4]${NC} Изменить порт моста (сейчас: ${relay_port})"
        echo -e "  ${BOLD}[5]${NC} Переключить транспорт моста (сейчас: ${bridge_transport})"
        echo -e "  ${BOLD}[6]${NC} Изменить uTLS отпечаток моста (сейчас: ${bridge_fp})"
        echo -e "  ${BOLD}[B]${NC} Сменить роль$([[ "${mod_cnt:-0}" -gt 0 ]] && echo " ${DIM:-}(сначала удалите модули)${NC}" || true)"
        echo -e "  ${BOLD}[0]${NC} Назад в главное меню"
        echo ""

        local choice=""
        read -rp "Выберите пункт: " choice || true
        case "$choice" in
            1) _eu_hub_show_ru_whitelist ;;
            2) _eu_hub_manage_exits ;;
            3) apply_v2_hub_configuration || true; read -rp "Нажмите Enter..." || true ;;
            4) _eu_hub_change_relay_port || true; read -rp "Нажмите Enter..." || true ;;
            5) _eu_hub_toggle_bridge_transport || true; read -rp "Нажмите Enter..." || true ;;
            6) _eu_hub_change_bridge_fp || true; read -rp "Нажмите Enter..." || true ;;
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
