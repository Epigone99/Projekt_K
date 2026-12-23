// Project_K — Lanceur Rapide Natif Rust (`native/pkctl-fast.rs`)
// Dispatch direct < 5 ms pour les apps, overlays et lectures rapides de thème,
// avec repli transparent vers Python `pkctl` pour les sous-commandes complexes (AI/KeePassXC).

use std::env;
use std::fs;
use std::os::unix::process::CommandExt;
use std::path::PathBuf;
use std::process::Command;

fn resolve_root() -> PathBuf {
    if let Ok(exe) = env::current_exe() {
        // native/bin/pkctl-fast -> PROJECT_ROOT
        if let Some(p) = exe.parent().and_then(|p| p.parent()).and_then(|p| p.parent()) {
            if p.join("pkctl").exists() {
                return p.to_path_buf();
            }
        }
    }
    if let Ok(cwd) = env::current_dir() {
        if cwd.join("pkctl").exists() {
            return cwd;
        }
    }
    PathBuf::from(".")
}

fn target_script<'a>(sub: &str) -> Option<&'a str> {
    match sub {
        "app" | "files" => Some("app/main.py"),
        "hub" => Some("app/pk_hub.py"),
        "perf" => Some("app/pk_perf.py"),
        "term" => Some("app/pk_term.py"),
        "browser" => Some("app/pk_browser.py"),
        "vault" => Some("app/pk_vault.py"),
        "vault-bridge" => Some("app/pk_vault_bridge.py"),
        "notes" => Some("app/pk_notes.py"),
        "kanban" => Some("app/pk_kanban.py"),
        "clock" | "calendar" => Some("app/pk_clock.py"),
        "devtools" => Some("app/pk_devtools.py"),
        "nettools" => Some("app/pk_nettools.py"),
        "calc" => Some("app/pk_calc.py"),
        "color" => Some("app/pk_color.py"),
        "media" | "music" => Some("app/pk_media.py"),
        "archive" => Some("app/pk_archive.py"),
        "store" | "install-app" => Some("app/pk_store.py"),
        "viewer" => Some("app/pk_viewer.py"),
        "net" => Some("overlay-os/net/pk-net.py"),
        "power" => Some("overlay-os/power/pk-power.py"),
        "welcome" => Some("overlay-os/welcome/pk-welcome.py"),
        "settings" => Some("overlay-os/settings/pk-settings.py"),
        "clipboard" => Some("overlay-os/clipboard/pk-clip.py"),
        "hud" => Some("overlay-os/hud/pk-hud.py"),
        _ => None,
    }
}

fn print_fast_themes() {
    println!("crimson-ember | monochrome-wireframe | neon-hud | obsidian-slate | stealth-glass");
}

fn read_setting_field(key: &str) -> Option<String> {
    let home = env::var("HOME").ok()?;
    let cfg = PathBuf::from(home).join(".config/project_k/settings.json");
    let raw = fs::read_to_string(cfg).ok()?;
    let needle = format!("\"{}\"", key);
    let idx = raw.find(&needle)?;
    let rest = &raw[idx + needle.len()..];
    let colon = rest.find(':')?;
    let val = rest[colon + 1..].trim_start();
    if let Some(stripped) = val.strip_prefix('"') {
        let end = stripped.find('"')?;
        return Some(stripped[..end].to_string());
    }
    let end = val.find(|c: char| c == ',' || c == '}' || c.is_whitespace()).unwrap_or(val.len());
    Some(val[..end].to_string())
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    let root = resolve_root();

    if args.is_empty() {
        let err = Command::new("python3").arg(root.join("pkctl")).exec();
        eprintln!("pkctl-fast exec error: {}", err);
        std::process::exit(1);
    }

    let sub = args[0].as_str();
    if sub == "--self-test" {
        println!("PKCTL-FAST RUST OK (root={})", root.display());
        return;
    }

    // Lecture ultra-rapide thème / opacité sans démarrer Python
    if sub == "theme" && args.len() == 2 && args[1] == "list" {
        print_fast_themes();
        return;
    }
    if sub == "theme" && args.len() == 2 && args[1] == "get" {
        if let Some(t) = read_setting_field("active_theme") {
            println!("{}", t);
            return;
        }
    }
    if sub == "opacity" && args.len() == 2 && args[1] == "get" {
        if let Some(op) = read_setting_field("opacity") {
            println!("{}", op);
            return;
        }
    }

    // Dispatch direct vers l'application cible (évite l'overhead pkctl Python)
    if let Some(rel) = target_script(sub) {
        let script = root.join(rel);
        if script.exists() {
            let err = Command::new("python3")
                .arg(script)
                .args(&args[1..])
                .exec();
            eprintln!("pkctl-fast exec error: {}", err);
            std::process::exit(1);
        }
    }

    // Repli transparent vers pkctl Python pour le reste (ai, storage, config, diag...)
    let err = Command::new("python3")
        .arg(root.join("pkctl"))
        .args(&args)
        .exec();
    eprintln!("pkctl-fast fallback error: {}", err);
    std::process::exit(1);
}
