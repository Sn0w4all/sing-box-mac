# Подключить в ~/.zshrc:   source ~/dev/sing-box-mac/shell/claude-vps.zsh
# (вынесено из ~/.zshrc, разделы "Claude через VPS" и "Codex через VPS")

CVPS_LA=~/Library/LaunchAgents
CVPS_UID=$(id -u)
CVPS_NETSERVICE="${CVPS_NETSERVICE:-Wi-Fi}"
CVPS_SHELL_PATH="${${(%):-%x}:A}"

_cvps_error() { print -ru2 -- "$*"; }

_cvps_job_target() { print -r -- "gui/$CVPS_UID/com.anton.claude-vps.$1"; }

_cvps_job_loaded() { launchctl print "$(_cvps_job_target "$1")" >/dev/null 2>&1; }

_cvps_job_running() {
  launchctl print "$(_cvps_job_target "$1")" 2>/dev/null |
    awk '$1 == "state" && $2 == "=" && !found { found = 1; running = ($3 == "running") } END { exit !running }'
}

_cvps_unload_job() {
  local job="$1" attempt
  _cvps_job_loaded "$job" || return 0
  if ! launchctl bootout "$(_cvps_job_target "$job")" && _cvps_job_loaded "$job"; then
    _cvps_error "Не удалось выгрузить службу $job."
    return 1
  fi
  for attempt in {1..20}; do
    _cvps_job_loaded "$job" || return 0
    sleep 0.25
  done
  _cvps_error "Служба $job всё ещё загружена."
  return 1
}

_cvps_settings() {
  local mode="$1" settings_file="$HOME/.claude/settings.json" pending filter
  local valid='length == 1 and (.[0] | type == "object" and (.env == null or (.env | type == "object")))'
  if [[ -e "$settings_file" ]]; then
    if ! jq -es "$valid" "$settings_file" >/dev/null; then
      _cvps_error "Проверь JSON в $settings_file."
      return 1
    fi
  elif [[ "$mode" != on ]]; then
    return 0
  fi
  [[ "$mode" == check ]] && return 0

  if [[ "$mode" == on ]]; then
    filter='.env = (.env // {}) + {"HTTPS_PROXY":"http://127.0.0.1:7890","HTTP_PROXY":"http://127.0.0.1:7890","NO_PROXY":"localhost,127.0.0.1,::1"}'
  else
    filter='if .env then .env |= del(.HTTPS_PROXY, .HTTP_PROXY, .NO_PROXY) else . end'
  fi
  mkdir -p -m 700 "${settings_file:h}" || return 1
  pending=$(mktemp "${settings_file}.XXXXXX") || return 1
  if { if [[ -e "$settings_file" ]]; then
         jq -e "$filter" "$settings_file"
       else
         jq -en "{} | $filter"
       fi } > "$pending"; then
    if [[ -e "$settings_file" ]] && cmp -s "$pending" "$settings_file"; then
      rm -f "$pending"
      return 0
    fi
    mv -f "$pending" "$settings_file" && return 0
  fi
  rm -f "$pending"
  _cvps_error "Не удалось обновить $settings_file."
  return 1
}

_cvps_ready() {
  local snapshot="$1" attempt
  for attempt in {1..20}; do
    if _cvps_job_running singbox && _cvps_up; then
      if [[ -n "$snapshot" ]]; then
        _cvps_egress accept /dev/stdin <<< "$snapshot"
      else
        _cvps_egress probe
      fi
      return $?
    fi
    sleep 0.25
  done
  _cvps_error "Локальный sing-box на 7890 не готов."
  return 1
}

_cvps_egress() { python3 -IB "${CVPS_SHELL_PATH:h:h}/scripts/check-egress.py" "$@"; }

_cvps_rollback_new_jobs() {
  local snapshot="$1" job failed=0
  shift
  for job in "$@"; do
    _cvps_unload_job "$job" || failed=1
  done
  if [[ -n "$snapshot" ]] && ! _cvps_egress restore /dev/stdin <<< "$snapshot"; then
    failed=1
  fi
  (( failed == 0 )) || _cvps_error "Не удалось полностью откатить запуск новых служб."
}

