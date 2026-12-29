#!/usr/bin/env python3
"""War-tech Telegram channel bot.

Posts worldwide news about weapons technology and systems only (guns, rockets,
missiles, jets, drones, naval and air-defense systems). Politics, casualties
and battlefield reporting are filtered out.

Accuracy rules:
  * Gemini may only use facts present in the fetched article text.
  * Every number in the post must also appear in the article text, or the item
    is skipped.
  * Anything the article presents as unconfirmed is labelled "claimed".
  * Every post carries the source link.

Usage:
  python bot.py              # normal run (random gate + active hours)
  python bot.py --force      # ignore the random gate and active hours
  python bot.py --dry-run    # print the post instead of sending it
  python bot.py --selftest   # offline tests of the grounding and formatting
"""
import argparse
import datetime as dt
import hashlib
import html
import json
import os
import random
import re
import sys
import time
from urllib.parse import urlparse

import feedparser
import requests
from bs4 import BeautifulSoup

# extras.py and more.py do "import bot". When this file is the script, make that return this same module; otherwise they get
# a second copy with its own SENT / GEMINI_* counters and the weekly repeat guard never sees their posts.
sys.modules.setdefault("bot", sys.modules[__name__])

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(ROOT, "posted.json")
FEEDS_FILE = os.path.join(ROOT, "feeds.json")

GEMINI_MODEL = os.getenv("GEMINI_MODEL") or "gemini-3.8-flash"
GEMINI_FALLBACKS = ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]  # tried in order when a model fails
GEMINI_DOWN = set()   # models that already failed in this run; skipped for the rest of it
GEMINI_FAILED = 0     # prompts that no model answered in this run
POST_PROBABILITY = float(os.getenv("POST_PROBABILITY", "0.3"))  # ~5 posts/day over 17 active hours
ACTIVE_HOURS_IST = (7, 23)  # run only between 07:00 and 23:00 IST
MAX_AGE_HOURS = 48
MAX_GEMINI_TRIES = 8
MAX_IMAGES = int(os.getenv("MAX_IMAGES", "6"))  # Telegram albums allow up to 10
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
RECENT_SYSTEM_HOURS = 72  # do not post the same weapon system twice within 3 days
FEED_FAILS = []
ALERTED = set()
WHATSAPP_URL = "https://whatsapp.com/channel/0029VbEf7tEIt5roRlLm3Y2t"  # "" removes the link everywhere
WHATSAPP_LINE = f'💬 <a href="{WHATSAPP_URL}">Follow on WhatsApp</a>\n' if WHATSAPP_URL else ""
DISCLAIMER = WHATSAPP_LINE + "ℹ️ <i>Educational purposes only</i>"  # last lines of every post
ALL_TITLES = []  # every recent headline seen in the feeds, used to find corroborating outlets
STOP_WORDS = set("with from that this will have been over after into their about more than says said "
                 "were what when which would could also amid near while".split())
UA = {"User-Agent": "Mozilla/5.0 (compatible; WarTechBot/1.0)"}
# Wikimedia asks bots to identify themselves with a contact link and throttles those that do not.
WIKI_UA = {"User-Agent": "WarTechDailyBot/1.0 (https://t.me/wartechdaily; https://github.com/pavanannareddy999-hub/wartech-daily-bot)"}
_last_wiki = 0.0


def wiki_busy(r):
    """True when Wikimedia says 'slow down': HTTP 429/503, or a 200 reply whose JSON holds a busy error."""
    if r.status_code in (429, 503):
        return True
    try:
        code = (r.json().get("error") or {}).get("code", "")
    except ValueError:
        return False
    return "too-busy" in code or code in ("ratelimited", "maxlag")


def wiki_get(url, params, timeout=25):
    """GET from Wikipedia/Commons: at most one request a second, and wait and retry when told to slow down."""
    global _last_wiki
    for attempt in range(4):
        time.sleep(max(0.0, 1.0 - (time.time() - _last_wiki)))
        r = requests.get(url, headers=WIKI_UA, timeout=timeout, params=params)
        _last_wiki = time.time()
        if not wiki_busy(r):
            r.raise_for_status()
            return r
        if attempt < 3:
            after = r.headers.get("Retry-After", "")
            time.sleep(min(int(after), 60) if after.isdigit() else 5 * 2 ** attempt)
    raise RuntimeError(f"Wikimedia is busy (HTTP {r.status_code}), gave up after 4 tries")


KEYWORDS = re.compile(
    r"missile|rocket|artillery|howitzer|fighter|jet\b|aircraft|bomber|drone|\buav\b|\bucav\b|"
    r"radar|air.?defen[cs]e|hypersonic|torpedo|submarine|destroyer|frigate|corvette|warship|"
    r"carrier|\btank\b|armou?red|\bifv\b|rifle|pistol|carbine|machine.?gun|munition|loitering|"
    r"interceptor|\bf-?(?:16|22|35|47)\b|\bsu-?\d+|\bj-?(?:20|35)\b|rafale|tejas|brahmos|himars|"
    r"patriot|s-?400|electronic warfare|laser weapon|railgun|stealth|cruise|ballistic|warhead|"
    r"anti-ship|anti-tank|\bsam\b|ammunition|gun\b|helicopter|\bcuas\b|c-uas|counter-drone",
    re.I,
)

CATEGORY_EMOJI = {
    "Missiles": "🚀",
    "Rockets & Artillery": "💥",
    "Fighter & Combat Jets": "✈️",
    "Drones & UAVs": "🛸",
    "Naval Systems": "⚓",
    "Armored Vehicles": "🛡️",
    "Small Arms": "🔫",
    "Ammunition": "🔸",
    "Bombs & Munitions": "💣",
    "Air Defense": "📡",
    "Hypersonic & Space": "🌌",
    "Electronic Warfare": "📶",
    "Helicopters": "🚁",
    "Other": "🎯",
}

PROMPT = """You are the editor of a Telegram channel about WEAPONS TECHNOLOGY AND SYSTEMS worldwide
(guns, rockets, missiles, jets, drones, naval, armored vehicles, air defense, electronic warfare).

Decide whether the ARTICLE below is mainly about a weapon system or military technology
(its development, testing, capabilities, procurement, deployment of a system, upgrade, specs).
Mark relevant=false if it is mainly about politics, diplomacy, casualties, battlefield events,
sanctions, budgets without a specific system, opinion, or anything else.

STRICT FACT RULES:
- Use ONLY facts stated in the ARTICLE text. Never add outside knowledge, never guess.
- Do not invent or round numbers. Copy figures exactly as written in the article.
- If the article calls something a claim, rumour, report, or unconfirmed, set confirmed=false.
- Neutral tone. No glorification, no opinions, no taking sides.
- specs: up to 4 items, each "Label: value", only if explicitly stated in the article.
- system: the main weapon/system name exactly as written in the article (e.g. "AK-203"), or "".
- image_queries: up to 4 names of the specific weapon, its variants, or its components
  (e.g. rifle model, cartridge type, missile name) that are EXPLICITLY NAMED in the article.
  Never generic words like "rifle" or "missile" alone.
- Set relevant=false if the article is mainly instructions for building, modifying, 3D-printing
  or illegally converting weapons or ammunition.

Return JSON only, with exactly these keys:
{{"relevant": bool,
  "category": one of {categories},
  "country": "country or countries of the system's origin/operator, or empty string",
  "headline": "max 90 characters",
  "summary": "2-3 sentences, max 60 words",
  "specs": ["Label: value", ...],
  "system": "string",
  "image_queries": ["string", ...],
  "confirmed": bool}}

TITLE: {title}
ARTICLE:
{text}
"""


# ---------------------------------------------------------------- state
def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"items": {}}


def save_state(state):
    items = state["items"]
    if len(items) > 3000:
        newest = sorted(items.items(), key=lambda kv: kv[1]["t"], reverse=True)[:3000]
        state["items"] = dict(newest)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)


def item_id(link):
    return hashlib.sha1(link.encode()).hexdigest()[:16]


# ---------------------------------------------------------------- fetching
def entry_time(e):
    t = e.get("published_parsed") or e.get("updated_parsed")
    if not t:
        return None
    return dt.datetime(*t[:6], tzinfo=dt.timezone.utc)


