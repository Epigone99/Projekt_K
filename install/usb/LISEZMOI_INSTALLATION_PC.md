# Installation de Project_K sur le PC (remplacement d'Ubuntu)

Cette procédure remplace **uniquement** ta partition Linux Ubuntu par **Arch Linux + Project_K**, tout en **conservant Windows et la partition EFI**.

## 1. Partitions détectées sur ce PC

| Partition | Taille | Type | Action |
|---|---|---|---|
| `/dev/nvme0n1p1` | 1 Go | `vfat` (EFI) | **PRÉSERVÉE** (jamais formatée — conserve Windows Boot Manager) |
| `/dev/nvme0n1p2` | 390 Go | `ext4` (Ubuntu) | **REMPLACÉE** par `PROJECT_K_ROOT` (Arch + Project_K) |
| `/dev/nvme0n1p3` | 16 Mo | MSR Windows | **PRÉSERVÉE** |
| `/dev/nvme0n1p4` | 85,9 Go | BitLocker Windows | **PRÉSERVÉE** |
| `/dev/sda1` | 58,6 Go | `vfat` (`PROJECT_K`) | Clé Live USB (non touchée) |

## 2. Sauvegardes à faire AVANT de redémarrer

Sauvegarde sur un disque externe / Cloud ou dans un dossier sûr :
- `~/.ssh/` (clés SSH GitHub `Epigone99/Projekt_K`)
- `~/Home/PProjets/Super_Swarm/.env` (tes clés API gratuites Super Swarm)
- `~/.Documents/Images/` (tes cartes Tarot et fonds personnels)
- `~/Documents/`, `~/Téléchargements/`, favoris navigateur, et tout fichier hors dépôt Git

## 3. Remplacer Ubuntu par Project_K (3 étapes)

1. Redémarre le PC et ouvre le menu de boot BIOS/UEFI (`F2` / `F12` / `Esc`), puis choisis la clé **`PROJECT_K`**.
2. Connecte-toi à Internet (Ethernet automatique, ou Wi-Fi via `iwctl`).
3. Lance l'installateur sécurisé depuis la clé :
   ```bash
   bash /run/archiso/bootmnt/INSTALLER_PROJECT_K_SUR_PC.sh --dry-run
   bash /run/archiso/bootmnt/INSTALLER_PROJECT_K_SUR_PC.sh
   ```
   Tape exactement `INSTALLER PROJECT_K` quand il affiche les partitions préservées (`nvme0n1p1`, `nvme0n1p3`, `nvme0n1p4`) et celle remplacée (`nvme0n1p2`).
4. Une fois terminé : `umount -R /mnt && reboot`, puis retire la clé USB.

## 4. Auto-amélioration directe depuis ton nouveau PC

Une fois démarré sous Project_K (`~/Projekt_K`), tu pourras modifier et déployer l'OS en direct sans clé USB :
```bash
cd ~/Projekt_K
./native/build.sh
./install.sh --full
git add -A && git commit -m "amélioration" && git push origin main
```
