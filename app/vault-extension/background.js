const NATIVE_HOST = "project_k_vault";
let cachedBridgeConfig = undefined;

async function loadBridgeConfig() {
  if (cachedBridgeConfig !== undefined) {
    return cachedBridgeConfig;
  }
  try {
    const url = browser.runtime.getURL("bridge_config.json");
    const resp = await fetch(url);
    if (resp.ok) {
      const cfg = await resp.json();
      if (cfg && cfg.token && cfg.port) {
        cachedBridgeConfig = { port: Number(cfg.port), token: String(cfg.token) };
        return cachedBridgeConfig;
      }
    }
  } catch (_err) {
    // Pas de bridge_config.json embarqué -> repli Native Messaging
  }
  cachedBridgeConfig = null;
  return null;
}

async function callHttpBridge(cfg, payload) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 2500);
  try {
    const resp = await fetch(`http://127.0.0.1:${cfg.port}/rpc`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-PK-Vault-Token": cfg.token
      },
      body: JSON.stringify(payload),
      signal: controller.signal
    });
    const data = await resp.json().catch(() => null);
    if (data && typeof data === "object") {
      return data;
    }
    return { ok: false, offline: true, error: `Réponse invalide (${resp.status})` };
  } catch (_err) {
    return {
      ok: false,
      offline: true,
      error: "Project_K Vault n'est pas lancé (ouvre Vault et déverrouille ton coffre)."
    };
  } finally {
    clearTimeout(timer);
  }
}

async function callVault(payload) {
  const cfg = await loadBridgeConfig();
  if (cfg) {
    const httpRes = await callHttpBridge(cfg, payload);
    if (httpRes && (!httpRes.offline || httpRes.locked)) {
      return httpRes;
    }
    // Si le pont HTTP loopback est hors ligne, on tente aussi Native Messaging en secours
    try {
      const nativeRes = await browser.runtime.sendNativeMessage(NATIVE_HOST, payload);
      if (nativeRes) return nativeRes;
    } catch (_err) {
      // ignore -> retourne le message propre du pont HTTP
    }
    return httpRes;
  }

  try {
    const resp = await browser.runtime.sendNativeMessage(NATIVE_HOST, payload);
    return resp || { ok: false, error: "Réponse vide du pont natif." };
  } catch (err) {
    return {
      ok: false,
      offline: true,
      error: `Pont natif indisponible (${err && err.message ? err.message : String(err)})`
    };
  }
}

browser.runtime.onMessage.addListener((message, sender) => {
  if (!message || typeof message !== "object") {
    return undefined;
  }
  const tabUrl = message.url || (sender && sender.tab && sender.tab.url) || "";

  if (message.type === "vault:status") {
    return callVault({ action: "status" });
  }
  if (message.type === "vault:query") {
    return callVault({
      action: "query",
      url: tabUrl,
      username: message.username || ""
    });
  }
  if (message.type === "vault:get_password") {
    return callVault({
      action: "get_password",
      id: message.id || "",
      url: tabUrl
    });
  }
  if (message.type === "vault:lookup_by_username") {
    return callVault({
      action: "lookup_by_username",
      url: tabUrl,
      username: message.username || ""
    });
  }
  return undefined;
});

browser.commands.onCommand.addListener(async (command) => {
  if (command !== "pk-autofill") {
    return;
  }
  const tabs = await browser.tabs.query({ active: true, currentWindow: true });
  if (tabs && tabs[0] && tabs[0].id !== undefined) {
    browser.tabs.sendMessage(tabs[0].id, { type: "pk:trigger_autofill" }).catch(() => {});
  }
});