def fetch_candidates(state):
    with open(FEEDS_FILE, encoding="utf-8") as f:
        feeds = json.load(f)
    now = dt.datetime.now(dt.timezone.utc)
    out = []
    for feed in feeds:
        try:
            r = requests.get(feed["url"], headers=UA, timeout=20)
            r.raise_for_status()
            parsed = feedparser.parse(r.content)
        except Exception as ex:
            print(f"[feed fail] {feed['name']}: {ex}")
            FEED_FAILS.append(feed["name"])
            continue
        n = 0
        for e in parsed.entries:
            link = e.get("link")
            title = (e.get("title") or "").strip()
            if not link or not title:
                continue
            ts = entry_time(e)
            if ts and (now - ts).total_seconds() > MAX_AGE_HOURS * 3600:
                continue
            ALL_TITLES.append({"title": title, "source": feed["name"]})
            if item_id(link) in state["items"]:
                continue
            blob = title + " " + (e.get("summary") or "")
            if not KEYWORDS.search(blob) or BUILD_PAT.search(blob):
                continue
            out.append({
                "source": feed["name"], "title": title, "link": link,
                "summary": BeautifulSoup(e.get("summary") or "", "html.parser").get_text(" "),
                "ts": ts or now,
            })
            n += 1
        print(f"[feed ok] {feed['name']}: {n} candidates")
    if len(FEED_FAILS) * 2 >= len(feeds):
        alert("feeds", f"{len(FEED_FAILS)} of {len(feeds)} feeds failed: {', '.join(FEED_FAILS)}")
    # newest first, but shuffle within 6h buckets so one outlet does not dominate
    random.shuffle(out)
    out.sort(key=lambda c: int(c["ts"].timestamp() // (6 * 3600)), reverse=True)
    return out


def article_text(c):
    try:
        r = requests.get(c["link"], headers=UA, timeout=25)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        for t in soup(["script", "style", "nav", "footer", "aside", "form"]):
            t.decompose()
        paras = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        text = "\n".join(p for p in paras if len(p) > 40)
    except Exception as ex:
        print(f"[article fail] {c['link']}: {ex}")
        text = ""
    if len(text) < 600:
        text = (text + "\n" + c["summary"]).strip()
    return text[:7000]


# ---------------------------------------------------------------- gemini
def gemini_review(c, text):
    return gemini_json(PROMPT.format(categories=json.dumps(list(CATEGORY_EMOJI)), title=c["title"], text=text))


def gemini_json(prompt):
    """Ask each model in turn. A model that fails is skipped for the rest of the run, so an outage ends quickly."""
    global GEMINI_FAILED
    key = os.environ["GEMINI_API_KEY"]
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        # no temperature: newer Gemini models deprecate it; the prompt plus number-grounding keep output strict
        "generationConfig": {"responseMimeType": "application/json"},
    }
    problems = []
    for model in dict.fromkeys([GEMINI_MODEL] + GEMINI_FALLBACKS):
        if model in GEMINI_DOWN:
            continue
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        last = ""
        for attempt in range(2):
            try:
                r = requests.post(url, headers={"x-goog-api-key": key}, json=body, timeout=60)
            except requests.RequestException as ex:
                last = type(ex).__name__
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {r.status_code}"
                if attempt == 0:
                    time.sleep(8)
                continue
            if r.status_code == 404:
                last = "HTTP 404 (retired?)"
                break
            if not r.ok:
                GEMINI_FAILED += 1
                raise RuntimeError(f"Gemini {r.status_code} on {model}: {r.text[:300]}")
            try:
                return json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
            except (ValueError, KeyError, IndexError) as ex:
                last = f"bad response ({type(ex).__name__})"
        if not last.startswith("bad response"):  # a bad answer is about this prompt, not the model
            GEMINI_DOWN.add(model)
        problems.append(f"{model}: {last}")
        print(f"[gemini] {model} failed: {last}, trying next")
    GEMINI_FAILED += 1
    raise RuntimeError("Gemini unavailable. " + ("; ".join(problems) or "every model already failed in this run"))


def gemini_all_down():
    return {GEMINI_MODEL, *GEMINI_FALLBACKS} <= GEMINI_DOWN


# ---------------------------------------------------------------- grounding
def numbers_in(s):
    return set(re.findall(r"\d+(?:\.\d+)?", s.replace(",", "")))


def grounded(review, source_text):
    """Every number in headline/summary/specs must appear in the article text."""
    src = numbers_in(source_text)
    review["specs"] = [s for s in review.get("specs", [])
                       if isinstance(s, str) and numbers_in(s) <= src]
    for field in ("headline", "summary"):
        if not numbers_in(review.get(field, "")) <= src:
            return False
    return True


# ---------------------------------------------------------------- images
OK_LICENSE = re.compile(r"(CC BY(-SA)?\b(?!-N)|CC0|Public domain|PD\b)", re.I)
BAD_TITLE = re.compile(r"logo|flag|\bmaps?\b|operators?\b|diagram|\bchart\b|stamp|coat of arms|patch|insignia|poster|screenshot|cartoon", re.I)
# Safety: never use photos of casualties, wreckage or aftermath; prefer neutral museum/test/parade shots.
SENSITIVE = re.compile(
    r"\b(dead|death|died|killed|casualt\w*|wounded|injur\w*|victims?|corpses?|bodies|funeral|massacre|"
    r"atrocit\w*|execution|aftermath|wreck\w*|burning|burnt|blood\w*|prisoners?|captured|hostages?|"
    r"bombing of|rubble|destroyed|crash\w*|damage\w*)\b", re.I)
NEUTRAL = re.compile(
    r"parade|museum|exhibit\w*|display|test\w*|exercise|launch\w*|training|ceremony|demonstrat\w*|"
    r"airshow|show|static|factory|unveil\w*", re.I)


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def query_in_text(q, text):
    """A query is only allowed if the article itself names it (all its words appear in the article)."""
    qt = norm(q).split()
    if not qt:
        return False
    words = set(norm(text).split())
    return all(t in words for t in qt)


# The photo's own title, description or categories must show that it is about military or space hardware.
# This is what separates the CAESAR howitzer from paintings of Caesar.
MILITARY = re.compile(
    r"militar\w*|weapon\w*|missile\w*|rocket\w*|artillery|howitzer\w*|\bguns?\b|gunship|rifles?\b|pistols?\b|"
    r"handguns?\b|carbines?\b|firearms?\b|cartridges?\b|ammunition|munitions?\b|bombs?\b|bombers?\b|warhead\w*|torpedo\w*|"
    r"grenade\w*|launchers?\b|\btanks?\b|armou?red|combat|fighter|warplane|aircraft|airplanes?\b|helicopters?\b|jet engine\w*|"
    r"unmanned|\buavs?\b|\bdrones?\b|warships?\b|frigates?\b|destroyers?\b|corvettes?\b|submarines?\b|naval|\bnavy\b|"
    r"\barmy\b|air force|marine corps|defen[cs]e|radars?\b|sonar|satellites?\b|spacecraft|ordnance", re.I)
UNRELATED = re.compile(
    r"paintings?\b|engravings?\b|etchings?\b|woodcut|lithograph\w*|fresco\w*|mosaics?\b|sculptures?\b|statues?\b|"
    r"\bbusts?\b|drawings? by|\bcoins?\b|manuscript|tapestr\w*|ancient rom\w*|roman emp\w*|\bdogs?\b|canine|"
    r"television\w*|\btv sets?\b|video games?\b|cosplay|\btoys?\b|\blego\b", re.I)
TYPE_WORDS = {
    "missile", "rocket", "tank", "submarine", "destroyer", "frigate", "corvette", "carrier", "ship", "rifle", "pistol",
    "carbine", "gun", "howitzer", "torpedo", "bomb", "grenade", "helicopter", "fighter", "bomber", "aircraft", "jet",
    "drone", "uav", "ammunition", "cartridge", "munition", "launcher", "radar", "satellite", "projectile"}
# Too general to identify a photo: any warship matches "Indian Navy ...".
GENERIC_WORDS = TYPE_WORDS | {
    "weapon", "system", "vehicle", "armoured", "armored", "recovery", "machine", "assault", "sniper", "attack", "combat",
    "underwater", "self", "propelled", "anti", "light", "heavy", "the", "of", "and", "for", "firearm", "weaponry",
    "indian", "india", "american", "us", "russian", "chinese", "british", "french", "german", "israeli", "ukrainian",
    "army", "navy", "air", "force", "marine", "hal", "drdo", "iwi", "imi", "lockheed", "martin", "boeing", "dassault",
    "sukhoi", "raytheon", "general", "dynamic", "electric", "atomic", "shield", "ai", "heckler", "koch", "accuracy",
    "international", "technologie", "technology"}


def singular(w):
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def model_codes(query):
    """Model names with a number, as word sequences: 'WZT-3 recovery vehicle' -> [['wzt', '3']], 'Glock 17' -> [['glock', '17']]."""
    out, prev = [], []
    for raw in query.replace("×", "x").split():
        parts = ["mk" if p == "mark" else p for p in norm(raw).split()]
        if parts and any(ch.isdigit() for ch in raw):
            alone = all(p.isdigit() for p in parts) and len(parts) == 1
            out.append(prev + parts if alone and prev else parts)
        prev = parts
    return out


def title_matches(query, title, blob):
    """The photo must show the thing that was searched for, not something that shares half of its name."""
    t = re.sub(r"\bmark\b", "mk", norm(title.replace("×", "x")))  # "Mark 48" and "Mk 48" are the same
    if "nato" in norm(query).split() and "nato" not in norm(blob).split():
        return False  # 7.62 NATO is not 7.62x39
    codes = model_codes(query)
    if codes:  # the whole model name must be there; variants such as T-72M1 or MQ-9A are fine
        return any(re.search(r"\b" + r" ?".join(map(re.escape, c)) + r"(?:[a-z]{1,3}\d?|x\d+[a-z]*)?\b", t) for c in codes)
    words = [singular(w) for w in norm(query).split()]
    have = {singular(w) for w in t.split()}
    names = [w for w in words if w not in GENERIC_WORDS]
    if not all(w in have for w in (names or words)):
        return False
    kinds = [w for w in words if w in TYPE_WORDS]  # "Meteor missile" must not find the Meteor jet
    about = {singular(w) for w in norm(blob).split()}
    return not kinds or any(k in about for k in kinds)


HULL = re.compile(r"corvettes?\b|frigates?\b|destroyers?\b|cruisers?\b|submarines?\b|warships?\b|hovercraft|patrol (?:boat|vessel)s?\b", re.I)


def parse_commons(data, query, limit, hint=""):
    """Keep only free-licensed photos of the searched weapon or system.
    hint: what a one-word name should be; "Bora" (missile) must not bring the Bora corvette."""
    pages = (data.get("query") or {}).get("pages") or {}
    out = []
    for p in sorted(pages.values(), key=lambda p: p.get("index", 999)):
        info = (p.get("imageinfo") or [{}])[0]
        title = p.get("title", "")
        meta = info.get("extmetadata") or {}
        lic = (meta.get("LicenseShortName") or {}).get("value", "")
        if not info.get("thumburl") or not OK_LICENSE.match(lic):
            continue
        if info.get("mime") not in ("image/jpeg", "image/png"):
            continue
        if (meta.get("Restrictions") or {}).get("value"):
            continue
        if info.get("width", 0) < 600 or BAD_TITLE.search(title):
            continue
        desc = BeautifulSoup((meta.get("ImageDescription") or {}).get("value", ""), "html.parser").get_text(" ", strip=True)
        blob = f"{title} {desc} {(meta.get('Categories') or {}).get('value', '')}"
        if SENSITIVE.search(blob):
            continue
        other_thing = hint and hint != "ship" and len(query.split()) == 1 and not model_codes(query) and HULL.search(title)
        if other_thing or UNRELATED.search(blob) or not MILITARY.search(blob) or not title_matches(query, title, blob):
            print(f"[images] not a match for '{query}', skipped: {title}")
            continue
        artist = BeautifulSoup((meta.get("Artist") or {}).get("value", ""), "html.parser").get_text(" ", strip=True)[:40] or "Unknown"
        out.append({"url": info["thumburl"], "page": info.get("descriptionurl", ""), "artist": artist,
                    "license": lic, "score": len(NEUTRAL.findall(blob))})
    out.sort(key=lambda im: -im["score"])  # stable: neutral shots first, search order otherwise
    return out[:limit]


def gather_images(review, text):
    raw = [q for q in (review.get("image_queries") or [])[:4] if isinstance(q, str)]
    qs = []
    for q in raw:
        if not query_in_text(q, text):
            print(f"[images] query not in article, dropped: '{q}'")
            continue
        qs.append(q)
        fam = re.sub(r"(\d)[A-Za-z]\b", r"\1", q)  # UH-60L -> UH-60 (same family)
        if fam != q:
            qs.append(fam)
    if not qs:
        print(f"[images] no usable queries from {raw}")
    return commons_search(qs, SEARCH_HINT.get(review.get("category"), ""))


SEARCH_HINT = {"Missiles": "missile", "Rockets & Artillery": "artillery", "Fighter & Combat Jets": "aircraft",
               "Naval Systems": "ship", "Helicopters": "helicopter"}


def commons_search(queries, hint=""):
    """hint: added to one-word names without a number ('CAESAR artillery'), which often mean something else too."""
    imgs, seen = [], set()
    for q in queries:
        term = f"{q} {hint}" if hint and len(q.split()) == 1 and not model_codes(q) else q
        try:
            r = wiki_get(COMMONS_API, timeout=20, params={
                "action": "query", "generator": "search", "gsrsearch": term + " filetype:bitmap",
                "gsrnamespace": 6, "gsrlimit": 12, "prop": "imageinfo",
                "iiprop": "url|mime|size|extmetadata", "iiurlwidth": 1280, "format": "json"})
            r.raise_for_status()
            found = parse_commons(r.json(), q, 2, hint)
        except Exception as ex:
            print(f"[commons fail] {q}: {ex}")
            continue
        print(f"[images] '{q}': {len(found)} usable")
        for im in found:
            if im["url"] not in seen:
                seen.add(im["url"])
                imgs.append(im)
        if len(imgs) >= MAX_IMAGES:
            break
    return imgs[:MAX_IMAGES]


def credits_line(imgs):
    esc = html.escape
    parts = [f'<a href="{esc(i["page"], quote=True)}">{esc(i["artist"])}</a> ({esc(i["license"])})' for i in imgs]
    return "📷 Illustrative photos, Wikimedia Commons: " + "; ".join(parts)


# ---------------------------------------------------------------- formatting
def head_html(review):
    cat = review.get("category") if review.get("category") in CATEGORY_EMOJI else "Other"
    head = f"{CATEGORY_EMOJI[cat]} <b>{html.escape(review['headline'].strip())}</b>"
    if not review.get("confirmed", True):
        head = "⚠️ <i>Claimed / unconfirmed</i>\n" + head
    return head


COUNTRY_TAGS = {"Türkiye": "Turkey", "Turkiye": "Turkey", "USA": "UnitedStates", "US": "UnitedStates",
                "UnitedStatesofAmerica": "UnitedStates", "UK": "UnitedKingdom"}


def country_tag(name):
    """One hashtag per country ("Türkiye" and "Turkey" are the same); letters such as ü are kept."""
    tag = re.sub(r"[\W_]", "", re.sub(r"^the ", "", (name or "").split(",")[0].strip(), flags=re.I))
    return COUNTRY_TAGS.get(tag, tag)


def format_post(review, c, also=None):
    cat = review.get("category") if review.get("category") in CATEGORY_EMOJI else "Other"
    esc = html.escape
    lines = [head_html(review), ""]
    lines.append(esc(review["summary"].strip()))
    if review.get("specs"):
        lines.append("")
        lines += [f"▪️ {esc(s)}" for s in review["specs"][:4]]
    tags = ["#" + re.sub(r"[^A-Za-z0-9]", "", cat)]
    country = country_tag(review.get("country"))
    if country:
        tags.append("#" + country)
    lines.append("")
    lines.append(" ".join(tags))
    if also:
        lines.append("🗞 Also reported by: " + esc(", ".join(also[:3])))
    domain = urlparse(c["link"]).netloc.replace("www.", "")
    lines.append(f'🔗 <a href="{esc(c["link"], quote=True)}">Source: {esc(c["source"])} ({esc(domain)})</a>')
    lines.append(DISCLAIMER)
    return "\n".join(lines)[:4000]


def target_chat():
    """Staging is the default. Posts go to the public channel only when CHANNEL_MODE=live."""
    if (os.getenv("CHANNEL_MODE") or "staging").lower() == "live":
        return os.environ["TELEGRAM_CHAT_ID"]
    staging = os.getenv("TELEGRAM_STAGING_CHAT_ID")
    if not staging:
        raise RuntimeError("CHANNEL_MODE is staging but TELEGRAM_STAGING_CHAT_ID is not set. "
                           "Set it, or set CHANNEL_MODE=live to post to the public channel.")
    return staging


SENT = 0  # successful Telegram send* calls this run (used by the weekly repeat guard)


def tg_post(method, tries=4, **kw):
    """POST to Telegram, retrying dropped connections, rate limits and server errors.
    A read timeout is not retried: the message may already be out, and a retry would post it twice.
    Errors never include the URL, because it contains the bot token."""
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}"
    for attempt in range(1, tries + 1):
        wait = 3 * attempt
        try:
            r = requests.post(url, timeout=60, **kw)
        except requests.ConnectionError as ex:
            if attempt == tries:
                raise RuntimeError(f"Telegram {method}: no connection after {tries} tries ({type(ex).__name__})") from None
            print(f"[telegram] {method}: connection dropped, retrying in {wait}s")
        except requests.RequestException as ex:
            raise RuntimeError(f"Telegram {method}: {type(ex).__name__}") from None
        else:
            if attempt == tries or not (r.status_code == 429 or r.status_code >= 500):
                return r
            if r.status_code == 429:
                try:
                    wait = min(int(r.json()["parameters"]["retry_after"]) + 1, 60)
                except Exception:
                    pass
            print(f"[telegram] {method}: HTTP {r.status_code}, retrying in {wait}s")
        time.sleep(wait)


