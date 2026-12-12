"""Solve Cloudflare Turnstile inside a nodriver tab.

The flow is the same one you'd do by hand: read the sitekey off the page, hand
the (url, sitekey) pair to a solver, then drop the returned token back into the
widget's hidden input and fire the callback the page registered. nodriver drives
a real Chrome, so the page state, cookies, and TLS all belong to the browser you
are already using. The solver only supplies the token.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import unquote

import httpx

PEAK_ENDPOINT = "https://api.peak.fo/solve"
USER_AGENT = "nodriver-turnstile/0.1.2 (+https://github.com/CircuitSavage/nodriver-turnstile)"


class TurnstileError(RuntimeError):
    """Raised when the sitekey can't be found or the solve fails."""


@dataclass
class SolveResult:
    token: str
    cost: float
    elapsed: float
    # True when a success callback ran with the token: a data-callback global,
    # or a turnstile.render() callback recorded by watch_turnstile().
    callback_ran: bool = False


# JS that looks for a Turnstile sitekey. Order: a turnstile.render() call
# recorded by watch_turnstile(), a data-sitekey attribute, an iframe the DOM
# can see, the widget iframe's entry in the resource timing list, then the
# managed-challenge options. turnstile.render() puts the iframe in a closed
# shadow root where selectors can't reach it, but Chrome still lists the
# frame's URL as a resource, and that URL holds the sitekey. Returns a bare
# sitekey or an iframe URL; sitekey_from_src() handles the URL.
_FIND_SITEKEY = r"""
(() => {
  const seen = window.__ntWidgets || [];
  for (let i = seen.length - 1; i >= 0; i--) {
    if (seen[i] && seen[i].sitekey) return String(seen[i].sitekey);
  }
  const el = document.querySelector('[data-sitekey]');
  if (el && el.getAttribute('data-sitekey')) return el.getAttribute('data-sitekey');
  const f = document.querySelector('iframe[src*="challenges.cloudflare.com"]');
  if (f && f.getAttribute('src')) return f.getAttribute('src');
  try {
    const entries = performance.getEntriesByType('resource');
    for (let k = entries.length - 1; k >= 0; k--) {
      const e = entries[k];
      if (e.initiatorType === 'iframe' &&
          e.name.indexOf('challenges.cloudflare.com') !== -1) return e.name;
    }
  } catch (err) {}
  if (window.turnstile && window.__cfChlOpt && window.__cfChlOpt.sitekey)
    return String(window.__cfChlOpt.sitekey);
  return null;
})()
"""

# Script for watch_turnstile(). Runs before the page's own scripts and wraps
# turnstile.render so the sitekey and the success callback of an explicitly
# rendered widget are kept on the page. Those widgets carry no data-sitekey
# and no data-callback attribute.
_WATCH_RENDER = r"""(function () {
  if (window.top !== window || window.__ntWatching) { return; }
  window.__ntWatching = true;
  window.__ntWidgets = [];
  var wrap = function (ts) {
    try {
      if (!ts || ts.__ntWrapped || typeof ts.render !== 'function') { return; }
      var render = ts.render;
      ts.render = function (container, params) {
        try {
          var p = params || {};
          window.__ntWidgets.push({ sitekey: p.sitekey, callback: p.callback });
        } catch (e) {}
        return render.apply(this, arguments);
      };
      ts.__ntWrapped = true;
    } catch (e) {}
  };
  // api.js refuses to start when "turnstile" is already a property of window,
  // so no setter trap. A script's load event fires before api.js runs the
  // site's onload callback, which is early enough to wrap render.
  var check = function () { try { wrap(window.turnstile); } catch (e) {} };
  document.addEventListener('load', check, true);
  document.addEventListener('readystatechange', check, true);
})();"""

# JS that installs the token: fills every cf-turnstile-response field, fires
# input/change so listeners react, then runs the success callback: the
# data-callback global, plus any callback passed to turnstile.render() that
# watch_turnstile() recorded. Returns "<fields filled>:<callbacks run>".
_INJECT = r"""
(token) => {
  let fields = 0, calls = 0;
  document.querySelectorAll(
    'input[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"]'
  ).forEach((i) => {
    i.value = token;
    i.dispatchEvent(new Event('input', { bubbles: true }));
    i.dispatchEvent(new Event('change', { bubbles: true }));
    fields++;
  });
  document.querySelectorAll('[name="g-recaptcha-response"]').forEach((i) => { i.value = token; });
  document.querySelectorAll('[data-callback]').forEach((el) => {
    try {
      const cb = el.getAttribute('data-callback');
      if (cb && typeof window[cb] === 'function') { window[cb](token); calls++; }
    } catch (e) {}
  });
  (window.__ntWidgets || []).forEach((w) => {
    if (w && typeof w.callback === 'function') {
      try { w.callback(token); calls++; } catch (e) {}
    }
  });
  return fields + ':' + calls;
}
"""

_SRC_QUERY_RE = re.compile(r"[?&]sitekey=([^&#]+)")
_SRC_PATH_RE = re.compile(r"/([0-9]x[0-9A-Za-z_-]{16,})(?=[/?#]|$)")


