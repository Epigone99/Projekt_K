#!/usr/bin/env python3
"""Feature registry and @e2e_test metadata collector for Project_K E2E suite."""

from collections import OrderedDict
import functools
import unittest
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple


FEATURE_CATALOG: "OrderedDict[str, str]" = OrderedDict(
    [
        ("F-R1-01", "Hyprland zero-bar config (overlay-os/hyprland.conf)"),
        ("F-R1-02", "Hyprland dynamic theme colors (overlay-os/hyprland-colors.conf)"),
        ("F-R1-03", "Password lockscreen (overlay-os/lock/)"),
        ("F-R1-04", "Kitty integration & theming (overlay-os/kitty/kitty.conf)"),
        ("F-R1-05", "Wofi integration & theming (overlay-os/wofi/)"),
        ("F-R1-06", "Ephemeral Cyberpunk HUD (overlay-os/hud/pk-hud.py)"),
        ("F-R1-07", "Optional disableable LoL HUD action (hud.lol_*)"),
        ("F-R1-08", "Unified Theme Engine (app/theme_engine.py)"),
        ("F-R1-09", "Cross-component theme propagation"),
        ("F-R2-01", "Browser theme sync (zen-custom/theme-vars.css)"),
        ("F-R2-02", "Auto-hidden zero-bar userChrome.css"),
        ("F-R2-03", "Browser RAM/speed/privacy user.js"),
        ("F-R2-04", "Automated uBlock Origin integration"),
        ("F-R2-05", "Dynamic Cyberpunk startpage/index.html + startpage-data.js"),
        ("F-R2-06", "Zen Browser profile setup & Firefox fallback (install_zen.py)"),
        ("F-R3-01", "Central App GTK3 + VTE + Cairo RGBA (app/main.py)"),
        ("F-R3-02", "1px resizable hpaned/vpaned"),
        ("F-R3-03", "Fullscreen button / F11 toggle"),
        ("F-R3-04", "Dedicated Settings menu (gear overlay)"),
        ("F-R3-05", "Pinned left column (folders & files)"),
        ("F-R3-06", "Persistent 'Ouvrir avec' & 'Toujours ouvrir avec'"),
        ("F-R3-07", "Hybrid Cloud storage (app/storage_engine.py)"),
        ("F-R3-08", "AI Agent (app/ai_agent.py) & configurable network targets"),
        ("F-R3-09", "Master CLI pkctl"),
        ("F-R3-10", "Config schema & atomic concurrency safety"),
        ("F-R4-01", "Idempotent CLI & desktop entry install"),
        ("F-R4-02", "Modular & full installer flags"),
        ("F-R4-03", "Overlay & Zen deployment in install.sh"),
        ("F-R4-04", "Multi-machine config & sync bootstrap"),
        ("F-R4-05", "Ubuntu 26.04 LTS dependency check"),
        ("F-R4-06", "Isolated $HOME end-to-end verification"),
    ]
)

VALID_TIERS = (1, 2, 3, 4)


def e2e_test(
    tier: int,
    features: Iterable[str],
    scenario_id: Optional[str] = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Attach validated E2E tier and feature metadata to a unittest test method."""
    if tier not in VALID_TIERS:
        raise ValueError(f"Invalid E2E tier {tier!r}; must be one of {VALID_TIERS}")
    feature_tuple = tuple(features)
    if not feature_tuple:
        raise ValueError("@e2e_test requires at least one feature ID")
    for fid in feature_tuple:
        if fid not in FEATURE_CATALOG:
            raise ValueError(f"Unknown feature ID {fid!r} in @e2e_test")
    if tier in (1, 2) and len(feature_tuple) < 1:
        raise ValueError(f"Tier {tier} test must declare at least 1 feature ID")

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            return func(*args, **kwargs)

        wrapper._e2e_tier = tier  # type: ignore[attr-defined]
        wrapper._e2e_features = feature_tuple  # type: ignore[attr-defined]
        wrapper._e2e_scenario_id = scenario_id  # type: ignore[attr-defined]
        return wrapper

    return decorator


def iter_test_cases(suite: unittest.TestSuite) -> List[unittest.TestCase]:
    """Recursively flatten a unittest.TestSuite into individual TestCase instances."""
    cases: List[unittest.TestCase] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            cases.extend(iter_test_cases(item))
        else:
            cases.append(item)
    return cases


def get_test_metadata(case: unittest.TestCase) -> Tuple[int, Tuple[str, ...], Optional[str]]:
    """Extract (_e2e_tier, _e2e_features, _e2e_scenario_id) from a TestCase."""
    method_name = getattr(case, "_testMethodName", None)
    if not method_name:
        raise ValueError(f"TestCase {case!r} has no _testMethodName")
    method = getattr(case, method_name, None)
    if method is None:
        raise ValueError(f"Cannot resolve method {method_name} on {case!r}")
    tier = getattr(method, "_e2e_tier", None)
    features = getattr(method, "_e2e_features", None)
    scenario_id = getattr(method, "_e2e_scenario_id", None)
    if tier not in VALID_TIERS or not features:
        raise ValueError(
            f"Test method {case.id()} is missing valid @e2e_test(tier, features) metadata"
        )
    return int(tier), tuple(features), scenario_id


def collect_e2e_tests(suite: unittest.TestSuite) -> Dict[str, Any]:
    """
    Collect all @e2e_test cases from a TestSuite and build the 31-feature x 4-tier matrix.
    Raises ValueError if any test method in the suite is missing @e2e_test metadata.
    """
    matrix: Dict[str, Dict[int, List[str]]] = {
        fid: {1: [], 2: [], 3: [], 4: []} for fid in FEATURE_CATALOG
    }
    tier_tests: Dict[int, List[Dict[str, Any]]] = {1: [], 2: [], 3: [], 4: []}
    records: List[Dict[str, Any]] = []

    for case in iter_test_cases(suite):
        tier, features, scenario_id = get_test_metadata(case)
        rec = {
            "id": case.id(),
            "tier": tier,
            "features": list(features),
            "scenario_id": scenario_id,
            "case": case,
        }
        records.append(rec)
        tier_tests[tier].append(rec)
        for fid in features:
            matrix[fid][tier].append(case.id())

    return {
        "records": records,
        "tier_tests": tier_tests,
        "matrix": matrix,
        "counts": {
            "tier_1": len(tier_tests[1]),
            "tier_2": len(tier_tests[2]),
            "tier_3": len(tier_tests[3]),
            "tier_4": len(tier_tests[4]),
            "total": len(records),
        },
    }