def tg(method, payload):
    global SENT
    r = tg_post(method, json=payload)
    if not r.ok:
        raise RuntimeError(f"Telegram {method} error {r.status_code}: {r.text[:300]}")
    if method.startswith("send"):
        SENT += 1
    return r.json()


def record(state, kind, key, headline, link, category, country=""):
    """History entry for non-news posts (profiles, comparisons, terms); feeds the archive site and stats."""
    state["items"][f"{kind}-{key}-{int(time.time())}"] = {
        "t": time.time(), "status": "posted", "kind": kind, "title": headline, "headline": headline,
        "link": link, "category": category, "country": country}


def title_tokens(t):
    out = set()
    for w in norm(t).split():
        if any(ch.isdigit() for ch in w) and len(w) >= 2:
            out.add(w)  # model names like f35, su57, ak203
        elif len(w) >= 4 and w not in STOP_WORDS:
            out.add(w)
    return out


def corroborating(c, titles):
    """Other outlets whose recent headline covers the same story."""
    ta = title_tokens(c["title"])
    found = set()
    for o in titles:
        if o["source"] == c["source"]:
            continue
        shared = ta & title_tokens(o["title"])
        distinctive = any(any(ch.isdigit() for ch in w) for w in shared)
        if len(shared) >= 4 or (distinctive and len(shared) >= 2):
            found.add(o["source"])
    return sorted(found)


