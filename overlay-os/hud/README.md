# Project_K — Ephemeral Cyberpunk HUD (`pk-hud.py`)

Le HUD éphémère de **Project_K** (`overlay-os/hud/pk-hud.py`) remplace toute barre permanente par un overlay transparent invocable à la demande (`Super` ou `F1`).

## Fonctionnalités
- **Télémétrie temps réel** : Heure (`time`), Batterie (`battery`), Réseau/Wi-Fi (`wifi`), Audio/Volume (`sound` / `audio`).
- **Lanceur rapide** : `wofi`, `lymusic`, `kitty`, `zen` (résolution automatique : `zen-browser` natif -> Flatpak `app.zen_browser.zen` -> repli `firefox`), `pkctl`, et `lock` (`lock.sh`).
- **Agent IA intégré** : Champ direct relié à `ProjectKAIAgent` (`gemini`, `ollama`, `openai`).
- **Thème synchronisé** : Charge automatiquement `overlay-os/hud/hud-theme.css` généré par `ThemeEngine`.

## Action Optionnelle League of Legends (`lol_fastswitch_enabled`)
Comme l'anti-triche kernel *Vanguard* bloque Linux natif, `pk-hud.py` propose une action optionnelle et désactivable dans `config/settings.json` (`hud.lol_fastswitch_enabled`):
1. **Mode Dual-Boot Fast-Switch (`lol_mode: "efibootmgr"`)** :
   - Prépare un redémarrage unique vers la partition Windows (`efibootmgr --bootnext <lol_windows_bootnum>`) afin que le prochain boot démarre directement sur Windows et revienne sur Linux au redémarrage suivant.
2. **Mode Streaming Local (`lol_mode: "moonlight"`)** :
   - Lance un flux basse latence via `moonlight stream <lol_moonlight_host> "<lol_moonlight_app>"`.

### Sécurité & Confirmation Obligatoire
Toute exécution de l'action League of Legends exige une **confirmation explicite** (`requires_confirmation: true`, bouton de confirmation dans l'interface ou drapeau `--confirm-lol` avec `--trigger-lol` en CLI). Sans `--confirm-lol`, aucune commande système n'est exécutée.
