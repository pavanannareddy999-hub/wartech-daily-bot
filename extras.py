"""Extra features: spec-card image fallback, comparison posts, weekly quiz, weekly digest, audit.

Everything here reuses bot.py (state, Telegram, Gemini, Wikipedia, Commons) and keeps the same
accuracy rule: numbers in generated text must appear in the source text.
"""
import html
import io
import itertools
import os
import random
import re
import time

from PIL import Image, ImageDraw, ImageFont

import bot
from bot import CATEGORY_EMOJI, numbers_in

CHANNEL_NAME = os.getenv("CHANNEL_NAME", "WAR TECH")
CROSSPROMO = os.getenv("CROSSPROMO_LINE", "🤖 Also follow AI Drop for daily AI news: @aidrop_daily")

ACCENT = {
    "Missiles": (230, 90, 70), "Rockets & Artillery": (235, 140, 50), "Fighter & Combat Jets": (80, 160, 235),
    "Drones & UAVs": (120, 200, 140), "Naval Systems": (70, 130, 200), "Armored Vehicles": (170, 160, 90),
    "Small Arms": (200, 170, 80), "Air Defense": (150, 110, 220), "Hypersonic & Space": (90, 200, 220),
    "Electronic Warfare": (220, 100, 180), "Helicopters": (110, 190, 170),
}


# ---------------------------------------------------------------- spec card (no-photo fallback)
def _font(size, bold=False):
    names = (["DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"] if bold else []) + ["DejaVuSans.ttf", "LiberationSans-Regular.ttf"]
    for n in names:
        for d in ("", "/usr/share/fonts/truetype/dejavu/", "/usr/share/fonts/truetype/liberation/"):
            try:
                return ImageFont.truetype(d + n, size)
            except OSError:
                pass
    return ImageFont.load_default(size)


def _wrap(draw, text, font, max_w):
    lines, cur = [], ""
    for word in str(text).split():
        trial = (cur + " " + word).strip()
        if draw.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def render_card(headline, category, specs, w=1280, h=720):
    """Own-made branded graphic: no licensing risk, used when no free photo is found."""
    img = Image.new("RGB", (w, h), (15, 19, 27))
    d = ImageDraw.Draw(img)
    accent = ACCENT.get(category, (200, 160, 60))
    d.rectangle([0, 0, 18, h], fill=accent)
    d.text((70, 48), CHANNEL_NAME.upper(), font=_font(34, True), fill=accent)
    d.text((70, 100), (category or "").upper(), font=_font(28), fill=(150, 160, 175))
    y, f = 170, _font(60, True)
    for line in _wrap(d, headline, f, w - 140)[:3]:
        d.text((70, y), line, font=f, fill=(240, 244, 250))
        y += 76
    y += 20
    fs = _font(34)
    for s in (specs or [])[:5]:
        lines = _wrap(d, s, fs, w - 170)
        if lines:
            d.text((70, y), "•  " + lines[0], font=fs, fill=(200, 208, 220))
            y += 50
    d.text((70, h - 70), "Source-checked  •  Educational purposes only", font=_font(26), fill=(110, 120, 135))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


# ---------------------------------------------------------------- comparison post
COMPARE_PROMPT = """You compare two weapon systems for a Telegram channel (news and education only).
Use ONLY the two SOURCES below. Copy numbers exactly as written; never convert, round or calculate.
No instructions for building or modifying weapons. Neutral tone.

Return JSON only: {{"rows": [{{"label": "e.g. Range", "a": "value for A", "b": "value for B"}}, ...]}}
Up to 6 rows. Include a row only if BOTH values are explicitly stated in their own source.

SYSTEM A: {na}
SOURCE A:
{sa}

SYSTEM B: {nb}
SOURCE B:
{sb}
"""


def candidate_pairs(systems, used):
    out = []
    for a, b in itertools.combinations(systems, 2):
        if a["category"] != b["category"]:
            continue
        key = "|".join(sorted((a["id"], b["id"])))
        if key not in used:
            out.append((a, b, key))
    return out


def ground_rows(rows, src_a, src_b):
    na, nb = numbers_in(src_a), numbers_in(src_b)
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        label, a, b = (str(r.get(k, "")).strip() for k in ("label", "a", "b"))
        if label and a and b and numbers_in(a) <= na and numbers_in(b) <= nb:
            out.append({"label": label, "a": a, "b": b})
    return out[:6]


