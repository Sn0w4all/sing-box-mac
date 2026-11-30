# Если сломалось

Диагностика рабочего профиля начинается с **KG** (`185.224.208.129`). `vps-reality` тоже подключается к KG. Старый KZ нужен для ручного отката. [Инструкция KG](https://github.com/Sn0w4all/vps-infra/blob/main/docs/vps-kg.md).

Начать с `scripts/status.sh`: он показывает launchd, порты, PAC, выход через VPS и соединения Thunderbird.

## Таблица симптомов

| Симптом | Причина | Что делать |
|---|---|---|
| `прокси не отвечает` в `status.sh` | sing-box не запущен или VPS недоступен | `launchctl print gui/$(id -u)/com.anton.claude-vps.singbox`; лог `~/Library/Logs/claude-vps-singbox.log`; `ssh` на VPS и проверить Xray/3x-ui |
| 7891 не слушается | упал PAC-сервер | `launchctl kickstart -k gui/$(id -u)/com.anton.claude-vps.pac` |
| Правка PAC не действует | macOS и приложения кэшируют PAC | `networksetup -setautoproxystate "Wi-Fi" off`, затем `on`; перезапустить приложение |
| Claude Desktop не идёт через VPS | PAC выключен на этом сетевом сервисе (Ethernet, USB) | `scripts/install.sh --service "<имя сервиса>"`; список: `networksetup -listallnetworkservices` |
| В логе sing-box `missing default interface` | сеть переключалась (Wi-Fi переподключался) | обычно само проходит; если нет: `launchctl kickstart -k gui/$(id -u)/com.anton.claude-vps.singbox` |
| В логе `connection download closed` | VPS или путь до него оборвал соединение | повторить; если часто, проверить VPS (`vps-infra`), память 1 ГБ тесная |
| Почта Migadu опять с таймаутами | sing-box остановлен и PAC откатился на `DIRECT`, либо Thunderbird без `user.js` | `scripts/status.sh` (блок Thunderbird), см. [migadu-thunderbird.md](migadu-thunderbird.md) |
| После `claude-vps-off` закрылся Thunderbird | так задумано: без VPS почта Migadu идёт с потерями пакетов | `claude-vps-on`, затем запустить Thunderbird |
| `status.sh`: «PAC не действует: подключён VPN …» | подключён HAPP, V2Box или другой VPN-клиент; macOS берёт прокси из его настроек | отключить этот VPN; стек sing-box при этом исправен |
| Работает только резерв `vps-reality` | основной gRPC не отвечает, сторож переключил | `tail ~/Library/Logs/claude-vps-failover.log`; проверить inbound `in-443-grpc` и сертификат на VPS; сторож сам вернёт основной |
| `status.sh`: «clash API не отвечает» | старый конфиг без `experimental.clash_api` или sing-box не запущен | `scripts/install.sh` |
| После `install.sh` все службы пропали из launchd | старая версия скрипта: `bootstrap` сразу после асинхронного `bootout` падал (было 2026-11-04) | текущий `install.sh` ждёт выгрузки и проверяет 7890 с автооткатом; вручную: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.anton.claude-vps.<имя>.plist` для `singbox`, `pac`, `failover` |
| `sing-box check` падает после `install.sh` | не заполнен или неверен `secrets.env` | `render.py` ругнётся на пустые ключи; сверить значения с панелью 3x-ui |
| Тест "в отслеживаемых файлах нет UUID" красный | в git попал секрет | убрать файл из индекса, **сменить UUID клиента в 3x-ui**, переписать историю |

## Полезные команды

```bash
launchctl print gui/$(id -u)/com.anton.claude-vps.singbox | grep -E 'state|pid'
launchctl kickstart -k gui/$(id -u)/com.anton.claude-vps.singbox     # перезапуск
tail -f ~/Library/Logs/claude-vps-singbox.log
curl -s -4 -x http://127.0.0.1:7890 https://api.ipify.org            # для рабочего профиля ожидается 185.224.208.129
curl -s http://127.0.0.1:9090/proxies/proxy                           # какой канал выбран (now)
tail ~/Library/Logs/claude-vps-failover.log                           # история переключений
scutil --proxy                                                         # что видит macOS
sing-box check -c ~/.config/claude-vps/singbox.json
```

## Потери пакетов до конкретного хоста

Сравнить Mac и VPS: если на VPS 0%, а на Mac большие потери, проблема в пути вашей сети.

```bash
ping -c 30 -i 0.2 -q <ip>                       # на Mac
ssh root@<vps> 'ping -c 30 -i 0.2 -q <ip>'      # на VPS
traceroute -n -q 2 -w 2 -m 14 <ip>
```

ICMP может ограничиваться самим хостом, поэтому ориентироваться надо на TCP: ретрансмиты и очереди сокетов (`netstat -anp tcp`, `nettop -p <pid> -J bytes_in,bytes_out,re-tx -L 1 -m tcp`).

## Правила изменений

После правки конфигов обновить документацию, запустить `tests/run.sh`. PAC менять осторожно: он общий для всех приложений Mac, а откат лежит в git.
