-- ══════════════════════════════════════════════════════════════════════
-- PROJECT_K — SURCOUCHE HYPRLAND (CONFIG LUA, Hyprland >= 0.55) "ZÉRO BARRE"
-- ══════════════════════════════════════════════════════════════════════
-- Équivalent de hyprland.conf (hyprlang) pour les versions de Hyprland qui n'acceptent
-- plus que la configuration Lua (ex. Arch Linux rolling, Hyprland 0.57+).
-- Le thème est synchronisé via `pkctl theme set <id>` (fichier hyprland-colors.conf).

local HOME = os.getenv("HOME") or ""

-- ─── Couleurs du thème (lues depuis hyprland-colors.conf, généré par le ThemeEngine) ───
local function config_dir()
    local src = debug.getinfo(1, "S").source or ""
    if src:sub(1, 1) == "@" then
        return src:sub(2):match("^(.*)/[^/]*$")
    end
    return nil
end

local theme = {
    active_border   = "rgba(ffffffff)",
    inactive_border = "rgba(71717a66)",
    border_size     = 1,
    rounding        = 2,
    active_opacity  = 1.00,
    inactive_opacity = 0.96,
}

local function load_theme()
    local candidates = {
        (config_dir() or "") .. "/hyprland-colors.conf",
        HOME .. "/.config/hypr/hyprland-colors.conf",
        HOME .. "/.config/project_k/overlay-os/hyprland-colors.conf",
    }
    for _, path in ipairs(candidates) do
        local f = io.open(path, "r")
        if f then
            for line in f:lines() do
                local key, val = line:match("^%s*([%w%._]+)%s*=%s*(.-)%s*$")
                if key and val and val ~= "" then
                    if key == "col.active_border" then
                        theme.active_border = val
                    elseif key == "col.inactive_border" then
                        theme.inactive_border = val
                    elseif key == "border_size" then
                        theme.border_size = tonumber(val) or theme.border_size
                    elseif key == "rounding" then
                        theme.rounding = tonumber(val) or theme.rounding
                    elseif key == "active_opacity" then
                        theme.active_opacity = tonumber(val) or theme.active_opacity
                    elseif key == "inactive_opacity" then
                        theme.inactive_opacity = tonumber(val) or theme.inactive_opacity
                    end
                end
            end
            f:close()
            return
        end
    end
end
load_theme()

