#!/usr/bin/env python3
"""Reusable opaque-box static parsers, DOM runners, and GTK inspection helpers."""

import json
from pathlib import Path
import re
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from bs4 import BeautifulSoup
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402
import tinycss2  # noqa: E402

from tests.e2e.isolation import HeadlessGtkHelper, StaticValidators  # noqa: E402


def parse_hypr_blocks(text: str) -> Dict[str, Any]:
    """Parse Hyprland/Hyprlock config lines and block nesting without mutating anything."""
    depth = 0
    min_depth = 0
    stack: List[str] = []
    blocks: List[Tuple[str, str]] = []
    assignments: List[Tuple[str, str, str]] = []
    sources: List[str] = []
    binds: List[Dict[str, Any]] = []
    bindms: List[Dict[str, Any]] = []
    execs: List[str] = []
    active_lines: List[str] = []

    for raw_line in text.splitlines():
        # Strip inline comments only outside quotes/colors if preceded by whitespace or at start
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # Remove trailing `# comment` when preceded by whitespace
        line = re.sub(r"\s+#.*$", "", stripped).strip()
        if not line:
            continue
        active_lines.append(line)

        if line.endswith("{"):
            name = line[:-1].strip()
            path_name = ".".join(stack + [name]) if stack else name
            stack.append(name)
            blocks.append((path_name, name))
            depth += 1
            continue

        if line == "}":
            depth -= 1
            min_depth = min(min_depth, depth)
            if stack:
                stack.pop()
            continue

        if "=" in line:
            k, v = [p.strip() for p in line.split("=", 1)]
            scope = ".".join(stack)
            assignments.append((scope, k, v))
            if k == "source":
                sources.append(v)
            elif k in ("exec", "exec-once"):
                execs.append(v)
            elif k in ("bind", "binde", "bindl", "bindr"):
                parts = [p.strip() for p in v.split(",", 2)]
                binds.append({"kind": k, "raw": v, "parts": parts})
            elif k == "bindm":
                parts = [p.strip() for p in v.split(",", 2)]
                bindms.append({"raw": v, "parts": parts})

    return {
        "final_depth": depth,
        "min_depth": min_depth,
        "blocks": [b[0] for b in blocks],
        "assignments": assignments,
        "sources": sources,
        "binds": binds,
        "bindms": bindms,
        "execs": execs,
        "active_lines": active_lines,
    }


def parse_kitty_conf(text: str) -> Dict[str, str]:
    """Parse non-comment key value lines from kitty.conf."""
    cfg: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) == 2:
            cfg[parts[0]] = parts[1].strip()
        else:
            cfg[parts[0]] = ""
    return cfg


def extract_css_vars(css_text_or_path: Any) -> Dict[str, str]:
    """Extract --pk-* custom properties from :root using tinycss2."""
    nodes, errors = StaticValidators.parse_css(css_text_or_path)
    if errors:
        raise AssertionError(f"CSS parse errors: {errors}")
    vars_map: Dict[str, str] = {}
    for node in nodes:
        if getattr(node, "type", None) == "qualified-rule":
            prelude = tinycss2.serialize(node.prelude).strip()
            if ":root" in prelude:
                decls = tinycss2.parse_declaration_list(
                    node.content, skip_comments=True, skip_whitespace=True
                )
                for decl in decls:
                    if getattr(decl, "type", None) == "declaration" and decl.name.startswith("--"):
                        vars_map[decl.name] = tinycss2.serialize(decl.value).strip()
    return vars_map


def extract_var_refs(css_text: str) -> List[str]:
    return sorted(set(re.findall(r"var\(\s*(--pk-[a-zA-Z0-9_-]+)", css_text)))