SAME_NEWS_DAYS = 21


def same_system(a, b):
    """"KAAN" and "KAAN-1" are one system; Agni-V and Agni-P, or F-35 and F-15, are not."""
    x, y = set(a.split()), set(b.split())
    return x <= y or y <= x


def same_news(state, titles, system="", now=None, strict=False):
    """The headline of an earlier news post about the same event, even from another website; '' if there is none.
    strict: only the feed title is known yet (before Gemini), so ask for a closer match."""
    now = now or time.time()
    for v in state["items"].values():
        if v.get("status") != "posted" or v.get("kind", "news") != "news" or now - v["t"] > SAME_NEWS_DAYS * 86400:
            continue
        if system and v.get("system") and not same_system(system, v["system"]):
            continue  # Agni-V and Agni-P tests read alike but are different news
        for old in filter(None, (v.get("title"), v.get("headline"))):
            b = title_tokens(old)
            nb = {w for w in b if any(ch.isdigit() for ch in w)}
            for t in filter(None, titles):
                a = title_tokens(t)
                na = {w for w in a if any(ch.isdigit() for ch in w)}
                if na and nb and not na & nb:
                    continue  # different model numbers
                shared, small = len(a & b), min(len(a), len(b))
                if shared >= (5 if strict else 4) and shared / small >= (0.75 if strict else 0.6):
                    return v.get("headline") or old
    return ""


def alert(key, msg):
    """Private failure alert to the owner (TELEGRAM_ALERT_CHAT_ID). One alert per key every 6 hours."""
    print(f"[ALERT:{key}] {msg}")
    if key in ALERTED:  # at most one message per problem per run
        return
    ALERTED.add(key)
    chat = os.getenv("TELEGRAM_ALERT_CHAT_ID")
    if not chat:
        return
    state = load_state()
    last = state.setdefault("alerts", {})
    if time.time() - last.get(key, 0) < 6 * 3600:
        return
    try:
        tg("sendMessage", {"chat_id": chat, "text": f"⚠️ War-tech bot: {msg}"[:4000]})
        last[key] = time.time()
        save_state(state)
    except Exception as ex:
        print(f"[alert send failed] {ex}")


def tg_upload_photo(chat, png, caption):
    r = tg_post("sendPhoto", data={"chat_id": chat, "caption": caption, "parse_mode": "HTML"},
                files={"photo": ("card.png", png, "image/png")})
    if not r.ok:
        raise RuntimeError(f"Telegram sendPhoto upload error {r.status_code}: {r.text[:300]}")
    global SENT
    SENT += 1


def make_card(headline, category, specs):
    try:
        import extras
        return extras.render_card(headline, category, specs)
    except Exception as ex:
        print(f"[card failed] {ex}")
        return None


def visible_len(text):
    """Length as Telegram counts it: tags and link addresses are free, emoji count as two."""
    return len(html.unescape(re.sub(r"<[^>]+>", "", text)).encode("utf-16-le")) // 2


def publish(post, head, imgs, card=None):
    """Photos if we have free ones, else the generated spec card, else text only."""
    if imgs or not card:
        return publish_album(post, head, imgs)
    chat = target_chat()
    single = visible_len(post) <= 1024
    try:
        tg_upload_photo(chat, card, post if single else head)
    except Exception as ex:
        print(f"[card upload failed, falling back to text] {ex}")
        return publish_album(post, head, [])
    if not single:
        tg("sendMessage", {"chat_id": chat, "text": post[:4096], "parse_mode": "HTML", "disable_web_page_preview": True})


def send_photos(chat, imgs, caption):
    if len(imgs) == 1:
        tg("sendPhoto", {"chat_id": chat, "photo": imgs[0]["url"], "caption": caption, "parse_mode": "HTML"})
        return
    media = [{"type": "photo", "media": i["url"]} for i in imgs]
    media[0].update({"caption": caption, "parse_mode": "HTML"})
    tg("sendMediaGroup", {"chat_id": chat, "media": media})


def publish_album(post, head, imgs):
    """Photo album (gun + components) with the post as caption; text-only if no image works."""
    chat = target_chat()
    imgs = list(imgs)
    while imgs:
        full = post + "\n\n" + credits_line(imgs)  # credits name only the photos that are really sent
        single = visible_len(full) <= 1024  # Telegram caption limit
        try:
            send_photos(chat, imgs, full if single else head)
        except Exception as ex:
            print(f"[album failed] {ex}")
            bad = re.search(r"failed to send message #(\d+)", str(ex))
            if bad and 1 <= int(bad.group(1)) <= len(imgs):  # Telegram names the photo it could not load: go on without it
                dropped = imgs.pop(int(bad.group(1)) - 1)
                print(f"[album] dropped {dropped['url']}, {len(imgs)} photo(s) left")
                continue
            break
        if not single:  # long post: details and credits follow the album
            tg("sendMessage", {"chat_id": chat, "text": full[:4096], "parse_mode": "HTML", "disable_web_page_preview": True})
        return
    tg("sendMessage", {"chat_id": chat, "text": post, "parse_mode": "HTML"})


# ---------------------------------------------------------------- weekly profile
# Educational-only guardrail: skip anything about building, converting or reloading weapons/ammo.
BUILD_PAT = re.compile(
    r"3d[- ]?print|ghost gun|homemade|\bdiy\b|how to (build|make|convert)|auto sear|"
    r"full[- ]auto conversion|handload|reloading|silencer kit|80% lower", re.I)
WIKI_API = "https://en.wikipedia.org/w/api.php"
SYSTEMS_FILE = os.path.join(ROOT, "systems.json")

PROFILE_PROMPT = """You write the weekly "Weapon Profile" for a Telegram channel about weapons technology
(news and education only).

STRICT RULES:
- Use ONLY the SOURCE below (Wikipedia text and infobox wikitext). Never add outside knowledge.
- Copy numbers exactly as written in the source. Do not convert, round or calculate.
- No instructions for building, modifying, maintaining or reloading weapons or ammunition.
- Neutral tone. No glorification, no opinions.

Return JSON only, with exactly these keys:
{{"headline": "max 80 characters: system name plus a short descriptor",
  "intro": "3-4 sentences, max 90 words",
  "specs": ["Label: value", ...],
  "history": "1-2 sentences, max 45 words, origin and service, only from the source",
  "country": "country of origin, or empty string"}}
specs: up to 8 items, only values stated in the source.

SYSTEM: {name}
SOURCE:
{text}
"""


def load_systems():
    with open(SYSTEMS_FILE, encoding="utf-8") as f:
        return json.load(f)


def wiki_source(title):
    base = {"action": "query", "redirects": 1, "titles": title, "format": "json", "formatversion": 2}
    r1 = wiki_get(WIKI_API, params={
        **base, "prop": "extracts|info", "explaintext": 1, "exsectionformat": "plain", "inprop": "url"})
    r1.raise_for_status()
    page = r1.json()["query"]["pages"][0]
    extract, url = page.get("extract", ""), page.get("fullurl", "")
    r2 = wiki_get(WIKI_API, params={
        **base, "prop": "revisions", "rvprop": "content", "rvslots": "main"})
    r2.raise_for_status()
    wt = r2.json()["query"]["pages"][0]["revisions"][0]["slots"]["main"]["content"]
    i = wt.find("{{Infobox")
    infobox = wt[i:i + 4500] if i >= 0 else ""
    return url, extract[:8000] + "\n\nINFOBOX (wikitext):\n" + infobox


def grounded_profile(p, src_text):
    src = numbers_in(src_text)
    p["specs"] = [s for s in p.get("specs", []) if isinstance(s, str) and numbers_in(s) <= src]
    if not p.get("headline") or not p.get("intro"):
        return False
    return all(numbers_in(p.get(k, "") or "") <= src for k in ("headline", "intro", "history"))


def format_profile(p, s, url):
    esc = html.escape
    emoji = CATEGORY_EMOJI.get(s["category"], "🎯")
    head = f"📘 <b>WEAPON PROFILE</b>\n{emoji} <b>{esc(p['headline'].strip())}</b>"
    lines = [head, "", esc(p["intro"].strip())]
    if p.get("specs"):
        lines += [""] + [f"▪️ {esc(x)}" for x in p["specs"][:8]]
    if p.get("history"):
        lines += ["", "📜 " + esc(p["history"].strip())]
    tags = ["#WeaponProfile", "#" + re.sub(r"[^A-Za-z0-9]", "", s["category"])]
    country = country_tag((s.get("country") or p.get("country") or "").split("/")[0])
    if country:
        tags.append("#" + country)
    lines += ["", " ".join(tags), f'🔗 <a href="{esc(url, quote=True)}">Source: Wikipedia (CC BY-SA 4.0)</a>', DISCLAIMER]
    return "\n".join(lines)[:4000], head


