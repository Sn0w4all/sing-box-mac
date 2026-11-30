# Архитектура

## Компоненты

| Компонент | Где на Mac | Роль |
|---|---|---|
| sing-box (brew, v1.14.0 на 2026-11-04) | `/opt/homebrew/bin/sing-box` | inbound `mixed` на `127.0.0.1:7890` (HTTP и SOCKS5); outbounds `vps-grpc` (основной), `vps-reality` (резерв) и селектор `proxy` над ними |
| Clash API sing-box | `127.0.0.1:9090` | только локально: какой канал выбран, задержка каналов, переключение (`status.sh`, `failover.sh`) |
| Сторож каналов | `~/.config/claude-vps/failover.sh`, launchd `com.anton.claude-vps.failover` | раз в 30 с проверяет основной канал и переключает селектор; лог `~/Library/Logs/claude-vps-failover.log` (пишет только при переключении) |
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
    PAC{{proxy.pac :7891}} -->|PROXY / SOCKS5| SB[sing-box :7890, селектор proxy]
    PAC -->|остальное| D[(напрямую)]
    FO[failover.sh, раз в 30 с] -.->|clash API :9090| SB
  end
  SB -->|основной: VLESS + gRPC + TLS :443| VPS[VPS KG, 3x-ui / Xray]
  SB -.->|резерв: VLESS + Reality + Vision :8443| VPS
  VPS --> NET[(интернет)]
```

## Каналы и переключение

| Канал | Тег | Протокол | Порт | Маскировка | Плюсы и минусы |
|---|---|---|---|---|---|
| Основной | `vps-grpc` | VLESS + gRPC (gun) + TLS, ALPN h2 | 443/TCP | свой домен с сертификатом Let's Encrypt | быстрее на новых соединениях (мультиплекс в одном h2); gRPC в Xray помечен устаревшим |
| Резерв | `vps-reality` | VLESS + Reality + Vision, uTLS chrome | 8443/TCP | чужой сайт `github.com` | не нужен домен; каждое новое соединение ~на 0.5 с дольше; Xray предупреждает, что Reality не на 443 повышает риск блокировки IP |

Почему не `urltest` (автовыбор sing-box по задержке): задержки каналов почти равны, и он случайно выбирал Reality основным. Это медленнее и гонит постоянный трафик на 8443. Поэтому селектор `proxy` с `default: vps-grpc` и отдельный сторож:

- основной не отвечает 2 раза подряд (~1 мин) и резерв жив → `proxy` переключается на `vps-reality`;
- основной снова отвечает 3 раза подряд (~1.5 мин) → возврат на `vps-grpc`;
- оба не отвечают → ничего не переключается, в логе запись;
- после перезапуска sing-box селектор снова на основном.

Проверка канала: `GET /proxies/<тег>/delay` через clash API, URL `https://www.gstatic.com/generate_204`, таймаут 5 с. Пороги можно менять переменными `CVPS_FAIL_N`, `CVPS_OK_N`.

Ручное переключение:

```bash
curl -X PUT -H 'Content-Type: application/json' -d '{"name":"vps-reality"}' http://127.0.0.1:9090/proxies/proxy
```

Сторож вернёт основной канал через ~1.5 мин, если тот жив. Чтобы держать резерв дольше, выгрузить сторожа: `launchctl bootout gui/$(id -u)/com.anton.claude-vps.failover`.

Проверено 2026-11-04 с домашней сети: 2.5 мин параллельной нагрузки, 0 сбоев на обоих каналах; скорость одинаковая (~2.2 МБ/с на 10 МБ).

Что решает PAC (`config/proxy.pac`):

| Хосты | Ответ PAC |
|---|---|
| `claude.ai`, `claude.com`, `anthropic.com`, `claudeusercontent.com`, `clau.de` и поддомены | `PROXY 127.0.0.1:7890` |
| `openai.com`, `chatgpt.com`, `oaistatic.com`, `oaiusercontent.com`, `openaiapi-site.azureedge.net`, `sora.com` и поддомены | `PROXY 127.0.0.1:7890` |
| `imap.migadu.com`, `smtp.migadu.com` | `SOCKS5 127.0.0.1:7890; DIRECT` (почте нужен SOCKS, HTTP-прокси для IMAP/SMTP не работает; `DIRECT` как откат) |
| всё остальное | `DIRECT` |