_cvps_on() {
  local job plist snapshot='' restore_snapshot=''
  local -a jobs=(singbox pac monitor failover) new_jobs=()
  if [ -f "$CVPS_LA/com.anton.claude-vps.mihomo.plist" ]; then
    jobs=(mihomo "${jobs[@]}")
  fi
  _cvps_settings check || return 1
  for job in "${jobs[@]}"; do
    plist="$CVPS_LA/com.anton.claude-vps.$job.plist"
    if ! _cvps_job_loaded "$job" && [[ ! -f "$plist" ]]; then
      _cvps_error "Не найден plist службы $job. Сначала установи стек."
      return 1
    fi
  done
  if ! _cvps_job_loaded failover; then
    local state_file="$HOME/.config/claude-vps/failover/state.json"
    if _cvps_job_running singbox; then
      snapshot=$(_cvps_egress snapshot "$state_file") || return 1
      restore_snapshot="$snapshot"
    else
      snapshot=$(_cvps_egress snapshot "$state_file" --offline) || return 1
    fi
  fi
  for job in "${jobs[@]}"; do
    [[ "$job" == failover ]] && continue
    if ! _cvps_job_loaded "$job"; then
      plist="$CVPS_LA/com.anton.claude-vps.$job.plist"
      if ! launchctl bootstrap "gui/$CVPS_UID" "$plist"; then
        _cvps_error "Не удалось загрузить службу $job."
        _cvps_rollback_new_jobs '' "$job" "${new_jobs[@]}"
        return 1
      fi
      new_jobs=("$job" "${new_jobs[@]}")
    fi
  done
  if ! _cvps_ready "$snapshot"; then
    _cvps_rollback_new_jobs "$restore_snapshot" "${new_jobs[@]}"
    return 1
  fi
  if [[ -n "$snapshot" ]]; then
    new_jobs=(failover "${new_jobs[@]}")
    if ! launchctl bootstrap "gui/$CVPS_UID" "$CVPS_LA/com.anton.claude-vps.failover.plist"; then
      _cvps_error "Не удалось загрузить службу failover."
      _cvps_rollback_new_jobs "$restore_snapshot" "${new_jobs[@]}"
      return 1
    fi
  fi
  if ! _cvps_settings on; then
    _cvps_rollback_new_jobs "$restore_snapshot" "${new_jobs[@]}"
    return 1
  fi
  echo "ВКЛ. Перезапусти Claude Desktop (⌘Q)."
}

_cvps_check_tun() {
  local interfaces
  interfaces=$(ifconfig) || { _cvps_error "Не удалось проверить состояние Codex TUN."; return 1; }
  if launchctl print system/com.anton.claude-vps.codex-tun >/dev/null 2>&1 ||
     awk '$1 == "inet" && ($2 == "198.18.222.1" || $2 == "172.28.222.1") { active = 1 } END { exit !active }' <<< "$interfaces"; then
    _cvps_error "Сначала останови Codex TUN. Службы прокси ещё работают."
    return 1
  fi
  return 0
}

_cvps_close_thunderbird() {
  local attempt process_status=0
  pgrep -ix thunderbird >/dev/null || process_status=$?
  case "$process_status" in
    1) return 0 ;;
    0) ;;
    *) _cvps_error "Не удалось определить состояние Thunderbird."; return 1 ;;
  esac
  if osascript -e 'tell application "Thunderbird" to quit' >/dev/null; then
    for attempt in {1..20}; do
      process_status=0
      pgrep -ix thunderbird >/dev/null || process_status=$?
      case "$process_status" in
        1) echo "Thunderbird закрыт."; return 0 ;;
        0) ;;
        *) _cvps_error "Не удалось подтвердить остановку Thunderbird."; return 1 ;;
      esac
      sleep 0.5
    done
  fi
  _cvps_error "Thunderbird ещё открыт. Заверши приложение и повтори команду."
  return 1
}

