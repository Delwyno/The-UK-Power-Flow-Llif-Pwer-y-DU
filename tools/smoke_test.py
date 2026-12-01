#!/usr/bin/env python3
"""Smoke test: open the map in a headless browser and check nothing is broken.

It serves the repository locally, opens index.html on a desktop and a phone screen, in English and Welsh, and checks:
  * no JavaScript errors
  * the map draws its sites, regions and hydrogen markers
  * the first-screen headline appears
  * every tab (and every Future and Curtailment sub-tab) opens without an error
  * tapping a site and a hydrogen marker opens its panel
  * "How this map works" opens
Screenshots of anything that fails go in --out.

  python3 tools/smoke_test.py [--out DIR] [--offline --d3 PATH]

--offline blocks every outside address (live feeds, fonts, the d3 library), so the test runs with no network; the map then
shows its built-in snapshot. --d3 PATH serves d3 from a local file, online or offline. The GitHub workflow runs it online.
Exit status 1 if anything failed.
"""
import argparse
import functools
import http.server
import socketserver
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def serve():
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(ROOT)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/index.html"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="smoke-test")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--d3")
    a = ap.parse_args()
    from playwright.sync_api import sync_playwright
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    srv, url = serve()
    fails = []

    def check(name, ok, page=None, detail=""):
        print(("PASS " if ok else "FAIL ") + name + (f": {detail}" if detail and not ok else ""))
        if not ok:
            fails.append(name)
            if page is not None:
                page.screenshot(path=str(out / (name.replace(" ", "_").replace("/", "-")[:80] + ".png")))

    d3 = Path(a.d3).read_text() if a.d3 else None
    with sync_playwright() as p:
        b = p.chromium.launch()
        for label, vp, lang in [("desktop en", {"width": 1440, "height": 900}, "en"), ("phone cy", {"width": 390, "height": 800}, "cy")]:
            ctx = b.new_context(viewport=vp)
            ctx.add_init_script(f"try{{localStorage.setItem('lang','{lang}')}}catch(e){{}}")
            pg = ctx.new_page()
            errs = []
            pg.on("pageerror", lambda e: errs.append(str(e)[:300]))
            if a.offline:
                pg.route(lambda u: not u.startswith("http://127.0.0.1"), lambda r: r.abort())
            if d3:   # a local copy of d3, for machines that can't reach its CDN
                pg.route("**/d3.min.js", lambda r: r.fulfill(body=d3, content_type="application/javascript"))
            pg.goto(url, wait_until="load")
            pg.wait_for_timeout(4000)
            pg.evaluate("[...document.querySelectorAll('button')].filter(b=>/^(Got it|Iawn)$/.test(b.innerText.trim())).forEach(b=>b.click())")
            n = pg.evaluate("document.querySelectorAll('g.mk').length")
            check(f"{label}: sites drawn", n > 50, pg, f"{n} markers")
            check(f"{label}: hydrogen markers", pg.evaluate("document.querySelectorAll('g.h2s').length") > 5, pg)
            check(f"{label}: headline", pg.evaluate("!!document.querySelector('.headline')"), pg)
            tabs = pg.evaluate("[...document.querySelectorAll('.tabs [data-tab]')].map(b=>b.dataset.tab)")
            for t in tabs:
                before = len(errs)
                pg.evaluate(f"document.querySelector('.tabs [data-tab={t}]').click()"); pg.wait_for_timeout(900)
                subs = pg.evaluate("[...document.querySelectorAll('#panel .seg [data-fut],#panel .seg [data-cu]')].map(b=>b.dataset.fut?'fut:'+b.dataset.fut:'cu:'+b.dataset.cu)")
                for sub in subs:
                    k, v = sub.split(":")
                    pg.evaluate(f"(document.querySelector('#panel .seg [data-{k}={v}]')||{{click(){{}}}}).click()"); pg.wait_for_timeout(700)
                check(f"{label}: tab {t}" + (f" ({len(subs)} sub-tabs)" if subs else ""), len(errs) == before and pg.evaluate("document.getElementById('panel').innerText.length") > 40, pg, "; ".join(errs[before:]))
            pg.evaluate("document.querySelector('.tabs [data-tab=map]').click()"); pg.wait_for_timeout(500)
            pg.evaluate("(()=>{const g=document.querySelector('g.mk:not(.compact)'); g&&g.dispatchEvent(new MouseEvent('click',{bubbles:true}));})()"); pg.wait_for_timeout(1200)
            check(f"{label}: site panel opens", pg.evaluate("!!document.getElementById('back')"), pg)
            pg.evaluate("document.getElementById('back')&&document.getElementById('back').click()"); pg.wait_for_timeout(500)
            pg.evaluate("(()=>{const g=document.querySelector('g.h2s'); g&&g.dispatchEvent(new MouseEvent('click',{bubbles:true}));})()"); pg.wait_for_timeout(1200)
            check(f"{label}: hydrogen panel opens", pg.evaluate("!!document.getElementById('h2back')"), pg)
            before = len(errs)
            pg.evaluate("document.querySelector('[data-methods]').click()"); pg.wait_for_timeout(2500)
            check(f"{label}: 'How this map works' opens", pg.evaluate("document.getElementById('mtoc').innerText.length") > 50, pg)
            check(f"{label}: no JavaScript errors", not errs, pg, " | ".join(errs[:5]))
            ctx.close()
        b.close()
    srv.shutdown()
    print(f"\n{len(fails)} check(s) failed." if fails else "\nAll checks passed.")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