def run_profile(dry, only=None):
    state = load_state()
    systems = load_systems()
    used = set(state.get("profiles", []))
    pool = [s for s in systems if s["id"] not in used]
    if not pool:  # every system covered once: start a new cycle
        state["profiles"], pool = [], list(systems)
    if only:
        pool = [s for s in systems if s["id"] == only]
    random.shuffle(pool)
    for s in pool[:5]:
        try:
            url, src = wiki_source(s["title"])
            if len(src) < 800:
                print(f"[wiki too short] {s['title']}")
                continue
            p = gemini_json(PROFILE_PROMPT.format(name=s["name"], text=src))
        except Exception as ex:
            print(f"[profile fail] {s['title']}: {ex}")
            continue
        if not grounded_profile(p, src):
            print(f"[ungrounded profile] {s['title']}")
            continue
        post, head = format_profile(p, s, url)
        imgs = commons_search(s["image_queries"])
        if dry:
            print("----- DRY RUN (profile) -----\n" + post)
            if imgs:
                print("\n" + credits_line(imgs))
                print("\n".join(i["url"] for i in imgs))
            print("-----------------------------")
        else:
            card = None if imgs else make_card(p["headline"], s["category"], p.get("specs", []))
            publish(post, head, imgs, card)
            print(f"Posted profile: {s['name']} ({len(imgs)} images)")
            state.setdefault("profiles", []).append(s["id"])
            record(state, "profile", s["id"], p["headline"], url, s["category"], s.get("country", ""))
        break
    else:
        print("No profile could be produced.")
    if not dry:
        save_state(state)


DAILY_PROMPT = """You write the "{label} OF THE DAY" post for a Telegram channel about weapons technology
(news and education only). The subject is a weapon that is still in use today.

STRICT RULES:
- Use ONLY the SOURCE below (Wikipedia text and infobox wikitext). Never add outside knowledge.
- Copy numbers and years exactly as written in the source. Do not convert, round or calculate.
- History only: origin, development, notable versions and service. Neutral tone.
- Never include: instructions for building, modifying, maintaining, loading, reloading, arming or fuzing;
  explosive composition or quantities; tactics for use; casualties, atrocities or politics; glorification.

Return JSON only, with exactly these keys:
{{"headline": "max 80 characters: name plus a short descriptor",
  "intro": "2-3 sentences, max 70 words: what it is and what it is for",
  "history": "3-4 sentences, max 90 words: how it came to be and how it has been used over time",
  "timeline": ["YEAR: short event", ...],
  "specs": ["Label: value", ...],
  "country": "country of origin, or empty string"}}
timeline: 3 to 4 items in date order, each starting with a year that appears in the source.
specs: up to 6 items, only values stated in the source (size, weight, range, caliber and similar).

SUBJECT: {name}
SOURCE:
{text}
"""

KIND_LABEL = {"gun": ("GUN", "🔫", "#GunOfTheDay"), "bomb": ("BOMB", "💣", "#BombOfTheDay")}


def grounded_daily(p, src_text):
    src = numbers_in(src_text)
    p["specs"] = [x for x in p.get("specs", []) if isinstance(x, str) and numbers_in(x) <= src]
    p["timeline"] = [x for x in p.get("timeline", []) if isinstance(x, str) and re.match(r"^\d{3,4}\b", x.strip())
                     and numbers_in(x) <= src][:4]
    if not p.get("headline") or not p.get("intro") or len(p["timeline"]) < 2:
        return False
    return all(numbers_in(p.get(k, "") or "") <= src for k in ("headline", "intro", "history"))


def format_daily(p, s, url, kind):
    esc = html.escape
    label, icon, tag = KIND_LABEL[kind]
    head = f"{icon} <b>{label} OF THE DAY</b>\n<b>{esc(p['headline'].strip())}</b>"
    lines = [head, "", esc(p["intro"].strip())]
    if p.get("history"):
        lines += ["", "📜 " + esc(p["history"].strip())]
    if p.get("timeline"):
        lines += [""] + [f"🕰 {esc(x.strip())}" for x in p["timeline"]]
    if p.get("specs"):
        lines += [""] + [f"▪️ {esc(x)}" for x in p["specs"][:6]]
    tags = [tag, "#" + re.sub(r"[^A-Za-z0-9]", "", s["category"])]
    country = country_tag((s.get("country") or p.get("country") or "").split("/")[0])
    if country:
        tags.append("#" + country)
    lines += ["", " ".join(tags), f'🔗 <a href="{esc(url, quote=True)}">Source: Wikipedia (CC BY-SA 4.0)</a>', DISCLAIMER]
    return "\n".join(lines)[:4000], head


DISCOVER_CATEGORIES = {
    "gun": ["Assault rifles", "Battle rifles", "Sniper rifles", "Submachine guns", "Semi-automatic pistols", "Revolvers",
            "Machine guns", "Light machine guns", "Shotguns", "Carbines", "Anti-materiel rifles", "Grenade launchers",
            "Squad automatic weapons", "Personal defense weapons", "Designated marksman rifles"],
    "bomb": ["Aerial bombs", "Guided bombs", "Hand grenades", "Rifle grenades", "Artillery shells", "Torpedoes", "Depth charges"],
}
STILL_IN_USE = re.compile(r"(\d{4}\s*[–—-]\s*present)|still in (?:service|use)|remains? in (?:service|use)|currently in (?:service|use)|"
                          r"in service (?:with|today)|in use today|continues? to be (?:used|produced)|currently (?:used|produced)", re.I)
NOT_NOW = re.compile(r"\b(retired|withdrawn|decommissioned|obsolete|discontinued|replaced by|out of service|never entered service|cancell?ed)\b", re.I)
NOT_FOR_US = re.compile(r"nuclear|atomic|thermonuclear|neutron|chemical|biological|nerve agent|cluster|anti-personnel mine|landmine|incendiary|napalm|improvised", re.I)


def still_in_service(src):
    head = src[:1500]
    return bool(STILL_IN_USE.search(src)) and not NOT_NOW.search(head) and not NOT_FOR_US.search(head)


def category_members(cat):
    r = wiki_get(WIKI_API, params={
        "action": "query", "list": "categorymembers", "cmtitle": "Category:" + cat, "cmnamespace": 0,
        "cmtype": "page", "cmlimit": 500, "format": "json", "formatversion": 2})
    r.raise_for_status()
    return [m["title"] for m in r.json()["query"]["categorymembers"]]


def discover_one(kind, state, dry):
    """Find a gun or bomb that Wikipedia says is still in service, has free photos and passes the safety filters."""
    seen = set(state.get(f"daily_{kind}_wiki", []))
    curated = {x["title"] for x in load_systems()}
    cats = list(DISCOVER_CATEGORIES[kind])
    random.shuffle(cats)
    tried = 0
    for cat in cats:
        try:
            members = [t for t in category_members(cat) if t not in seen and t not in curated
                       and not t.startswith(("List of", "Comparison of", "Timeline of")) and not NOT_FOR_US.search(t)]
        except Exception as ex:
            print(f"[discover] category {cat} failed: {ex}")
            continue
        random.shuffle(members)
        for title in members[:6]:
            if tried >= 10:
                return None
            tried += 1
            seen.add(title)
            state[f"daily_{kind}_wiki"] = sorted(seen)
            try:
                url, src = wiki_source(title)
            except Exception as ex:
                print(f"[discover] {title}: {ex}")
                continue
            if len(src) < 1500 or not still_in_service(src):
                print(f"[discover] skip (not clearly in service or too short): {title}")
                continue
            name = re.sub(r"\s*\(.*?\)", "", title)
            imgs = commons_search([name])
            if not imgs:
                print(f"[discover] skip (no free photos): {title}")
                continue
            return {"id": "wiki-" + re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-"), "title": title, "name": name,
                    "category": "Small Arms" if kind == "gun" else "Bombs & Munitions", "country": "",
                    "image_queries": [name], "kind": kind, "in_service": True, "_imgs": imgs, "_src": (url, src)}
    return None


def run_daily(kind, dry, only=None):
    """One gun or one bomb per day, each with photos and its history. Curated list first, then endless discovery from Wikipedia."""
    state = load_state()
    pool_all = [x for x in load_systems() if x.get("kind") == kind and x.get("in_service")]
    key = f"daily_{kind}"
    used = set(state.get(key, []))
    pool = [x for x in pool_all if x["id"] not in used]
    prio = (state.get("priority") or {}).get(kind)
    if prio and any(x["id"] == prio for x in pool_all) and not only:
        pool = [x for x in pool_all if x["id"] == prio] + [x for x in pool if x["id"] != prio]
        pool = pool[:1] + random.sample(pool[1:], len(pool) - 1)  # the voted weapon first, then random
    elif only:
        pool = [x for x in pool_all if x["id"] == only]
    else:
        random.shuffle(pool)
    if not pool and not only:  # curated list used up: switch to endless discovery from Wikipedia categories
        for _ in range(3):
            found = discover_one(kind, state, dry)
            if found:
                pool.append(found)
        if not pool:  # nothing new found: start the curated list again rather than skip the day
            state[key] = []
            pool = list(pool_all)
            random.shuffle(pool)
    label = KIND_LABEL[kind][0]
    for sysm in pool[:6]:
        try:
            url, src = sysm["_src"] if sysm.get("_src") else wiki_source(sysm["title"])
            if len(src) < 800:
                print(f"[wiki too short] {sysm['title']}")
                continue
            p = gemini_json(DAILY_PROMPT.format(label=label, name=sysm["name"], text=src))
        except Exception as ex:
            print(f"[daily {kind} fail] {sysm['title']}: {ex}")
            continue
        if not grounded_daily(p, src):
            print(f"[ungrounded daily] {sysm['title']}")
            continue
        post, head = format_daily(p, sysm, url, kind)
        imgs = sysm.get("_imgs") or commons_search(sysm["image_queries"])
        if dry:
            print(f"----- DRY RUN ({kind} of the day) -----\n" + post)
            if imgs:
                print("\n" + credits_line(imgs))
                print("\n".join(i["url"] for i in imgs))
            print("---------------------------------------")
        else:
            card = None if imgs else make_card(p["headline"], sysm["category"], p.get("specs", []))
            publish(post, head, imgs, card)
            print(f"Posted {kind} of the day: {sysm['name']} ({len(imgs)} images)")
            state.setdefault(key, []).append(sysm["id"])
            if (state.get("priority") or {}).get(kind) == sysm["id"]:
                state["priority"].pop(kind, None)
            record(state, kind, sysm["id"], p["headline"], url, sysm["category"], sysm.get("country", ""))
        break
    else:
        print(f"No {kind} of the day could be produced.")
    if not dry:
        save_state(state)


