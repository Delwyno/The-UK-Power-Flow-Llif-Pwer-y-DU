#!/usr/bin/env python3
"""Source check: has a page behind one of the map's sources changed, moved or disappeared?

The hydrogen entries, the subsidy figures and a short watch list cite web pages. Those pages change faster than this
repository does, so once a week this script fetches each one, reduces it to its visible text and compares it with the
copy it kept last time. It writes a short report; the workflow turns that into a GitHub issue.

Nothing here changes any figure on the map. It only says "look at this page again".

  python3 tools/check_sources.py [--state FILE] [--report FILE] [--extra FILE ...] [--threshold 0.97]

  --state      where the last copy of each page is kept (default source-state.json)
  --report     the report to write, in Markdown (default source-report.md)
  --extra      more [label, url] lists to check, as JSON (data/watch.json is always read if it exists)
  --threshold  a page counts as changed when it is less similar than this to the last copy (default 0.97), so a
               new timestamp or cookie banner does not raise a false alarm

Exit status is 0 whatever the result; the report says what was found. Run with --self-test to check the comparison logic.
"""
import argparse
import difflib
import hashlib
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UA = "Mozilla/5.0 (compatible; UKPowerFlow-source-check; +https://github.com/delwyno/The-UK-Power-Flow-Llif-Pwer-y-DU)"
KEEP = 20000        # characters of each page kept for comparison
FAILS_BEFORE_REPORT = 2   # a page must fail on two runs in a row before it is reported as broken


class Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "head", "svg", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.depth = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.depth += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if not self.depth:
            self.out.append(data)


def visible_text(raw: bytes, ctype: str) -> str:
    if "html" not in ctype.lower():
        return "binary:" + hashlib.sha256(raw[:2_000_000]).hexdigest()
    p = Text()
    p.feed(raw.decode("utf-8", "replace"))
    return re.sub(r"\s+", " ", " ".join(p.out)).strip()[:KEEP]


