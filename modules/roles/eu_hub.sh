#!/usr/bin/env bash
# =============================================================================
# JUST1KNODE v2 - Роль 2: 🌍 Зарубежный ХАБ (чистый транзитный мост 443)
# =============================================================================

_eu_hub_show_ru_whitelist() {
    clear
    title "ДОСТУП ОТ РУ ХАБОВ (UFW 443, СИНХРОНИЗАЦИЯ БОТА)"
    local my_ip domain t_uuid
    my_ip="$(get_public_ipv4 2>/dev/null || echo "-")"
    domain="$(get_state_val "domain" "-")"
    t_uuid="$(get_state_val "tunnel_uuid" "-")"

    echo -e "  ${BOLD}Параметры этого Зарубежного ХАБа для админки / РУ ХАБа:${NC}"
    echo -e "    IP:          ${CYAN}${my_ip}${NC}"
    echo -e "    Порт:        ${CYAN}443${NC}"
    echo -e "    SNI (FQDN):  ${CYAN}${domain}${NC}"
    echo -e "    Bridge UUID: ${YELLOW}${t_uuid}${NC}\n"

    echo -e "  ${BOLD}Разрешённые IP РУ ХАБов (синхронизированы ботом в links.json):${NC}"
    python3 - "${LINKS_FILE:-${STATE_DIR:-/etc/just1knode}/links.json}" <<'PYEOF'
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as fp:
        lk = json.load(fp)
except Exception:
    lk = {}
if not isinstance(lk, dict):
    lk = {}
ips = []
for x in (lk.get("allowed_ru_ips") or []):
    s = x.get("ip") if isinstance(x, dict) else x
    s = str(s or "").strip()
    if s and s != "-" and s not in ips:
        ips.append(s)
for arr_k in ("incoming_ru_hubs", "incoming_hubs"):
    for item in (lk.get(arr_k) or []):
        if isinstance(item, dict):
            s = str(item.get("ip") or "").strip()
            if s and s != "-" and s not in ips:
                ips.append(s)
if not ips:
    print("    ⚪ Нет синхронизированных IP РУ ХАБов (порт 443 закрыт от мира — Fail-Closed).")
else:
    for i, ip in enumerate(ips, 1):
        print(f"    {i}. {ip}")
PYEOF
    echo ""
    echo -e "  ${DIM:-}Белый список управляется централизованно через админку бота (PUT /v1/node/links).${NC}\n"
    read -rp "Нажмите Enter для возврата..." || true
}

_eu_hub_manage_exits() {
    while true; do
        clear
        title "ВЫХОДНЫЕ НОДЫ (links.json)"
        python3 - "${LINKS_FILE:-${STATE_DIR:-/etc/just1knode}/links.json}" <<'PYEOF'
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as fp:
        lk = json.load(fp)
except Exception:
    lk = {}
ex_api = (lk.get("exit_nodes") or []) if isinstance(lk, dict) else []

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
        local domain counts exits_cnt ru_cnt mod_cnt
        domain="$(get_state_val "domain" "-")"
        counts="$(python3 - "${LINKS_FILE:-${STATE_DIR:-/etc/just1knode}/links.json}" <<'PYEOF' 2>/dev/null || echo "0|0"
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as fp:
        lk = json.load(fp)
except Exception:
    lk = {}
if not isinstance(lk, dict):
    lk = {}
ru = set()
for x in (lk.get("allowed_ru_ips") or []):
    s = x.get("ip") if isinstance(x, dict) else x
    s = str(s or "").strip()
    if s and s != "-":
        ru.add(s)
for arr_k in ("incoming_ru_hubs", "incoming_hubs"):
    for item in (lk.get(arr_k) or []):
        if isinstance(item, dict):
            s = str(item.get("ip") or "").strip()
            if s and s != "-":
                ru.add(s)
ex = len(lk.get("exit_nodes") or [])
print(f"{len(ru)}|{ex}")
PYEOF
)"
        ru_cnt="${counts%%|*}"
        exits_cnt="${counts#*|}"
        mod_cnt="$(count_enabled_modules)"

        echo -e "${BOLD}${BLUE}═════════════════════════════════════════════════════════════${NC}"
        echo -e "${BOLD}  🌍 УПРАВЛЕНИЕ РОЛЬЮ: ЗАРУБЕЖНЫЙ ХАБ (ТРАНЗИТНЫЙ МОСТ)${NC}"
        echo -e "${BOLD}${BLUE}═════════════════════════════════════════════════════════════${NC}"
        echo -e "  Домен (SNI):   ${CYAN}${domain}${NC}   |   Порт: ${CYAN}443 (TLS без freedom)${NC}"
        echo -e "  РУ ХАБы (UFW): ${CYAN}${ru_cnt}${NC}      |   Выходные НОДЫ: ${CYAN}${exits_cnt}${NC}\n"

        echo -e "  ${BOLD}[1]${NC} Доступ от РУ ХАБов (Белый список UFW + данные подключения)"
        echo -e "  ${BOLD}[2]${NC} Связи с Выходными НОДАми (${exits_cnt} шт.)"
        echo -e "  ${BOLD}[3]${NC} Переприменить конфигурацию моста, SSL и UFW"
        echo -e "  ${BOLD}[B]${NC} Сменить роль$([[ "${mod_cnt:-0}" -gt 0 ]] && echo " ${DIM:-}(сначала удалите модули)${NC}" || true)"
        echo -e "  ${BOLD}[0]${NC} Назад в главное меню"
        echo ""

        local choice=""
        read -rp "Выберите пункт: " choice || true
        case "$choice" in
            1) _eu_hub_show_ru_whitelist ;;
            2) _eu_hub_manage_exits ;;
            3) apply_v2_hub_configuration || true; read -rp "Нажмите Enter..." || true ;;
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
