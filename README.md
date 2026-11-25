<div align="center">

# nodriver-turnstile

**Solve Cloudflare Turnstile inside a [nodriver](https://github.com/ultrafunkamsterdam/nodriver) browser.** Read the sitekey off the page, get a token, drop it into the widget. Three lines, and it works with the real Chrome nodriver already drives.

<p>
  <img src="https://img.shields.io/badge/python-3.9+-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/nodriver-async-00A67E?style=for-the-badge" alt="nodriver">
  <img src="https://img.shields.io/badge/license-MIT-007EC7?style=for-the-badge" alt="MIT License">
</p>

</div>

---

nodriver gets you past most bot checks on its own. It's a real Chrome with no CDP fingerprints. What it can't do is *answer* a Turnstile challenge, because that's a token the widget mints server-side, not something a browser flag turns off. This library fills that one gap: it hands the `(url, sitekey)` to a solver and puts the returned token back where the page expects it. Everything else (cookies, TLS, the session) stays in your nodriver browser.

## Install

```bash
pip install nodriver-turnstile
```

## Use it

```python
import asyncio, os
import nodriver as uc
from nodriver_turnstile import solve_turnstile

async def main():
    browser = await uc.start()
    tab = await browser.get("https://site-with-turnstile.example/login")

    result = await solve_turnstile(tab, os.environ["PEAK_API_KEY"])
    print(result.elapsed, result.cost)   # token is already in the page

    await (await tab.select("button[type=submit]")).click()

asyncio.run(main())
```

That's the whole thing. `solve_turnstile` finds the sitekey (explicit-render div, implicit div, or the managed iframe), requests a token, fills every `cf-turnstile-response` field, and fires the widget's callback if the page registered one.

## Matching the exit IP

Turnstile scores the IP that submits the token. If your nodriver browser runs behind a proxy, give the solver the same one so the token and the request line up:

```python
result = await solve_turnstile(tab, api_key, proxy="http://user:pass@host:port")
```

Leave `proxy` off and the token is minted from a clean pool instead. That's fine for a lot of sites; test it against yours.

## Lower-level pieces

You don't have to hand it the tab. Pull the sitekey and token yourself when you want control over injection:

```python
from nodriver_turnstile import read_sitekey, request_token

sitekey = await read_sitekey(tab)
res = await request_token(api_key, url="https://target.example/", sitekey=sitekey)
await tab.evaluate(f'document.querySelector("[name=cf-turnstile-response]").value = {res.token!r}')
```

## Getting a key

`solve_turnstile` needs an API key for the solver it calls: [Peak](https://peak.fo/?utm_source=github&utm_medium=readme&utm_campaign=packages&utm_content=nodriver-turnstile). You pay only for the solves that land, and the free tier (1,000 solves, no card) is enough to wire this up and test it end to end. Peak also solves the Cloudflare 5-second challenge (`task_type: "cloudflare5stask"`); this package covers Turnstile.

<div align="center">

<a href="https://peak.fo/?utm_source=github&utm_medium=readme&utm_campaign=packages&utm_content=nodriver-turnstile"><img src="https://img.shields.io/badge/Get_a_key-Peak-FF6B35?style=for-the-badge" alt="Peak"></a>
<br>
<sub><strong>$0.90 per 1,000 Turnstile solves</strong>, down to $0.35 at volume · pay only on success · 1,000 free solves · <a href="https://peak.fo/?utm_source=github&utm_medium=readme&utm_campaign=packages&utm_content=nodriver-turnstile#pricing">peak.fo</a></sub>

</div>

## Troubleshooting

The failures people report with this package come down to a short list. Each one has a longer write-up on the Peak blog.

- **`TurnstileError: no Turnstile sitekey on the page after 15s`.** `read_sitekey` polls the DOM for 15 seconds and gives up. The widget had not rendered yet, or the site loads it from a script the selectors never see. Navigate first, wait for `.cf-turnstile` or the `challenges.cloudflare.com` iframe, then call `solve_turnstile`. If the sitekey lives somewhere odd, read it by hand and call `request_token` with it. [How to find a Cloudflare Turnstile sitekey](https://blog.peak.fo/how-to-find-a-cloudflare-turnstile-sitekey/) covers the DevTools route and the places sites hide it (also on [Hashnode](https://peakfo.hashnode.dev/how-to-find-a-cloudflare-turnstile-sitekey)).
- **`TurnstileError: got a token but found nowhere to put it`.** The solve worked. The page has no `cf-turnstile-response` input and no `data-callback`, which happens on widgets rendered through the JS API with a callback closure. Use `request_token` and hand the token to the page's own handler with `tab.evaluate`.
- **`cf-turnstile-response` is empty when your own code reads it.** You read the field before the solve returned, or the page re-rendered the widget after injection and wiped the hidden input. Await `solve_turnstile`, then click submit in the same step. [cf-turnstile-response is empty](https://blog.peak.fo/cf-turnstile-response-empty/) lists the causes in order, and [the cf-turnstile-response token explained](https://blog.peak.fo/the-cf-turnstile-response-token-explained/) covers what the server does with the token once it arrives.
- **The page still answers 403 after the token lands.** That is a different wall. A Turnstile token satisfies a widget on a form. A 403 interstitial wants a `cf_clearance` cookie from the 5-second challenge, which is Peak's `cloudflare5stask`, not this package. [Turnstile token vs cookie](https://blog.peak.fo/cloudflare-turnstile-token-vs-cookie/) explains which one you need, [Cloudflare Turnstile 403](https://blog.peak.fo/cloudflare-turnstile-403-scraper-fix/) walks through the fix, and [the Cloudflare 5-second challenge explained](https://blog.peak.fo/the-cloudflare-5-second-challenge-explained/) covers the cookie side.
- **The widget shows an error code** such as 110200, 300030 or 600010. [Cloudflare Turnstile error codes](https://blog.peak.fo/cloudflare-turnstile-error-codes/) groups them by what failed, from a domain missing on the sitekey's allowlist to a challenge run that died inside the iframe.

For the bigger picture, including why the `proxy` you pass to Peak should match the browser's egress IP, read [How to solve Cloudflare Turnstile in 2026](https://blog.peak.fo/how-to-solve-cloudflare-turnstile-in-2026-dev-guide/).

## Related

Same pattern for other stacks: [pydoll-turnstile](https://github.com/CircuitSavage/pydoll-turnstile) · [drissionpage-turnstile](https://github.com/CircuitSavage/drissionpage-turnstile) · [patchright-turnstile](https://github.com/CircuitSavage/patchright-turnstile) · [playwright-turnstile](https://github.com/CircuitSavage/playwright-turnstile) · [camoufox-turnstile](https://github.com/CircuitSavage/camoufox-turnstile) · [selenium-turnstile](https://github.com/CircuitSavage/selenium-turnstile) · [botasaurus-turnstile](https://github.com/CircuitSavage/botasaurus-turnstile) · [scrapling-turnstile](https://github.com/CircuitSavage/scrapling-turnstile) · [crawlee-turnstile](https://github.com/CircuitSavage/crawlee-turnstile) · [puppeteer-extra-plugin-turnstile](https://github.com/CircuitSavage/puppeteer-extra-plugin-turnstile) · [browser-use-turnstile](https://github.com/CircuitSavage/browser-use-turnstile) · [scrapy-turnstile](https://github.com/CircuitSavage/scrapy-turnstile) · [turnstile-curl](https://github.com/CircuitSavage/turnstile-curl) · [cloudscraper-turnstile](https://github.com/CircuitSavage/cloudscraper-turnstile) · [crawl4ai-turnstile](https://github.com/CircuitSavage/crawl4ai-turnstile). Full list in [awesome-turnstile-solvers](https://github.com/CircuitSavage/awesome-turnstile-solvers).

If you want to know what the widget does before it hands out a token, [cloudflare-turnstile-reversed](https://github.com/CircuitSavage/cloudflare-turnstile-reversed) documents the challenge flow, the widget parameters and the fingerprinting it runs.

## Notes

Use this on sites and accounts you're allowed to automate. Respect each target's Terms of Service and `robots.txt`. This is tooling for legitimate automation, testing, and public-data scraping; nothing here helps with credential stuffing or abuse. Not affiliated with Cloudflare.

## License

MIT