def check_systems():
    """Print every entry in systems.json whose Wikipedia page or photos cannot be found. Run once after editing the list."""
    bad = 0
    for x in load_systems():
        try:
            url, src = wiki_source(x["title"])
            ok_wiki = len(src) >= 800
        except Exception as ex:
            ok_wiki, url = False, str(ex)[:80]
        imgs = commons_search(x["image_queries"]) if ok_wiki else []
        flag = "OK " if ok_wiki and imgs else "BAD"
        if flag == "BAD":
            bad += 1
        print(f"{flag} {x['id']:<14} wiki={'yes' if ok_wiki else 'NO '} photos={len(imgs)}  {x['title']}")
    print(f"{bad} entries need a fix (wrong Wikipedia title or no free photos).")


# ---------------------------------------------------------------- main
def in_active_hours():
    ist = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30)))
    return ACTIVE_HOURS_IST[0] <= ist.hour < ACTIVE_HOURS_IST[1]


IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DAILY_TARGET = int(os.getenv("DAILY_TARGET", "5"))   # average news posts per day
DAILY_MAX = DAILY_TARGET + 2                         # never more than this many news posts in one IST day
MIN_NEWS_GAP_MIN = 40                                # minutes between two news posts


def post_probability(state, now=None):
    """Chance of posting on this run. Random, but catches up when the day is behind schedule."""
    now = now or dt.datetime.now(IST)
    start, end = ACTIVE_HOURS_IST
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    news = [v["t"] for v in state["items"].values()
            if v.get("status") == "posted" and v.get("kind", "news") == "news" and v["t"] >= day0]
    n = len(news)
    if n >= DAILY_MAX:
        return 0.0, f"daily cap {n}/{DAILY_MAX}"
    if news and now.timestamp() - max(news) < MIN_NEWS_GAP_MIN * 60:
        return 0.0, "posted less than 40 min ago"
    hour = now.hour + now.minute / 60
    expected = DAILY_TARGET * max(0.0, min(1.0, (hour - start) / (end - start)))
    behind = expected - n
    if behind >= 1:
        return 1.0, f"behind schedule: {n} posted, ~{expected:.1f} expected"
    if behind >= 0.5:
        return 0.6, f"slightly behind: {n} posted, ~{expected:.1f} expected"
    if behind <= -1:
        return 0.1, f"ahead of schedule: {n} posted, ~{expected:.1f} expected"
    return POST_PROBABILITY, f"on schedule: {n} posted, ~{expected:.1f} expected"


MIN_POSTS_PER_DAY = 3


def low_posts(state, now=None):
    """Late evening (from 22:00 IST): the number of posts today if it is under MIN_POSTS_PER_DAY, else None."""
    now = now or dt.datetime.now(IST)
    if now.hour < 22:
        return None
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    n = sum(v.get("status") == "posted" and v["t"] >= day0 for v in state["items"].values())
    return n if n < MIN_POSTS_PER_DAY else None


def run(force, dry):
    state = load_state()
    if not force:
        if not in_active_hours():
            print("Outside active hours, skipping.")
            return
        p, why = post_probability(state)
        if random.random() > p:
            print(f"Random gate: not posting this run ({why}, p={p:.2f}).")
            return
        print(f"Gate passed ({why}, p={p:.2f}).")
    cands = fetch_candidates(state)
    print(f"{len(cands)} candidates total")
    tries = 0
    for c in cands:
        if tries >= MAX_GEMINI_TRIES:
            break
        iid = item_id(c["link"])
        now = time.time()
        old = same_news(state, [c["title"]], now=now, strict=True)
        if old:  # checked before Gemini, so a repeat costs no quota
            print(f"[same news already posted] skipped: {c['title']} (posted: {old})")
            state["items"][iid] = {"t": now, "status": "skipped-duplicate-news"}
            continue
        tries += 1
        text = article_text(c)
        if len(text) < 300:
            state["items"][iid] = {"t": now, "status": "skipped-short"}
            continue
        try:
            review = gemini_review(c, text)
        except Exception as ex:
            print(f"[gemini fail] {ex}")
            alert("gemini", f"Gemini call failed (quota or key problem?): {ex}")
            if gemini_all_down():
                print("Every Gemini model is down, stopping this run.")
                break
            continue
        if not review.get("relevant") or not review.get("headline") or not review.get("summary"):
            state["items"][iid] = {"t": now, "status": "skipped-irrelevant"}
            continue
        if not grounded(review, text):
            print(f"[ungrounded numbers] skipped: {c['title']}")
            state["items"][iid] = {"t": now, "status": "skipped-ungrounded"}
            continue
        sysname = norm(review.get("system") or "")
        recent = state.setdefault("recent", [])
        recent[:] = [r for r in recent if now - r["t"] < RECENT_SYSTEM_HOURS * 3600]
        if sysname and any(r["s"] == sysname for r in recent):
            print(f"[same system posted recently] skipped: {c['title']}")
            state["items"][iid] = {"t": now, "status": "skipped-duplicate-system"}
            continue
        old = same_news(state, [c["title"], review["headline"]], sysname, now)
        if old:
            print(f"[same news already posted] skipped: {c['title']} (posted: {old})")
            state["items"][iid] = {"t": now, "status": "skipped-duplicate-news"}
            continue
        # Two-source rule. TWO_SOURCE_RULE=claims (default): unconfirmed claims need a second outlet.
        # "all": every post needs a second outlet. "off": no check.
        rule = (os.getenv("TWO_SOURCE_RULE") or "claims").lower()
        also = corroborating(c, ALL_TITLES)
        if not also and (rule == "all" or (rule == "claims" and not review.get("confirmed", True))):
            print(f"[needs a second source] skipped: {c['title']}")
            state["items"][iid] = {"t": now, "status": "skipped-uncorroborated"}
            continue
        post = format_post(review, c, also)
        imgs = gather_images(review, text)
        if dry:
            print("----- DRY RUN -----\n" + post)
            if imgs:
                print("\n" + credits_line(imgs))
                print("\n".join(i["url"] for i in imgs))
            print("-------------------")
        else:
            card = None if imgs else make_card(review["headline"], review.get("category", "Other"), review.get("specs", []))
            publish(post, head_html(review), imgs, card)
            print(f"Posted: {c['title']} ({len(imgs)} images)")
            try:
                import whatsapp
                whatsapp.offer(sys.modules[__name__], state, review, c, also)
            except Exception as ex:  # a bonus; the post is already out
                print(f"[whatsapp] skipped: {type(ex).__name__}")
        if sysname:
            recent.append({"s": sysname, "t": now})
        state["items"][iid] = {"t": now, "status": "dry" if dry else "posted", "kind": "news", "source": c["source"],
                               "title": c["title"], "link": c["link"],
                               "headline": review["headline"], "system": sysname,
                               "category": review.get("category", "Other"), "country": review.get("country", "")}
        break
    else:
        print("No suitable item found.")
    if not dry:
        save_state(state)


