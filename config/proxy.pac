function FindProxyForURL(url, host) {
  var d = ["claude.ai", "claude.com", "anthropic.com", "claudeusercontent.com", "clau.de",
           // OpenAI / ChatGPT / Codex (добавлено 2026-10-01 при переезде)
           "openai.com", "chatgpt.com", "oaistatic.com", "oaiusercontent.com", "openaiapi-site.azureedge.net", "sora.com"];
  for (var i = 0; i < d.length; i++) {
    if (host == d[i] || shExpMatch(host, "*." + d[i])) {
      return "PROXY 127.0.0.1:7890";
    }
  }
  // Migadu mail (2026-11-04): путь с Мака до их IP теряет ~80% пакетов, ведём через sing-box -> VPS.
  // Если sing-box недоступен, откат на DIRECT.
  if (host == "imap.migadu.com" || host == "smtp.migadu.com") {
    return "SOCKS5 127.0.0.1:7890; DIRECT";
  }
  return "DIRECT";
}