def sitekey_from_src(src: Optional[str]) -> Optional[str]:
    """Pull the sitekey out of a Turnstile iframe URL.

    Cloudflare puts it in the path today
    (``.../turnstile/f/av0/rch/abcde/0x4AAAAAAA.../auto/...``). Older widgets
    used a ``?sitekey=`` parameter. Both forms are read.
    """
    if not src or "challenges.cloudflare.com" not in src:
        return None
    match = _SRC_QUERY_RE.search(src)
    if match:
        return unquote(match.group(1))
    match = _SRC_PATH_RE.search(src)
    return match.group(1) if match else None


def _clean_sitekey(value) -> Optional[str]:
    """Accept a bare sitekey or an iframe URL that holds one."""
    if not value or not isinstance(value, str):
        return None
    value = value.strip()
    if "challenges.cloudflare.com" in value:
        return sitekey_from_src(value)
    return value or None


async def watch_turnstile(tab) -> None:
    """Record ``turnstile.render()`` calls on every page ``tab`` loads.

    Call it once on the tab, before the navigation that shows the widget.
    Sites that draw the widget from JavaScript pass the sitekey and the
    success callback as arguments, so neither shows up as an attribute. With
    the watch in place ``solve_turnstile`` reads the sitekey from the recorded
    call and runs the recorded callback with the token.

    The script is registered through the DevTools command
    ``Page.addScriptToEvaluateOnNewDocument`` and stays active for the life
    of the tab.
    """
    try:
        from nodriver import cdp
    except ImportError as exc:  # pragma: no cover - nodriver is the host library
        raise TurnstileError("watch_turnstile needs nodriver installed") from exc
    # Chrome ignores the script on a session where the Page domain is off.
    await tab.send(cdp.page.enable())
    await tab.send(cdp.page.add_script_to_evaluate_on_new_document(source=_WATCH_RENDER))


async def read_sitekey(tab, timeout: float = 15.0, poll: float = 0.5) -> str:
    """Wait for the widget to render and return its sitekey."""
    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        key = _clean_sitekey(await tab.evaluate(_FIND_SITEKEY, await_promise=False))
        if key:
            return key
        if asyncio.get_event_loop().time() >= deadline:
            raise TurnstileError(
                "no Turnstile sitekey on the page after "
                f"{timeout:.0f}s. Is the widget on this page?"
            )
        await asyncio.sleep(poll)


async def request_token(
    api_key: str,
    url: str,
    sitekey: str,
    proxy: Optional[str] = None,
    timeout: float = 120.0,
) -> SolveResult:
    """Ask Peak for a token. Pass a proxy to match the browser's exit IP, or
    leave it out to use Peak's proxyless pool."""
    task = "turnstiletask" if proxy else "turnstiletaskproxyless"
    body = {"task_type": task, "url": url, "sitekey": sitekey}
    if proxy:
        body["proxy"] = proxy

    loop = asyncio.get_event_loop()
    t0 = loop.time()
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(
            PEAK_ENDPOINT,
            headers={
                "X-API-Key": api_key,
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
            json=body,
        )
    elapsed = loop.time() - t0
    try:
        data = r.json()
    except ValueError:
        raise TurnstileError(f"solve failed: HTTP {r.status_code} {r.text[:200]}")
    if not data.get("success"):
        raise TurnstileError(f"solve failed: {data.get('error') or r.text[:200]}")
    return SolveResult(
        token=data["data"]["token"],
        cost=float(data.get("cost", 0.0)),
        elapsed=elapsed,
    )


def _parse_inject(value) -> tuple:
    """Turn the inject script's "<fields>:<callbacks>" answer into two ints."""
    try:
        fields, calls = str(value).split(":", 1)
        return int(fields), int(calls)
    except (ValueError, TypeError):
        return 0, 0


async def solve_turnstile(
    tab,
    api_key: str,
    proxy: Optional[str] = None,
    url: Optional[str] = None,
    timeout: float = 120.0,
    sitekey: Optional[str] = None,
    sitekey_timeout: float = 15.0,
) -> SolveResult:
    """End to end: read the sitekey off ``tab``, solve it, inject the token.

    ``tab`` is a nodriver tab/page. ``url`` defaults to the tab's current URL.
    ``sitekey`` skips the page lookup when you already know it.
    ``sitekey_timeout`` is how long to wait for the widget to show up.
    Returns the :class:`SolveResult`; the token is already in the page, and
    ``result.callback_ran`` says whether a success callback ran with it.
    """
    page_url = url or await tab.evaluate("location.href", await_promise=False)
    if not sitekey:
        sitekey = await read_sitekey(tab, timeout=sitekey_timeout)
    result = await request_token(api_key, str(page_url), sitekey, proxy, timeout)
    answer = await tab.evaluate(
        f"({_INJECT})({json.dumps(result.token)})", await_promise=False
    )
    fields, calls = _parse_inject(answer)
    if not fields and not calls:
        raise TurnstileError(
            "got a token but found nowhere to put it: the page has no "
            "cf-turnstile-response field and no callback to run. Call "
            "watch_turnstile(tab) before the page loads, or pass "
            "result.token to the page yourself."
        )
    result.callback_ran = calls > 0
    return result