def run_startpage_in_node(
    html_path: Path,
    data_js_path: Optional[Path] = None,
    prompt_submit_value: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Parse startpage/index.html with BeautifulSoup, validate CSS/JS, and run its inline
    script + optional startpage-data.js inside a lightweight Node.js DOM harness.
    """
    html_text = html_path.read_text(encoding="utf-8")
    _, html_errors = StaticValidators.parse_html(html_text)
    soup = BeautifulSoup(html_text, "html5lib")

    style_blocks = [(tag.string or tag.get_text() or "") for tag in soup.find_all("style")]
    css_errors: List[str] = []
    for sb in style_blocks:
        _, errs = StaticValidators.parse_css(sb)
        css_errors.extend(errs)

    inline_scripts = [
        (tag.string or tag.get_text() or "")
        for tag in soup.find_all("script")
        if not tag.get("src") and (tag.string or tag.get_text() or "").strip()
    ]
    script_srcs = [tag.get("src") for tag in soup.find_all("script") if tag.get("src")]
    stylesheet_hrefs = [
        tag.get("href")
        for tag in soup.find_all("link")
        if "stylesheet" in (tag.get("rel") or [])
    ]

    # Collect initial element IDs from HTML
    element_ids = [tag.get("id") for tag in soup.find_all(id=True)]
    data_js = data_js_path.read_text(encoding="utf-8") if (data_js_path and data_js_path.exists()) else ""
    combined_inline = "\n".join(inline_scripts)

    node_harness = f"""
const vm = require('vm');
const initialIds = {json.dumps(element_ids)};
const elementsById = new Map();

function makeEl(tag, id) {{
  const children = [];
  const listeners = {{}};
  let _innerHTML = '';
  let _textContent = '';
  const attrs = {{}};
  const classSet = new Set();
  const el = {{
    tagName: (tag || 'DIV').toUpperCase(),
    id: id || '',
    value: '',
    href: '',
    style: {{}},
    dataset: {{}},
    children,
    className: '',
    classList: {{
      add: (...c) => c.forEach(x => classSet.add(x)),
      remove: (...c) => c.forEach(x => classSet.delete(x)),
      contains: (c) => classSet.has(c),
      toggle: (c) => classSet.has(c) ? classSet.delete(c) : classSet.add(c),
    }},
    setAttribute: (k, v) => {{ attrs[k] = String(v); if (k === 'href') el.href = String(v); }},
    getAttribute: (k) => (k === 'href' ? el.href : attrs[k] ?? null),
    appendChild: (c) => {{ children.push(c); return c; }},
    replaceChildren: (...cs) => {{ children.length = 0; children.push(...cs); }},
    addEventListener: (ev, fn) => {{ (listeners[ev] = listeners[ev] || []).push(fn); }},
    dispatchEvent: (ev) => {{
      const list = listeners[ev.type] || [];
      for (const fn of list) fn(ev);
    }},
    querySelector: (sel) => {{
      if (sel.startsWith('#')) return elementsById.get(sel.slice(1)) || null;
      return null;
    }},
    querySelectorAll: () => [],
    focus: () => {{}},
    get innerHTML() {{ return _innerHTML; }},
    set innerHTML(v) {{ _innerHTML = String(v); }},
    get textContent() {{ return _textContent; }},
    set textContent(v) {{ _textContent = String(v); }},
    _attrs: attrs,
    _listeners: listeners,
    _classes: () => Array.from(classSet),
  }};
  if (id) elementsById.set(id, el);
  return el;
}}

for (const eid of initialIds) makeEl('div', eid);

const docListeners = {{}};
const document = {{
  documentElement: makeEl('html', ''),
  body: makeEl('body', ''),
  getElementById: (id) => elementsById.get(id) || null,
  querySelector: (sel) => {{
    if (sel.startsWith('#')) return elementsById.get(sel.slice(1)) || null;
    return null;
  }},
  querySelectorAll: () => [],
  createElement: (tag) => makeEl(tag, ''),
  addEventListener: (ev, fn) => {{ (docListeners[ev] = docListeners[ev] || []).push(fn); }},
}};

const window = {{
  document,
  location: {{ href: '' }},
  addEventListener: (ev, fn) => {{ (docListeners[ev] = docListeners[ev] || []).push(fn); }},
}};
window.window = window;

const ctx = vm.createContext({{
  window,
  document,
  console,
  setTimeout: () => 0,
  clearTimeout: () => {{}},
  setInterval: () => 0,
  clearInterval: () => {{}},
  fetch: async () => ({{ ok: false, json: async () => ({{}}), text: async () => '' }}),
  URL,
  Date,
  Math,
  JSON,
  encodeURIComponent,
  decodeURIComponent,
}});

const dataJs = {json.dumps(data_js)};
const inlineJs = {json.dumps(combined_inline)};

if (dataJs.trim()) {{
  vm.runInContext(dataJs, ctx, {{ filename: 'startpage-data.js' }});
}}
if (inlineJs.trim()) {{
  vm.runInContext(inlineJs, ctx, {{ filename: 'startpage-inline.js' }});
}}
for (const fn of (docListeners['DOMContentLoaded'] || [])) {{
  fn({{ type: 'DOMContentLoaded' }});
}}
for (const fn of (docListeners['load'] || [])) {{
  fn({{ type: 'load' }});
}}

function serializeEl(el) {{
  return {{
    tag: el.tagName,
    id: el.id,
    text: el.textContent,
    innerHTML: el.innerHTML,
    href: el.href || el._attrs.href || '',
    children: el.children.map(serializeEl),
  }};
}}

const outElements = {{}};
for (const [k, v] of elementsById.entries()) {{
  outElements[k] = serializeEl(v);
}}
console.log(JSON.stringify({{
  projectKData: window.PROJECT_K_DATA || null,
  elements: outElements,
}}));
"""
    proc = subprocess.run(
        ["node", "-e", node_harness],
        capture_output=True,
        text=True,
        timeout=15,
    )
    dom_result = {}
    if proc.returncode == 0 and proc.stdout.strip():
        dom_result = json.loads(proc.stdout)

    return {
        "html_errors": html_errors,
        "css_errors": css_errors,
        "script_srcs": script_srcs,
        "stylesheet_hrefs": stylesheet_hrefs,
        "inline_script_count": len(inline_scripts),
        "node_returncode": proc.returncode,
        "node_stderr": proc.stderr.strip(),
        "dom": dom_result,
    }


def collect_dom_text(node: Dict[str, Any]) -> str:
    parts = [node.get("text", ""), node.get("innerHTML", ""), node.get("href", "")]
    for ch in node.get("children", []):
        parts.append(collect_dom_text(ch))
    return "\n".join(p for p in parts if p)


def find_buttons_by_text(root: Gtk.Widget, substring: str) -> List[Gtk.Button]:
    found: List[Gtk.Button] = []
    for w in HeadlessGtkHelper.iter_widgets(root):
        if isinstance(w, Gtk.Button):
            lbl = w.get_label() or ""
            tip = w.get_tooltip_text() or ""
            if substring in lbl or substring in tip:
                found.append(w)
    return found


def find_widgets_by_type(root: Gtk.Widget, cls: type) -> List[Any]:
    return [w for w in HeadlessGtkHelper.iter_widgets(root) if isinstance(w, cls)]
