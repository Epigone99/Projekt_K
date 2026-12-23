const badgeEl = document.getElementById("status-badge");
const hostEl = document.getElementById("site-host");
const filterEl = document.getElementById("user-filter");
const listEl = document.getElementById("cred-list");
const footEl = document.getElementById("feedback");

let currentTab = null;

function setFeedback(msg) {
  footEl.textContent = msg;
}

async function copyText(text, label) {
  try {
    await navigator.clipboard.writeText(text);
    setFeedback(`${label} copié dans le presse-papiers`);
  } catch (err) {
    setFeedback(`Impossible de copier : ${err}`);
  }
}

function renderCredentials(creds) {
  listEl.innerHTML = "";
  if (!creds || creds.length === 0) {
    const empty = document.createElement("div");
    empty.className = "pk-empty";
    empty.textContent = "Aucun identifiant trouvé pour ce site.";
    listEl.appendChild(empty);
    return;
  }

  for (const cred of creds) {
    const card = document.createElement("div");
    card.className = "pk-item";

    const title = document.createElement("div");
    title.className = "pk-item-title";
    title.textContent = cred.title || "(sans titre)";
    card.appendChild(title);

    const user = document.createElement("div");
    user.className = "pk-item-user";
    user.textContent = cred.username ? `user: ${cred.username}` : "(aucun identifiant)";
    card.appendChild(user);

    const actions = document.createElement("div");
    actions.className = "pk-actions";

    const btnFill = document.createElement("button");
    btnFill.className = "pk-btn primary";
    btnFill.textContent = "remplir";
    btnFill.addEventListener("click", async () => {
      const resp = await browser.runtime.sendMessage({
        type: "vault:get_password",
        id: cred.id,
        url: currentTab ? currentTab.url : ""
      });
      if (!resp || !resp.ok) {
        setFeedback((resp && resp.error) || "Erreur récupération");
        return;
      }
      if (currentTab && currentTab.id !== undefined) {
        await browser.tabs.sendMessage(currentTab.id, {
          type: "pk:fill_credential",
          username: resp.username || "",
          password: resp.password || ""
        }).catch(() => {});
        setFeedback(`Rempli pour ${resp.username || cred.title}`);
      }
    });
    actions.appendChild(btnFill);

    const btnUser = document.createElement("button");
    btnUser.className = "pk-btn";
    btnUser.textContent = "copier user";
    btnUser.addEventListener("click", () => copyText(cred.username || "", "Identifiant"));
    actions.appendChild(btnUser);

    const btnPass = document.createElement("button");
    btnPass.className = "pk-btn";
    btnPass.textContent = "copier mdp";
    btnPass.addEventListener("click", async () => {
      const resp = await browser.runtime.sendMessage({
        type: "vault:get_password",
        id: cred.id,
        url: currentTab ? currentTab.url : ""
      });
      if (resp && resp.ok) {
        copyText(resp.password || "", "Mot de passe");
      } else {
        setFeedback((resp && resp.error) || "Erreur récupération");
      }
    });
    actions.appendChild(btnPass);

    card.appendChild(actions);
    listEl.appendChild(card);
  }
}

async function refresh() {
  const tabs = await browser.tabs.query({ active: true, currentWindow: true });
  currentTab = tabs && tabs[0] ? tabs[0] : null;
  const tabUrl = currentTab && currentTab.url ? currentTab.url : "";

  try {
    hostEl.textContent = tabUrl ? new URL(tabUrl).hostname : "onglet local";
  } catch {
    hostEl.textContent = tabUrl || "—";
  }

  const st = await browser.runtime.sendMessage({ type: "vault:status" });
  if (!st || !st.ok) {
    badgeEl.textContent = "HORS LIGNE";
    badgeEl.className = "pk-badge err";
    listEl.innerHTML = `<div class="pk-empty">${(st && st.error) || "Ouvrez Project_K Vault."}</div>`;
    return;
  }
  if (!st.unlocked) {
    badgeEl.textContent = "VERROUILLÉ";
    badgeEl.className = "pk-badge err";
    listEl.innerHTML = '<div class="pk-empty">Déverrouillez Project_K Vault pour accéder aux mots de passe.</div>';
    return;
  }

  badgeEl.textContent = `OK (${st.entries_count || 0})`;
  badgeEl.className = "pk-badge ok";

  const q = await browser.runtime.sendMessage({
    type: "vault:query",
    url: tabUrl,
    username: filterEl.value.trim()
  });
  if (q && q.ok) {
    renderCredentials(q.credentials || []);
  } else {
    listEl.innerHTML = `<div class="pk-empty">${(q && q.error) || "Erreur requête"}</div>`;
  }
}

filterEl.addEventListener("input", () => refresh());
refresh();
