"""Unit tests that stub out the browser and the network.

Run with: pytest -q
"""

import asyncio
import sys
import types

import pytest

from nodriver_turnstile import (
    TurnstileError,
    sitekey_from_src,
    solve_turnstile,
    watch_turnstile,
)
from nodriver_turnstile import solver

DEMO_SRC = (
    "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile"
    "/f/av0/rch/mie5l/0x4AAAAAAGSWI6OU6d73zgSI/auto/fbE/new/normal?lang=auto"
)


class FakeTab:
    """Just enough of a nodriver tab for the solver."""

    def __init__(self, sitekey=None, inject="1:0"):
        self.url = "https://protected.example/login"
        self._sitekey = sitekey
        self._inject = inject
        self.injected_js = None
        self.sent = []

    async def evaluate(self, js, await_promise=False):
        if js == "location.href":
            return self.url
        if js is solver._FIND_SITEKEY:
            return self._sitekey
        if js.startswith("(" + solver._INJECT):
            self.injected_js = js
            return self._inject
        raise AssertionError("unexpected script: " + js[:60])

    async def send(self, command):
        self.sent.append(command)


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def fake_solver(monkeypatch, seen=None):
    async def fake_request_token(api_key, url, sitekey, proxy=None, timeout=120.0):
        if seen is not None:
            seen.update(url=url, sitekey=sitekey, proxy=proxy)
        return solver.SolveResult(token="SOLVED-TOKEN", cost=0.0009, elapsed=0.8)

    monkeypatch.setattr(solver, "request_token", fake_request_token)


def test_solves_and_injects(monkeypatch):
    seen = {}
    fake_solver(monkeypatch, seen)
    tab = FakeTab(sitekey="0x4AAAAAAABkMYinukE8nzKd")
    result = run(solve_turnstile(tab, api_key="pk_test"))
    assert result.token == "SOLVED-TOKEN"
    assert seen["sitekey"] == "0x4AAAAAAABkMYinukE8nzKd"
    assert seen["url"] == "https://protected.example/login"
    assert '"SOLVED-TOKEN"' in tab.injected_js
    assert result.callback_ran is False


def test_sitekey_read_from_iframe_url(monkeypatch):
    seen = {}
    fake_solver(monkeypatch, seen)
    tab = FakeTab(sitekey=DEMO_SRC)
    run(solve_turnstile(tab, api_key="pk_test"))
    assert seen["sitekey"] == "0x4AAAAAAGSWI6OU6d73zgSI"


def test_callback_ran_is_reported(monkeypatch):
    fake_solver(monkeypatch)
    tab = FakeTab(sitekey="0xSITEKEY", inject="1:1")
    assert run(solve_turnstile(tab, api_key="pk_test")).callback_ran is True


def test_callback_alone_is_enough(monkeypatch):
    fake_solver(monkeypatch)
    tab = FakeTab(sitekey="0xSITEKEY", inject="0:1")
    assert run(solve_turnstile(tab, api_key="pk_test")).callback_ran is True


def test_raises_when_nowhere_to_put_token(monkeypatch):
    fake_solver(monkeypatch)
    tab = FakeTab(sitekey="0xSITEKEY", inject="0:0")
    with pytest.raises(TurnstileError, match="watch_turnstile"):
        run(solve_turnstile(tab, api_key="pk_test"))


def test_explicit_sitekey_skips_the_lookup(monkeypatch):
    seen = {}
    fake_solver(monkeypatch, seen)
    tab = FakeTab(sitekey=None)
    run(solve_turnstile(tab, api_key="pk_test", sitekey="0xGIVEN"))
    assert seen["sitekey"] == "0xGIVEN"


def test_read_sitekey_times_out():
    tab = FakeTab(sitekey=None)
    with pytest.raises(TurnstileError):
        run(solver.read_sitekey(tab, timeout=0.2, poll=0.05))


def test_read_sitekey_waits_for_a_late_widget():
    tab = FakeTab(sitekey=None)
    calls = {"n": 0}

    async def late(js, await_promise=False):
        calls["n"] += 1
        return DEMO_SRC if calls["n"] >= 3 else None

    tab.evaluate = late
    key = run(solver.read_sitekey(tab, timeout=2, poll=0.01))
    assert key == "0x4AAAAAAGSWI6OU6d73zgSI"
    assert calls["n"] == 3