-- Un dégradé "rgba(a) rgba(b) 45deg" devient { colors = {...}, angle = 45 }
local function gradient(value)
    local colors = {}
    for c in value:gmatch("rgba?%b()") do
        colors[#colors + 1] = c
    end
    if #colors <= 1 then
        return colors[1] or value
    end
    local angle = tonumber(value:match("(%d+)deg")) or 45
    return { colors = colors, angle = angle }
end

-- ─── Moniteurs ───
hl.monitor({ output = "Virtual-1", mode = "preferred", position = "0x0", scale = 1 })
hl.monitor({ output = "", mode = "preferred", position = "auto", scale = 1 })

-- ─── Variables ───
local mainMod    = "SUPER"
local pkBin      = "~/.local/bin/pkctl"
local kittyCfg   = "~/.config/project_k/overlay-os/kitty/kitty.conf"
local wofiStyle  = "~/.config/project_k/overlay-os/wofi/style.css"
local wofiConf   = "~/.config/project_k/overlay-os/wofi/config"
local hudBin     = "~/.config/project_k/overlay-os/hud/pk-hud.py"
local settingsPy   = "~/.config/project_k/overlay-os/settings/pk-settings.py"
local wallPickerPy = "~/.config/project_k/overlay-os/wallpaper/pk-wallpicker.py"
local clipPy     = "~/.config/project_k/overlay-os/clipboard/pk-clip.py"
local lockBin    = "~/.config/project_k/overlay-os/lock/lock.sh"

-- ─── Environnement ───
hl.env("XCURSOR_THEME", "Project_K_Cursor")
hl.env("XCURSOR_SIZE", "24")
hl.env("MOZ_ENABLE_WAYLAND", "1")

-- ─── Autostart ───
hl.on("hyprland.start", function()
    hl.exec_cmd("dbus-update-activation-environment --systemd WAYLAND_DISPLAY XDG_CURRENT_DESKTOP")
    hl.exec_cmd("sh -c 'command -v gsettings >/dev/null 2>&1 && { gsettings set org.gnome.desktop.wm.preferences button-layout \":minimize,maximize,close\"; gsettings set org.gnome.desktop.interface color-scheme \"prefer-dark\"; cur=$(gsettings get org.gnome.desktop.interface gtk-theme 2>/dev/null); case \"$cur\" in *Adwaita-dark*) [ -d /usr/share/themes/Adwaita-dark ] || gsettings set org.gnome.desktop.interface gtk-theme \"Adwaita\";; esac; } || true'")
    hl.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py --init")
    hl.exec_cmd("~/.config/project_k/overlay-os/cursor/pk-cursor.py && hyprctl setcursor Project_K_Cursor 24")
    hl.exec_cmd("sh -c 'for b in ~/.local/bin/pk-shelld ~/Project_k/native/bin/pk-shelld ~/Projekt_K/native/bin/pk-shelld; do if [ -x \"$b\" ]; then exec \"$b\"; fi; done; ~/.config/project_k/overlay-os/wallpaper/pk-wall.py --apply & ~/.config/project_k/overlay-os/notify/pk-notify.py --daemon & ~/.config/project_k/overlay-os/bar/pk-bar.py & ~/.config/project_k/overlay-os/avatar/pk-avatar.py & [ -x ~/Project_k/native/bin/pk-fx ] && ~/Project_k/native/bin/pk-fx & wait'")
    hl.exec_cmd("~/.config/project_k/overlay-os/welcome/pk-welcome.py --first-run")
    hl.exec_cmd("sh -c 'command -v udiskie >/dev/null && exec udiskie -t'")
    hl.exec_cmd("sh -c 'command -v cliphist >/dev/null && exec wl-paste --type text --watch cliphist store'")
    hl.exec_cmd("sh -c 'command -v hypridle >/dev/null && exec hypridle -c ~/.config/project_k/overlay-os/lock/hypridle.conf'")
end)

-- ─── Apparence ───
hl.config({
    input = {
        kb_layout = "fr",
        follow_mouse = 1,
        sensitivity = 0,
        touchpad = {
            natural_scroll = true,
        },
    },

    general = {
        gaps_in = 5,
        gaps_out = 10,
        border_size = theme.border_size,
        layout = "dwindle",
        allow_tearing = false,
        resize_on_border = true,
        extend_border_grab_area = 8,
        hover_icon_on_border = true,
        col = {
            active_border = gradient(theme.active_border),
            inactive_border = gradient(theme.inactive_border),
        },
    },

    decoration = {
        rounding = theme.rounding,
        active_opacity = theme.active_opacity,
        inactive_opacity = theme.inactive_opacity,
        blur = {
            enabled = true,
            size = 6,
            passes = 2,
            xray = true,
            vibrancy = 0.16,
            noise = 0.01,
            new_optimizations = true,
        },
        shadow = {
            enabled = true,
            range = 14,
            render_power = 3,
            color = "rgba(00000088)",
        },
    },

    animations = {
        enabled = true,
    },

    dwindle = {
        preserve_split = true,
    },

    binds = {
        hide_special_on_workspace_change = true,
    },

    misc = {
        disable_hyprland_logo = true,
        disable_splash_rendering = true,
        force_default_wallpaper = 0,
        on_focus_under_fullscreen = 1,
        allow_session_lock_restore = true,
        -- VFR reste actif par défaut via debug:vfr sur Hyprland >= 0.55 (misc.vfr rejeté en Lua)
    },
})

hl.curve("cyberSnap",    { type = "bezier", points = { { 0.16, 1.0 }, { 0.3, 1.0 } } })
hl.curve("pkExpoOut",    { type = "bezier", points = { { 0.16, 1.0 }, { 0.3, 1.0 } } })
hl.curve("pkSoftSpring", { type = "bezier", points = { { 0.22, 1.0 }, { 0.36, 1.0 } } })
hl.curve("pkExit",       { type = "bezier", points = { { 0.4, 0.0 },  { 0.2, 1.0 } } })
hl.animation({ leaf = "windowsIn",   enabled = true, speed = 2.2, bezier = "pkExpoOut",    style = "popin 94%" })
hl.animation({ leaf = "windowsOut",  enabled = true, speed = 1.8, bezier = "pkExit",       style = "popin 94%" })
hl.animation({ leaf = "windowsMove", enabled = true, speed = 2.4, bezier = "pkSoftSpring" })
hl.animation({ leaf = "fadeIn",      enabled = true, speed = 2.0, bezier = "pkExpoOut" })
hl.animation({ leaf = "fadeOut",     enabled = true, speed = 1.8, bezier = "pkExit" })
hl.animation({ leaf = "layersIn",    enabled = true, speed = 2.0, bezier = "pkExpoOut",    style = "fade" })
hl.animation({ leaf = "layersOut",   enabled = true, speed = 1.6, bezier = "pkExit",       style = "fade" })
hl.animation({ leaf = "workspaces",  enabled = true, speed = 1.9, bezier = "pkExpoOut",    style = "slide" })
hl.animation({ leaf = "border",      enabled = true, speed = 3.2, bezier = "pkSoftSpring" })

-- ─── Règles de fenêtres & couches (centrage automatique sur l'écran) ───
hl.window_rule({
    name  = "pk-float-all-class",
    match = { class = ".*" },
    float = true, center = true, pin = false,
})
hl.window_rule({
    name  = "pk-hud",
    match = { title = "^(PROJECT_K // HUD)$" },
    float = true, center = true, border_size = 1,
})
hl.window_rule({
    name  = "pk-wofi",
    match = { class = "^(wofi)$" },
    float = true, center = true,
})
hl.window_rule({
    name  = "pk-kitty",
    match = { class = "^(kitty)$" },
    float = true, center = true, size = "960 600",
})
hl.window_rule({
    name  = "pk-zen",
    match = { class = "^(zen|zen-alpha|zen-browser)$" },
    float = true, center = true, size = "1280 780",
    opacity = "1.00 0.96",
    no_blur = true,
    no_anim = true,
})
hl.window_rule({
    name  = "pk-portal-picker",
    match = { class = "^(xdg-desktop-portal-gtk|org\\.gnome\\.Nautilus)$" },
    float = true, center = true, size = "840 540",
})
hl.window_rule({
    name  = "pk-file-dialogs",
    match = { title = "^(.*(Enregistrer|Ouvrir|Choisir|Save|Open|Select|File Upload).*)$" },
    float = true, center = true, size = "840 540",
})
hl.window_rule({
    name  = "pk-bar",
    match = { title = "^(PROJECT_K // BAR)$" },
    float = true, pin = true, move = "0 0", border_size = 0,
    no_shadow = true, no_blur = true, no_anim = true, no_initial_focus = true,
})
hl.window_rule({
    name  = "pk-wallpaper",
    match = { title = "^(PROJECT_K // WALLPAPER)$" },
    float = true, pin = true, move = "0 0", border_size = 0,
    no_shadow = true, no_blur = true, no_anim = true, no_initial_focus = true,
})
hl.window_rule({
    name  = "pk-notify",
    match = { title = "^(PROJECT_K // NOTIFY)$" },
    float = true, pin = true, border_size = 0,
    no_shadow = true, no_blur = true, no_anim = true, no_initial_focus = true,
})
hl.window_rule({
    name  = "pk-notify-center",
    match = { title = "^(PROJECT_K // NOTIFY CENTER)$" },
    float = true, border_size = 1,
})
hl.window_rule({
    name  = "pk-switch",
    match = { title = "^(PROJECT_K // SWITCH)$" },
    float = true, center = true, pin = true, border_size = 0,
    no_shadow = true, no_anim = true,
})
hl.window_rule({
    name  = "pk-agent",
    match = { title = "^(Agent IA|PROJECT_K // AGENT HUD)$" },
    float = true, center = false, size = "460 560",
})
hl.window_rule({
    name  = "pk-avatar",
    match = { title = "^(PROJECT_K // AVATAR)$" },
    float = true, center = false, pin = true, size = "68 68", border_size = 0,
    no_shadow = true, no_blur = true, no_anim = true, no_initial_focus = true,
})
hl.window_rule({
    name  = "pk-spatial3d",
    match = { title = "^(PROJECT_K // SPATIAL 3D)$" },
    border_size = 0, opacity = "1.00 1.00",
    no_shadow = true, no_blur = true, no_anim = true,
})
hl.window_rule({
    name  = "pk-netmap3d",
    match = { title = "^(PROJECT_K // NETMAP 3D)$" },
    border_size = 0, opacity = "1.00 1.00",
    no_shadow = true, no_blur = true, no_anim = true,
})
hl.layer_rule({
    name  = "pk-wofi-layer",
    match = { namespace = "wofi" },
    blur = true, ignore_alpha = 0,
})
hl.layer_rule({
    name  = "pk-switch-layer",
    match = { namespace = "pk-switch" },
    blur = true, ignore_alpha = 0,
})
hl.layer_rule({
    name  = "pk-notify-layer",
    match = { namespace = "pk-notify" },
    blur = true, ignore_alpha = 0,
})
hl.layer_rule({
    name  = "pk-notify-center-layer",
    match = { namespace = "pk-notify-center" },
    blur = true, ignore_alpha = 0,
})
hl.layer_rule({
    name  = "pk-avatar-layer",
    match = { namespace = "pk-avatar" },
    no_anim = true,
})
hl.layer_rule({
    name  = "pk-agent-layer",
    match = { namespace = "pk-agent" },
    no_anim = true,
})
hl.layer_rule({
    name  = "pk-fx-layer",
    match = { namespace = "pk-fx" },
    no_anim = true,
})
hl.layer_rule({
    name  = "pk-wallpaper-layer",
    match = { namespace = "^(wallpaper|pk-wallpaper)$" },
    no_anim = true,
})
hl.layer_rule({
    name  = "pk-wallpicker-layer",
    match = { namespace = "pk-wallpicker" },
    no_anim = true,
})
hl.layer_rule({
    name  = "pk-bar-layer",
    match = { namespace = "pk-bar" },
    no_anim = true,
})
hl.layer_rule({
    name  = "pk-lock-layer",
    match = { namespace = "pk-lock" },
    no_anim = true,
})

local function pk_is_overlay_title(t)
    return t == "PROJECT_K // BAR"
        or t == "PROJECT_K // WALLPAPER"
        or t == "PROJECT_K // WALLPICKER"
        or t == "PROJECT_K // LOCK"
        or t == "PROJECT_K // NOTIFY"
        or t == "PROJECT_K // AVATAR"
        or t == "PROJECT_K // SWITCH"
end

-- Garantir que chaque nouvelle fenêtre standard s'ouvre en mode flottant déplaçable et non épinglée
hl.on("window.open", function(win)
    if not win then return end
    local t = win.title or ""
    if pk_is_overlay_title(t) then
        return
    end
    if not win.floating then
        hl.dispatch(hl.dsp.window.float({ action = "set" }))
    end
    if win.pinned and win.address and win.address ~= "" then
        hl.dispatch(hl.dsp.window.pin({ window = "address:" .. win.address }))
    end
end)

-- Empêcher toute fenêtre normale (non-overlay) de rester épinglée accidentellement
hl.on("window.pin", function(win)
    if not win or not win.pinned then return end
    if pk_is_overlay_title(win.title or "") then return end
    if win.address and win.address ~= "" then
        hl.dispatch(hl.dsp.window.pin({ window = "address:" .. win.address }))
    end
end)

-- Réduction instantanée 100% Lua pur (zéro plugin binaire) vers `special:minimized`
local function pk_minimize_window(win)
    if not win then return end
    if pk_is_overlay_title(win.title or "") then return end
    local ws = win.workspace
    local ws_name = (ws and ws.name) or ""
    if ws_name == "special:minimized" then return end
    local ws_id = (ws and ws.id) or 1
    local addr = win.address or ""
    local geom = ""
    if win.at and win.size then
        local ax = win.at.x or win.at[1] or 200
        local ay = win.at.y or win.at[2] or 150
        local sw = win.size.x or win.size[1] or 800
        local sh = win.size.y or win.size[2] or 500
        geom = string.format(" --geom %d,%d,%d,%d", math.floor(ax), math.floor(ay), math.floor(sw), math.floor(sh))
    end
    hl.dispatch(hl.dsp.window.move({ workspace = "special:minimized", silent = true, window = win }))
    if addr ~= "" then
        hl.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py record-minimized --address " .. addr .. " --ws " .. tostring(ws_id) .. geom)
    end
end

hl.on("window.minimize", function(win, minimized)
    if minimized == false then return end
    pk_minimize_window(win)
end)

-- ─── Raccourcis clavier (alignés sur tes raccourcis Ubuntu + Project_K) ─
hl.bind(mainMod .. " + T", hl.dsp.exec_cmd("kitty --config " .. kittyCfg))
hl.bind("CTRL + ALT + T", hl.dsp.exec_cmd("kitty --config " .. kittyCfg))
hl.bind(mainMod .. " + Return", hl.dsp.exec_cmd(pkBin .. " term"))
hl.bind(mainMod .. " + SHIFT + Return", hl.dsp.exec_cmd("kitty --config " .. kittyCfg))

hl.bind("CTRL + space", hl.dsp.exec_cmd("wofi --conf " .. wofiConf .. " --style " .. wofiStyle))
hl.bind("ALT + F2", hl.dsp.exec_cmd("wofi --conf " .. wofiConf .. " --style " .. wofiStyle))
hl.bind(mainMod .. " + space", hl.dsp.exec_cmd("sh -c 'f=/tmp/pk_kb_layout; cur=$(cat \"$f\" 2>/dev/null || echo fr); if [ \"$cur\" = fr ]; then nxt=us; else nxt=fr; fi; echo \"$nxt\" > \"$f\"; hyprctl keyword input:kb_layout \"$nxt\"'"))

hl.bind(mainMod .. " + A", hl.dsp.exec_cmd(pkBin .. " hub"))
hl.bind(mainMod .. " + H", hl.dsp.exec_cmd(pkBin .. " hub"))
hl.bind(mainMod .. " + G", hl.dsp.exec_cmd(pkBin .. " agent"))
hl.bind(mainMod .. " + SHIFT + G", hl.dsp.exec_cmd(pkBin .. " agent --voice"))
hl.bind(mainMod .. " + E", hl.dsp.exec_cmd(pkBin .. " app"))
hl.bind(mainMod .. " + K", hl.dsp.exec_cmd(pkBin .. " vault"))
hl.bind(mainMod .. " + I", hl.dsp.exec_cmd(pkBin .. " store"))
hl.bind(mainMod .. " + S", hl.dsp.exec_cmd(pkBin .. " settings"))
hl.bind(mainMod .. " + W", hl.dsp.exec_cmd(wallPickerPy))
hl.bind(mainMod .. " + N", hl.dsp.exec_cmd(pkBin .. " net"))
hl.bind(mainMod .. " + U", hl.dsp.exec_cmd(pkBin .. " audio"))
hl.bind(mainMod .. " + SHIFT + 3", hl.dsp.exec_cmd(pkBin .. " spatial3d"))
hl.bind(mainMod .. " + SHIFT + N", hl.dsp.exec_cmd(pkBin .. " notify --center"))
hl.bind(mainMod .. " + P", hl.dsp.exec_cmd("python3 " .. settingsPy .. " --page displays"))
hl.bind("XF86Display", hl.dsp.exec_cmd("python3 " .. settingsPy .. " --page displays"))
hl.bind(mainMod .. " + SHIFT + P", hl.dsp.exec_cmd(pkBin .. " perf"))
hl.bind(mainMod .. " + V", hl.dsp.exec_cmd(clipPy))
hl.bind(mainMod .. " + M", hl.dsp.exec_cmd(clipPy))
hl.bind(mainMod .. " + C", hl.dsp.exec_cmd(clipPy))
hl.bind(mainMod .. " + slash", hl.dsp.exec_cmd(hudBin))
hl.bind(mainMod .. " + L", hl.dsp.exec_cmd(lockBin))
hl.bind(mainMod .. " + B", hl.dsp.exec_cmd(
    "sh -c \"MOZ_ENABLE_WAYLAND=1; export MOZ_ENABLE_WAYLAND; command -v zen-browser >/dev/null 2>&1 && exec zen-browser || (command -v flatpak >/dev/null 2>&1 && flatpak info app.zen_browser.zen >/dev/null 2>&1 && exec flatpak run app.zen_browser.zen) || exec "
    .. pkBin .. " browser\""))
hl.bind(mainMod .. " + SHIFT + B", hl.dsp.exec_cmd(pkBin .. " browser"))

-- Gestion des fenêtres (Alt+F4, Alt+Tab, Super+Tab, Alt+F10, Alt+F9 minimiser, Super+D, etc.)
hl.bind("ALT + F4", hl.dsp.window.close())
hl.bind(mainMod .. " + Q", hl.dsp.window.close())
hl.bind(mainMod .. " + X", hl.dsp.window.close())
hl.bind("CTRL + SHIFT + Q", hl.dsp.window.close())
hl.bind("ALT + F10", hl.dsp.window.fullscreen())
hl.bind("F11", hl.dsp.window.fullscreen())
hl.bind("ALT + F9", function() pk_minimize_window(hl.get_active_window()) end)
hl.bind(mainMod .. " + SHIFT + down", function() pk_minimize_window(hl.get_active_window()) end)
hl.bind(mainMod .. " + SHIFT + M", hl.dsp.workspace.toggle_special({ name = "minimized" }))
hl.bind(mainMod .. " + F", hl.dsp.window.fullscreen())
hl.bind(mainMod .. " + SHIFT + F", hl.dsp.window.float({ action = "toggle" }))
hl.bind(mainMod .. " + D", hl.dsp.workspace.toggle_special({ name = "desktop" }))
hl.bind("SUPER + Super_L", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/switcher/pk-switch.py --super-release"), { release = true })
hl.bind("SUPER + Super_R", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/switcher/pk-switch.py --super-release"), { release = true })
hl.bind("ALT + Tab", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/switcher/pk-switch.py --cycle-workspace"))
hl.bind("ALT + SHIFT + Tab", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/switcher/pk-switch.py --cycle-workspace --reverse"))
hl.bind(mainMod .. " + Tab", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/switcher/pk-switch.py --all --step --release-confirm"))
hl.bind(mainMod .. " + SHIFT + Tab", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/switcher/pk-switch.py --all --step --reverse --release-confirm"))

hl.bind(mainMod .. " + CTRL + left",  hl.dsp.window.resize({ x = -40, y = 0,  relative = true }), { repeating = true })
hl.bind(mainMod .. " + CTRL + right", hl.dsp.window.resize({ x = 40,  y = 0,  relative = true }), { repeating = true })
hl.bind(mainMod .. " + CTRL + up",    hl.dsp.window.resize({ x = 0,   y = -40, relative = true }), { repeating = true })
hl.bind(mainMod .. " + CTRL + down",  hl.dsp.window.resize({ x = 0,   y = 40,  relative = true }), { repeating = true })

hl.bind(mainMod .. " + left",  hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py snap-left"))
hl.bind(mainMod .. " + right", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py snap-right"))
hl.bind(mainMod .. " + up",    hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py snap-up"))
hl.bind(mainMod .. " + down",  hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py snap-down"))
hl.bind(mainMod .. " + SHIFT + left",  hl.dsp.exec_cmd("hyprctl dispatch movewindow mon:l"))
hl.bind(mainMod .. " + SHIFT + right", hl.dsp.exec_cmd("hyprctl dispatch movewindow mon:r"))
hl.bind(mainMod .. " + SHIFT + up",    hl.dsp.exec_cmd("hyprctl dispatch movewindow mon:u"))

-- Souris : déplacer, redimensionner et réduire toutes les fenêtres (Super OU Alt + clic)
hl.bind(mainMod .. " + mouse:272", hl.dsp.window.drag(),   { mouse = true })
hl.bind(mainMod .. " + mouse:273", hl.dsp.window.resize(), { mouse = true })
hl.bind(mainMod .. " + mouse:274", function() pk_minimize_window(hl.get_active_window()) end, { mouse = true })
hl.bind("ALT + mouse:272", hl.dsp.window.drag(),   { mouse = true })
hl.bind("ALT + mouse:273", hl.dsp.window.resize(), { mouse = true })

-- Bureaux virtuels (1 à 5, y compris bureaux vides via r-1/r+1) + raccourcis Ubuntu
hl.bind("CTRL + ALT + left",       hl.dsp.focus({ workspace = "r-1" }))
hl.bind("CTRL + ALT + right",      hl.dsp.focus({ workspace = "r+1" }))
hl.bind(mainMod .. " + ALT + left",  hl.dsp.focus({ workspace = "r-1" }))
hl.bind(mainMod .. " + ALT + right", hl.dsp.focus({ workspace = "r+1" }))
hl.bind(mainMod .. " + Page_Up",     hl.dsp.focus({ workspace = "r-1" }))
hl.bind(mainMod .. " + Page_Down",   hl.dsp.focus({ workspace = "r+1" }))
hl.bind(mainMod .. " + Home",        hl.dsp.focus({ workspace = 1 }))
hl.bind(mainMod .. " + End",         hl.dsp.focus({ workspace = 5 }))
hl.bind("CTRL + ALT + SHIFT + left",       hl.dsp.window.move({ workspace = "r-1" }))
hl.bind("CTRL + ALT + SHIFT + right",      hl.dsp.window.move({ workspace = "r+1" }))
hl.bind(mainMod .. " + SHIFT + ALT + left",  hl.dsp.window.move({ workspace = "r-1" }))
hl.bind(mainMod .. " + SHIFT + ALT + right", hl.dsp.window.move({ workspace = "r+1" }))
hl.bind(mainMod .. " + SHIFT + Page_Up",     hl.dsp.window.move({ workspace = "r-1" }))
hl.bind(mainMod .. " + SHIFT + Page_Down",   hl.dsp.window.move({ workspace = "r+1" }))

for i = 1, 5 do
    local code = "code:" .. tostring(9 + i)
    hl.bind(mainMod .. " + " .. i,                 hl.dsp.focus({ workspace = i }))
    hl.bind(mainMod .. " + " .. code,              hl.dsp.focus({ workspace = i }))
    hl.bind(mainMod .. " + SHIFT + " .. i,         hl.dsp.window.move({ workspace = i }))
    hl.bind(mainMod .. " + SHIFT + " .. code,      hl.dsp.window.move({ workspace = i }))
end

-- Capture d'écran & touches matérielles universelles (tous PC : son, micro, luminosité, trackpad, média)
hl.bind("Print", hl.dsp.exec_cmd("sh -c 'mkdir -p ~/Images && grim -g \"$(slurp)\" ~/Images/capture_$(date +%Y%m%d_%H%M%S).png'"))
hl.bind("SHIFT + Print", hl.dsp.exec_cmd("sh -c 'mkdir -p ~/Images && grim ~/Images/ecran_$(date +%Y%m%d_%H%M%S).png'"))
hl.bind("ALT + Print", hl.dsp.exec_cmd("sh -c 'mkdir -p ~/Images && out=~/Images/fenetre_$(date +%Y%m%d_%H%M%S).png; geo=$(hyprctl activewindow -j 2>/dev/null | python3 -c \"import json,sys; d=json.load(sys.stdin); print(f\\\"{d['at'][0]},{d['at'][1]} {d['size'][0]}x{d['size'][1]}\\\")\" 2>/dev/null); if [ -n \"$geo\" ]; then grim -g \"$geo\" \"$out\"; else grim \"$out\"; fi'"))
hl.bind("CTRL + Print", hl.dsp.exec_cmd("sh -c 'grim -g \"$(slurp)\" - | wl-copy'"))
hl.bind("XF86AudioRaiseVolume", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py vol-up"), { repeating = true })
hl.bind("XF86AudioLowerVolume", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py vol-down"), { repeating = true })
hl.bind("XF86AudioMute", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py vol-mute"))
hl.bind("XF86AudioMicMute", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py mic-mute"))
hl.bind("XF86MonBrightnessUp", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py bri-up"), { repeating = true })
hl.bind("XF86MonBrightnessDown", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py bri-down"), { repeating = true })
-- Alias F-keys directs (compatibles VM QEMU & claviers sans Fn-Lock ; sans conflit avec Alt+F4)
hl.bind("F2", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py vol-down"), { repeating = true })
hl.bind("F3", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py vol-up"), { repeating = true })
hl.bind("F4", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py vol-mute"))
hl.bind("F5", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py bri-down"), { repeating = true })
hl.bind("F6", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py bri-up"), { repeating = true })
hl.bind(mainMod .. " + F2", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py vol-down"), { repeating = true })
hl.bind(mainMod .. " + F3", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py vol-up"), { repeating = true })
hl.bind(mainMod .. " + F5", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py bri-down"), { repeating = true })
hl.bind(mainMod .. " + F6", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py bri-up"), { repeating = true })
hl.bind("XF86TouchpadToggle", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py touchpad-toggle"))
hl.bind("XF86TouchpadOn", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py touchpad-on"))
hl.bind("XF86TouchpadOff", hl.dsp.exec_cmd("~/.config/project_k/overlay-os/scripts/pk-hw.py touchpad-off"))
hl.bind("XF86AudioPlay", hl.dsp.exec_cmd("playerctl play-pause"))
hl.bind("XF86AudioPause", hl.dsp.exec_cmd("playerctl play-pause"))
hl.bind("XF86AudioNext", hl.dsp.exec_cmd("playerctl next"))
hl.bind("XF86AudioPrev", hl.dsp.exec_cmd("playerctl previous"))

-- Submap étanche (aucun raccourci actif ; bind Escape no_op requis pour que Hyprland enregistre le submap)
hl.define_submap("pk_locked", function()
    hl.bind("Escape", hl.dsp.no_op())
end)

-- Raccourcis personnalisés utilisateur (édités depuis Paramètres > Clavier)
local user_binds = HOME .. "/.config/project_k/overlay-os/hyprland-user-binds.lua"
local ubf = io.open(user_binds, "r")
if ubf then
    ubf:close()
    pcall(dofile, user_binds)
end
