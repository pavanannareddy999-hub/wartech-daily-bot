#!/usr/bin/env python3
"""Build a static archive website (for GitHub Pages) from posted.json.

The site lists headlines with links to the original sources, by category and country.
It stores no article text and no copied images, only headline, date and source link.

  python site_build.py        # writes ./docs
"""
import datetime as dt
import html
import json
import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(ROOT, "posted.json")
OUT_DIR = os.path.join(ROOT, "docs")
NAME = os.getenv("CHANNEL_NAME") or "War Tech Archive"
TG_URL = os.getenv("CHANNEL_URL", "")
WA_URL = "https://whatsapp.com/channel/0029VbEf7tEIt5roRlLm3Y2t"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
# links to our other archive sites, shown at the bottom of every page
MORE_FROM_US = ('More from us: '
             '<a href="https://pavanannareddy999-hub.github.io/ai-pulse-daily-bot/">🤖 AI Drop</a>'
             ' · '
             '<a href="https://pavanannareddy999-hub.github.io/cybersecurity-stories-bot/">🔐 Cyber Security Stories</a>')
KIND_LABEL = {"news": "News", "profile": "Profile", "compare": "Comparison", "term": "Tech term"}

CSS = """
body{font:16px/1.5 system-ui,sans-serif;margin:0;background:#0f131b;color:#e6eaf2}
main{max-width:760px;margin:0 auto;padding:20px 16px 60px}
a{color:#6db3ff;text-decoration:none}a:hover{text-decoration:underline}
h1{font-size:26px;margin:8px 0 4px}p.sub{color:#8d97a8;margin:0 0 16px}
input{width:100%;box-sizing:border-box;padding:12px;border-radius:8px;border:1px solid #2a3344;background:#171d29;color:#e6eaf2;font-size:16px}
nav a{display:inline-block;margin:10px 8px 0 0;padding:4px 10px;border:1px solid #2a3344;border-radius:20px;font-size:14px}
ul{list-style:none;padding:0}li{padding:12px 0;border-bottom:1px solid #1f2735}
.m{color:#8d97a8;font-size:13px;margin-top:2px}.k{font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:#0f131b;background:#c9a64a;border-radius:4px;padding:1px 6px;margin-right:6px}
footer{color:#6c7686;font-size:13px;margin-top:30px}
"""


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-") or "other"


def load_items(path=STATE_FILE):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        state = json.load(f)
    items = [v for v in state.get("items", {}).values()
             if v.get("status") == "posted" and v.get("headline") and v.get("link")]
    items.sort(key=lambda v: v["t"], reverse=True)
    return items[:1000]


def entry(v, base):
    esc = html.escape
    date = dt.datetime.fromtimestamp(v["t"], IST).strftime("%d %b %Y")
    cat = v.get("category") or "Other"
    bits = [date, f'<a href="{base}c/{slug(cat)}.html">{esc(cat)}</a>']
    country = (v.get("country") or "").split(",")[0].split("/")[0].strip()
    if country:
        bits.append(f'<a href="{base}country/{slug(country)}.html">{esc(country)}</a>')
    kind = KIND_LABEL.get(v.get("kind", "news"), "News")
    q = esc(f'{v["headline"]} {cat} {country}'.lower(), quote=True)
    return (f'<li data-q="{q}"><span class="k">{kind}</span>'
            f'<a href="{esc(v["link"], quote=True)}" rel="nofollow noopener">{esc(v["headline"])}</a>'
            f'<div class="m">{" · ".join(bits)}</div></li>')


def page(title, heading, sub, items, base, nav_html, search):
    esc = html.escape
    tg = f' · <a href="{esc(TG_URL, quote=True)}">Join on Telegram</a>' if TG_URL else ""
    tg += f' · <a href="{esc(WA_URL, quote=True)}">Follow on WhatsApp</a>' if WA_URL else ""
    box = '<input id="q" placeholder="Search headlines, systems, countries" autocomplete="off">' if search else ""
    js = ("<script>const q=document.getElementById('q');if(q){q.addEventListener('input',()=>{const t=q.value.toLowerCase();"
          "document.querySelectorAll('li[data-q]').forEach(li=>{li.style.display=li.dataset.q.includes(t)?'':'none'})})}</script>")
    body = "\n".join(entry(v, base) for v in items) or "<li>No posts yet.</li>"
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(title)}</title><style>{CSS}</style></head><body><main>'
            f'<h1>{esc(heading)}</h1><p class="sub">{esc(sub)}{tg}</p>{box}{nav_html}<ul>{body}</ul>'
            f'<footer>Headlines link to the original sources. News and education only. '
            f'Profile text: Wikipedia, CC BY-SA 4.0.<p>{MORE_FROM_US}</p></footer></main>{js}</body></html>')


def build(items, out_dir=OUT_DIR):
    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(os.path.join(out_dir, "c"))
    os.makedirs(os.path.join(out_dir, "country"))
    cats, countries = {}, {}
    for v in items:
        cats.setdefault(v.get("category") or "Other", []).append(v)
        c = (v.get("country") or "").split(",")[0].split("/")[0].strip()
        if c:
            countries.setdefault(c, []).append(v)
    nav_root = "<nav>" + "".join(f'<a href="c/{slug(k)}.html">{html.escape(k)} ({len(v)})</a>' for k, v in sorted(cats.items())) + \
               "".join(f'<a href="country/{slug(k)}.html">{html.escape(k)} ({len(v)})</a>' for k, v in sorted(countries.items())) + "</nav>"
    nav_sub = '<nav><a href="../index.html">All posts</a></nav>'

    def write(rel, content):
        with open(os.path.join(out_dir, rel), "w", encoding="utf-8") as f:
            f.write(content)

    write("index.html", page(NAME, NAME, "Archive of weapons technology posts", items, "", nav_root, True))
    for k, v in cats.items():
        write(f"c/{slug(k)}.html", page(f"{k} | {NAME}", k, f"{len(v)} posts", v, "../", nav_sub, True))
    for k, v in countries.items():
        write(f"country/{slug(k)}.html", page(f"{k} | {NAME}", k, f"{len(v)} posts", v, "../", nav_sub, True))
    return 1 + len(cats) + len(countries)


def selftest():
    import tempfile
    now = dt.datetime.now().timestamp()
    items = [{"t": now, "status": "posted", "kind": "news", "headline": "A & B <jet> tested", "link": "https://x.test/a?b=1&c=2",
              "category": "Fighter & Combat Jets", "country": "India"},
             {"t": now - 5, "status": "posted", "kind": "profile", "headline": "AK-47", "link": "https://en.wikipedia.org/wiki/AK-47",
              "category": "Small Arms", "country": "Russia"}]
    with tempfile.TemporaryDirectory() as d:
        n = build(items, os.path.join(d, "docs"))
        idx = open(os.path.join(d, "docs", "index.html"), encoding="utf-8").read()
        assert n == 5 and "A &amp; B &lt;jet&gt; tested" in idx and "&amp;c=2" in idx
        assert os.path.exists(os.path.join(d, "docs", "c", "small-arms.html"))
        assert os.path.exists(os.path.join(d, "docs", "country", "india.html"))
        assert "<jet>" not in idx and MORE_FROM_US in idx


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
        print("site selftest OK")
    else:
        n = build(load_items())
        print(f"Built {n} pages in {OUT_DIR}")