def fetch(url: str, timeout: int = 30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/pdf,*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.geturl(), r.headers.get("Content-Type", ""), r.read(3_000_000)


def collect(extra_files):
    """[(label, url)] from the hydrogen and subsidy data, the watch list and any --extra files; duplicates dropped."""
    found = []
    try:
        h = json.loads((ROOT / "data/hydrogen.json").read_text(encoding="utf-8"))
        found += [(f"Hydrogen: {v[0]}", v[1]) for v in h.get("src", {}).values()]
    except Exception:
        pass
    try:
        s = json.loads((ROOT / "data/subsidy.json").read_text(encoding="utf-8"))
        found += [(f"Subsidy: {v[0]}", v[1]) for v in s.get("src", [])]
    except Exception:
        pass
    for f in [ROOT / "data/watch.json", *map(Path, extra_files)]:
        try:
            found += [(str(a), str(b)) for a, b in json.loads(Path(f).read_text(encoding="utf-8"))]
        except Exception:
            pass
    seen, out = set(), []
    for label, url in found:
        if url.startswith("http") and url not in seen:
            seen.add(url)
            out.append((label, url))
    return out


def compare(old, new_text, threshold):
    """'same', 'changed' or 'new', with the similarity (1.0 = identical)."""
    if not old:
        return "new", None
    if old == new_text:
        return "same", 1.0
    if old.startswith("binary:") or new_text.startswith("binary:"):
        return "changed", 0.0
    sim = difflib.SequenceMatcher(None, old, new_text, autojunk=False).quick_ratio()
    if sim >= threshold:
        sim = difflib.SequenceMatcher(None, old, new_text, autojunk=False).ratio()
    return ("same" if sim >= threshold else "changed"), sim


def run(urls, state, threshold, fetcher=fetch):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    result = {"changed": [], "broken": [], "moved": [], "new": [], "blocked": [], "ok": 0}
    new_state = {}
    for label, url in urls:
        old = state.get(url, {})
        try:
            status, final, ctype, raw = fetcher(url)
            text = visible_text(raw, ctype)
            verdict, sim = compare(old.get("text"), text, threshold)
            moved = final.rstrip("/") != url.rstrip("/")
            entry = {"label": label, "text": text, "checked": now, "fails": 0,
                     "changed": now if verdict == "changed" else old.get("changed")}
            if verdict == "changed":
                result["changed"].append((label, url, sim))
            elif verdict == "new":
                result["new"].append((label, url))
            else:
                result["ok"] += 1
            if moved and final.rstrip("/") != old.get("final", "").rstrip("/") and old:
                result["moved"].append((label, url, final))
            entry["final"] = final
            new_state[url] = entry
        except Exception as e:   # a page that fails once is kept as it was; it is reported only if it keeps failing
            if getattr(e, "code", None) in (401, 403, 429):   # the site refuses automatic visits: not a broken link
                new_state[url] = dict(old) if old else {"label": label, "text": ""}
                result["blocked"].append((label, url))
                continue
            fails = old.get("fails", 0) + 1
            entry = dict(old) if old else {"label": label, "text": ""}
            entry.update({"fails": fails, "checked": old.get("checked", now)})
            new_state[url] = entry
            if fails >= FAILS_BEFORE_REPORT:
                reason = getattr(e, "code", None) or type(e).__name__
                result["broken"].append((label, url, str(reason)))
    return result, new_state


def report(res, total):
    n = len(res["changed"]) + len(res["broken"]) + len(res["moved"])
    L = [f"Checked {total} pages on {datetime.now(timezone.utc):%d %B %Y}. "
         + (f"{n} need a look." if n else "Nothing has changed."), ""]
    if res["changed"]:
        L += ["### Changed", "These pages read differently from last time. Check whether the map still says the same.", ""]
        L += [f"- [{a}]({u}) · {round((s or 0) * 100)}% the same" for a, u, s in res["changed"]] + [""]
    if res["moved"]:
        L += ["### Moved", "These addresses now redirect somewhere else. Update the link if the new address is the right page.", ""]
        L += [f"- [{a}]({u}) now goes to {f}" for a, u, f in res["moved"]] + [""]
    if res["broken"]:
        L += ["### Not reachable", f"These failed on {FAILS_BEFORE_REPORT} runs in a row.", ""]
        L += [f"- [{a}]({u}) · {r}" for a, u, r in res["broken"]] + [""]
    if res["new"]:
        L += [f"{len(res['new'])} page(s) were seen for the first time and are now being watched.", ""]
    if res["blocked"]:
        L += [f"{len(res['blocked'])} page(s) refuse automatic visits, so they cannot be checked here. Open them by hand now and then:", ""]
        L += [f"- [{a}]({u})" for a, u in res["blocked"]] + [""]
    return "\n".join(L)


def self_test():
    assert compare(None, "a", .97)[0] == "new"
    assert compare("hello world " * 50, "hello world " * 50, .97) == ("same", 1.0)
    base = "The shortlist has 27 projects. " * 40
    assert compare(base, base + " Updated 3 Dec", .97)[0] == "same"             # a tiny edit is not a change
    assert compare(base, "Page not found. " * 40, .97)[0] == "changed"           # a different page is
    pages = {"http://x/a": "<html><body><p>one</p></body></html>", "http://x/b": "<html><body><p>two</p></body></html>"}
    fx = lambda u: (200, u, "text/html", pages[u].encode())
    urls = [("A", "http://x/a"), ("B", "http://x/b")]
    r1, st = run(urls, {}, .97, fx)
    assert len(r1["new"]) == 2 and not r1["changed"]
    pages["http://x/b"] = "<html><body><p>completely different words appear here now</p></body></html>"
    r2, st = run(urls, st, .97, fx)
    assert [c[0] for c in r2["changed"]] == ["B"] and r2["ok"] == 1
    def boom(u): raise urllib.error.URLError("down")
    r3, st = run(urls, st, .97, boom)
    assert not r3["broken"]                                                       # one failure is not reported
    r4, st = run(urls, st, .97, boom)
    assert len(r4["broken"]) == 2                                                 # two in a row is
    print("self-test passed")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="source-state.json")
    ap.add_argument("--report", default="source-report.md")
    ap.add_argument("--extra", nargs="*", default=[])
    ap.add_argument("--threshold", type=float, default=0.97)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    urls = collect(a.extra)
    sp = Path(a.state)
    state = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
    res, new_state = run(urls, state, a.threshold)
    sp.write_text(json.dumps(new_state, ensure_ascii=False), encoding="utf-8")
    Path(a.report).write_text(report(res, len(urls)), encoding="utf-8")
    print(report(res, len(urls)))
    flag = len(res["changed"]) + len(res["broken"]) + len(res["moved"])
    print(f"::notice::{flag} source(s) need a look" if flag else "::notice::no source changes", file=sys.stderr)


if __name__ == "__main__":
    main()
