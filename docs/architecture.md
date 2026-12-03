# Архитектура

[Открыть подробную HTML-схему](architecture.html).

## Компоненты

| Компонент | Где на Mac | Роль |
|---|---|---|
| sing-box (Homebrew, проверена версия 1.14.0) | `/opt/homebrew/bin/sing-box` | inbound `mixed` на `127.0.0.1:7890` (HTTP и SOCKS5), селектор `proxy` до шести каналов KG |
| Clash API sing-box | `127.0.0.1:9090` | локальные проверки отдельных каналов и управление селектором из `failover.sh` |
| Сторож каналов | `~/.config/claude-vps/failover.sh`, launchd `com.anton.claude-vps.failover` | раз в 30 с проверяет каналы, обновляет состояние и переключает селектор; события пишет в `~/Library/Logs/claude-vps-failover.log` |
| Панель | launchd `com.anton.claude-vps.monitor`, `127.0.0.1:7892` | читает `failover/state.json` и сохраняет выбранный режим Comet в `failover/comet.json` |
| Конфиг sing-box | `~/.config/claude-vps/singbox.json` (права 600) | рендерится из `config/singbox.json.template` |
| PAC-файл | `~/.config/claude-vps/pac/proxy.pac` | решает, какие хосты идут через 7890 |
| PAC-сервер | launchd `com.anton.claude-vps.pac` | `python3 -m http.server 7891` на `127.0.0.1`, раздаёт каталог `pac/` |
| Автозапуск sing-box | `~/Library/LaunchAgents/com.anton.claude-vps.singbox.plist` | `RunAtLoad`, `KeepAlive`, лог ошибок в `~/Library/Logs/claude-vps-singbox.log` |
| Codex TUN | `/Library/LaunchDaemons/com.anton.claude-vps.codex-tun.plist` | системная служба, начинает маршрутизацию после проверки основного SOCKS |
| Системный PAC | только при явном `install.sh --system-proxy` | применяется ко всем приложениям, которые используют системные настройки прокси |

Имена launchd-меток (`com.anton.claude-vps.*`) и каталога `claude-vps` историческое: стек появился ради Claude и разросся.

## Потоки

```mermaid
flowchart LR
  subgraph Mac
    OTHER[Остальные приложения] -->|внешний трафик TUN| TUN[Codex TUN · gVisor]
    APP[ChatGPT Desktop и Codex] -->|правила по процессам| TUN
    TUN -->|остальные процессы| D[(Прямой выход Wi-Fi или Ethernet)]
    TUN -->|выбранные процессы · SOCKS5| SB
    DAEMON[Системный LaunchDaemon] -.->|после проверки SOCKS| TUN
    MCP[Chrome DevTools MCP · свой Chrome] -->|явный HTTP-прокси| SB
    COMET[Comet] -->|через VPS по переключателю| SB
    COMET -->|по умолчанию| TUN
    MON -->|POST /comet| COMETSTATE[comet.json]
    COMETSTATE -.->|GET /api/comet через панель| COMET
    TB[Thunderbird] -->|свой PAC, type=2| PAC
    CC[Claude Code CLI] -->|HTTPS_PROXY из settings.json| SB
    CX[Codex / openai CLI] -->|обёртка zsh + config.toml| SB
    PAC{{proxy.pac :7891}} -->|PROXY / SOCKS5| SB[sing-box :7890, селектор proxy]
    PAC -->|остальное| TUN
    FO[failover.sh, раз в 30 с] -.->|Clash API :9090| SB
    FO --> STATE[state.json]
    STATE --> MON[Панель :7892]
  end
  FO -.-> TG[Telegram]
  SB -->|основной: VLESS + gRPC + TLS :443| VPS[VPS KG, 3x-ui / Xray]
  SB -.->|резерв: VLESS + Reality + Vision :8443| VPS
  SB -.->|резерв: Hysteria2 UDP :39876| HY2[VPS KG, Hysteria2]
  SB -.->|резерв: локальный SOCKS Mihomo| AWG[VPS KG · AmneziaWG]
  SB -.->|резерв: Tailscale, при необходимости DERP| TS[VPS KG · exit node]
  SB -.->|резерв: Gecko UDP :39878| HY2
  D --> NET[(интернет)]
  AWG --> NET
  TS --> NET
  VPS --> NET
  HY2 --> NET
```

## Каналы и переключение

| Приоритет | Тег | Протокол | Порт KG |
|---|---|---|---|
| 1 | `vps-grpc` | VLESS + gRPC + TLS, ALPN h2 | 443/TCP |
| 2 | `vps-reality` | VLESS + Reality + Vision | 8443/TCP |
| 3 | `vps-hysteria2` | QUIC, проверка TLS-сертификата, Salamander | 39876/UDP |
| 4 | `vps-amneziawg` | AmneziaWG 3.1 через локальный SOCKS Mihomo | 39879/UDP |
| 5 | `vps-tailscale` | Tailscale в userspace, DERP при недоступности прямого соединения | Исходящие соединения к control plane и DERP |
| 6 | `vps-hysteria2-gecko` | QUIC, проверка TLS-сертификата, Gecko | 39878/UDP |

