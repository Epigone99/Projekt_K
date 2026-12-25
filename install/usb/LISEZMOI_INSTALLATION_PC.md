# Installation 1-Clic de Project_K sur le PC (remplacement d'Ubuntu)

Cette procédure remplace **uniquement** ta partition Linux Ubuntu par **Arch Linux + Project_K**, tout en **conservant Windows et la partition EFI**.

## 1. Contenu installé automatiquement (1-clic)

- **Socle OS** : Arch Linux + Hyprland + `greetd` + `Project_K` (binaires natifs C/Rust compilés)
- **Applications demandées** :
  - **Discord** (paquet officiel Arch)
  - **KeePassXC** (coffre-fort `Home/snap/passwords.kdbx` restauré)
  - **Zen Browser `1.28b`** (bundle offline `Bundles/zen-latest.tar.xz` + profil complet mis à jour : onglets, workspaces, favoris, extensions, thèmes, identifiants)
  - **Antigravity 2.0 (`v2.31.0`)** + CLI `agy` + config/authentification `.gemini/config` (bundle offline `Bundles/antigravity-2.0.tar.zst`)
- **Sauvegarde personnelle** : restauration automatique depuis `Backup_Ubuntu/` (`--keep-newer-files`, vérification SHA-256)

*(Steam n'est pas installé par défaut pour garder l'installation rapide ; option `--with-steam` ou `sudo pacman -S steam` ensuite.)*

## 2. Partitions détectées sur ce PC

| Partition | Taille | Type | Action |
|---|---|---|---|
| `/dev/nvme0n1p1` | 1 Go | `vfat` (EFI) | **PRÉSERVÉE** (jamais formatée — conserve Windows Boot Manager) |
| `/dev/nvme0n1p2` | 390 Go | `ext4` (Ubuntu) | **REMPLACÉE** par `PROJECT_K_ROOT` (Arch + Project_K) |
| `/dev/nvme0n1p3` | 16 Mo | MSR Windows | **PRÉSERVÉE** |
| `/dev/nvme0n1p4` | 85,9 Go | BitLocker Windows | **PRÉSERVÉE** |
| `/dev/sda1` | 58,6 Go | `vfat` (`PROJECT_K`) | Clé Live USB (non touchée) |

## 3. Lancer l'installation en 1 clic (2 méthodes au choix)

### Méthode A — Directement au menu de démarrage UEFI (la plus rapide)
1. Redémarre le PC et ouvre le menu de boot (`F2` / `F12` / `Esc`), puis choisis la clé **`PROJECT_K`**.
2. Dans le menu `systemd-boot` (8 s), sélectionne :
   **`Project_K - INSTALLER SUR LE PC (Remplacer Ubuntu)`**.
3. Si tu n'es pas en Ethernet, l'assistant Wi-Fi (`iwctl`) s'ouvre automatiquement en AZERTY.
4. Tape exactement **`INSTALLER PROJECT_K`** à la confirmation unique, puis définis ton mot de passe utilisateur.
5. Une fois terminé, retire la clé USB et appuie sur **Entrée** pour redémarrer sous Hyprland + Project_K.

### Méthode B — Depuis le Live OS Project_K (interface graphique)
1. Démarre normalement sur **`Project_K - Live OS (RAM, AZERTY)`**.
2. Ouvre Wofi et lance **`Installer Project_K sur le PC (Remplacer Ubuntu)`**.

## 4. Auto-amélioration directe depuis ton nouveau PC

Une fois démarré sous Project_K (`~/Projekt_K`) :
```bash
cd ~/Projekt_K
./native/build.sh
./install.sh --full
```
