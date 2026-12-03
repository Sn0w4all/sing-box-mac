#!/bin/bash
set -euo pipefail
PATH=/usr/bin:/bin:/usr/sbin:/sbin

repo="$(cd "$(dirname "$0")/.." && pwd)"
label=com.anton.claude-vps.codex-tun
target="/Library/Application Support/CodexTUN"
plist="/Library/LaunchDaemons/$label.plist"
mode=install
if [[ $# -gt 0 ]]; then mode="$1"; fi

if [[ "$mode" != install && "$mode" != uninstall ]]; then
  echo "Использование: $0 [install|uninstall]" >&2
  exit 2
fi
if [[ "$EUID" != 0 ]]; then
  exec sudo -- /bin/bash "$0" "$mode"
fi

if [[ "$mode" == uninstall ]]; then
  if launchctl print "system/$label" >/dev/null 2>&1; then
    launchctl bootout "system/$label"
  fi
  rm -f "$plist"
  if [[ -d "$target" ]]; then
    archive="$(mktemp -d "/Library/Application Support/CodexTUN-archive.XXXXXX")"
    mv "$target" "$archive/files"
    echo "Файлы и журнал сохранены в $archive/files."
  fi
  echo "Автозапуск TUN снят."
  exit
fi

if [[ -e "$plist" || -e "$target" ]]; then
  echo "Установка уже существует или осталась её копия: $target. См. docs/codex-tun.md." >&2
  exit 1
fi

source_plist="$repo/launchd/$label.plist"
plutil -lint "$source_plist"
[[ "$(curl -q -4 -fsS --max-time 8 --noproxy '' --proxy socks5h://127.0.0.1:7890 https://api.ipify.org)" == 185.224.208.129 ]]

installed=false
loaded=false
cleanup() {
  if [[ "$installed" == true ]]; then return; fi
  if [[ "$loaded" == true ]] && ! launchctl bootout "system/$label"; then
    echo "Не удалось выгрузить TUN. Файлы оставлены для ручного отката." >&2
    return
  fi
  rm -f "$plist"
  rm -f "$target/bin/sing-box" "$target/config/codex-tun.json" "$target/scripts/codex-tun.py" "$target/service.log"
  rmdir "$target/bin" "$target/config" "$target/scripts" "$target" 2>/dev/null || true
}
mkdir -m 0755 "$target"
trap cleanup EXIT
for dir in bin config scripts; do install -d -o root -g wheel -m 0755 "$target/$dir"; done
install -o root -g wheel -m 0755 /opt/homebrew/bin/sing-box "$target/bin/sing-box"
install -o root -g wheel -m 0644 "$repo/config/codex-tun.json" "$target/config/codex-tun.json"
install -o root -g wheel -m 0644 "$repo/scripts/codex-tun.py" "$target/scripts/codex-tun.py"
install -o root -g wheel -m 0600 /dev/null "$target/service.log"
/usr/bin/python3 -IB "$target/scripts/codex-tun.py" check

echo "Если TUN запущен в другом окне Terminal, останови его там через Ctrl+C."
for ((i=0; i<60; i++)); do
  if ! ifconfig | awk '$1 == "inet" && ($2 == "198.18.222.1" || $2 == "172.28.222.1") {found=1} END {exit !found}'; then
    break
  fi
  if [[ "$i" == 59 ]]; then echo "Предыдущий TUN всё ещё работает." >&2; exit 1; fi
  sleep 2
done
install -o root -g wheel -m 0644 "$source_plist" "$plist"
launchctl enable "system/$label"
launchctl bootstrap system "$plist"
loaded=true
for ((i=0; i<35; i++)); do
  if grep -q '^TUN активен' "$target/service.log"; then
    installed=true
    echo "Автозапуск установлен. TUN проверил прямой выход и выход через KG."
    exit
  fi
  sleep 1
done
tail -12 "$target/service.log" >&2
echo "Служба не прошла проверку запуска. Выполняется откат." >&2
exit 1