Порядок каналов задаёт `selector.outbounds` в отрендеренном профиле. Сторож читает этот список через Clash API. Раз в 30 секунд он запрашивает через Clash API два HTTPS-адреса для каждого настроенного канала. Таймаут каждой пробы — 5 секунд. Канал доступен, если ответил хотя бы один адрес. В панели показывается наименьшая задержка успешной пробы.

После двух неуспешных циклов активного канала Auto выбирает первый доступный по приоритету. После трёх успешных циклов канала выше по приоритету Auto возвращается на него. Если все каналы недоступны, селектор сохраняет последний выбор и сторож регистрирует сбой. После паузы больше 90 секунд счётчики начинаются заново. Пороги задают `CVPS_FAIL_N` и `CVPS_OK_N`.

Ручная фиксация держит выбранный канал даже при сбое и восстанавливается очередной проверкой после перезапуска sing-box. Команда `auto` возвращает автоматический выбор со следующего цикла. Новые соединения идут по выбранному каналу. При разрыве существующую сессию открывает заново само приложение.

```bash
scripts/failover.sh select vps-hysteria2
scripts/failover.sh auto
```

Все транспорты используют один VPS KG. Gecko, AmneziaWG и Tailscale добавляются по отдельности после подготовки соответствующего профиля. [Подключение резервов](kg-reserves.md)

Что решает PAC (`config/proxy.pac`):

| Хосты | Ответ PAC |
|---|---|
| `claude.ai`, `claude.com`, `anthropic.com`, `claudeusercontent.com`, `clau.de` и поддомены | `PROXY 127.0.0.1:7890` |
| `openai.com`, `chatgpt.com`, `oaistatic.com`, `oaiusercontent.com`, `openaiapi-site.azureedge.net`, `sora.com` и поддомены | `PROXY 127.0.0.1:7890` |
| `imap.migadu.com`, `smtp.migadu.com` | `SOCKS5 127.0.0.1:7890; DIRECT` (почте нужен SOCKS, HTTP-прокси для IMAP/SMTP не работает; `DIRECT` как откат) |
| всё остальное | `DIRECT` |

Трафик на порту 7890 идёт по выбранному каналу через `route.final = proxy`. Приложения направляют запросы в прокси по PAC или переменным окружения.

## Мониторинг и оповещения

