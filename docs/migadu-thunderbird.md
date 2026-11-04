# Thunderbird и почта Migadu

Ящик `inbox@sn0w4all.fyi` живёт на Migadu: IMAP `imap.migadu.com:993` (SSL), SMTP `smtp.migadu.com:465`. Хоста `inbox.sn0w4all.fyi` не существует, `inbox` — имя ящика.

## Инцидент 2026-11-04: постоянные таймауты

**Симптом.** Thunderbird то и дело выдаёт таймаут соединения.

**Что проверили и исключили:** DNS (MX на Migadu), настройки аккаунта, открытость портов, прокси и VPN-клиенты, потери до шлюза, нагрузка Wi-Fi.

**Что нашли в логе Thunderbird** (запуск с `MOZ_LOG="IMAP:5,SMTP:5,nsSocketTransport:5,timestamp,append,sync"` и `MOZ_LOG_FILE`):
Migadu присылал баннер и `+` на `AUTHENTICATE PLAIN`, Thunderbird отправлял логин, а ответа не было ровно 100 секунд. Затем `NS_ERROR_NET_TIMEOUT` (`0x804b000e`), `login failed entirely`.

**Подтверждение:**

| Проверка | Результат |
|---|---|
| `nettop` / `netstat` по сокетам Thunderbird | неподтверждённые исходящие байты (Send-Q 24 и 64), ретрансмиты 240 и 448, сокет в `FIN_WAIT_1` |
| `ping 51.210.3.20` с Mac | потери 83% |
| `ping 51.210.3.20` с VPS в КЗ | потери 0% (30/30, 107 мс) |
| Ping до шлюза, 1.1.1.1, 8.8.8.8, VPS | потерь нет |
| Тест неверного логина к Migadu | ответ за 0.12 с (сервер здоров) |

**Вывод:** на пути от домашней сети до серверов Migadu (`51.210.3.x`, `141.94.97.118`, `57.128.22.240`) теряются пакеты. Короткие тесты проходят, а логин в Thunderbird иногда теряется. Сервер Migadu и Thunderbird исправны. Маршрут идёт через провайдерскую сеть с NAT (`10.179.x`, `10.221.x`), выход `178.18.224.252`.

## Решение

Пустить трафик Migadu через sing-box на VPS (с VPS до Migadu потерь нет).

1. В `config/proxy.pac` правило `imap.migadu.com` и `smtp.migadu.com` → `SOCKS5 127.0.0.1:7890; DIRECT`.
2. В профиль Thunderbird кладётся `thunderbird/user.js`:

```js
user_pref("network.proxy.type", 2);
user_pref("network.proxy.autoconfig_url", "http://127.0.0.1:7891/proxy.pac");
```

Почему не режим по умолчанию (`type=5`, системный прокси): при старте первое соединение уходило напрямую, пока PAC ещё не загрузился. С `type=2` Thunderbird сам грузит PAC и ждёт его.

3. Установка: закрыть Thunderbird, `scripts/install.sh --thunderbird ~/Library/Thunderbird/Profiles/<профиль>`, запустить.

**Результат:** все 5 почтовых соединений идут через `127.0.0.1:7890`, ретрансмитов 0, очереди пустые, почта синхронизируется.

## Как проверить

```bash
scripts/status.sh            # блок "Thunderbird": прямых соединений на 993/465/587 быть не должно
lsof -nP -a -p $(pgrep -x thunderbird) -iTCP | grep -E '7890|993|465'
```

## Риски и откат

- С 2026-11-04 у sing-box два канала до VPS (gRPC и резерв Reality), так что почта переживает отказ одного из них.
- Почта зависит от sing-box и PAC-сервера. Если sing-box остановлен, PAC молча откатывается на `DIRECT` (как раньше, с потерями). `claude-vps-off` останавливает sing-box и поэтому первым шагом штатно закрывает Thunderbird; запускать его снова после `claude-vps-on`.
- Через туннель логин занимал 1–9 с при серии подряд идущих запросов; для живой почты это приемлемо.
- Откат: удалить `user.js` из профиля и строки `network.proxy.*` из `prefs.js`, убрать правило Migadu из PAC.
- Лучшее долгосрочное решение: пожаловаться провайдеру на потери до `51.210.3.0/24` (Migadu на OVH).

## Как снова отладить Thunderbird

```bash
osascript -e 'tell application "Thunderbird" to quit'
MOZ_LOG="IMAP:5,SMTP:5,timestamp,append,sync" MOZ_LOG_FILE=/tmp/tb-log.txt \
  /Applications/Thunderbird.app/Contents/MacOS/thunderbird -profile ~/Library/Thunderbird/Profiles/<профиль> &
```

Лог растёт очень быстро (с `nsSocketTransport:5` — мегабайты за секунды), включать на минуты и потом удалять. Искать `NS_ERROR_NET_TIMEOUT`, `0x804b000e`, `login failed entirely`.
