# Архитектура

## Компоненты

| Компонент | Где на Mac | Роль |
|---|---|---|
| sing-box (brew, v1.14.0 на 2026-11-04) | `/opt/homebrew/bin/sing-box` | единственный inbound `mixed` на `127.0.0.1:7890` (HTTP и SOCKS5), единственный outbound `vps` (VLESS+gRPC+TLS) |
| Конфиг sing-box | `~/.config/claude-vps/singbox.json` (права 600) | рендерится из `config/singbox.json.template` |
| PAC-файл | `~/.config/claude-vps/pac/proxy.pac` | решает, какие хосты идут через 7890 |
| PAC-сервер | launchd `com.anton.claude-vps.pac` | `python3 -m http.server 7891` на `127.0.0.1`, раздаёт каталог `pac/` |
| Автозапуск sing-box | `~/Library/LaunchAgents/com.anton.claude-vps.singbox.plist` | `RunAtLoad`, `KeepAlive`, лог ошибок в `~/Library/Logs/claude-vps-singbox.log` |
| Системный PAC | `networksetup` для сервиса `Wi-Fi` | `http://127.0.0.1:7891/proxy.pac` |

Имена launchd-меток (`com.anton.claude-vps.*`) и каталога `claude-vps` историческое: стек появился ради Claude и разросся.

## Потоки

```mermaid
flowchart LR
  subgraph Mac
    CD[Claude Desktop / ChatGPT app] -->|системный PAC| PAC
    TB[Thunderbird] -->|свой PAC, type=2| PAC
    CC[Claude Code CLI] -->|HTTPS_PROXY из settings.json| SB
    CX[Codex / openai CLI] -->|обёртка zsh + config.toml| SB
    PAC{{proxy.pac :7891}} -->|PROXY / SOCKS5| SB[sing-box :7890]
    PAC -->|остальное| D[(напрямую)]
  end
  SB -->|VLESS + gRPC + TLS :443| VPS[VPS KZ, 3x-ui / Xray]
  VPS --> NET[(интернет)]
```

Что решает PAC (`config/proxy.pac`):

| Хосты | Ответ PAC |
|---|---|
| `claude.ai`, `claude.com`, `anthropic.com`, `claudeusercontent.com`, `clau.de` и поддомены | `PROXY 127.0.0.1:7890` |
| `openai.com`, `chatgpt.com`, `oaistatic.com`, `oaiusercontent.com`, `openaiapi-site.azureedge.net`, `sora.com` и поддомены | `PROXY 127.0.0.1:7890` |
| `imap.migadu.com`, `smtp.migadu.com` | `SOCKS5 127.0.0.1:7890; DIRECT` (почте нужен SOCKS, HTTP-прокси для IMAP/SMTP не работает; `DIRECT` как откат) |
| всё остальное | `DIRECT` |

Внутри sing-box разделения трафика нет: `route.final = vps`, всё, что пришло на 7890, уходит на VPS. Разделение делает только PAC и переменные окружения.

## Как приложения подключаются

- **Claude Desktop, ChatGPT/Codex app.** Берут системный PAC. Он включён только на сервисе `Wi-Fi` (`networksetup -getautoproxyurl`). На другом сетевом сервисе (Ethernet, USB-раздача) PAC выключен, трафик пойдёт напрямую. Для другого сервиса: `scripts/install.sh --service "Ethernet"`.
- **Claude Code.** `claude-vps-on` добавляет в `~/.claude/settings.json` блок `env`: `HTTPS_PROXY`, `HTTP_PROXY` = `http://127.0.0.1:7890`, `NO_PROXY` = `localhost,127.0.0.1,::1`. `claude-vps-off` убирает.
- **Codex.** Обёртки `codex` и `openai` в `shell/claude-vps.zsh` ставят `HTTPS_PROXY` только на время запуска и только если порт 7890 слушается. Дополнительно в `~/.codex/config.toml` (правится вручную, в репозитории не хранится):

```toml
[shell_environment_policy.set]
HTTPS_PROXY = "http://127.0.0.1:7890"
HTTP_PROXY = "http://127.0.0.1:7890"
NO_PROXY = "localhost,127.0.0.1,::1"
```

- **Thunderbird.** `network.proxy.type=2` и `autoconfig_url` на тот же PAC (файл `thunderbird/user.js`). Работает независимо от системного PAC. Подробности и причины: [migadu-thunderbird.md](migadu-thunderbird.md).

## Сервер (VPS в Казахстане)

Описан в репозитории [vps-infra](https://github.com/Sn0w4all/vps-infra), здесь только то, что нужно клиенту:

- Панель 3x-ui, inbound `in-443-grpc`: VLESS, порт 443, транспорт gRPC (режим gun), TLS, ALPN `h2`.
- Домен с сертификатом Let's Encrypt (acme.sh) идёт в `VLESS_SNI`. `VPS_HOST` в клиентском конфиге — IP сервера.
- `flow` у клиента пустой: `xtls-rprx-vision` с gRPC не работает.
- UUID клиента и `serviceName` берутся из панели 3x-ui (клиент `mac`). Панель слушает только `127.0.0.1`, доступ через SSH-туннель (инструкция в `vps-infra/docs/vpn-kz.md`).
- Резерв: Hysteria2 на UDP (для клиента HAPP), в этот стек не входит.

## Что не входит в репозиторий

- Секреты (`secrets.env`), SSH-ключи, пароли.
- Приложения HAPP, V2Box, Urban VPN, VPN Proxy Master: на Mac установлены, но отключены и к этому стеку не относятся.
- `launchd/legacy/local.vps-socks-tunnel.plist` (autossh на порт 1080) лежит как справка: он ссылается на SSH-алиас `vps`, которого нет в `~/.ssh/config`, поэтому не работает. Ставится в `/Library/LaunchAgents` с sudo, `install.sh` его не трогает.

## Перенос на другой Mac

1. Клонировать репозиторий, получить `secrets.env` (см. README).
2. `scripts/install.sh --secrets ...`, подключить `shell/claude-vps.zsh`, `claude-vps-on`.
3. Thunderbird: закрыть, `scripts/install.sh --thunderbird ~/Library/Thunderbird/Profiles/<профиль>`, запустить.
4. Если путь до Migadu на новой сети нормальный, PAC-правило Migadu и `user.js` можно не ставить: проверить `ping` до `imap.migadu.com` с потерями и сравнить с VPS.
5. `scripts/status.sh` и `tests/run.sh`.