Панель [127.0.0.1:7892](http://127.0.0.1:7892/) раз в 5 секунд перечитывает локальный снимок сторожа. Она показывает выбранный канал, режим, задержку, последний успех и отказы подряд. При возрасте снимка больше 90 секунд показывает «Данные устарели». Серверный [srvmon KG](https://antonkg.duckdns.org:9443/) показывает состояние Xray и Hysteria2 на VPS.

Для Telegram создай вне репозитория `~/.config/claude-vps/telegram.json` с правами `0600` и двумя полями — `bot_token` и `chat_id`. Подтверди личный чат пробной отправкой `scripts/failover.sh test-alert`. При переносе на другой Mac перенеси эти данные отдельно через защищённое хранилище. Для проверки без сообщения используй `scripts/status.sh`.

Сторож отправляет из Mac события смены канала, потери всех каналов, недоступности sing-box и восстановления. Пока Telegram недоступен, сохраняет до 64 последних событий на диске и пробует отправить по одному в каждом цикле. Событие удаляется после подтверждения Telegram.

## Как приложения подключаются

- **Остальные приложения.** При выключенном системном PAC используют обычное подключение. Активный TUN пропускает их внешний трафик через outbound `direct`. Loopback, локальные подсети и multicast исключены из захвата.
- **Claude Code.** `claude-vps-on` добавляет в `~/.claude/settings.json` блок `env`: `HTTPS_PROXY`, `HTTP_PROXY` = `http://127.0.0.1:7890`, `NO_PROXY` = `localhost,127.0.0.1,::1`. `claude-vps-off` убирает.
- **Codex.** Обёртки `codex` и `openai` в `shell/claude-vps.zsh` ставят `HTTPS_PROXY` только на время запуска и только если порт 7890 слушается. Дополнительно в `~/.codex/config.toml` (правится вручную, в репозитории не хранится):

```toml
[shell_environment_policy.set]
HTTPS_PROXY = "http://127.0.0.1:7890"
HTTP_PROXY = "http://127.0.0.1:7890"
NO_PROXY = "localhost,127.0.0.1,::1"
```

- **ChatGPT Desktop и интерфейс Codex.** [Codex TUN](codex-tun.md) направляет внешние соединения выбранных процессов в действующий локальный SOCKS. Автозапуск управляется отдельным системным LaunchDaemon. Системный DNS сохраняет настройки сети. Chrome DevTools MCP получает прокси отдельно.
- **Comet.** Расширение читает `GET /api/comet` через loopback по таймеру с периодом 30 секунд. Браузер может отложить запуск таймера. Локальная форма требует совпадения `Origin` и `Host`. Панель отображает выбранный режим, значок расширения показывает применённый. [Установка и ограничения](../README.md#comet).
- **Thunderbird.** `network.proxy.type=2` и `autoconfig_url` на тот же PAC (файл `thunderbird/user.js`). Работает независимо от системного PAC. Подробности и причины: [migadu-thunderbird.md](migadu-thunderbird.md).

### Выключатель: `claude-vps-on` и `claude-vps-off`

Функции из `shell/claude-vps.zsh`, подключаются в `~/.zshrc` строкой `source ~/dev/sing-box-mac/shell/claude-vps.zsh`.

| | `claude-vps-on` | `claude-vps-off` |
|---|---|---|
| Thunderbird | не трогает (запустить вручную) | **первым шагом штатно закрывает**: без VPS почта Migadu идёт с потерями пакетов |
| Системный PAC (сервис `Wi-Fi`) | сохраняет настройку | выключает |
| launchd: sing-box, PAC-сервер, сторож, панель, Mihomo при наличии профиля AmneziaWG | загружает | выгружает |
| `~/.claude/settings.json` | добавляет `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY` | убирает только эти ключи, остальное `env` не трогает |

`claude-vps-status` показывает состояние служб, PAC, переменную для Claude Code и внешний IP через прокси. `scripts/status.sh` также показывает результат последней проверки всех каналов и состояние Telegram.

После обоих команд перезапустить Claude Desktop (⌘Q): он читает прокси при старте.

## Сервер (рабочий VPS KG в Кыргызстане)

Рабочий адрес всех трёх транспортов — `185.224.208.129`. Для ручного отката на KZ нужен отдельный профиль. [Инструкция KG](https://github.com/Sn0w4all/vps-infra/blob/main/docs/vps-kg.md).

- Панель 3x-ui, inbound `in-443-grpc`: VLESS, порт 443, транспорт gRPC (режим gun), TLS, ALPN `h2`.
- Для рабочего профиля `VLESS_SNI=antonkg.duckdns.org` и `VPS_HOST=185.224.208.129`.
- `flow` у клиента пустой: `xtls-rprx-vision` с gRPC не работает.
- UUID клиента и `serviceName` берутся из панели 3x-ui (клиент `mac`). Панель слушает только `127.0.0.1`, доступ через SSH-туннель (инструкция в `vps-infra/docs/vps-kg.md`).
- Inbound `in-8443-tcp` для резервного канала: VLESS, 8443/TCP, Reality, `target` и `serverNames` = `github.com`, клиент Reality из профиля KG с flow `xtls-rprx-vision`. Публичный ключ для клиента: на сервере `xray x25519 -i <privateKey>`.
- Hysteria2 слушает UDP `39876` с TLS и Salamander. Значения для sing-box берутся из защищённого профиля KG. При заполненных `HYSTERIA2_*` шаблон использует фиксированный порт. Диапазон hopping `20000–30000` проверяется отдельным профилем. [Порты Hysteria2 KG](https://github.com/Sn0w4all/vps-infra/blob/main/docs/vps-kg.md#доступ-и-службы).

## Что не входит в репозиторий

- Секреты (`secrets.env`, `telegram.json`), SSH-ключи, пароли.
- Приложения HAPP, V2Box, Urban VPN, VPN Proxy Master: на Mac установлены и к этому стеку не относятся. **Если любой из них подключён**, маршрут по умолчанию идёт через его туннель, и macOS берёт прокси из настроек VPN-сервиса, а системный PAC не действует. `status.sh` об этом сообщает. Thunderbird не страдает: он грузит PAC сам.
- `launchd/legacy/local.vps-socks-tunnel.plist` (autossh на порт 1080) лежит как справка: он ссылается на SSH-алиас `vps`, которого нет в `~/.ssh/config`, поэтому не работает. Ставится в `/Library/LaunchAgents` с sudo, `install.sh` его не трогает.

## Перенос на другой Mac

1. Клонировать репозиторий, получить `secrets.env` (см. README).
2. `scripts/install.sh --secrets ...`, подключить `shell/claude-vps.zsh` в `~/.zshrc` (старую встроенную копию функций удалить), новое окно терминала, проверить `functions claude-vps-off | grep -c Thunderbird` = `2`, затем `claude-vps-on`.
3. Thunderbird: закрыть, `scripts/install.sh --thunderbird ~/Library/Thunderbird/Profiles/<профиль>`, запустить.
4. Если путь до Migadu на новой сети нормальный, PAC-правило Migadu и `user.js` можно не ставить: проверить `ping` до `imap.migadu.com` с потерями и сравнить с VPS.
5. `scripts/status.sh` и `tests/run.sh`.