def format_compare(a, b, rows, url_a, url_b):
    esc = html.escape
    head = f"⚖️ <b>{esc(a['name'])} vs {esc(b['name'])}</b>"
    lines = [head, ""]
    for r in rows:
        lines += [f"<b>{esc(r['label'])}</b>", f"• {esc(a['name'])}: {esc(r['a'])}", f"• {esc(b['name'])}: {esc(r['b'])}", ""]
    cat = re.sub(r"[^A-Za-z0-9]", "", a["category"])
    lines.append(f"#Comparison #{cat}")
    lines.append(f'🔗 Sources: <a href="{esc(url_a, quote=True)}">{esc(a["name"])}</a> · '
                 f'<a href="{esc(url_b, quote=True)}">{esc(b["name"])}</a> (Wikipedia, CC BY-SA 4.0)')
    lines.append(bot.DISCLAIMER)
    return "\n".join(lines)[:4000], head


def run_compare(dry):
    state = bot.load_state()
    systems = bot.load_systems()
    used = set(state.get("compares", []))
    pairs = candidate_pairs(systems, used)
    if not pairs:
        state["compares"], pairs = [], candidate_pairs(systems, set())
    random.shuffle(pairs)
    for a, b, key in pairs[:3]:
        try:
            url_a, sa = bot.wiki_source(a["title"])
            url_b, sb = bot.wiki_source(b["title"])
            res = bot.gemini_json(COMPARE_PROMPT.format(na=a["name"], nb=b["name"], sa=sa[:6000], sb=sb[:6000]))
        except Exception as ex:
            print(f"[compare fail] {a['id']} vs {b['id']}: {ex}")
            continue
        rows = ground_rows(res.get("rows"), sa, sb)
        if len(rows) < 3:
            print(f"[compare skipped, too few verified rows] {a['id']} vs {b['id']}")
            continue
        post, head = format_compare(a, b, rows, url_a, url_b)
        imgs = bot.commons_search([a["image_queries"][0], b["image_queries"][0]])
        card = None if imgs else render_card(f"{a['name']} vs {b['name']}", a["category"],
                                             [f"{r['label']}: {r['a']} | {r['b']}" for r in rows[:4]])
        if dry:
            print("----- DRY RUN (compare) -----\n" + post)
            if imgs:
                print("\n" + bot.credits_line(imgs))
        else:
            bot.publish(post, head, imgs, card)
            state.setdefault("compares", []).append(key)
            bot.record(state, "compare", key.replace("|", "-"), f"{a['name']} vs {b['name']}", url_a, a["category"])
            print(f"Posted comparison: {a['name']} vs {b['name']}")
        break
    else:
        print("No comparison could be produced.")
    if not dry:
        bot.save_state(state)


# ---------------------------------------------------------------- weekly quiz
QUIZ_PROMPT = """Write ONE multiple-choice quiz question about the weapon system below for a Telegram channel
(news and education only).

STRICT RULES:
- The question must be answerable ONLY from the SOURCE. Never use outside knowledge.
- Exactly 4 options, exactly one correct. Wrong options must be clearly wrong according to the source;
  never make a wrong option that the source would also support.
- Copy numbers exactly as written in the source.
- Nothing about casualties or politics. Nothing about building or modifying weapons.
- explanation: one sentence from the source, max 150 characters.

Return JSON only: {{"question": "max 280 characters", "options": ["..", "..", "..", ".."],
"correct": 0, "explanation": ".."}}   (correct = index 0-3 of the right option)

SYSTEM: {name}
SOURCE:
{text}
"""


def validate_quiz(q, src):
    try:
        opts = [str(o).strip() for o in q["options"]]
        ci = int(q["correct"])
        question = str(q["question"]).strip()
        expl = str(q.get("explanation", "")).strip()
    except Exception:
        return None
    if len(opts) != 4 or len({o.lower() for o in opts}) != 4 or not 0 <= ci < 4:
        return None
    if not question or len(question) > 280 or any(not o or len(o) > 100 for o in opts):
        return None
    srcn = numbers_in(src)
    for t in (question, opts[ci], expl):  # wrong options may contain other numbers by design
        if not numbers_in(t) <= srcn:
            return None
    order = list(range(4))
    random.shuffle(order)
    return {"question": "🧠 " + question, "options": [opts[i] for i in order], "correct": order.index(ci),
            "explanation": (expl[:165].rstrip() + " (Wikipedia)")[:200]}