def selftest():
    import more
    more.selftest()
    assert visible_len('<a href="https://x.test/long">ab</a> &amp; 🔫') == 7
    assert WHATSAPP_URL in format_post({"headline": "H", "summary": "S"}, {"link": "https://x.test/a", "source": "A"})
    assert still_in_service("The rifle entered service in 1974 and remains in service with several armies.")
    assert not still_in_service("The rifle was retired in 1990. It remains in service with a few units.")
    assert not still_in_service("A nuclear bomb. It remains in service.")
    assert not still_in_service("A rifle introduced in 1950, replaced in 1970.")
    # gun / bomb of the day
    _src = "The AK-47 rifle was introduced in 1947 and adopted in 1949. Variants appeared in 1959 and 1974. Length 880 mm. Weight 3.8 kg."
    _p = {"headline": "AK-47: Soviet assault rifle", "intro": "A gas-operated rifle.", "history": "Adopted in 1949 and updated in 1959.",
          "timeline": ["1947: introduced", "1949: adopted", "1959: variant appeared", "1999: invented fact"],
          "specs": ["Length: 880 mm", "Weight: 9.9 kg"]}
    assert grounded_daily(_p, _src)
    assert _p["timeline"] == ["1947: introduced", "1949: adopted", "1959: variant appeared"] and _p["specs"] == ["Length: 880 mm"]
    _post, _ = format_daily(_p, {"category": "Small Arms", "country": "Russia"}, "https://en.wikipedia.org/wiki/AK-47", "gun")
    assert "GUN OF THE DAY" in _post and "#GunOfTheDay" in _post and "Educational purposes only" in _post
    assert not grounded_daily({"headline": "x", "intro": "y", "history": "In 1888 it began.", "timeline": ["1947: a", "1949: b"]}, _src)
    _ss = load_systems()
    assert sum(1 for x in _ss if x.get("kind") == "gun") >= 40 and sum(1 for x in _ss if x.get("kind") == "bomb") >= 20
    assert len({x["id"] for x in _ss}) == len(_ss)
    assert all(x["category"] in CATEGORY_EMOJI for x in _ss)
    # catch-up gate
    _now = dt.datetime(2026, 12, 21, 15, 0, tzinfo=IST)
    _t = lambda h, m=0: dt.datetime(2026, 12, 21, h, m, tzinfo=IST).timestamp()
    empty = {"items": {}}
    assert post_probability(empty, _now)[0] == 1.0                       # 15:00, nothing posted -> must post
    one = {"items": {"a": {"t": _t(8), "status": "posted", "kind": "news"}}}
    assert post_probability(one, _now)[0] == 1.0                         # still behind
    three = {"items": {k: {"t": _t(h), "status": "posted", "kind": "news"} for k, h in (("a", 8), ("b", 10), ("c", 12))}}
    assert post_probability(three, _now)[0] == POST_PROBABILITY          # on schedule
    recent = {"items": {"a": {"t": _t(14, 40), "status": "posted", "kind": "news"}}}
    assert post_probability(recent, _now)[0] == 0.0                      # 20 minutes ago -> wait
    seven = {"items": {str(i): {"t": _t(7 + i), "status": "posted", "kind": "news"} for i in range(7)}}
    assert post_probability(seven, _now)[0] == 0.0                       # daily cap
    weekly_only = {"items": {"p": {"t": _t(9), "status": "posted", "kind": "profile"}}}
    assert post_probability(weekly_only, _now)[0] == 1.0                 # weekly posts do not count
    src = "The missile has a range of 1,500 km and flies at Mach 5. Tested in 2025."
    ok = {"headline": "X missile tested", "summary": "Range is 1500 km at Mach 5.", "specs": ["Range: 1500 km", "Weight: 900 kg"]}
    assert grounded(ok, src) and ok["specs"] == ["Range: 1500 km"], ok
    bad = {"headline": "X", "summary": "Range is 2000 km.", "specs": []}
    assert not grounded(bad, src)
    c = {"link": "https://www.example.com/a?b=1&c=2", "source": "Example <News>"}
    post = format_post({"headline": "A & B <jet>", "summary": "Test.", "specs": ["Speed: Mach 2"],
                        "category": "Fighter & Combat Jets", "country": "India, France", "confirmed": False}, c)
    assert "&amp;" in post and "&lt;jet&gt;" in post and "#India" in post and "Claimed" in post, post
    assert KEYWORDS.search("India tests BrahMos missile") and not KEYWORDS.search("Senate passes budget bill")
    assert query_in_text("AK-47", "The AK 47 rifle fires 7.62 rounds") and not query_in_text("M16", "The AK 47 rifle")

    def mk(i, title, lic, w=2000, cats="Assault rifles"):
        return str(i), {"index": i, "title": title, "imageinfo": [{
            "thumburl": f"https://upload.wikimedia.org/{i}.jpg", "descriptionurl": f"https://commons.wikimedia.org/wiki/{i}",
            "mime": "image/jpeg", "width": w,
            "extmetadata": {"LicenseShortName": {"value": lic}, "Categories": {"value": cats}, "Artist": {"value": "<a href='#'>Jane Doe</a>"}}}]}
    fake = {"query": {"pages": dict([mk(1, "File:AK-47 rifle.jpg", "CC BY-SA 4.0"), mk(2, "File:AK-47 NC.jpg", "CC BY-NC 2.0"),
                                      mk(3, "File:Random tank.jpg", "CC0"), mk(4, "File:AK-47 small.jpg", "Public domain", 300),
                                      mk(5, "File:AK-47 flag.jpg", "CC BY 2.0"), mk(6, "File:AK-47 left.jpg", "Public domain")])}}
    got = parse_commons(fake, "AK-47", 5)
    assert [g["url"][-5:] for g in got] == ["1.jpg", "6.jpg"], got
    assert got[0]["artist"] == "Jane Doe"

    # photos must show the weapon itself, not something that shares its name
    def picks(query, *photos):
        d = {"query": {"pages": dict(mk(i, "File:" + t + ".jpg", "CC0", cats=c) for i, (t, c) in enumerate(photos, 1))}}
        return [int(g["url"][:-4].rsplit("/", 1)[1]) for g in parse_commons(d, query, 9)]
    assert picks("CAESAR", ("Octavius Caesar Augustus from Twelve Caesars on Horseback MET DP-1341-001", "Engravings in the Metropolitan Museum"),
                 ("Ceiling of Caesar Augustus speaks with essays", "Vatican Museums"),
                 ("CAESAR self-propelled howitzer", "CAESAR howitzer|Self-propelled artillery of France")) == [3]
    assert picks("WZT-3", ("WZT Wis\u0142a", "Television sets of Poland"), ("WZT Lazuryt", "WZT"),
                 ("WZT-3 at Kielce", "Armoured recovery vehicles of Poland")) == [3]
    assert picks("T-72", ("T-72M1 parade", "Tanks"), ("T72 tank", "Tanks"), ("T-720 tractor", "Army")) == [1, 2]
    assert picks("M1 Abrams", ("M16 rifle", "Rifles"), ("M1A2 on range", "Tanks")) == [2]
    assert picks("Glock 17", ("Glock 19", "Pistols"), ("Glock 17 Gen4", "Pistols")) == [2]
    assert picks("Meteor missile", ("Gloster Meteor", "Jet fighter aircraft"), ("Meteor on Gripen", "Air-to-air missiles")) == [2]
    assert picks("K9", ("K9 unit", "Military dogs"), ("K9 Thunder in Poland", "Self-propelled howitzers")) == [2]
    assert picks("Indian Navy underwater ROV", ("INS Vikrant Indian Navy", "Ships"), ("ROV on deck", "Naval equipment")) == [2]
    assert picks("Small Diameter Bombs", ("Small diameter bomb test", "Bombs")) == [1]
    assert picks("7.62×39mm", ("7.62x39mm FMJ", "Rifle cartridges"), ("7.62×39mm", "Cartridges"), ("7.62x51mm", "Cartridges")) == [1, 2]
    assert picks("7.62 NATO cartridge", ("7.62x39mm", "Cartridges"), ("7.62x51mm NATO", "Cartridges")) == [2]
    for q in ("Mark 48 torpedo", "Mk 48 torpedo"):
        assert picks(q, ("Mark 48 torpedo operators", "Torpedoes"), ("Mark 48 operators", "Maps of military equipment"),
                     ("Mk 48 torpedo maintenance 1982", "Torpedoes"), ("Mark 46 torpedo", "Torpedoes"), ("MK 48 Torpedo 2364", "Torpedoes")) == [3, 5]
    assert picks("Loitering munition", ("BXL-01 loitering munition of Z131 Factory", "Munitions")) == [1]

    # the same event from another website is not news again
    _n = time.time()
    def _posted(title, headline, system, days):
        return {"items": {"x": {"t": _n - days * 86400, "status": "posted", "kind": "news", "title": title, "headline": headline, "system": system}}}
    _am = ("Indian Navy Commissions ASW Shallow Water Craft INS Amini and Diving Support Craft",
           "Indian Navy Commissions ASW SWC INS Amini and Diving Support Craft DSC A22", "ins amini")
    _new = "Indian Navy Commissions ASW SWC \u2013 INS Amini and Diving Support Craft \u2013 DSC A22"
    assert same_news(_posted(*_am, 4), [_new], strict=True) and same_news(_posted(*_am, 4), [_new], "ins amini")
    assert not same_news(_posted(*_am, 40), [_new], strict=True)
    assert not same_news(_posted(*_am, 4), ["Indian Navy Commissions Submarine INS Vagsheer"], "ins vagsheer")
    _ag = _posted("India Tests Agni-V Ballistic Missile From Odisha Coast", "India Tests Agni-V Ballistic Missile", "agni v", 3)
    assert not same_news(_ag, ["India Tests Agni-P Ballistic Missile"], "agni p")
    _ka = _posted("KAAN-1 stealth fighter makes first flight near Ankara",
                  "KAAN-1 stealth fighter prototype completes first flight", "kaan 1", 1)
    assert same_news(_ka, ["Turkey Flies KAAN Stealth Fighter Prototype Built for Serial Production",
                           "Turkey Flies New KAAN Stealth Fighter Prototype"], "kaan")
    assert not same_news(_posted("France Orders More Rafale F4 Fighter Jets For Air Force", "", "", 3),
                         ["France Orders More Rafale F5 Fighter Jets For Air Force"], strict=True)

    # staging is the default target
    for k in ("CHANNEL_MODE", "TELEGRAM_STAGING_CHAT_ID", "TELEGRAM_CHAT_ID"):
        os.environ.pop(k, None)
    try:
        target_chat()
        raise AssertionError("staging without a staging chat must refuse")
    except RuntimeError:
        pass
    os.environ["TELEGRAM_STAGING_CHAT_ID"], os.environ["TELEGRAM_CHAT_ID"] = "@stage", "@live"
    assert target_chat() == "@stage"
    os.environ["CHANNEL_MODE"] = "live"
    assert target_chat() == "@live"

    # educational-only filter
    assert BUILD_PAT.search("How to 3D print a receiver") and not BUILD_PAT.search("India tests BrahMos missile")

    # weekly profile data and grounding
    systems = load_systems()
    assert len({s["id"] for s in systems}) == len(systems)
    assert all(s["category"] in CATEGORY_EMOJI and s["image_queries"] and s["title"] for s in systems)
    prof = {"headline": "AK-47 rifle", "intro": "Adopted in 1949.", "history": "Designed in 1947.",
            "specs": ["Weight: 4.3 kg", "Range: 9999 m"]}
    assert grounded_profile(prof, "AK-47 adopted 1949, designed 1947, weight 4.3 kg") and prof["specs"] == ["Weight: 4.3 kg"]
    assert not grounded_profile({"headline": "X", "intro": "Built in 1960.", "specs": []}, "adopted 1949")
    ppost, phead = format_profile(prof, systems[0], "https://en.wikipedia.org/wiki/AK-47")
    assert "WEAPON PROFILE" in ppost and "Wikipedia" in ppost and "#Russia" in ppost and "Educational purposes only" in ppost
    assert post.rstrip().endswith("Educational purposes only</i>"), post
    print(credits_line(got))
    print(post)
    # image safety: no casualty/aftermath photos, neutral shots ranked first
    p4 = dict([mk(4, "File:AK-47 view.jpg", "CC0")])
    p4["4"]["imageinfo"][0]["extmetadata"]["ImageDescription"] = {"value": "aftermath of a massacre"}
    pages = dict([mk(1, "File:AK-47 at museum.jpg", "CC0"), mk(2, "File:AK-47 victims.jpg", "CC0"), mk(3, "File:AK-47 plain.jpg", "CC0")])
    pages.update(p4)
    _ev = dt.datetime(2026, 12, 29, 22, 5, tzinfo=IST)
    _day = {"items": {str(i): {"t": _ev.timestamp() - 3600 * i, "status": "posted"} for i in (1, 2, 30)}}
    assert low_posts(_day, _ev) == 2 and low_posts(_day, _ev.replace(hour=21)) is None
    _day["items"]["3"] = {"t": _ev.timestamp() - 7200, "status": "posted", "kind": "gun"}
    assert low_posts(_day, _ev) is None

    def _ship(title):
        return {"query": {"pages": {"1": {"title": title, "index": 1, "imageinfo": [{
            "thumburl": "https://x/1.jpg", "mime": "image/jpeg", "width": 2000, "descriptionurl": "https://x",
            "extmetadata": {"LicenseShortName": {"value": "Public domain"}, "ImageDescription": {"value": "Navy missile"}}}]}}}}
    _bora = _ship("File:Bora missile corvette 2008 G3.jpg")
    assert not parse_commons(_bora, "Bora", 2, "missile") and parse_commons(_bora, "Bora", 2, "ship")
    assert parse_commons(_ship("File:Bora missile launcher parade.jpg"), "Bora", 2, "missile")
    assert country_tag("Türkiye") == country_tag("Turkey") == "Turkey" and country_tag("USA, India") == "UnitedStates"
    assert country_tag("Côte d'Ivoire") == "CôtedIvoire" and country_tag("") == ""
    got2 = parse_commons({"query": {"pages": pages}}, "AK-47", 5)
    assert [g["url"][-5:] for g in got2] == ["1.jpg", "3.jpg"], got2

    # two-source rule
    allt = [{"title": "India tests BrahMos extended range missile", "source": "A"},
            {"title": "BrahMos extended range missile tested by India", "source": "B"},
            {"title": "Senate passes budget bill after debate", "source": "C"}]
    assert corroborating(allt[0], allt) == ["B"] and corroborating(allt[2], allt) == []
    assert "Also reported by: B" in format_post({"headline": "H", "summary": "S", "category": "Missiles"}, {"link": "https://x.test/a", "source": "A"}, ["B"])

    import extras
    extras.selftest()
    import site_build
    site_build.selftest()
    import whatsapp
    whatsapp.selftest()
    print("selftest OK")



