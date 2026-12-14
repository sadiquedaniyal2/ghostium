"""Smart select: operate any dropdown like a person, then verify the result.

Handles native ``<select>``, ARIA comboboxes/listboxes (MUI, Ant Design,
Headless UI, Radix, react-select...), options rendered in portals at
``<body>`` level, open shadow roots, searchable/async autocompletes, and
virtualized lists where only visible rows exist in the DOM.

Playwright's ``select_option`` only supports native ``<select>`` and sets the
value via script; here every step is real pointer/keyboard input.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..human.actions import Human


class SelectError(RuntimeError):
    pass


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def match_index(labels: list[str], wanted: str, *, exact: bool = False) -> int:
    """Best match: exact > prefix > substring (case/space-insensitive). -1 if none."""
    w = _norm(wanted)
    normed = [_norm(x) for x in labels]
    for i, n in enumerate(normed):
        if n == w:
            return i
    if exact:
        return -1
    for i, n in enumerate(normed):
        if n.startswith(w):
            return i
    for i, n in enumerate(normed):
        if w in n:
            return i
    return -1


def typeahead_prefix(labels: list[str], index: int, *, min_len: int = 2) -> str:
    """Shortest prefix (>= min_len chars) that uniquely identifies ``labels[index]``."""
    target = labels[index]
    others = [_norm(x) for i, x in enumerate(labels) if i != index]
    for n in range(min_len, len(target) + 1):
        p = _norm(target[:n])
        if not any(o.startswith(p) for o in others):
            return target[:n]
    return target


# --------------------------------------------------------------- page scripts
_NATIVE_INFO = """el => {
  if (el.tagName !== 'SELECT') return null;
  return {
    multiple: el.multiple,
    selectedIndex: el.selectedIndex,
    options: [...el.options].map(o => ({text: (o.label || o.text).trim(), disabled: o.disabled || (o.parentElement && o.parentElement.disabled) || false})),
  };
}"""

# Runs with the trigger element as `el`. Finds visible options anywhere
# (portals, open shadow roots), preferring listboxes the trigger points to.
_FIND = r"""(el, args) => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const want = norm(args.want);
  const ROLE_SEL = '[role=option],[role=menuitem],[role=menuitemradio],[role=menuitemcheckbox],[role=treeitem]';
  const all = [];
  const walk = root => { for (const n of root.querySelectorAll('*')) { all.push(n); if (n.shadowRoot) walk(n.shadowRoot); } };
  walk(document);
  const visible = n => {
    const r = n.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(n);
    return s.display !== 'none' && s.visibility !== 'hidden' && parseFloat(s.opacity || '1') > 0.05;
  };
  const scrollParent = n => {
    for (let p = n.parentElement; p && p !== document.body; p = p.parentElement) {
      const s = getComputedStyle(p);
      if (/(auto|scroll)/.test(s.overflowY) && p.scrollHeight > p.clientHeight + 2) return p;
    }
    return null;
  };
  // listboxes referenced by the trigger (or its descendants)
  const ids = new Set();
  for (const n of [el, ...el.querySelectorAll('*')]) {
    for (const a of ['aria-controls', 'aria-owns']) (n.getAttribute(a) || '').split(/\s+/).filter(Boolean).forEach(i => ids.add(i));
  }
  const owned = [...ids].map(i => document.getElementById(i)).filter(Boolean);
  let options = [];
  for (const root of owned) options.push(...root.querySelectorAll(ROLE_SEL));
  if (!options.length) options = all.filter(n => n.matches(ROLE_SEL));
  // Menus are often rendered *inside* the trigger (react-select). Only nodes that
  // already existed before we opened it (the displayed value, the arrow) are excluded.
  const pre = window.__ghostiumPre;
  const fresh = n => !(el.contains(n) && pre && pre.has(n));
  options = options.filter(n => fresh(n) && visible(n));
  let usedFallback = false;
  if (!options.length) {
    // no ARIA: visible leaf-ish elements that appeared on opening (or live outside the trigger) and match
    usedFallback = true;
    options = all.filter(n => n !== el && fresh(n) && (pre || !el.contains(n)) && visible(n) && n.children.length <= 2 && norm(n.textContent) && norm(n.textContent).length < 200)
                 .filter(n => norm(n.textContent).includes(want));
  }
  const labels = options.map(n => norm(n.getAttribute('aria-label') || n.textContent));
  let idx = labels.indexOf(want);
  if (idx < 0 && !args.exact) idx = labels.findIndex(l => l.startsWith(want));
  if (idx < 0 && !args.exact) idx = labels.findIndex(l => l.includes(want));
  if (usedFallback && idx >= 0) {  // choose the deepest matching element
    const matching = options.filter((n, i) => labels[i] === labels[idx]);
    const best = matching.reduce((a, b) => (a.contains(b) ? b : a));
    idx = options.indexOf(best);
  }
  const container = owned.find(o => o.scrollHeight > o.clientHeight + 2) || (options[0] && scrollParent(options[0])) || owned[0] || null;
  const rectOf = n => { const r = n.getBoundingClientRect(); return {x: r.x, y: r.y, width: r.width, height: r.height}; };
  let found = null;
  if (idx >= 0) {
    const n = options[idx];
    const r = n.getBoundingClientRect();
    let inView = r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth;
    const sp = scrollParent(n);
    if (sp) { const c = sp.getBoundingClientRect(); inView = inView && r.top >= c.top - 1 && r.bottom <= c.bottom + 1; }
    found = {rect: rectOf(n), inView, text: (n.textContent || '').trim(), offset: sp ? r.top - sp.getBoundingClientRect().top - sp.clientHeight / 2 : 0};
  }
  return {
    found,
    optionCount: options.length,
    container: container ? {rect: rectOf(container), scrollTop: container.scrollTop, scrollHeight: container.scrollHeight, clientHeight: container.clientHeight} : null,
    // read-only / inputmode=none inputs (non-searchable react-select) take no typing: click + scroll only
    editable: [el, ...el.querySelectorAll('input:not([type=hidden]),textarea,[contenteditable=""],[contenteditable=true]')]
      .some(n => n.matches('input:not([type=hidden]),textarea,[contenteditable=""],[contenteditable=true]') && !n.readOnly && !n.disabled
                 && n.getAttribute('inputmode') !== 'none' && n.getAttribute('aria-readonly') !== 'true'),
  };
}"""

_MARK_PRE = "el => { window.__ghostiumPre = new WeakSet([el, ...el.querySelectorAll('*')]); }"

# Wheel scrolling is animated (~150 ms per notch in Chrome): read the list only once it
# stops moving, or every reading lands mid-animation and the next scroll overshoots.
# Runs in the isolated world, so the page cannot see this listener.
_SETTLE = r"""el => new Promise(res => {
  let t, quiet = 0;
  const done = () => { removeEventListener('scroll', on, true); clearInterval(t); res(); };
  const on = () => { quiet = 0; };
  addEventListener('scroll', on, true);
  t = setInterval(() => { if (++quiet >= 3) done(); }, 50);
  setTimeout(done, 1500);
})"""

_VERIFY = r"""(el, want) => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const w = norm(want);
  // the trigger's own text, without an (inline) menu that may still be open
  const c = el.cloneNode(true);
  c.querySelectorAll('[role=listbox],[role=menu],[role=option]').forEach(n => n.remove());
  const texts = [c.textContent, el.value, ...[...el.querySelectorAll('input')].map(i => i.value)];
  const own = el.getAttribute('aria-activedescendant');
  return texts.some(t => norm(t).includes(w)) || (own && norm((document.getElementById(own) || {}).textContent).includes(w));
}"""


# --------------------------------------------------------------------- native
async def _select_native(human: Human, locator, info: dict, option: str, exact: bool, allow_js_fallback: bool) -> str:
    labels = [o["text"] for o in info["options"]]
    idx = match_index(labels, option, exact=exact)
    if idx < 0:
        raise SelectError(f"option {option!r} not found in <select> ({len(labels)} options)")
    if info["options"][idx]["disabled"]:
        raise SelectError(f"option {labels[idx]!r} is disabled")
    if info["selectedIndex"] == idx:
        return labels[idx]

    enabled = [i for i, o in enumerate(info["options"]) if not o["disabled"]]
    cur = info["selectedIndex"] if info["selectedIndex"] in enabled else (enabled[0] if enabled else 0)
    steps = enabled.index(idx) - (enabled.index(cur) if cur in enabled else 0)

    await human.click(locator)  # opens the real popup
    await human.pause(0.2, 0.5)
    if abs(steps) <= 8:
        key = "ArrowDown" if steps > 0 else "ArrowUp"
        for _ in range(abs(steps)):
            await human.press(key)
            await asyncio.sleep(human.rng.uniform(0.05, 0.16))
    else:  # long list: type-ahead like a person would
        prefix = typeahead_prefix(labels, idx)
        await human.type(None, prefix)
    await human.pause(0.1, 0.3)
    await human.press("Enter")
    await asyncio.sleep(0.15)

    if await locator.evaluate("el => el.selectedIndex") == idx:
        return labels[idx]
    # retry on the closed (focused) select with arrow keys from the new position
    now = await locator.evaluate("el => el.selectedIndex")
    if now in enabled:
        delta = enabled.index(idx) - enabled.index(now)
        for _ in range(abs(delta)):
            await human.press("ArrowDown" if delta > 0 else "ArrowUp")
            await asyncio.sleep(human.rng.uniform(0.05, 0.14))
    if await locator.evaluate("el => el.selectedIndex") == idx:
        return labels[idx]
    if allow_js_fallback:
        await locator.select_option(index=idx)
        return labels[idx]
    raise SelectError(f"could not select {labels[idx]!r} with real input")


# ------------------------------------------------------------------- keyboard
# Text of the option the widget itself reports as highlighted (aria-activedescendant
# on the trigger, a descendant, or the focused element), or null if it reports none.
_ACTIVE = r"""el => {
  const holders = [document.activeElement, el, ...el.querySelectorAll('[aria-activedescendant]')];
  for (const h of holders) {
    const id = h && h.getAttribute && h.getAttribute('aria-activedescendant');
    if (id) { const n = document.getElementById(id); if (n) return (n.getAttribute('aria-label') || n.textContent || '').trim(); }
  }
  const sel = document.querySelector('[role=option][aria-selected=true]:focus, [role=option]:focus');
  return sel ? sel.textContent.trim() : null;
}"""


async def _keyboard_pick(human: Human, locator, option: str, exact: bool, max_steps: int = 400) -> str | None:
    """Arrow through the list reading the widget's own highlight; Enter only on the exact option."""
    state = await locator.evaluate(_FIND, {"want": option, "exact": exact})
    if state["optionCount"] == 0:
        await human.click(locator)
        await asyncio.sleep(0.3)
    if await locator.evaluate(_ACTIVE) is None:
        await human.press("ArrowDown")  # many widgets highlight the first option on the first arrow
        await asyncio.sleep(0.1)
    labels: list[str] = []
    key = "ArrowDown"
    for _ in range(max_steps):
        cur = await locator.evaluate(_ACTIVE)
        if cur is None:
            return None  # widget does not expose a highlight: cannot do this safely
        if _norm(cur) == _norm(option) or (not exact and labels and match_index([cur], option) == 0
                                           and match_index(labels + [cur], option) == len(labels)):
            await human.pause(0.1, 0.25)
            await human.press("Enter")
            await asyncio.sleep(0.25)
            if await locator.evaluate(_VERIFY, cur):
                return cur
            return None
        if labels and _norm(cur) == _norm(labels[-1]):
            if key == "ArrowUp":
                return None  # both ends reached
            key = "ArrowUp"  # bottom reached (no wrap): go back up
        elif labels and _norm(cur) == _norm(labels[0]) and len(labels) > 1:
            return None  # wrapped around: option is not in the list
        labels.append(cur)
        await human.press(key)
        await asyncio.sleep(human.rng.uniform(0.03, 0.07))  # key-repeat pace
    return None