def test_read_sitekey_ignores_non_string_results():
    # nodriver hands objects back as lists of pairs; those are not a sitekey.
    tab = FakeTab(sitekey=[["a", {"type": "number", "value": 1}]])
    with pytest.raises(TurnstileError):
        run(solver.read_sitekey(tab, timeout=0.1, poll=0.05))


@pytest.mark.parametrize(
    "src, expected",
    [
        (DEMO_SRC, "0x4AAAAAAGSWI6OU6d73zgSI"),
        (
            "https://challenges.cloudflare.com/turnstile/if/ov2/av0/rcv/x/0x4AAAAAAABkMYinukE8nzKd",
            "0x4AAAAAAABkMYinukE8nzKd",
        ),
        (
            "https://challenges.cloudflare.com/cdn-cgi/x?sitekey=1x00000000000000000000AA&theme=dark",
            "1x00000000000000000000AA",
        ),
        ("https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit", None),
        ("https://example.com/0x4AAAAAAGSWI6OU6d73zgSI/", None),
        ("", None),
        (None, None),
    ],
)
def test_sitekey_from_src(src, expected):
    assert sitekey_from_src(src) == expected


def test_watch_script_has_no_window_property_trap():
    # api.js refuses to load when "turnstile" is already a property of window.
    assert "defineProperty" not in solver._WATCH_RENDER
    assert "__ntWidgets" in solver._WATCH_RENDER
    assert "__ntWidgets" in solver._FIND_SITEKEY
    assert "__ntWidgets" in solver._INJECT


def test_watch_turnstile_enables_page_then_registers(monkeypatch):
    page = types.SimpleNamespace(
        enable=lambda: ("enable",),
        add_script_to_evaluate_on_new_document=lambda source: ("add", source),
    )
    fake_nodriver = types.ModuleType("nodriver")
    fake_nodriver.cdp = types.SimpleNamespace(page=page)
    monkeypatch.setitem(sys.modules, "nodriver", fake_nodriver)

    tab = FakeTab()
    run(watch_turnstile(tab))
    assert tab.sent == [("enable",), ("add", solver._WATCH_RENDER)]


class FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


def fake_http(monkeypatch, payload, sent):
    class FakeAsyncClient:
        def __init__(self, timeout=120.0):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            sent.update(url=url, headers=headers, json=json)
            return FakeResponse(payload)

    monkeypatch.setattr(solver.httpx, "AsyncClient", FakeAsyncClient)


def test_request_token_raises_on_failure(monkeypatch):
    fake_http(monkeypatch, {"success": False, "error": "bad sitekey"}, {})
    with pytest.raises(TurnstileError, match="bad sitekey"):
        run(solver.request_token("pk_test", "https://x.example/", "0xSITEKEY"))


def test_request_token_uses_proxyless_task_without_proxy(monkeypatch):
    sent = {}
    fake_http(monkeypatch, {"success": True, "data": {"token": "T"}, "cost": 0.0009}, sent)
    res = run(solver.request_token("pk_test", "https://x.example/", "0xSITEKEY"))
    assert res.token == "T"
    assert sent["json"] == {
        "task_type": "turnstiletaskproxyless",
        "url": "https://x.example/",
        "sitekey": "0xSITEKEY",
    }
    assert sent["headers"]["X-API-Key"] == "pk_test"
    assert "nodriver-turnstile/" in sent["headers"]["User-Agent"]


def test_request_token_uses_proxied_task_with_proxy(monkeypatch):
    sent = {}
    fake_http(monkeypatch, {"success": True, "data": {"token": "T"}}, sent)
    run(solver.request_token("pk_test", "https://x.example/", "0xK", proxy="http://u:p@h:1"))
    assert sent["json"]["task_type"] == "turnstiletask"
    assert sent["json"]["proxy"] == "http://u:p@h:1"


def test_user_agent_matches_version():
    import nodriver_turnstile

    assert f"nodriver-turnstile/{nodriver_turnstile.__version__} " in solver.USER_AGENT
