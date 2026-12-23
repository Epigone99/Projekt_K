#cloud-config
# Image Arch Linux jetable pour les tests OS de Project_K (rendu par run_vm_tests.sh via envsubst)
hostname: pk-vm
users:
  - name: arch
    sudo: ALL=(ALL) NOPASSWD:ALL
    shell: /bin/bash
    lock_passwd: false
    plain_text_passwd: arch
    ssh_authorized_keys:
      - ${PUBKEY}
ssh_pwauth: false
write_files:
  - path: /etc/profile.d/pk-vm.sh
    content: |
      export XDG_RUNTIME_DIR=/run/user/$(id -u)
      export LIBGL_ALWAYS_SOFTWARE=1
      export WLR_RENDERER_ALLOW_SOFTWARE=1
  - path: /etc/systemd/system/getty@tty1.service.d/autologin.conf
    content: |
      [Service]
      ExecStart=
      ExecStart=-/sbin/agetty --autologin arch --noclear %I $TERM
runcmd:
  - [ bash, -c, "echo 'arch:arch' | chpasswd || true" ]
  - [ bash, -c, "echo 'KEYMAP=fr' > /etc/vconsole.conf && localectl set-keymap fr || true" ]
  - [ bash, -c, "systemctl restart systemd-vconsole-setup || loadkeys fr || true" ]
  - [ bash, -c, "pacman-key --init && pacman-key --populate archlinux || true" ]
  - [ bash, -c, "sed -i '/^#\\[multilib\\]/{N;s/#\\[multilib\\]\\n#Include/[multilib]\\nInclude/}' /etc/pacman.conf || true" ]
  - [ bash, -c, "pacman -Syu --noconfirm --needed base-devel python python-pip python-gobject python-cairo python-cryptography python-beautifulsoup4 python-html5lib python-tinycss2 python-vosk espeak-ng gtk3 vte3 webkit2gtk-4.1 gtk-layer-shell gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad swaybg mako grim slurp brightnessctl keepassxc kitty wofi rclone neovim ripgrep fd discord xorg-server-xvfb xorg-xauth mesa mesa-utils nodejs git rsync curl zsh ttf-dejavu ttf-jetbrains-mono pipewire wireplumber pipewire-pulse libpulse alsa-utils wl-clipboard playerctl cliphist flatpak xdg-desktop-portal-gtk mpv ffmpeg || echo 'paquets de base partiellement indisponibles' >> /var/log/pk-vm-notes.log" ]
  - [ bash, -c, "echo 'arch ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/99-project-k-ai && chmod 440 /etc/sudoers.d/99-project-k-ai || true" ]
  - [ bash, -c, "flatpak remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo || true" ]
  - [ bash, -c, "pacman -S --noconfirm --needed hyprland hyprlock hypridle xdg-desktop-portal-hyprland || echo 'hyprland indisponible' >> /var/log/pk-vm-notes.log" ]
  - [ bash, -c, "if [ ! -d /home/arch/.oh-my-zsh ]; then git clone --depth 1 https://github.com/ohmyzsh/ohmyzsh.git /home/arch/.oh-my-zsh && cp /home/arch/.oh-my-zsh/templates/zshrc.zsh-template /home/arch/.zshrc; fi && sed -i 's/^ZSH_THEME=.*/ZSH_THEME=\"robbyrussell\"/' /home/arch/.zshrc && grep -q 'ZSH_THEME_GIT_PROMPT_DIRTY' /home/arch/.zshrc || cat >> /home/arch/.zshrc <<'ZSHPK'
# Project_K — Prompt Ubuntu épuré
ZSH_THEME_GIT_PROMPT_PREFIX=\"%F{242}git:(%F{248}\"
ZSH_THEME_GIT_PROMPT_SUFFIX=\"%F{242})%f \"
ZSH_THEME_GIT_PROMPT_DIRTY=\"%F{red}✗%f\"
ZSH_THEME_GIT_PROMPT_CLEAN=\"\"
PROMPT='%F{red}➜  %c \$(git_prompt_info)%f'
ZSHPK
chown -R arch:arch /home/arch/.oh-my-zsh /home/arch/.zshrc; chsh -s /usr/bin/zsh arch || echo 'oh-my-zsh indisponible' >> /var/log/pk-vm-notes.log" ]
  - [ bash, -c, "mkdir -p /opt/zen-browser && curl -fL --retry 3 https://github.com/zen-browser/desktop/releases/latest/download/zen.linux-x86_64.tar.xz -o /tmp/zen.tar.xz && tar -xJf /tmp/zen.tar.xz -C /opt/zen-browser --strip-components=1 && printf '#!/usr/bin/env bash\nexport MOZ_ENABLE_WAYLAND=1\nexec /opt/zen-browser/zen --profile \"$HOME/.zen/project_k.default\" \"$@\"\n' > /usr/local/bin/zen-browser && chmod +x /usr/local/bin/zen-browser && rm -f /tmp/zen.tar.xz || echo 'zen tarball indisponible' >> /var/log/pk-vm-notes.log" ]
  - [ bash, -c, "systemctl daemon-reload && systemctl restart getty@tty1 || true" ]
  - [ bash, -c, "loginctl enable-linger arch || true" ]
  - [ bash, -c, "touch /var/lib/pk-vm-provisioned" ]
final_message: "Project_K VM Arch provisionnée après $UPTIME secondes"
