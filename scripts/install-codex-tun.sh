#!/bin/bash

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
label=com.anton.claude-vps.codex-tun
job="system/$label"
support="/Library/Application Support"
target="$support/CodexTUN"
plist="/Library/LaunchDaemons/$label.plist"

loaded() { launchctl print "$job" >/dev/null 2>&1; }

disabled_state() {
  local settings
  settings="$(launchctl print-disabled system)" || return 1
  awk -v label="\"$label\"" '$1 == label && ($3 == "disabled" || $3 == "true") {off=1}
      END {print off ? "yes" : "no"}' <<< "$settings"
}

set_disabled() {
  local current
  current="$(disabled_state)" || return 1
  [[ "$current" != "$1" ]] || return 0
  if [[ "$1" == yes ]]; then launchctl disable "$job"; else launchctl enable "$job"; fi
}

stop_service() {
  local attempt
  if ! loaded; then return 0; fi
  launchctl bootout "$job" || return 1
  for ((attempt=0; attempt<40; attempt++)); do
    if ! loaded; then return 0; fi
    sleep 0.5
  done
  echo "launchd не подтвердил остановку TUN." >&2
  return 1
}

wait_for_tun_down() {
  local attempt interfaces
  for ((attempt=0; attempt<40; attempt++)); do
    interfaces="$(ifconfig)" || return 1
    if ! awk '$1 == "inet" && ($2 == "198.18.222.1" || $2 == "172.28.222.1") {found=1}
        END {exit !found}' <<< "$interfaces"; then
      return 0
    fi
    sleep 0.5
  done
  echo "Прежний TUN всё ещё активен. Для ручного TUN используй Ctrl+C в его Terminal." >&2
  return 1
}

probe_proxy() {
  local ip
  ip="$(curl -q -4 -fsS --max-time 8 --noproxy '' --proxy socks5h://127.0.0.1:7890 https://api.ipify.org)" || return 1
  [[ "$ip" == 185.224.208.129 ]] || {
    echo "Основной SOCKS не подтвердил выход через KG." >&2
    return 1
  }
}

start_service() {
  local old_disabled="$1" first_byte attempt pid
  local runtime_log="$target/service.log"
  if [[ ! -f "$runtime_log" ]]; then
    install -o root -g wheel -m 0600 /dev/null "$runtime_log" || return 1
  fi
  first_byte="$(wc -c < "$runtime_log")" || return 1
  first_byte=$((first_byte + 1))
  set_disabled no || return 1
  launchctl bootstrap system "$plist" || return 1
  for ((attempt=0; attempt<60; attempt++)); do
    pid="$(launchctl print "$job" 2>/dev/null | awk '$1=="pid" && $2=="=" {print $3; exit}')" || pid=""
    if [[ "$pid" =~ ^[0-9]+$ ]]; then
      if tail -c "+$first_byte" "$runtime_log" | grep -Fx "Codex TUN ready pid=$pid" >/dev/null ||
         { [[ "$2" == legacy ]] &&
           tail -c "+$first_byte" "$runtime_log" | grep '^TUN активен\.' >/dev/null; }; then
        set_disabled "$old_disabled"
        return
      fi
    fi
    sleep 1
  done
  echo "Текущий запуск TUN не подтвердил готовность. Журнал: $runtime_log" >&2
  return 1
}

check_candidate() {
  local candidate="$1" readiness="$2"
  plutil -lint "$candidate/launchd.plist" || return 1
  "$candidate/files/bin/sing-box" check -c "$candidate/files/config/codex-tun.json" || return 1
  if [[ "$readiness" == pid ]]; then
    /usr/bin/python3 -IB "$candidate/files/scripts/codex-tun.py" check \
      --sing-box "$candidate/files/bin/sing-box"
  fi
}

