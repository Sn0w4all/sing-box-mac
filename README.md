# sing-box-mac

Основной gRPC и запасной Reality работают на **KG** (`185.224.208.129`). Автопереключение выбирает транспорт внутри KG. **KZ** — старый сервер для ручного возврата через сохранённый профиль. [Инструкция KG](https://github.com/Sn0w4all/vps-infra/blob/main/docs/vps-kg.md).

Всё, что нужно, чтобы поднять на Mac локальный прокси `sing-box` с выходом через рабочий VPS KG в Кыргызстане: конфиг, PAC, автозапуск, обвязка для Claude, Codex и Thunderbird, документация и тесты. Репозиторий приватный. Секретов в нём нет.

## Что это делает

```
приложение ──> PAC (127.0.0.1:7891) ──> нужный домен? ──да──> sing-box (127.0.0.1:7890) ──┬─ основной: VLESS+gRPC+TLS :443 ──┐
                                         └─нет──> напрямую                                 └─ резерв:   VLESS+Reality+Vision :8443 ┴─> VPS (KG) ──> интернет
```

Два канала на один и тот же VPS. Основной gRPC, резерв Reality. Сторож `failover.sh` (launchd, раз в 30 с) переключает на резерв после 2 провалов основного подряд и возвращает после 3 удачных проверок. Подробности: [docs/architecture.md](docs/architecture.md#каналы-и-переключение).

| Что идёт через VPS | Как попадает в sing-box |
|---|---|
| Claude Desktop, ChatGPT/Codex app, браузерные сайты Claude/OpenAI | системный PAC (сетевой сервис Wi-Fi) |
| Claude Code (CLI) | `HTTPS_PROXY` в `~/.claude/settings.json`, включает `claude-vps-on` |
| Codex, OpenAI CLI | функции-обёртки в `shell/claude-vps.zsh` и `~/.codex/config.toml` |
| Почта Migadu в Thunderbird | PAC с правилом `SOCKS5` + `user.js` в профиле Thunderbird |

Почему почта Migadu тоже идёт через VPS: прямой путь с домашней сети до Migadu теряет до 80% пакетов. Подробности в [docs/migadu-thunderbird.md](docs/migadu-thunderbird.md).

## Быстрый старт на новом Mac

Нужны: Homebrew, `jq` (для `claude-vps-on`), файл `secrets.env`.

```bash
gh repo clone Sn0w4all/sing-box-mac ~/dev/sing-box-mac
cd ~/dev/sing-box-mac
```

1. Секреты. На старом Mac: `scripts/export-secrets.sh` создаёт `~/.config/claude-vps/secrets.env` (права 600). Перенеси его в менеджер паролей или AirDrop, **не через git**. Если старого Mac нет: `cp secrets.env.example secrets.env` и заполни из панели 3x-ui (см. [docs/architecture.md](docs/architecture.md), раздел «Сервер»).
2. Установка:

```bash
scripts/install.sh --secrets /путь/к/secrets.env
# при необходимости: --service "Ethernet", --no-system-proxy, --thunderbird ПАПКА_ПРОФИЛЯ
```

3. В `~/.zshrc` добавить `source ~/dev/sing-box-mac/shell/claude-vps.zsh`, открыть новое окно терминала, затем `claude-vps-on`. Если в `~/.zshrc` уже есть старая встроенная копия функций (блок `# --- Claude через VPS ---`), её удалить: иначе работает она, а не версия из репозитория. Проверка: `functions claude-vps-off | grep -c Thunderbird` даёт `2` (`type` в zsh тело функции не показывает и всегда даёт 0).
4. Проверка: `scripts/status.sh` (все строки должны быть OK).

`install.sh` идемпотентен: перед перезаписью делает копии `*.bak-ДАТА`, проверяет конфиг через `sing-box check`, перезапускает launchd-сервисы.

## Состав репозитория

| Путь | Назначение |
|---|---|
| `config/singbox.json.template` | конфиг sing-box с плейсхолдерами `__VPS_HOST__` и т.п. |
| `config/proxy.pac` | какие домены идут через прокси (без секретов) |
| `launchd/*.plist.template` | автозапуск sing-box, PAC-сервера (порт 7891) и сторожа каналов |
| `scripts/failover.sh` | сторож: переключает селектор `proxy` между `vps-grpc` и `vps-reality` |
| `launchd/legacy/` | старый autossh-туннель, **не работает**, оставлен как справка |
| `shell/claude-vps.zsh` | `claude-vps-on/off/status`, обёртки `codex` и `openai`; `claude-vps-off` также закрывает Thunderbird |
| `thunderbird/user.js` | PAC-режим прокси для Thunderbird |
| `scripts/install.sh`, `render.py` | установка и рендер шаблонов |
| `scripts/export-secrets.sh` | вытащить секреты из живого конфига |
| `scripts/status.sh` | диагностика (только чтение) |
| `tests/run.sh` | тесты |
| `docs/` | [архитектура](docs/architecture.md), [Thunderbird и Migadu](docs/migadu-thunderbird.md), [если сломалось](docs/troubleshooting.md) |

## Секреты

В `secrets.env`: `VPS_HOST`, `VPS_PORT`, `VLESS_UUID`, `VLESS_SNI`, `GRPC_SERVICE_NAME`, `VLESS_FLOW` (основной канал) и `REALITY_PORT`, `REALITY_UUID`, `REALITY_SNI`, `REALITY_PUBLIC_KEY`, `REALITY_SHORT_ID` (резерв). Файл в `.gitignore`, тест проверяет, что UUID не попал ни в один отслеживаемый файл. Источник правды для UUID и serviceName — панель 3x-ui на сервере.

## Тесты

```bash
tests/run.sh
```

Ничего не ставят и не трогают систему: рендерят шаблоны с синтетическими секретами, проверяют обратную выгрузку `export-secrets.sh`, гоняют `sing-box check`, `plutil -lint`, проверяют логику PAC через `node` на 8 хостах, прогоняют 7 сценариев сторожа на имитации clash API и ищут секреты в git.

## Связанные репозитории

- [vps-infra](https://github.com/Sn0w4all/vps-infra): серверная сторона (3x-ui, VLESS-inbound, сертификаты, Hysteria2), см. [инструкцию KG](https://github.com/Sn0w4all/vps-infra/blob/main/docs/vps-kg.md). `REALITY_BIND_INTERFACE=en0` задаёт прямой интерфейс на рабочем Mac. При пустом значении sing-box выбирает интерфейс сам.
- [projects-hub](https://github.com/Sn0w4all/projects-hub): каталог всех проектов.
