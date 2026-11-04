# sing-box-mac

Конфиги и документация локального прокси sing-box на Mac. Обзор: [README.md](README.md), устройство: [docs/architecture.md](docs/architecture.md).

Правила:
- **Секретов в git нет.** UUID, IP сервера, serviceName только в `secrets.env` (в `.gitignore`). В шаблонах плейсхолдеры `__NAME__`. Репозиторий приватный.
- После любого изменения: обновить `docs/`, запустить `tests/run.sh`, при смене поведения дописать тест.
- Живые файлы Mac лежат вне репозитория (`~/.config/claude-vps/`, `~/Library/LaunchAgents/`). Правка там без правки репозитория = расхождение; проверка: `scripts/export-secrets.sh` во временный файл, `install.sh --render-only`, сравнить с живым конфигом.
- Серверная часть (3x-ui, VLESS-inbound) описана в репозитории `vps-infra`, здесь не дублируется.