def run_quiz(dry):
    state = bot.load_state()
    systems = bot.load_systems()
    recent = set(state.get("quizzes", [])[-15:])
    pool = [s for s in systems if s["id"] not in recent] or systems
    random.shuffle(pool)
    for s in pool[:4]:
        try:
            _, src = bot.wiki_source(s["title"])
            raw = bot.gemini_json(QUIZ_PROMPT.format(name=s["name"], text=src[:8000]))
        except Exception as ex:
            print(f"[quiz fail] {s['id']}: {ex}")
            continue
        q = validate_quiz(raw, src)
        if not q:
            print(f"[quiz rejected] {s['id']}")
            continue
        if dry:
            print("----- DRY RUN (quiz) -----")
            print(q)
        else:
            bot.tg("sendPoll", {"chat_id": bot.target_chat(), "question": q["question"], "options": q["options"],
                                "type": "quiz", "correct_option_id": q["correct"],
                                "explanation": q["explanation"], "is_anonymous": True})
            state.setdefault("quizzes", []).append(s["id"])
            print(f"Posted quiz about {s['name']}")
        break
    else:
        print("No quiz could be produced.")
    if not dry:
        bot.save_state(state)


# ---------------------------------------------------------------- weekly digest
def build_digest(items, now, days=7):
    esc = html.escape
    posted = [v for v in items.values() if v.get("status") == "posted" and v.get("headline")
              and v.get("link") and v.get("kind", "news") == "news" and now - v["t"] < days * 86400]
    if len(posted) < 3:
        return None
    posted.sort(key=lambda v: v["t"], reverse=True)
    picked, per_cat = [], {}
    for v in posted:  # newest first, at most 2 per category so the recap is varied
        c = v.get("category", "Other")
        if per_cat.get(c, 0) >= 2:
            continue
        picked.append(v)
        per_cat[c] = per_cat.get(c, 0) + 1
        if len(picked) == 5:
            break
    for v in posted:  # not enough variety: top up with the newest remaining stories
        if len(picked) >= 5:
            break
        if v not in picked:
            picked.append(v)
    lines = ["📅 <b>Week in Weapons Tech</b>", "Five stories from this week, each linked to its source:", ""]
    for i, v in enumerate(picked, 1):
        e = CATEGORY_EMOJI.get(v.get("category"), "🎯")
        lines.append(f'{i}. {e} <a href="{esc(v["link"], quote=True)}">{esc(v["headline"])}</a>')
    lines += ["", CROSSPROMO, bot.DISCLAIMER]
    return "\n".join(lines)


