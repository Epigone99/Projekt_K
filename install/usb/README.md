# Clé USB Live Project_K (Assistant Automatique)

Cette clé démarre **automatiquement** un assistant interactif en français (aucune commande Linux à connaître ni à taper).
Tout s'exécute **100 % en RAM** : le disque interne de l'ordinateur n'est jamais modifié.

## Comment l'utiliser
1. Branche la clé USB, redémarre le PC et ouvre le **Boot Menu UEFI** (`F12`, `F11`, `F9`, `F8` ou `Échap`).
   *(Désactive **Secure Boot** dans le BIOS si nécessaire.)*
2. Choisis la clé USB : l'entrée **« Project_K - Assistant Interactif Live (RAM) »** se lance toute seule.
   *(Si tu choisis l'entrée Arch Linux standard ou quittes l'assistant, tu peux le relancer avec `bash /run/archiso/bootmnt/lancer.sh`.)*
3. Réponds simplement aux 4 questions affichées à l'écran (avec `Entrée` ou `1`, `2`, `3`) :
   - **Clavier** : Français AZERTY (par défaut), Anglais QWERTY, Belge ou Suisse.
   - **Mode** : Bureau complet Hyprland (`NORMAL`) ou Serveur console (`SERVEUR`).
   - **Internet** : automatique en Ethernet, ou choix de ton Wi-Fi dans une liste numérotée.
   - **Applications** : installation optionnelle de Zen Browser (avec tes onglets) et Discord en RAM.
4. Le bureau **Project_K** s'ouvre tout seul (utilisateur `pk`, mot de passe `pk`).
5. Pour quitter : éteins ou redémarre et retire la clé.
