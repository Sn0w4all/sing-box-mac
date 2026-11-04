// 2026-11-04: почта Migadu идёт через sing-box -> VPS (прямой путь теряет ~80% пакетов).
// Thunderbird сам грузит PAC и ждёт его до первого подключения (type 5 давал гонку при старте).
// PAC: ~/.config/claude-vps/pac/proxy.pac; откат: удалить этот файл и строки network.proxy.* из prefs.js.
user_pref("network.proxy.type", 2);
user_pref("network.proxy.autoconfig_url", "http://127.0.0.1:7891/proxy.pac");
