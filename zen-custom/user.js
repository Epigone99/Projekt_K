// ══════════════════════════════════════════════════════════════════════
// PROJECT_K — ZEN BROWSER & FIREFOX PERFORMANCE / PRIVACY / ZERO-BAR (user.js)
// ══════════════════════════════════════════════════════════════════════

// 1. Activation de userChrome.css et de la transparence native
user_pref("toolkit.legacyUserProfileCustomizations.stylesheets", true);
user_pref("widget.transparent-windows", true);
user_pref("browser.tabs.allow_transparent_browser", true);
user_pref("zen.widget.linux.transparency", true);
user_pref("zen.theme.acrylic-elements", true);
user_pref("widget.wayland.opaque-region.enabled", false);
user_pref("zen.view.use-single-toolbar", true);
user_pref("svg.context-properties.content.enabled", true);
user_pref("layout.css.color-mix.enabled", true);

// 2. Barre d'onglets visible, sans plein écran intempestif ni flash blanc de transition
user_pref("zen.view.compact", false);
user_pref("zen.view.compact.enable-at-startup", false);
user_pref("zen.view.compact.hide-tabbar", false);
user_pref("zen.view.compact.hide-toolbar", false);
user_pref("zen.view.sidebar-expanded", true);
user_pref("zen.theme.accent-color", "#ffffff");
user_pref("browser.uidensity", 1);
user_pref("browser.tabs.inTitlebar", 1);
user_pref("zen.view.window.buttons.position", "right");
user_pref("full-screen-api.transition-duration.enter", "0 0");
user_pref("full-screen-api.transition-duration.leave", "0 0");
user_pref("full-screen-api.warning.timeout", 0);
user_pref("browser.fullscreen.autohide", false);
user_pref("ui.systemUsesDarkTheme", 1);

// 3. Restauration de session (onglets, workspaces, épinglés) & page d'accueil Project_K
user_pref("browser.startup.page", 3);
user_pref("zen.workspaces.continue-where-left-off", true);
user_pref("browser.sessionstore.resume_from_crash", true);
user_pref("browser.startup.homepage", "chrome://userchrome/content/startpage/index.html");

// 4. Accélération matérielle GPU & WebRender
user_pref("gfx.webrender.all", true);
user_pref("layers.acceleration.force-enabled", true);
user_pref("media.hardware-video-decoding.force-enabled", true);

// 5. Optimisation de la mémoire RAM & du cache
user_pref("browser.cache.memory.enable", true);
user_pref("browser.cache.memory.capacity", 65536);
user_pref("browser.cache.disk.enable", false);
user_pref("browser.sessionhistory.max_total_viewers", 2);
user_pref("browser.tabs.unloadOnLowMemory", true);

// 6. Confidentialité, désactivation télémétrie & activation auto uBlock Origin
user_pref("datareporting.healthreport.uploadEnabled", false);
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("toolkit.telemetry.enabled", false);
user_pref("toolkit.telemetry.unified", false);
user_pref("extensions.autoDisableScopes", 0);
user_pref("extensions.enabledScopes", 15);
user_pref("privacy.trackingprotection.enabled", true);