# Weekly posts must not repeat if a trigger fires twice (cron-job.org plus GitHub's own schedule, retries, test runs).
MIN_GAP_DAYS = {"chart": 5, "vote": 5, "thisday": 0.8, "gun": 0.8, "bomb": 0.8, "profile": 5, "compare": 5, "quiz": 5, "digest": 5, "stats": 5, "glossary": 1.5}


def weekly(mode, fn, force, dry):
    """Run a weekly post unless the same mode already posted within its minimum gap. --force overrides."""
    if not dry and not force:
        last = (load_state().get("last_weekly") or {}).get(mode, 0)
        if time.time() - last < MIN_GAP_DAYS[mode] * 86400:
            days = (time.time() - last) / 86400
            print(f"[repeat guard] '{mode}' already posted {days:.1f} days ago, skipping (use --force to override)")
            return
    before = SENT
    try:
        fn()
    finally:  # also after a crash: if part of the post is already out, a second trigger must not post again
        if not dry and SENT > before:
            st = load_state()
            st.setdefault("last_weekly", {})[mode] = time.time()
            save_state(st)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--profile", action="store_true", help="post the weekly weapon profile")
    ap.add_argument("--system", help="with --profile: profile this system id from systems.json")
    ap.add_argument("--compare", action="store_true", help="post a two-system comparison")
    ap.add_argument("--quiz", action="store_true", help="post a quiz poll")
    ap.add_argument("--digest", action="store_true", help="post the weekly digest")
    ap.add_argument("--gun", action="store_true", help="post the Gun of the Day")
    ap.add_argument("--bomb", action="store_true", help="post the Bomb of the Day")
    ap.add_argument("--chart", action="store_true", help="post the weekly cartridge size chart")
    ap.add_argument("--vote", action="store_true", help="post the vote for the next Gun/Bomb of the Day")
    ap.add_argument("--thisday", action="store_true", help="post 'on this day in weapons history'")
    ap.add_argument("--check-systems", action="store_true", help="verify every systems.json entry has a Wikipedia page and photos")
    ap.add_argument("--glossary", action="store_true", help="post a tech term explainer")
    ap.add_argument("--stats", action="store_true", help="send the weekly stats report to your private alert chat")
    ap.add_argument("--whatsapp-test", action="store_true", help="send yourself the latest WhatsApp-ready copy")
    ap.add_argument("--whatsapp-announce", action="store_true", help="post and pin the WhatsApp channel link once")
    ap.add_argument("--audit", type=int, metavar="N", help="print N random recent posts to check against sources")
    a = ap.parse_args()
    try:
        if a.selftest:
            selftest()
        elif a.audit:
            import extras
            extras.run_audit(a.audit)
        elif a.whatsapp_announce:
            import whatsapp
            whatsapp.announce(sys.modules[__name__], a.dry_run)
        elif a.whatsapp_test:
            import whatsapp
            whatsapp.resend_latest(sys.modules[__name__], a.dry_run)
        elif a.chart:
            import more
            weekly("chart", lambda: more.run_chart(a.dry_run), a.force, a.dry_run)
        elif a.vote:
            import more
            weekly("vote", lambda: more.run_vote(a.dry_run), a.force, a.dry_run)
        elif a.thisday:
            import more
            weekly("thisday", lambda: more.run_thisday(a.dry_run), a.force, a.dry_run)
        elif a.check_systems:
            check_systems()
        elif a.gun:
            weekly("gun", lambda: run_daily("gun", a.dry_run, a.system), a.force or bool(a.system), a.dry_run)
        elif a.bomb:
            weekly("bomb", lambda: run_daily("bomb", a.dry_run, a.system), a.force or bool(a.system), a.dry_run)
        elif a.profile:
            weekly("profile", lambda: run_profile(a.dry_run, a.system), a.force or bool(a.system), a.dry_run)
        elif a.compare:
            import extras
            weekly("compare", lambda: extras.run_compare(a.dry_run), a.force, a.dry_run)
        elif a.quiz:
            import extras
            weekly("quiz", lambda: extras.run_quiz(a.dry_run), a.force, a.dry_run)
        elif a.digest:
            import extras
            weekly("digest", lambda: extras.run_digest(a.dry_run), a.force, a.dry_run)
        elif a.glossary:
            import extras
            weekly("glossary", lambda: extras.run_glossary(a.dry_run), a.force, a.dry_run)
        elif a.stats:
            import extras
            weekly("stats", lambda: extras.run_stats(a.dry_run), a.force, a.dry_run)
        else:
            run(a.force, a.dry_run)
            few = None if a.dry_run else low_posts(load_state())
            if few is not None:
                alert("lowposts", f"Only {few} post(s) went out today (normal: 6 or more). Check the Actions log.")
    except Exception as ex:
        if not (a.selftest or a.dry_run or a.audit or a.check_systems):
            alert("crash", f"run crashed: {type(ex).__name__}: {ex}")
        raise
    if GEMINI_FAILED and not SENT and not (a.selftest or a.dry_run or a.audit or a.check_systems):
        alert("gemini", "Nothing was posted because Gemini did not answer.")
        print("::error::Nothing was posted because Gemini did not answer. See the [gemini] lines above.")
        sys.exit(1)  # show the run as failed instead of green