prepare_candidate() {
  local candidate="$stage/new" dir
  if [[ "$mode" == rollback ]]; then
    cp -pPR "$backup" "$candidate" || return 1
  else
    for dir in bin config scripts; do
      install -d -o root -g wheel -m 0755 "$candidate/files/$dir" || return 1
    done
    install -o root -g wheel -m 0755 /opt/homebrew/bin/sing-box "$candidate/files/bin/sing-box" || return 1
    install -o root -g wheel -m 0644 "$repo/config/codex-tun.json" "$candidate/files/config/codex-tun.json" || return 1
    install -o root -g wheel -m 0644 "$repo/scripts/codex-tun.py" "$candidate/files/scripts/codex-tun.py" || return 1
    install -o root -g wheel -m 0644 "$repo/launchd/$label.plist" "$candidate/launchd.plist" || return 1
    if [[ "$mode" == update ]] &&
       [[ "$(/usr/libexec/PlistBuddy -c 'Print :ProgramArguments:3' "$plist" 2>/dev/null)" == service ]] &&
       [[ "$(/usr/libexec/PlistBuddy -c 'Print :ProgramArguments:4' "$plist" 2>/dev/null)" == --recover-network ]]; then
      /usr/libexec/PlistBuddy -c 'Add :ProgramArguments:4 string --recover-network' "$candidate/launchd.plist" || return 1
    fi
  fi
  # Keep the promoted TUN directory private, including when restoring an older snapshot.
  chmod 0700 "$candidate/files" || return 1
  check_candidate "$candidate" "$new_readiness"
}

readiness_mode() {
  if grep -q 'Codex TUN ready pid=' "$1/scripts/codex-tun.py" 2>/dev/null; then
    echo pid
  else
    echo legacy
  fi
}

restore_previous() {
  if [[ "$new_bootstrap" == yes ]]; then
    stop_service && wait_for_tun_down || return 1
  fi
  if [[ "$mode" != uninstall && -d "$stage/new" ]]; then
    if [[ ! -e "$stage/new/files" && -e "$target" ]]; then
      mv "$target" "$stage/new/files" || return 1
    fi
    if [[ ! -e "$stage/new/launchd.plist" && -e "$plist" ]]; then
      mv "$plist" "$stage/new/launchd.plist" || return 1
    fi
  fi
  if [[ -e "$stage/old/files" ]]; then
    [[ ! -e "$target" ]] || return 1
    cp -pPR "$stage/old/files" "$stage/restore-files" && mv "$stage/restore-files" "$target" || return 1
  fi
  if [[ -e "$stage/old/launchd.plist" ]]; then
    [[ ! -e "$plist" ]] || return 1
    cp -pP "$stage/old/launchd.plist" "$plist" || return 1
  fi
  if [[ "$old_loaded" == yes && "$old_stopped" == yes ]] && ! loaded; then
    start_service "$old_disabled" "$old_readiness" || return 1
  else
    set_disabled "$old_disabled" || return 1
  fi
}

finish_transaction() {
  local result="$1"
  trap '' INT TERM
  if [[ "$result" != 0 && "$transaction_started" == yes ]]; then
    if restore_previous; then
      echo "Предыдущий TUN восстановлен." >&2
    else
      echo "Не удалось подтвердить откат TUN. Снимок и кандидат сохранены в $stage." >&2
      stage=""
    fi
  fi
  if [[ -n "$stage" ]]; then rm -rf "$stage"; fi
  if [[ -n "${operation_lock:-}" ]]; then rmdir "$operation_lock"; fi
}

