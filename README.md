# sing-box-mac

Рабочий профиль **KG** настроен на шесть каналов. После обновления 3 декабря 2026 сквозной HTTPS через рабочий прокси подтвердил выход через KG. В этом замере Auto использовал gRPC. [Приёмка и диагностика](docs/codex-tun.md#проверка-на-рабочем-mac) · [Инструкция KG](https://github.com/Sn0w4all/vps-infra/blob/main/docs/vps-kg.md)

Всё, что нужно, чтобы поднять на Mac локальный прокси `sing-box` с выходом через рабочий VPS KG в Кыргызстане: конфиг, PAC, автозапуск, обвязка для Claude, Codex и Thunderbird, документация и тесты. Репозиторий приватный. Секретов в нём нет.

[Интерактивное описание продукта](docs/product-overview.html) · [Архитектурная схема в HTML](docs/architecture.html) · [Техническое описание](docs/architecture.md)

## Что это делает

Прокси задаётся в выбранных приложениях. С выключенным системным PAC остальной трафик Mac идёт через обычное подключение. Auto держит один канал и проверяет все настроенные каждые 30 секунд. Приоритет — gRPC → Reality → Hysteria2 Salamander → AmneziaWG → Tailscale → Hysteria2 Gecko. Переключение происходит после двух неудачных проверок подряд, возврат на канал выше по приоритету — после трёх успешных. [Схема и алгоритм](docs/architecture.md#каналы-и-переключение) · [Подготовка новых профилей](docs/kg-reserves.md)

| Что идёт через VPS | Как попадает в sing-box |
|---|---|
| Claude Code (CLI) | `HTTPS_PROXY` в `~/.claude/settings.json`, включает `claude-vps-on` |
| Codex, OpenAI CLI | функции-обёртки в `shell/claude-vps.zsh` и `~/.codex/config.toml` |
| ChatGPT Desktop, интерфейс Codex, Grok Build и Cursor | системный TUN с правилами по процессам и прямым выходом для остальных приложений |
| Chrome DevTools MCP | явные настройки прокси для Node.js и отдельного браузера MCP |
| Comet по запросу | Расширение браузера и переключатель в локальной панели |
| Почта Migadu в Thunderbird | PAC с правилом `SOCKS5` + `user.js` в профиле Thunderbird |

Почему почта Migadu тоже идёт через VPS: прямой путь с домашней сети до Migadu теряет до 80% пакетов. Подробности в [docs/migadu-thunderbird.md](docs/migadu-thunderbird.md).

[Установка, автозапуск и откат Codex TUN](docs/codex-tun.md).

## Быстрый старт на новом Mac

Нужны Homebrew, Python 3, `jq` для `claude-vps-on` и файл `secrets.env`. Рабочий профиль проверен с sing-box 1.14.0. Для тестов нужен Python 3.11 или новее.

```bash
gh repo clone Sn0w4all/sing-box-mac ~/dev/sing-box-mac
cd ~/dev/sing-box-mac
```

1. Секреты. На старом Mac: `scripts/export-secrets.sh` создаёт `~/.config/claude-vps/secrets.env` (права 600). Перенеси его в менеджер паролей или AirDrop, **не через git**. Если старого Mac нет: `cp secrets.env.example secrets.env` и заполни из панели 3x-ui (см. [docs/architecture.md](docs/architecture.md), раздел «Сервер»).
2. Установка:

```bash
scripts/install.sh --secrets /путь/к/secrets.env
# для профиля с известным IPv4 выхода: --expected-exit-ip IPv4
# при необходимости: --thunderbird ПАПКА_ПРОФИЛЯ
```

3. В `~/.zshrc` добавить `source ~/dev/sing-box-mac/shell/claude-vps.zsh`, открыть новое окно терминала, затем `claude-vps-on`. Если в `~/.zshrc` уже есть старая встроенная копия функций (блок `# --- Claude через VPS ---`), её удалить: иначе работает она, а не версия из репозитория. Команда `functions claude-vps-off` должна показывать определение из подключённого файла.
4. Запустить `scripts/status.sh`. Проверить выход через VPS и свежий статус хотя бы одного канала. [Как читать результат](docs/troubleshooting.md)

## Управление

Панель [127.0.0.1:7892](http://127.0.0.1:7892/) показывает текущий канал, режим, задержки и очередь Telegram. Для ручной фиксации и возврата в Auto используй команды из каталога проекта.

```bash
scripts/failover.sh select vps-hysteria2
scripts/failover.sh auto
scripts/failover.sh status
```

После подключения `shell/claude-vps.zsh` эти же команды доступны через `claude-vps-channel`. Установщик и `claude-vps-on` по умолчанию сохраняют системные настройки прокси. Если PAC был включён раньше, выключи его командой `networksetup -setautoproxystate "Wi-Fi" off`. [Настройка Telegram-оповещений](docs/architecture.md#мониторинг-и-оповещения)

`install.sh` валидирует профиль и plist до перезапуска, затем подтверждает HTTPS через локальный прокси. При сбое восстанавливает прежние файлы и состояние служб и проверяет результат. При заданном `--expected-exit-ip` проверка также сверяет IPv4 выхода. PAC и Thunderbird применяются отдельными шагами со своим откатом. Ошибка опции даёт ненулевой код и сообщение о частичном результате. [Обновление и откат](docs/troubleshooting.md#обновление-и-откат)

### Comet

Открой `comet://extensions`, включи режим разработчика и один раз загрузи распакованное расширение из каталога `comet-extension/`. В панели появится управление **Comet → Через VPS**. По умолчанию браузер идёт напрямую. Выбор хранится между перезапусками. Расширение сверяет его по таймеру. Применённый режим и причину сбоя показывает значок расширения. При включении обычный веб-трафик Comet идёт на `127.0.0.1:7890` через выбранный канал sing-box. Если этот прокси недоступен, веб-запросы не переключаются на прямой выход.

Локальные адреса, включая панель, используют прямой доступ. WebRTC, UDP и отдельные фоновые компоненты могут обходить HTTP-прокси. Для приватных окон разрешение на использование расширения выдаётся отдельно. Для начала новой сессии обнови вкладку. При конфликте с другим расширением или политикой Comet проверь фактически применённый режим через значок расширения. Системный PAC остаётся выключенным.

Для отключения проксирования нажми «Через VPS» повторно. Панель покажет запрос «напрямую». Фактический режим проверь по значку расширения. Для удаления интеграции удали локальное расширение из профиля Comet, после чего браузер вернётся к своим настройкам прокси.

## Состав репозитория

| Путь | Назначение |
|---|---|
| `config/singbox.json.template` | конфиг sing-box с плейсхолдерами `__VPS_HOST__` и т.п. |
| `config/proxy.pac` | какие домены идут через прокси (без секретов) |
| `launchd/*.plist.template` | автозапуск sing-box, PAC-сервера, сторожа и локальной панели |
| `scripts/failover.sh`, `failover.py` | автоматический и ручной выбор канала, снимок состояния и очередь алертов |
| `scripts/monitor.py` | панель статуса каналов и переключатель Comet на порту 7892 |
| `comet-extension/` | расширение Comet и тесты его режимов |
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

Для Hysteria2 возьми из защищённого профиля KG четыре значения и заполни их вместе — `HYSTERIA2_PORT`, `HYSTERIA2_SNI`, `HYSTERIA2_PASSWORD`, `HYSTERIA2_OBFS_PASSWORD`. На рабочем Mac для Wi-Fi задан `HYSTERIA2_BIND_INTERFACE=en0`. При переходе на Ethernet или USB-раздачу сверь имя интерфейса или убери привязку, чтобы sing-box определял его сам. Прежний `secrets.env` без полей Hysteria2 создаёт профиль с двумя каналами. Пароли со специальными символами можно записать как JSON-строки. `export-secrets.sh` использует этот формат для обоих паролей Hysteria2.

## Тесты

```bash
tests/run.sh
```

Тесты используют временные файлы и локальный mock Clash API. Они проверяют рендер, экспорт, `sing-box check`, plist, PAC, автоматические и ручные переходы, повторную отправку уведомлений, локальную панель и режимы расширения Comet (при наличии Node.js).

## Связанные репозитории

- [vps-infra](https://github.com/Sn0w4all/vps-infra): серверная сторона (3x-ui, VLESS-inbound, сертификаты, Hysteria2), см. [инструкцию KG](https://github.com/Sn0w4all/vps-infra/blob/main/docs/vps-kg.md). `REALITY_BIND_INTERFACE=en0` задаёт прямой интерфейс на рабочем Mac. При пустом значении sing-box выбирает интерфейс сам.
- [projects-hub](https://github.com/Sn0w4all/projects-hub): каталог всех проектов.
