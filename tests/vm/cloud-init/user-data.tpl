#cloud-config
# Image Ubuntu jetable pour les tests OS de Project_K (rendu par run_vm_tests.sh via envsubst)
hostname: pk-vm
users:
  - name: ubuntu
    sudo: ALL=(ALL) NOPASSWD:ALL
    shell: /bin/bash
    lock_passwd: false
    plain_text_passwd: ubuntu
    ssh_authorized_keys:
      - ${PUBKEY}
ssh_pwauth: false
package_update: true
packages:
  - python3
  - python3-gi
  - python3-gi-cairo
  - python3-cairo
  - python3-cryptography
  - python3-bs4
  - python3-html5lib
  - python3-tinycss2
  - gir1.2-gtk-3.0
  - gir1.2-vte-2.91
  - gir1.2-webkit2-4.1
  - gir1.2-gtklayershell-0.1
  - swaybg
  - mako-notifier
  - grim
  - slurp
  - brightnessctl
  - pipewire
  - wireplumber
  - pipewire-pulse
  - pulseaudio-utils
  - alsa-utils
  - wl-clipboard
  - playerctl
  - flatpak
  - xdg-desktop-portal-gtk
  - keepassxc
  - kitty
  - wofi
  - rclone
  - xvfb
  - xauth
  - dbus-x11
  - mesa-utils
  - libgl1-mesa-dri
  - firefox
  - nodejs
  - git
  - rsync
  - curl
  - fonts-dejavu-core
  - fonts-jetbrains-mono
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
      ExecStart=-/sbin/agetty --autologin ubuntu --noclear %I $TERM
runcmd:
  # Clavier AZERTY + mot de passe ubuntu + Hyprland / hyprlock
  - [ bash, -c, "echo 'ubuntu:ubuntu' | chpasswd || true" ]
  - [ bash, -c, "sed -i 's/XKBLAYOUT=.*/XKBLAYOUT=\"fr\"/' /etc/default/keyboard && setupcon --force || true" ]
  - [ bash, -c, "apt-get install -y hyprland hyprlock xdg-desktop-portal-hyprland || echo 'hyprland indisponible sur cette release' >> /var/log/pk-vm-notes.log" ]
  - [ bash, -c, "flatpak remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo && flatpak install -y --noninteractive flathub app.zen_browser.zen || echo 'zen flatpak indisponible' >> /var/log/pk-vm-notes.log" ]
  - [ bash, -c, "systemctl daemon-reload && systemctl restart getty@tty1 || true" ]
  - [ bash, -c, "loginctl enable-linger ubuntu || true" ]
  - [ bash, -c, "touch /var/lib/pk-vm-provisioned" ]
final_message: "Project_K VM provisionnée après $UPTIME secondes"