# --------------------------------------------------------------------- custom
async def _select_custom(human: Human, locator, option: str, exact: bool, timeout: float, max_scrolls: int,
                         strategy: str = "auto") -> str:
    loop = asyncio.get_running_loop()
    if strategy == "keyboard":
        await locator.evaluate(_MARK_PRE)
        if picked := await _keyboard_pick(human, locator, option, exact):
            return picked
        raise SelectError(f"could not select {option!r} with the keyboard (no highlighted option exposed?)")
    await locator.evaluate(_MARK_PRE)
    await human.click(locator)
    deadline = loop.time() + timeout
    hard_deadline = loop.time() + timeout * 6
    typed = exhausted = waited_empty = False
    scrolls = stalls = 0
    last_scroll_top = None
    direction = 1

    while loop.time() < deadline:
        await asyncio.sleep(0.15)
        state = await locator.evaluate(_FIND, {"want": option, "exact": exact})
        found = state["found"]

        if found and not found["inView"] and state["container"]:
            await human.scroll_at(state["container"]["rect"], found["offset"])
            await locator.evaluate(_SETTLE)
            await human.pause(0.15, 0.3)
            continue
        if found:
            await human.pause(0.12, 0.35)  # reading time
            await human.click_box(found["rect"])
            await asyncio.sleep(0.25)
            if await locator.evaluate(_VERIFY, option) or await locator.evaluate(_VERIFY, found["text"]):
                return found["text"]
            break  # click did not take: fall back to the keyboard

        # Prefer looking + scrolling; typing filters are unreliable (fuzzy matches, wrong
        # first hit). Type only when the list is empty (async search) or fully scrolled.
        container = state["container"]
        if container and scrolls < max_scrolls and not exhausted:
            # virtualized or long list: scroll through it (reverse once at the end). The end is
            # read from geometry; "did not move" alone can just mean the smooth scroll has not
            # started yet, so it only counts as the end after a few tries.
            top = container["scrollTop"]
            stalled = last_scroll_top is not None and abs(top - last_scroll_top) < 1
            stalls = stalls + 1 if stalled else 0
            at_end = (top + container["clientHeight"] >= container["scrollHeight"] - 2) if direction == 1 else top <= 1
            if (at_end and last_scroll_top is not None) or stalls >= 3:
                if direction == -1:
                    exhausted = True
                    continue
                direction, stalls = -1, 0
            if last_scroll_top is not None and not stalled:
                # a long list scrolled at human pace can outlast the timeout; while it keeps
                # moving that is progress, not a failure (hard cap: 6x the timeout)
                deadline = min(max(deadline, loop.time() + 3.0), hard_deadline)
            last_scroll_top = top
            await human.scroll_at(container["rect"], direction * container["clientHeight"] * human.rng.uniform(0.6, 0.9))
            await locator.evaluate(_SETTLE)
            scrolls += 1
            continue

        if state["optionCount"] == 0 and not waited_empty and loop.time() + 1 < deadline:
            waited_empty = True  # popup still opening / results still loading
            await asyncio.sleep(0.6)
            continue

        if state["editable"] and not typed:
            # searchable/async combobox: type to filter, then click the exact match (never blind Enter)
            await human.type(None, option)
            typed = True
            exhausted, last_scroll_top, direction, scrolls, stalls = False, None, 1, 0, 0
            await human.pause(0.5, 1.0)
            continue

        if state["optionCount"] == 0 and loop.time() + 1 < deadline:
            continue
        break

    if strategy != "click" and (picked := await _keyboard_pick(human, locator, option, exact)):
        return picked
    raise SelectError(f"option {option!r} not found in dropdown")


# ----------------------------------------------------------------------- entry
async def smart_select(
    human: Human,
    locator,
    option: str,
    *,
    exact: bool = False,
    timeout: float = 10.0,
    max_scrolls: int = 60,
    allow_js_fallback: bool = False,
    strategy: str = "auto",
) -> str:
    """Select ``option`` in the dropdown at ``locator``. Returns the chosen label.

    ``strategy`` (custom dropdowns): "auto" scrolls and clicks the option, then falls
    back to arrow keys; "click" never uses the keyboard; "keyboard" arrows through the
    list reading the widget's own highlighted option and presses Enter on the exact one.
    """
    if strategy not in ("auto", "click", "keyboard"):
        raise ValueError("strategy must be 'auto', 'click' or 'keyboard'")
    await locator.wait_for(state="visible", timeout=timeout * 1000)
    info = await locator.evaluate(_NATIVE_INFO)
    if info is not None:
        return await _select_native(human, locator, info, option, exact, allow_js_fallback)
    return await _select_custom(human, locator, option, exact, timeout, max_scrolls, strategy)
