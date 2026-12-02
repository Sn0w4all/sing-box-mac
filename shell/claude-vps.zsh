# Подключить в ~/.zshrc:   source ~/dev/sing-box-mac/shell/claude-vps.zsh
# (вынесено из ~/.zshrc, разделы "Claude через VPS" и "Codex через VPS")

CVPS_LA=~/Library/LaunchAgents
CVPS_UID=$(id -u)
CVPS_NETSERVICE="Wi-Fi"   # сетевой сервис macOS, на котором включён PAC (networksetup -listallnetworkservices)

claude-vps-on() {
  local job
  if [ -f "$CVPS_LA/com.anton.claude-vps.mihomo.plist" ]; then
    launchctl bootstrap "gui/$CVPS_UID" "$CVPS_LA/com.anton.claude-vps.mihomo.plist" 2>/dev/null
  fi
  for job in singbox pac monitor failover; do
    launchctl bootstrap "gui/$CVPS_UID" "$CVPS_LA/com.anton.claude-vps.$job.plist" 2>/dev/null
  done
  jq '.env = (.env // {}) + {"HTTPS_PROXY":"http://127.0.0.1:7890","HTTP_PROXY":"http://127.0.0.1:7890","NO_PROXY":"localhost,127.0.0.1,::1"}' ~/.claude/settings.json > ~/.claude/settings.tmp && mv ~/.claude/settings.tmp ~/.claude/settings.json
  echo "ВКЛ. Перезапусти Claude Desktop (⌘Q)."
}

claude-vps-off() {
  # Thunderbird закрываем первым: без VPS почта Migadu идёт напрямую, а там теряется ~80% пакетов.
  # quit штатный: если открыт черновик, Thunderbird сам спросит, сохранить ли его.
  if pgrep -x thunderbird >/dev/null 2>&1; then
    osascript -e 'tell application "Thunderbird" to quit' >/dev/null 2>&1 \
      && echo "Thunderbird закрыт (без VPS почта Migadu работает с таймаутами)." \
      || echo "ВНИМАНИЕ: Thunderbird закрыть не удалось, закрой вручную."
  fi
  networksetup -setautoproxystate "$CVPS_NETSERVICE" off
  local job
  for job in failover monitor pac singbox mihomo; do
    launchctl bootout "gui/$CVPS_UID/com.anton.claude-vps.$job" 2>/dev/null
  done
  jq 'if .env then .env |= del(.HTTPS_PROXY, .HTTP_PROXY, .NO_PROXY) else . end' ~/.claude/settings.json > ~/.claude/settings.tmp && mv ~/.claude/settings.tmp ~/.claude/settings.json
  echo "ВЫКЛ. Перезапусти Claude Desktop (⌘Q). Thunderbird не запускай до claude-vps-on."
}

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
