(() => {
  const MARKER = "data-pk-vault-bound";
  let activePopup = null;
  let activePwInput = null;
  let dismissUntil = 0;

  function setInputValue(input, value) {
    if (!input) return;
    const proto = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value");
    if (proto && proto.set) {
      proto.set.call(input, value);
    } else {
      input.value = value;
    }
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function isVisible(el) {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden" && style.display !== "none";
  }

  function findUsernameInput(pwInput) {
    const scope = pwInput.form || pwInput.closest("form, main, section, body") || document.body;
    const candidates = Array.from(
      scope.querySelectorAll(
        'input[type="email"], input[type="text"], input[name*="user" i], input[name*="mail" i], input[name*="login" i], input[autocomplete="username"], input:not([type])'
      )
    ).filter((el) => el !== pwInput && !el.disabled && !el.readOnly && isVisible(el));

    if (candidates.length === 0) return null;
    const pwRect = pwInput.getBoundingClientRect();
    let best = candidates[0];
    let bestDist = Infinity;
    for (const c of candidates) {
      const r = c.getBoundingClientRect();
      const dy = pwRect.top - r.top;
      const score = dy >= -20 ? dy + Math.abs(pwRect.left - r.left) * 0.25 : Math.abs(dy) + 500;
      if (score < bestDist) {
        bestDist = score;
        best = c;
      }
    }
    return best;
  }

  function closePopup() {
    if (activePopup && activePopup.parentNode) {
      activePopup.parentNode.removeChild(activePopup);
    }
    activePopup = null;
    activePwInput = null;
  }

  function showToast(anchor, text) {
    const toast = document.createElement("div");
    const rect = anchor.getBoundingClientRect();
    Object.assign(toast.style, {
      position: "fixed",
      left: `${Math.max(8, Math.min(window.innerWidth - 280, rect.left))}px`,
      top: `${Math.min(window.innerHeight - 40, rect.bottom + 8)}px`,
      zIndex: "2147483647",
      background: "#0b0c0f",
      color: "#f4f4f5",
      border: "1px solid rgba(255,255,255,0.55)",
      borderRadius: "2px",
      padding: "6px 10px",
      fontFamily: "monospace",
      fontSize: "11px",
      boxShadow: "0 10px 28px rgba(0,0,0,0.75)"
    });
    toast.textContent = `PK VAULT // ${text}`;
    document.body.appendChild(toast);
    setTimeout(() => toast.remove(), 2200);
  }

  function positionPopup(popup, anchor) {
    const rect = anchor.getBoundingClientRect();
    const width = Math.max(250, Math.min(360, Math.round(rect.width)));
    const left = Math.max(8, Math.min(window.innerWidth - width - 8, rect.left));
    const spaceBelow = window.innerHeight - rect.bottom - 12;
    const top = spaceBelow >= 130 ? rect.bottom + 6 : Math.max(8, rect.top - 170);
    popup.style.left = `${left}px`;
    popup.style.top = `${top}px`;
    popup.style.width = `${width}px`;
  }

  function renderFloatingPopup(pwInput, userInput, typedUsername, res) {
    closePopup();
    if (!pwInput || !isVisible(pwInput)) return;

    const popup = document.createElement("div");
    popup.setAttribute("data-pk-vault-popup", "1");
    Object.assign(popup.style, {
      position: "fixed",
      maxHeight: "230px",
      overflowY: "auto",
      zIndex: "2147483647",
      background: "#0b0c0f",
      color: "#f4f4f5",
      border: "1px solid rgba(255,255,255,0.65)",
      borderRadius: "2px",
      padding: "6px",
      fontFamily: "monospace",
      fontSize: "11.5px",
      boxShadow: "0 14px 36px rgba(0,0,0,0.82)",
      boxSizing: "border-box"
    });
    positionPopup(popup, pwInput);

    // Header
    const hdr = document.createElement("div");
    Object.assign(hdr.style, {
      display: "flex",
      alignItems: "center",
      justifyContent: "space-between",
      padding: "2px 4px 6px 4px",
      borderBottom: "1px solid rgba(255,255,255,0.16)",
      marginBottom: "4px"
    });

    const title = document.createElement("span");
    title.textContent = "VAULT // PROJECT_K";
    Object.assign(title.style, {
      fontSize: "10px",
      fontWeight: "bold",
      letterSpacing: "0.06em",
      color: "#ffffff"
    });
    hdr.appendChild(title);

    const btnClose = document.createElement("button");
    btnClose.type = "button";
    btnClose.textContent = "×";
    btnClose.title = "Fermer (Échap)";
    Object.assign(btnClose.style, {
      background: "transparent",
      color: "#a1a1aa",
      border: "none",
      cursor: "pointer",
      fontFamily: "monospace",
      fontSize: "14px",
      lineHeight: "1",
      padding: "0 4px"
    });
    btnClose.addEventListener("mousedown", (e) => {
      e.preventDefault();
      dismissUntil = Date.now() + 800;
      closePopup();
    });
    hdr.appendChild(btnClose);
    popup.appendChild(hdr);

    if (!res || !res.ok) {
      const msg = document.createElement("div");
      msg.textContent = (res && res.error) || "Coffre indisponible (ouvre Project_K Vault).";
      Object.assign(msg.style, {
        padding: "6px 4px",
        color: "#a1a1aa",
        fontSize: "11px"
      });
      popup.appendChild(msg);
      document.body.appendChild(popup);
      activePopup = popup;
      activePwInput = pwInput;
      return;
    }

    const creds = Array.isArray(res.credentials) ? res.credentials : [];
    if (creds.length === 0) {
      const empty = document.createElement("div");
      empty.textContent = `Aucun compte trouvé pour ${res.host || window.location.hostname}.`;
      Object.assign(empty.style, {
        padding: "6px 4px",
        color: "#a1a1aa",
        fontSize: "11px"
      });
      popup.appendChild(empty);
      document.body.appendChild(popup);
      activePopup = popup;
      activePwInput = pwInput;
      return;
    }

    for (const cred of creds) {
      const row = document.createElement("button");
      row.type = "button";
      Object.assign(row.style, {
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        gap: "8px",
        width: "100%",
        textAlign: "left",
        background: cred.exact_username ? "rgba(255,255,255,0.10)" : "transparent",
        color: "#f4f4f5",
        border: cred.exact_username ? "1px solid rgba(255,255,255,0.45)" : "1px solid transparent",
        borderRadius: "2px",
        padding: "6px 7px",
        marginBottom: "2px",
        cursor: "pointer",
        fontFamily: "monospace",
        fontSize: "11px",
        boxSizing: "border-box"
      });

      const leftCol = document.createElement("div");
      Object.assign(leftCol.style, { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" });
      const uLine = document.createElement("div");
      uLine.textContent = cred.username || "(sans identifiant)";
      Object.assign(uLine.style, { fontWeight: "bold", color: "#ffffff", overflow: "hidden", textOverflow: "ellipsis" });
      const tLine = document.createElement("div");
      tLine.textContent = cred.title || cred.group || "";
      Object.assign(tLine.style, { fontSize: "10px", color: "#a1a1aa", overflow: "hidden", textOverflow: "ellipsis" });
      leftCol.appendChild(uLine);
      leftCol.appendChild(tLine);
      row.appendChild(leftCol);

      const badge = document.createElement("span");
      badge.textContent = cred.exact_username ? "MATCH ↵" : "REMPLIR";
      Object.assign(badge.style, {
        flexShrink: "0",
        fontSize: "9.5px",
        padding: "2px 6px",
        border: "1px solid rgba(255,255,255,0.35)",
        color: "#ffffff"
      });
      row.appendChild(badge);

      row.addEventListener("mouseenter", () => {
        row.style.background = "rgba(255,255,255,0.16)";
      });
      row.addEventListener("mouseleave", () => {
        row.style.background = cred.exact_username ? "rgba(255,255,255,0.10)" : "transparent";
      });
      row.addEventListener("mousedown", async (e) => {
        e.preventDefault();
        closePopup();
        const pwRes = await browser.runtime.sendMessage({
          type: "vault:get_password",
          id: cred.id,
          url: window.location.href
        });
        if (pwRes && pwRes.ok) {
          if (userInput && (!typedUsername || typedUsername !== pwRes.username) && pwRes.username) {
            setInputValue(userInput, pwRes.username);
          }
          setInputValue(pwInput, pwRes.password || "");
          showToast(pwInput, `rempli (${pwRes.username || cred.title})`);
        } else {
          showToast(pwInput, (pwRes && pwRes.error) || "erreur récupération");
        }
      });

      popup.appendChild(row);
    }

    document.body.appendChild(popup);
    activePopup = popup;
    activePwInput = pwInput;
  }

  async function openPopupForPasswordInput(pwInput) {
    if (!pwInput || !isVisible(pwInput)) return;
    if (Date.now() < dismissUntil) return;
    const userInput = findUsernameInput(pwInput);
    const typedUsername = userInput ? (userInput.value || "").trim() : "";

    const res = await browser.runtime.sendMessage({
      type: "vault:query",
      url: window.location.href,
      username: typedUsername
    });
    renderFloatingPopup(pwInput, userInput, typedUsername, res);
  }

  async function triggerInstantFill(pwInput) {
    if (!pwInput) return;
    const userInput = findUsernameInput(pwInput);
    const typedUsername = userInput ? (userInput.value || "").trim() : "";

    const res = await browser.runtime.sendMessage({
      type: "vault:lookup_by_username",
      url: window.location.href,
      username: typedUsername
    });

    if (!res || !res.ok) {
      showToast(pwInput, (res && res.error) || "coffre indisponible");
      return;
    }
    if (res.exact && res.credential) {
      if (userInput && !typedUsername && res.credential.username) {
        setInputValue(userInput, res.credential.username);
      }
      setInputValue(pwInput, res.credential.password || "");
      closePopup();
      showToast(pwInput, `rempli (${res.credential.username || res.credential.title})`);
    } else if (Array.isArray(res.credentials) && res.credentials.length > 0) {
      renderFloatingPopup(pwInput, userInput, typedUsername, {
        ok: true,
        host: window.location.hostname,
        credentials: res.credentials
      });
    } else {
      showToast(pwInput, "aucun identifiant correspondant");
    }
  }

  function bindPasswordField(pwInput) {
    if (pwInput.getAttribute(MARKER) === "1") return;
    pwInput.setAttribute(MARKER, "1");

    pwInput.addEventListener("focus", () => {
      openPopupForPasswordInput(pwInput);
    });
    pwInput.addEventListener("click", () => {
      if (!activePopup || activePwInput !== pwInput) {
        openPopupForPasswordInput(pwInput);
      }
    });
  }

  function scanPasswordFields() {
    document.querySelectorAll('input[type="password"]').forEach(bindPasswordField);
  }

  document.addEventListener("mousedown", (e) => {
    if (activePopup && !activePopup.contains(e.target) && e.target !== activePwInput) {
      closePopup();
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && activePopup) {
      closePopup();
    }
  });

  window.addEventListener(
    "scroll",
    () => {
      if (activePopup && activePwInput && isVisible(activePwInput)) {
        positionPopup(activePopup, activePwInput);
      }
    },
    true
  );

  window.addEventListener("resize", () => {
    if (activePopup && activePwInput && isVisible(activePwInput)) {
      positionPopup(activePopup, activePwInput);
    }
  });

  browser.runtime.onMessage.addListener((msg) => {
    if (!msg || typeof msg !== "object") return undefined;
    if (msg.type === "pk:trigger_autofill") {
      const active = document.activeElement;
      const pw =
        (active && active.tagName === "INPUT" && active.type === "password" && active) ||
        Array.from(document.querySelectorAll('input[type="password"]')).find(isVisible);
      if (pw) triggerInstantFill(pw);
      return Promise.resolve({ ok: Boolean(pw) });
    }
    if (msg.type === "pk:fill_credential") {
      const pw = Array.from(document.querySelectorAll('input[type="password"]')).find(isVisible);
      const userInput = pw ? findUsernameInput(pw) : null;
      if (userInput && msg.username) setInputValue(userInput, msg.username);
      if (pw && typeof msg.password === "string") setInputValue(pw, msg.password);
      closePopup();
      return Promise.resolve({ ok: Boolean(pw) });
    }
    return undefined;
  });

  scanPasswordFields();
  const observer = new MutationObserver(() => scanPasswordFields());
  if (document.body) {
    observer.observe(document.body, { childList: true, subtree: true });
  }
})();