Внутри sing-box разделения трафика по сайтам нет: `route.final = proxy`, всё, что пришло на 7890, уходит на VPS по выбранному каналу. Какие сайты идут через прокси, решают только PAC и переменные окружения.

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

### Выключатель: `claude-vps-on` и `claude-vps-off`

Функции из `shell/claude-vps.zsh`, подключаются в `~/.zshrc` строкой `source ~/dev/sing-box-mac/shell/claude-vps.zsh`.

| | `claude-vps-on` | `claude-vps-off` |
|---|---|---|
| Thunderbird | не трогает (запустить вручную) | **первым шагом штатно закрывает**: без VPS почта Migadu идёт с потерями пакетов |
| Системный PAC (сервис `Wi-Fi`) | включает | выключает |
| launchd: sing-box, PAC-сервер, сторож | загружает | выгружает |
| `~/.claude/settings.json` | добавляет `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY` | убирает только эти ключи, остальное `env` не трогает |

`claude-vps-status` показывает состояние трёх служб, PAC, переменную для Claude Code и внешний IP через прокси. Подробная проверка: `scripts/status.sh`.

После обоих команд перезапустить Claude Desktop (⌘Q): он читает прокси при старте.

## Сервер (рабочий VPS KG в Кыргызстане)

Рабочий адрес обоих транспортов — `185.224.208.129`. Старый KZ используется только для ручного отката через другой профиль. [Инструкция KG](https://github.com/Sn0w4all/vps-infra/blob/main/docs/vps-kg.md). Настройки клиента:

- Панель 3x-ui, inbound `in-443-grpc`: VLESS, порт 443, транспорт gRPC (режим gun), TLS, ALPN `h2`.
- Для рабочего профиля `VLESS_SNI=antonkg.duckdns.org` и `VPS_HOST=185.224.208.129`.
- `flow` у клиента пустой: `xtls-rprx-vision` с gRPC не работает.
- UUID клиента и `serviceName` берутся из панели 3x-ui (клиент `mac`). Панель слушает только `127.0.0.1`, доступ через SSH-туннель (инструкция в `vps-infra/docs/vps-kg.md`).
- Inbound `in-8443-tcp` для резервного канала: VLESS, 8443/TCP, Reality, `target` и `serverNames` = `github.com`, клиент Reality из профиля KG с flow `xtls-rprx-vision`. Публичный ключ для клиента: на сервере `xray x25519 -i <privateKey>`.
- Hysteria2 на UDP используется отдельным профилем HAPP. Состояние маршрута зависит от сети клиента. [Порты Hysteria2 KG](https://github.com/Sn0w4all/vps-infra/blob/main/docs/vps-kg.md#доступ-и-службы).

## Что не входит в репозиторий

- Секреты (`secrets.env`), SSH-ключи, пароли.
- Приложения HAPP, V2Box, Urban VPN, VPN Proxy Master: на Mac установлены и к этому стеку не относятся. **Если любой из них подключён**, маршрут по умолчанию идёт через его туннель, и macOS берёт прокси из настроек VPN-сервиса, а системный PAC не действует. `status.sh` об этом сообщает. Thunderbird не страдает: он грузит PAC сам.
- `launchd/legacy/local.vps-socks-tunnel.plist` (autossh на порт 1080) лежит как справка: он ссылается на SSH-алиас `vps`, которого нет в `~/.ssh/config`, поэтому не работает. Ставится в `/Library/LaunchAgents` с sudo, `install.sh` его не трогает.

## Перенос на другой Mac

1. Клонировать репозиторий, получить `secrets.env` (см. README).
2. `scripts/install.sh --secrets ...`, подключить `shell/claude-vps.zsh` в `~/.zshrc` (старую встроенную копию функций удалить), новое окно терминала, проверить `functions claude-vps-off | grep -c Thunderbird` = `2`, затем `claude-vps-on`.
3. Thunderbird: закрыть, `scripts/install.sh --thunderbird ~/Library/Thunderbird/Profiles/<профиль>`, запустить.
4. Если путь до Migadu на новой сети нормальный, PAC-правило Migadu и `user.js` можно не ставить: проверить `ping` до `imap.migadu.com` с потерями и сравнить с VPS.
5. `scripts/status.sh` и `tests/run.sh`.
