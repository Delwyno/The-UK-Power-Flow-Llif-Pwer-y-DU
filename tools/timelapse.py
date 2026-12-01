#!/usr/bin/env python3
"""Time-lapse: the last 7 days on Britain's grid as a short square video, ready for LinkedIn.

It opens the map in a headless browser with the side panel hidden, plays the map's own "Replay the last 7 days"
(each wind farm's hourly output, with the ones being turned down ringed in red), records it, and turns the recording
into an MP4 with ffmpeg. English and Welsh versions.

  python3 tools/timelapse.py [--out DIR] [--seconds 15] [--size 1080] [--lang en cy] [--offline --d3 PATH]

Makes timelapse-en.mp4 and timelapse-cy.mp4 in --out (default ./timelapse).
Needs Playwright with Chromium, and ffmpeg. The data comes from the repository's data/stations.json and data/curtail.json,
so run it after the daily refresh has updated them.
"""
import argparse
import functools
import http.server
import shutil
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TXT = {
    "en": ("Britain’s grid, the last 7 days", "Moving lines: each power station’s output, hour by hour. Red rings: wind farms paid to switch off.", "The UK Power Flow · delwyno.github.io/The-UK-Power-Flow-Llif-Pwer-y-DU"),
    "cy": ("Grid Prydain, y 7 diwrnod diwethaf", "Llinellau symudol: allbwn pob gorsaf bŵer, awr wrth awr. Cylchoedd coch: ffermydd gwynt sy’n cael eu talu i ddiffodd.", "Llif Pŵer y DU · delwyno.github.io/The-UK-Power-Flow-Llif-Pwer-y-DU"),
}
CSS = """header,.sheet,.pills,.ctl,.yearbar,.coach,.toast,.h2layer,g.rg,.culayer{display:none!important}
#film{position:absolute;left:28px;top:26px;width:380px;z-index:9;pointer-events:none;font-family:"Barlow Semi Condensed",system-ui,sans-serif}
#film h1{margin:0;font-size:44px;line-height:1.05;color:#14262c;text-shadow:0 0 6px #fff,0 0 12px #fff}
#film p{margin:10px 0 0;font:500 21px/1.3 "Barlow",system-ui,sans-serif;color:#33434a;text-shadow:0 0 6px #fff,0 0 10px #fff}
#filmfoot{position:absolute;left:24px;bottom:34px;z-index:9;font:600 20px "Barlow",system-ui,sans-serif;color:#14262c;text-shadow:0 0 6px #fff,0 0 10px #fff}
.wkchip{top:auto!important;left:28px!important;bottom:84px!important;transform:scale(1.5)!important;transform-origin:bottom left}"""


def serve():
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(ROOT)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/index.html"


def record(p, url, lang, a, tmp):
    size = a.size
    ctx = p.chromium.launch().new_context(viewport={"width": size, "height": size}, record_video_dir=str(tmp),
                                          record_video_size={"width": size, "height": size})
    ctx.add_init_script(f"try{{localStorage.setItem('lang','{lang}')}}catch(e){{}}"
                        f"document.addEventListener('DOMContentLoaded',()=>{{const s=document.createElement('style');s.textContent={CSS!r};document.head.appendChild(s);}});")
    pg = ctx.new_page()
    t0 = time.time()
    if a.offline:
        pg.route(lambda u: not u.startswith("http://127.0.0.1"), lambda r: r.abort())
        if a.d3:
            d3 = Path(a.d3).read_text()
            pg.route("**/d3.min.js", lambda r: r.fulfill(body=d3, content_type="application/javascript"))
    pg.goto(url, wait_until="load")
    pg.wait_for_timeout(3000)
    h, sub, foot = TXT[lang]
    pg.evaluate("""([h,sub,foot])=>{ const d=document.createElement('div'); d.id='film'; d.innerHTML='<h1></h1><p></p>'; d.querySelector('h1').textContent=h; d.querySelector('p').textContent=sub;
        const f=document.createElement('div'); f.id='filmfoot'; f.textContent=foot; const m=document.getElementById('mainlm'); m.appendChild(d); m.appendChild(f); }""", [h, sub, foot])
    pg.evaluate("wkStart()")
    for _ in range(40):                          # the replay data loads on demand
        if pg.evaluate("!!(S.wk&&WK)"):
            break
        pg.wait_for_timeout(250)
    if not pg.evaluate("!!(S.wk&&WK)"):
        ctx.close()
        raise SystemExit("The replay data (data/stations.json, data/curtail.json) did not load.")
    pg.evaluate("wkPlay(false); S.wk.i=0; wkTick();")
    pg.wait_for_timeout(500)                     # let the replay's own zoom-out finish, then frame Great Britain, nudged right to leave room for the words
    pg.evaluate(f"""(()=>{{ const a=P0([58.6,-3.2]), b=P0([50.0,-3.2]), c=P0([54.5,-2.6]), k=1.25*{size}/1080;
        svg.interrupt().call(zoom.transform,d3.zoomIdentity.translate(W/2+0.14*W-k*c[0],{size}/2+30-k*(a[1]+b[1])/2).scale(k)); }})()""")
    pg.wait_for_timeout(600)
    start = time.time() - t0
    steps = pg.evaluate("WK.t.length")
    ms = max(30, int(a.seconds * 1000 / steps))
    pg.evaluate(f"new Promise(res=>{{ const id=setInterval(()=>{{ if(S.wk.i>=WK.t.length-1){{ clearInterval(id); res(); return; }} S.wk.i++; wkTick(); }},{ms}); }})")
    pg.wait_for_timeout(1500)                    # hold the last frame
    end = time.time() - t0
    video = pg.video.path()
    ctx.close()
    return Path(video), start, end - start


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="timelapse")
    ap.add_argument("--seconds", type=float, default=15)
    ap.add_argument("--size", type=int, default=1080)
    ap.add_argument("--lang", nargs="*", default=["en", "cy"])
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--d3")
    a = ap.parse_args()
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg is needed")
    from playwright.sync_api import sync_playwright
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    tmp = out / "_raw"; tmp.mkdir(exist_ok=True)
    srv, url = serve()
    with sync_playwright() as p:
        for lang in a.lang:
            raw, ss, dur = record(p, url, lang, a, tmp)
            dest = out / f"timelapse-{lang}.mp4"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{ss:.2f}", "-i", str(raw), "-t", f"{dur:.2f}",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-r", "30",
                            "-movflags", "+faststart", "-an", str(dest)], check=True)
            print(f"{dest} ({dest.stat().st_size // 1024} KB, {dur:.1f} s)")
    shutil.rmtree(tmp, ignore_errors=True)
    srv.shutdown()


if __name__ == "__main__":
    main()