_cvps_off() {
  local job pac failed=0
  _cvps_check_tun && _cvps_settings check || return 1
  pac=$(LC_ALL=C networksetup -getautoproxyurl "$CVPS_NETSERVICE") || return 1
  if ! grep -qxE 'Enabled: (Yes|No)' <<< "$pac"; then
    _cvps_error "Не удалось определить состояние системного PAC для $CVPS_NETSERVICE."
    return 1
  fi
  _cvps_close_thunderbird || return 1
  if grep -qx 'Enabled: Yes' <<< "$pac" && ! networksetup -setautoproxystate "$CVPS_NETSERVICE" off; then
    _cvps_error "Не удалось выключить системный PAC для $CVPS_NETSERVICE."
    return 1
  fi
  for job in failover monitor pac singbox mihomo; do
    _cvps_unload_job "$job" || failed=1
  done
  (( failed == 0 )) || return 1
  _cvps_settings off || return 1
  echo "ВЫКЛ. Перезапусти Claude Desktop (⌘Q). Thunderbird не запускай до claude-vps-on."
}

_cvps_lifecycle() {
  CVPS_NETSERVICE="$CVPS_NETSERVICE" python3 -IB "${CVPS_SHELL_PATH:h:h}/scripts/operation-lock.py" \
    zsh -f "$CVPS_SHELL_PATH" --lifecycle "$1"
}

claude-vps-on() { _cvps_lifecycle on; }

claude-vps-off() { _cvps_lifecycle off; }

claude-vps-status() {
  local s
  for s in singbox pac failover monitor; do
    printf "%-8s " $s; launchctl print gui/$CVPS_UID/com.anton.claude-vps.$s 2>/dev/null | grep -m1 -E "^\s+state" || echo "не загружен"
  done
  if [ -f "$CVPS_LA/com.anton.claude-vps.mihomo.plist" ]; then
    printf "%-8s " mihomo; launchctl print "gui/$CVPS_UID/com.anton.claude-vps.mihomo" 2>/dev/null | grep -m1 -E "^\s+state" || echo "не загружен"
  fi
  scutil --proxy | grep ProxyAutoConfigEnable
  printf "env CLI: "; jq -r '.env.HTTPS_PROXY // "нет"' ~/.claude/settings.json
  printf "выход:   "; curl -s --max-time 15 -4 -x http://127.0.0.1:7890 https://api.ipify.org || printf "прокси не отвечает"; echo
  printf "монитор: http://127.0.0.1:7892/\n"
}

# claude-vps-channel [status | select TAG | auto | test-alert]
claude-vps-channel() {
  if [ "$#" -eq 0 ]; then
    "$HOME/.config/claude-vps/failover.sh" status
  else
    "$HOME/.config/claude-vps/failover.sh" "$@"
  fi
}

# Codex/OpenAI CLI: прокси только для процесса, если sing-box слушает 7890.
_cvps_up() { nc -z 127.0.0.1 7890 2>/dev/null; }

codex() {
  if _cvps_up; then
    HTTPS_PROXY=http://127.0.0.1:7890 HTTP_PROXY=http://127.0.0.1:7890 \
    NO_PROXY=localhost,127.0.0.1,::1 command codex "$@"
  else
    command codex "$@"
  fi
}

openai() {
  if _cvps_up; then
    HTTPS_PROXY=http://127.0.0.1:7890 HTTP_PROXY=http://127.0.0.1:7890 \
    NO_PROXY=localhost,127.0.0.1,::1 command openai "$@"
  else
    command openai "$@"
  fi
}

if [[ "$ZSH_EVAL_CONTEXT" == toplevel && "${1-}" == --lifecycle ]]; then
  case "${2-}" in
    on) _cvps_on ;;
    off) _cvps_off ;;
    *) exit 2 ;;
  esac
  exit $?
fi
