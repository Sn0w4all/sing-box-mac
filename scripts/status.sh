#!/usr/bin/env bash
# Быстрая диагностика стека. Только читает, ничего не меняет.
set -uo pipefail
UIDN="$(id -u)"
ok()   { printf '  \033[32mOK\033[0m   %s\n' "$*"; }
bad()  { printf '  \033[31mFAIL\033[0m %s\n' "$*"; }

echo "== launchd"
runtime_jobs=(singbox pac monitor)
awg_plist="$HOME/Library/LaunchAgents/com.anton.claude-vps.mihomo.plist"
if [ -f "$awg_plist" ]; then runtime_jobs+=(mihomo); fi
for name in "${runtime_jobs[@]}"; do
  st=$(launchctl print "gui/$UIDN/com.anton.claude-vps.$name" 2>/dev/null | grep -m1 -E '^\s+state' | awk '{print $3}')
  [ "$st" = running ] && ok "$name: running" || bad "$name: ${st:-не загружен}"
done

echo "== порты"
nc -z 127.0.0.1 7890 2>/dev/null && ok "7890 (sing-box mixed)" || bad "7890 не слушается"
nc -z 127.0.0.1 7891 2>/dev/null && ok "7891 (PAC-сервер)" || bad "7891 не слушается"
nc -z 127.0.0.1 7892 2>/dev/null && ok "7892 (панель sing-box)" || bad "7892 не слушается"
if [ -f "$awg_plist" ]; then
  nc -z 127.0.0.1 17920 2>/dev/null && ok "17920 (AmneziaWG SOCKS)" || bad "17920 не слушается"
fi

echo "== PAC"
pac=$(curl -s --max-time 3 http://127.0.0.1:7891/proxy.pac || true)
echo "$pac" | grep -q migadu && ok "PAC отдаётся и содержит правило Migadu" || bad "PAC недоступен или без правила Migadu"
if scutil --proxy | grep -q 'ProxyAutoConfigEnable : 1'; then
  ok "PAC действует (scutil --proxy)"
else
  vpn=$(scutil --nc list | grep -E '\(Connected\)' | sed -E 's/.*"([^"]+)".*/\1/' | head -1)
  if [ -n "$vpn" ]; then
    printf '  Системный PAC не активен. Подключён VPN "%s".\n' "$vpn"
  else
    printf '  Системный PAC выключен в настройках macOS.\n'
  fi
fi

echo "== выход через VPS"
ip=$(curl -q -fsS --max-time 15 -4 --noproxy '' -x http://127.0.0.1:7890 https://api.ipify.org || true)
[ -n "$ip" ] && ok "внешний IP через прокси: $ip" || bad "прокси не отвечает"

echo "== версии sing-box"
report_binary() {
  local description="$1" binary="$2" version digest
  if [[ -z "$binary" || ! -x "$binary" ]]; then
    printf '  %s: бинарник недоступен\n' "$description"
    return
  fi
  if version=$("$binary" version 2>/dev/null); then
    printf '  %s: %s (%s)\n' "$description" "${version%%$'\n'*}" "$binary"
    if digest=$(/usr/bin/shasum -a 256 "$binary" 2>/dev/null); then
      printf '    SHA-256 %s\n' "${digest%% *}"
    fi
  else
    bad "$description: версия недоступна ($binary)"
  fi
}

singbox_plist="$HOME/Library/LaunchAgents/com.anton.claude-vps.singbox.plist"
main_binary=$(/usr/libexec/PlistBuddy -c 'Print :ProgramArguments:0' "$singbox_plist" 2>/dev/null || true)
tun_binary="/Library/Application Support/CodexTUN/bin/sing-box"
report_binary "Пользовательский прокси" "$main_binary"
if [[ -d "${tun_binary%/bin/sing-box}" && ! -x "${tun_binary%/bin/sing-box}" ]]; then
  printf '  Системный TUN: версия доступна администратору (каталог защищён)\n'
else
  report_binary "Системный TUN" "$tun_binary"
fi
if [[ -n "$main_binary" && -r "$main_binary" && -r "$tun_binary" ]]; then
  if cmp -s "$main_binary" "$tun_binary"; then
    ok "сборки sing-box совпадают"
  else
    printf '  Сборки sing-box различаются. Системная копия обновляется отдельно.\n'
  fi
fi
python3 -I "$(dirname "$0")/codex-tun.py" status

echo "== каналы (selector proxy, clash API 127.0.0.1:9090)"
if launchctl print "gui/$UIDN/com.anton.claude-vps.failover" >/dev/null 2>&1; then
  ok "сторож failover загружен (запуск раз в 30 с)"
else
  bad "сторож failover не загружен"
fi
snapshot=$(bash "$(dirname "$0")/failover.sh" status)
python3 -I -c '
import json, sys, time
state = json.load(sys.stdin)
checked = state.get("checked_at")
if not checked or time.time() - checked > 90:
    print("  Статус проверок отсутствует или устарел")
else:
    print("  Режим {} · Состояние {} · Канал {}".format(
        state.get("mode"), state.get("health"), state.get("selected") or "—"))
    for tag, channel in state.get("channels", {}).items():
        delay = channel.get("delay_ms")
        outcome = f"{delay} мс" if delay is not None else "не отвечает"
        print(f"  {tag}: {outcome}")
    print("  Уведомлений в очереди: {}".format(state.get("pending_alerts", 0)))
    print("  Telegram {}".format("настроен" if state.get("notifications_enabled") else "выключен"))
' <<< "$snapshot"

echo "== Thunderbird (почта Migadu должна идти через 127.0.0.1:7890)"
tb_status=0
tb=$(pgrep -ix thunderbird 2>/dev/null) || tb_status=$?
if [ "$tb_status" = 1 ]; then
  echo "  Thunderbird не запущен"
elif [ "$tb_status" != 0 ]; then
  echo "  Состояние Thunderbird недоступно"
else
  tb=${tb%%$'\n'*}
  direct=$(lsof -nP -a -p "$tb" -iTCP 2>/dev/null | grep -cE ':(993|465|587)\b' || true)
  via=$(lsof -nP -a -p "$tb" -iTCP 2>/dev/null | grep -c '127.0.0.1:7890' || true)
  [ "${direct:-0}" = 0 ] && ok "прямых соединений на 993/465/587 нет, через прокси: $via" || bad "прямых соединений к почтовым портам: $direct (PAC не сработал?)"
fi