def run_digest(dry):
    state = bot.load_state()
    text = build_digest(state["items"], time.time())
    if not text:
        print("Not enough posts this week for a digest.")
        return
    if dry:
        print("----- DRY RUN (digest) -----\n" + text)
        return
    chat = bot.target_chat()
    res = bot.tg("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True})
    try:
        bot.tg("pinChatMessage", {"chat_id": chat, "message_id": res["result"]["message_id"], "disable_notification": True})
    except Exception as ex:
        print(f"[pin failed, give the bot 'pin messages' admin right] {ex}")
    print("Posted weekly digest")


# ---------------------------------------------------------------- tech term explainer
GLOSSARY_PROMPT = """Explain the military technology term below for a general audience on a Telegram channel
(news and education only).

STRICT RULES:
- Use ONLY the SOURCE. Never use outside knowledge. Copy numbers exactly as written.
- No instructions for building or modifying weapons. Neutral tone.

Return JSON only: {{"definition": "2-3 simple sentences, max 70 words",
"example": "one sentence about a real system or use that the SOURCE mentions, or empty string",
"known_as": "common abbreviation if the SOURCE gives one, or empty string"}}

TERM: {term}
SOURCE:
{text}
"""


def load_glossary():
    with open(os.path.join(bot.ROOT, "glossary.json"), encoding="utf-8") as f:
        return __import__("json").load(f)


def ground_term(g, src):
    srcn = numbers_in(src)
    return bool(g.get("definition")) and all(numbers_in(g.get(k, "") or "") <= srcn for k in ("definition", "example"))


def format_term(t, g, url):
    esc = html.escape
    head = "📖 <b>TECH TERM</b>\n<b>" + esc(t["term"]) + "</b>"
    if g.get("known_as") and g["known_as"].lower() != t["term"].lower():
        head += f" ({esc(g['known_as'])})"
    lines = [head, "", esc(g["definition"].strip())]
    if g.get("example"):
        lines += ["", "💡 " + esc(g["example"].strip())]
    lines += ["", "#TechTerm", f'🔗 <a href="{esc(url, quote=True)}">Source: Wikipedia (CC BY-SA 4.0)</a>', bot.DISCLAIMER]
    return "\n".join(lines)[:4000], head


def run_glossary(dry):
    state = bot.load_state()
    terms = load_glossary()
    recent = set(state.get("terms", [])[-30:])
    pool = [t for t in terms if t["id"] not in recent] or terms
    random.shuffle(pool)
    for t in pool[:4]:
        try:
            url, src = bot.wiki_source(t["title"])
            if len(src) < 500:
                continue
            g = bot.gemini_json(GLOSSARY_PROMPT.format(term=t["term"], text=src[:8000]))
        except Exception as ex:
            print(f"[glossary fail] {t['id']}: {ex}")
            continue
        if not ground_term(g, src):
            print(f"[glossary ungrounded] {t['id']}")
            continue
        post, head = format_term(t, g, url)
        imgs = bot.commons_search([t["title"]])[:2]
        card = None if imgs else render_card(t["term"], "Tech Term", [])
        if dry:
            print("----- DRY RUN (term) -----\n" + post)
        else:
            bot.publish(post, head, imgs, card)
            state.setdefault("terms", []).append(t["id"])
            bot.record(state, "term", t["id"], t["term"], url, "Tech Term")
            print(f"Posted term: {t['term']}")
        break
    else:
        print("No term could be produced.")
    if not dry:
        bot.save_state(state)


# ---------------------------------------------------------------- weekly stats (private report)
def compute_stats(items, now, days=7):
    from collections import Counter
    recent = [v for v in items.values() if now - v.get("t", 0) < days * 86400]
    by_status = Counter(v.get("status", "?") for v in recent)
    posted = [v for v in recent if v.get("status") == "posted"]
    return {
        "posted_by_kind": Counter(v.get("kind", "news") for v in posted),
        "news_by_category": Counter(v.get("category", "Other") for v in posted if v.get("kind", "news") == "news"),
        "news_by_source": Counter(v["source"] for v in posted if v.get("source")),
        "rejections": Counter({k: n for k, n in by_status.items() if k.startswith("skipped")}),
        "posted": len(posted),
    }


def format_stats(st):
    def fmt(c, n=6):
        return ", ".join(f"{k} {v}" for k, v in c.most_common(n)) or "none"
    rej = sum(st["rejections"].values())
    seen = rej + st["posted_by_kind"].get("news", 0)
    pct = f"{100 * rej // seen}%" if seen else "n/a"
    return "\n".join([
        "War-tech bot, last 7 days",
        f"Posted: {st['posted']} ({fmt(st['posted_by_kind'])})",
        f"News by category: {fmt(st['news_by_category'])}",
        f"News by source: {fmt(st['news_by_source'])}",
        f"Rejected articles: {rej} of {seen} reviewed ({pct}). Reasons: {fmt(st['rejections'])}",
        "If one reason dominates (for example skipped-ungrounded), review the filters. If a source is missing, check its feed.",
    ])


def run_stats(dry):
    state = bot.load_state()
    text = format_stats(compute_stats(state["items"], time.time()))
    chat = os.getenv("TELEGRAM_ALERT_CHAT_ID")
    if dry or not chat:
        print(text)
        if not dry:
            print("(Set TELEGRAM_ALERT_CHAT_ID to receive this privately.)")
        return
    bot.tg("sendMessage", {"chat_id": chat, "text": text})


# ---------------------------------------------------------------- audit helper
def run_audit(n):
    """Print a random sample of recently posted items so you can check each one against its source."""
    state = bot.load_state()
    now = time.time()
    posted = [v for v in state["items"].values() if v.get("status") == "posted" and v.get("headline") and now - v["t"] < 30 * 86400]
    random.shuffle(posted)
    for v in posted[:n]:
        print(f"- {v['headline']}\n  source: {v['link']}\n")
    print(f"{min(n, len(posted))} of {len(posted)} posts from the last 30 days. Open each source and confirm every claim and number.")


# ---------------------------------------------------------------- tests
def selftest():
    png = render_card("Tejas light combat aircraft enters service " * 2, "Fighter & Combat Jets", ["Range: 3000 km"] * 6)
    assert png[:4] == b"\x89PNG" and len(png) > 5000

    src = "Range is 1500 km. Introduced 1949. Speed 900 km/h."
    q = {"question": "When was it introduced?", "options": ["1949", "1955", "1961", "1970"], "correct": 0,
         "explanation": "Introduced in 1949."}
    v = validate_quiz(dict(q), src)
    assert v and v["options"][v["correct"]] == "1949" and len(v["explanation"]) <= 200
    assert validate_quiz({**q, "explanation": "Introduced in 1951."}, src) is None
    assert validate_quiz({**q, "options": ["1949", "1949", "1961", "1970"]}, src) is None

    rows = ground_rows([{"label": "Range", "a": "1500 km", "b": "900 km"},
                        {"label": "Speed", "a": "700 km/h", "b": "2 km"}], src, "range 900 km")
    assert len(rows) == 1 and rows[0]["label"] == "Range"

    systems = bot.load_systems()
    pairs = candidate_pairs(systems, set())
    assert pairs and all(a["category"] == b["category"] for a, b, _ in pairs)
    assert not any(k == pairs[0][2] for _, _, k in candidate_pairs(systems, {pairs[0][2]}))

    a, b = systems[0], systems[1]
    post, head = format_compare(a, b, [{"label": "Weight", "a": "4.3 kg", "b": "3.6 kg"}], "https://en.wikipedia.org/wiki/A", "https://en.wikipedia.org/wiki/B")
    assert "vs" in head and "#Comparison" in post and post.rstrip().endswith("Educational purposes only</i>")

    now = time.time()
    items = {str(i): {"t": now - i * 3600, "status": "posted", "headline": f"H{i} & co", "link": f"https://x/{i}",
                      "category": "Missiles" if i < 3 else "Air Defense"} for i in range(6)}
    d = build_digest(items, now)
    assert d and d.count("<a href") == 5 and "aidrop" in d and "&amp;" in d
    assert build_digest({}, now) is None
    items["p"] = {"t": now, "status": "posted", "kind": "profile", "headline": "Profile item", "link": "https://x/p", "category": "Small Arms"}
    assert "Profile item" not in build_digest(items, now)  # digest lists news only

    # tech term explainer
    g = {"definition": "A radar with 3 modules.", "example": "", "known_as": "AESA"}
    assert ground_term(dict(g), "radar with 3 modules") and not ground_term({"definition": "Has 9 modules."}, "radar with 3 modules")
    tp, th = format_term({"term": "AESA radar", "title": "Active electronically scanned array"}, g, "https://en.wikipedia.org/wiki/X")
    assert "TECH TERM" in tp and "(AESA)" in tp and "#TechTerm" in tp and "Educational purposes only" in tp
    assert "Educational purposes only" in build_digest(items, now)
    gl = load_glossary()
    assert len({t["id"] for t in gl}) == len(gl) and all(t["term"] and t["title"] for t in gl)

    # weekly stats
    st_items = {"1": {"t": now, "status": "posted", "kind": "news", "category": "Missiles", "source": "A"},
                "2": {"t": now, "status": "skipped-irrelevant"}, "3": {"t": now, "status": "skipped-ungrounded"},
                "4": {"t": now - 30 * 86400, "status": "posted", "kind": "news", "source": "OLD"}}
    st = compute_stats(st_items, now)
    assert st["posted"] == 1 and sum(st["rejections"].values()) == 2 and "OLD" not in format_stats(st)
    assert "66%" in format_stats(st)