run_transaction() {
  local installed=no desired_loaded desired_disabled
  stage=""
  transaction_started=no
  old_stopped=no
  new_bootstrap=no
  trap 'finish_transaction "$?"' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM

  if [[ -d "$target" && ! -L "$target" && -f "$plist" && ! -L "$plist" ]]; then
    installed=yes
  elif [[ -e "$target" || -L "$target" || -e "$plist" || -L "$plist" ]]; then
    echo "Обнаружена неполная установка TUN. Проверь $target и $plist." >&2
    return 1
  fi
  if [[ "$mode" == install && "$installed" == yes ]]; then
    echo "TUN уже установлен. Используй update." >&2
    return 1
  fi
  if [[ "$mode" != install && "$mode" != rollback && "$installed" == no ]]; then
    echo "Установка TUN отсутствует." >&2
    return 1
  fi

  old_loaded=no
  if loaded; then old_loaded=yes; fi
  if [[ "$installed" == no && "$old_loaded" == yes ]]; then
    echo "launchd уже содержит TUN без ожидаемых файлов." >&2
    return 1
  fi
  old_disabled="$(disabled_state)" || return 1
  old_readiness="$(readiness_mode "$target")"
  desired_loaded="$old_loaded"
  desired_disabled="$old_disabled"
  new_readiness=pid
  if [[ "$mode" == install ]]; then
    desired_loaded=yes
    desired_disabled=no
  elif [[ "$mode" == rollback ]]; then
    desired_loaded="$(cat "$backup/loaded")" || return 1
    desired_disabled="$(cat "$backup/disabled")" || return 1
    [[ "$desired_loaded" =~ ^(yes|no)$ && "$desired_disabled" =~ ^(yes|no)$ ]] || return 1
    new_readiness="$(readiness_mode "$backup/files")"
  fi

  stage="$(mktemp -d "$support/CodexTUN-backup.XXXXXX")" || return 1
  mkdir -m 0700 "$stage/old" || return 1
  if [[ "$mode" != uninstall ]]; then
    prepare_candidate || return 1
    if [[ "$desired_loaded" == yes ]]; then probe_proxy || return 1; fi
  fi

  printf '%s\n' "$old_loaded" > "$stage/old/loaded" || return 1
  printf '%s\n' "$old_disabled" > "$stage/old/disabled" || return 1
  transaction_started=yes
  if [[ "$old_loaded" == yes ]]; then
    old_stopped=yes
    stop_service || return 1
  fi
  if [[ "$old_loaded" == yes || ("$mode" != uninstall && "$desired_loaded" == yes) ]]; then
    wait_for_tun_down || return 1
  fi
  if [[ "$installed" == yes ]]; then
    mv "$target" "$stage/old/files" || return 1
    mv "$plist" "$stage/old/launchd.plist" || return 1
  fi

  if [[ "$mode" != uninstall ]]; then
    mv "$stage/new/files" "$target" || return 1
    mv "$stage/new/launchd.plist" "$plist" || return 1
    if [[ "$desired_loaded" == yes ]]; then
      new_bootstrap=yes
      start_service "$desired_disabled" "$new_readiness" || return 1
    else
      set_disabled "$desired_disabled" || return 1
    fi
  fi

  transaction_started=no
  if [[ "$installed" == yes ]]; then
    local saved="$stage/old"
    stage=""
    echo "Снимок для отката: $saved"
  fi
  if [[ "$mode" == uninstall ]]; then
    echo "Автозапуск TUN снят."
  elif [[ "$desired_loaded" == yes ]]; then
    echo "TUN запущен и подтвердил маршруты."
  else
    echo "Файлы TUN подготовлены, служба осталась выключенной."
  fi
}

main() {
  set -euo pipefail
  PATH=/usr/bin:/bin:/usr/sbin:/sbin
  umask 077
  mode="${1:-install}"
  backup=""
  case "$mode" in
    install|update|uninstall) [[ $# -le 1 ]] || exit 2 ;;
    rollback)
      [[ $# == 2 ]] || { echo "Укажи абсолютный путь к снимку из вывода update." >&2; exit 2; }
      backup="$2"
      ;;
    *) echo "Использование: $0 [install|update|rollback СНИМОК|uninstall]" >&2; exit 2 ;;
  esac
  if [[ "$EUID" != 0 ]]; then
    exec sudo -- /bin/bash "$0" "$@"
  fi
  if [[ "$mode" == rollback ]]; then
    local snapshot_parent
    snapshot_parent="${backup%/old}"
    if [[ "$backup" != "$support"/CodexTUN-backup.??????/old ||
          "${snapshot_parent%/*}" != "$support" || -L "$snapshot_parent" || -L "$backup" ||
          ! -d "$backup/files" || ! -f "$backup/launchd.plist" ||
          "$(stat -f '%u:%Lp' "$snapshot_parent")" != "0:700" ]]; then
      echo "Нужен приватный снимок TUN, созданный установщиком." >&2
      exit 2
    fi
  fi
  operation_lock="$support/.CodexTUN-install.lock"
  mkdir -m 0700 "$operation_lock" || {
    echo "Другая операция TUN активна или оставила блокировку $operation_lock." >&2
    exit 1
  }
  run_transaction
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
