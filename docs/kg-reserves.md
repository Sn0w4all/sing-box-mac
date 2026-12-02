# Подключение резервов KG на Mac

В выбранных приложениях указывай локальный прокси `127.0.0.1:7890` или настройку, предусмотренную для приложения. Системный PAC должен быть выключен. Профиль не создаёт TUN и не меняет DNS или маршрут macOS. Mihomo для AmneziaWG слушает только `127.0.0.1:17920`, а Tailscale работает внутри sing-box. [Подключение приложений](architecture.md#как-приложения-подключаются)

| Канал | Что нужно для активации |
|---|---|
| `vps-hysteria2-gecko` | `GECKO_SERVER`, `GECKO_PORT`, `GECKO_PASSWORD`, `GECKO_OBFS_PASSWORD`, `GECKO_SERVER_NAME`. `GECKO_BIND_INTERFACE` необязателен. `en0` привязывает профиль к Wi-Fi, включая раздачу телефона через Wi-Fi |
| `vps-amneziawg` | Клиентский JSON с KG и исполняемый файл Mihomo. Передай JSON как `--mihomo-config FILE`, а при необходимости расположение клиента как `--mihomo-bin /absolute/path` |
| `vps-tailscale` | `TAILSCALE_EXIT_NODE` — IPv4 или имя одобренного узла KG в tailnet. `TAILSCALE_AUTH_KEY` — для первоначальной регистрации клиента Mac. При использовании официального control plane поле `TAILSCALE_CONTROL_URL` можно опустить |

## Подготовка без запуска

На KG файл Gecko расположен в `/etc/kg-proxy/gecko-client.env`, профиль Mihomo — в `/opt/kg-amneziawg/client-mihomo.json`, адрес Tailscale — в `/etc/kg-proxy/tailscale-client.env`. Храни файлы в приватном каталоге и передавай по SSH без вывода на экран. Ключ клиента Tailscale выдаётся отдельно, в том же tailnet, где зарегистрирован и одобрен `kg-proxy-exit`.

Для первого добавления каналов можно собрать профиль в отдельной папке. Здесь `stage` — приватный временный каталог. Если прямой SSH не отвечает, используй проверенный маршрут через уже работающий SOCKS.

```bash
umask 077
stage="$(mktemp -d)"
install -m 600 "$HOME/.config/claude-vps/secrets.env" "$stage/secrets.env"
ssh root@185.224.208.129 'cat /etc/kg-proxy/gecko-client.env' > "$stage/gecko.env"
ssh root@185.224.208.129 'cat /opt/kg-amneziawg/client-mihomo.json' > "$stage/client-mihomo.json"
ssh root@185.224.208.129 'cat /etc/kg-proxy/tailscale-client.env' > "$stage/tailscale.env"
```

После успешной передачи перенеси значения Gecko в `$stage/secrets.env`, сохранив по одной записи на ключ. Добавь значения Tailscale после регистрации. Права каталога — `0700`, файлов с ключами — `0600`. Готовый профиль проверь без установки:

```bash
scripts/install.sh --secrets "$stage/secrets.env" \
  --mihomo-config "$stage/client-mihomo.json" --render-only "$stage/rendered"
sing-box check -c "$stage/rendered/singbox.json"
```

Если Mihomo расположен вне `PATH`, добавь к вызову `--mihomo-bin /абсолютный/путь/к/mihomo`. Архив Mihomo 1.19.34 для Apple Silicon и файл SHA-256 подготовлены на KG в `/opt/kg-proxy/client-artifacts/`. При переносе сверяй SHA-256 с доверенным источником, распакуй в постоянный приватный путь и передай его установщику. `--render-only` пишет только в указанный каталог.

## Включение после отдельной команды

Сохрани копию рабочего `secrets.env` для отката. Установщик использует входной файл при рендере, проверяет plist и включает установленные службы. Храни исходные параметры новых каналов отдельно с правами `0600`. После установки по-прежнему используй `claude-vps-on` и `claude-vps-off`.

```bash
scripts/install.sh --secrets "$stage/secrets.env" --mihomo-config "$stage/client-mihomo.json"

claude-vps-channel status
claude-vps-channel select vps-hysteria2-gecko
claude-vps-channel select vps-amneziawg
claude-vps-channel select vps-tailscale
claude-vps-channel auto
```

Выполняй ручной выбор по одному. После каждого переключения проверь панель, HTTPS `204`, IP выхода `185.224.208.129` и передачу 5 МиБ через `127.0.0.1:7890`. После проверки верни `auto`. Отдельно проверь начальное подключение Tailscale при недоступном прямом пути к KG. В [мониторе Mac](http://127.0.0.1:7892/) видны пробы и выбранный канал, в [srvmon KG](https://antonkg.duckdns.org:9443/) — состояние серверных служб.

## Приёмка 2 декабря 2026

На Mac активирован профиль из шести каналов. `kg-proxy-mac` зарегистрирован в том же tailnet, что и одобренный выход `kg-proxy-exit`. KG увидел Mac онлайн через DERP в Варшаве. Изолированная копия рабочего селектора подтвердила IP выхода `185.224.208.129`. После переноса регистрации рабочий Clash получил ответы от обеих HTTPS-проб, панель Auto показала Tailscale доступным с задержкой 785 мс. Основным остался Salamander, системный PAC выключен, маршрут по умолчанию через `en0`.

При восстановлении сохрани имя `kg-proxy-mac` и каталог `~/.config/claude-vps/tailscale` с правами `0700`. Внутри находятся регистрационное состояние и приватный каталог Taildrop. При первом входе после регистрации тестовому процессу понадобился перезапуск. При запуске рабочего процесса дождись получения карты tailnet и ближайшего цикла сторожа перед оценкой статуса.

Gecko с Mac не прошёл сквозную пробу. AmneziaWG установил handshake, но запросы HTTP и HTTPS с Mac не прошли, включая запросы по числовому IP. Серверная готовность этих служб проверяется отдельно в srvmon.

## Откат к трём каналам

Установщик при сбое восстанавливает прежние файлы и запущенные службы. Если новый профиль уже применён и нужно вернуть три прежних канала, используй их сохранённый файл секретов. В нём должны отсутствовать `GECKO_*` и `TAILSCALE_*`. Команда без `--mihomo-config` также выгрузит и уберёт задачу Mihomo.

```bash
scripts/install.sh --secrets /защищённый/путь/к/старому/secrets.env --no-system-proxy
claude-vps-channel auto
claude-vps-channel status
```

Состояние Tailscale храни вне Git. Отдельный ручной выбор и его отмену по-прежнему выполняют `claude-vps-channel select` и `claude-vps-channel auto`. [Откат установщика](troubleshooting.md#обновление-и-откат)
