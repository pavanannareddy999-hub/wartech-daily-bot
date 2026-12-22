"""Extra series: cartridge size chart, 'vote for the next weapon' poll, 'on this day in weapons history'.
Every fact comes from Wikipedia text (CC BY-SA 4.0). Nothing is invented or computed by the model."""
import datetime as dt
import html
import io
import random
import re
import time

import bot

# ---------------------------------------------------------------- cartridge size chart
def _param(infobox, key):
    m = re.search(r"^\|\s*" + key + r"\s*=\s*(.*)$", infobox, re.I | re.M)
    return m.group(1) if m else ""


def _mm(value):
    m = re.search(r"\{\{\s*(?:convert|cvt)\s*\|\s*([\d.]+)\s*\|\s*mm", value, re.I) or re.search(r"([\d.]+)\s*mm", value)
    try:
        return float(m.group(1)) if m else None
    except ValueError:
        return None


def parse_dims(src):
    """Case length, overall length, bullet diameter (and base diameter if given) in mm, from the infobox only."""
    i = src.find("INFOBOX (wikitext):")
    box = src[i:] if i >= 0 else ""
    d = {"case": _mm(_param(box, "case_length")), "oal": _mm(_param(box, "length")),
         "bullet": _mm(_param(box, "bullet")), "base": _mm(_param(box, "base"))}
    if not (d["case"] and d["oal"] and d["bullet"]) or d["oal"] < d["case"] or d["oal"] > 200 or d["bullet"] > 40:
        return None
    return d


def render_chart(items, channel):
    from PIL import Image, ImageDraw
    import extras
    W, H = 1280, 720
    img = Image.new("RGB", (W, H), "#0b1220")
    dr = ImageDraw.Draw(img)
    dr.text((60, 36), "CARTRIDGE SIZE CHART", font=extras._font(44, True), fill="#f8fafc")
    dr.text((60, 92), "Drawn to the same scale, from published dimensions", font=extras._font(24), fill="#94a3b8")
    base_y, top = 520, 150
    scale = (base_y - top) / max(it["oal"] for it in items)
    slot = (W - 120) / len(items)
    for k, it in enumerate(items):
        cx = 60 + slot * (k + 0.5)
        bw = it["bullet"] * scale
        cw = (it["base"] or it["bullet"] * 1.4) * scale
        ch = it["case"] * scale
        oal = it["oal"] * scale
        case_top = base_y - ch
        dr.rounded_rectangle((cx - cw / 2, case_top, cx + cw / 2, base_y), radius=max(2, cw * 0.08), fill="#c9a227")
        bt = base_y - oal
        dr.rectangle((cx - bw / 2, bt + bw * 0.9, cx + bw / 2, case_top + 2), fill="#b87333")
        dr.pieslice((cx - bw / 2, bt, cx + bw / 2, bt + bw * 1.8), 180, 360, fill="#b87333")
        f1, f2 = extras._font(30, True), extras._font(22)
        w1 = dr.textlength(it["name"], font=f1)
        dr.text((cx - w1 / 2, base_y + 24), it["name"], font=f1, fill="#f8fafc")
        for n, line in enumerate((f"Length {it['oal']:g} mm", f"Case {it['case']:g} mm", f"Bullet {it['bullet']:g} mm")):
            wl = dr.textlength(line, font=f2)
            dr.text((cx - wl / 2, base_y + 66 + n * 28), line, font=f2, fill="#94a3b8")
    dr.text((60, H - 40), f"{channel}  |  Source: Wikipedia (CC BY-SA 4.0)  |  Educational purposes only",
            font=extras._font(20), fill="#64748b")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def run_chart(dry):
    state = bot.load_state()
    carts = [x for x in bot.load_systems() if x["id"].startswith("cart-")]
    random.shuffle(carts)
    items, links = [], []
    for c in carts:
        if len(items) == 5:
            break
        try:
            url, src = bot.wiki_source(c["title"])
        except Exception as ex:
            print(f"[chart fetch fail] {c['title']}: {ex}")
            continue
        d = parse_dims(src)
        if not d:
            print(f"[chart skip, dimensions not in infobox] {c['title']}")
            continue
        items.append({"name": c["name"], **d})
        links.append((c["name"], url))
    if len(items) < 3:
        print("Not enough cartridges with published dimensions for a chart.")
        return
    items.sort(key=lambda x: x["oal"])
    png = render_chart(items, bot.os.getenv("CHANNEL_NAME", "WarTech Daily"))
    esc = html.escape
    lines = ["📏 <b>CARTRIDGE SIZE CHART</b>", "Drawn to the same scale, shortest to longest:", ""]
    lines += [f"▪️ {esc(i['name'])}: length {i['oal']:g} mm, case {i['case']:g} mm, bullet {i['bullet']:g} mm" for i in items]
    lines += ["", "🔗 " + " | ".join(f'<a href="{esc(u, quote=True)}">{esc(n)}</a>' for n, u in links),
              "Source: Wikipedia (CC BY-SA 4.0)", bot.DISCLAIMER]
    caption = "\n".join(lines)[:1024]
    if dry:
        print("----- DRY RUN (chart) -----\n" + caption + f"\n[image {len(png)} bytes]")
        return
    bot.tg_upload_photo(bot.target_chat(), png, caption)
    bot.record(state, "chart", str(int(time.time())), "Cartridge size chart", links[0][1], "Ammunition")
    bot.save_state(state)
    print("Posted cartridge chart")


# ---------------------------------------------------------------- vote for the next weapon
def pick_winner(options):
    """options: list of {'text','voter_count'}; returns the winning index or None when nobody voted or it is a tie."""
    best = max(o.get("voter_count", 0) for o in options)
    if best <= 0:
        return None
    top = [i for i, o in enumerate(options) if o.get("voter_count", 0) == best]
    return top[0] if len(top) == 1 else None


def run_vote(dry):
    state = bot.load_state()
    systems = bot.load_systems()
    by_id = {x["id"]: x for x in systems}
    notes = []
    prev = state.get("vote")
    if prev and not dry:
        try:
            res = bot.tg("stopPoll", {"chat_id": prev["chat"], "message_id": prev["message_id"]})["result"]
            w = pick_winner(res.get("options", []))
            if w is not None and w < len(prev["ids"]):
                wid = prev["ids"][w]
                state.setdefault("priority", {})[prev["kind"]] = wid
                notes.append(f"🗳 Last week's vote: <b>{html.escape(by_id[wid]['name'])}</b> won. It is coming up as a "
                             f"{prev['kind'].title()} of the Day.")
        except Exception as ex:
            print(f"[stopPoll failed] {ex}")
    kind = "gun" if dt.date.today().isocalendar()[1] % 2 == 0 else "bomb"
    used = set(state.get(f"daily_{kind}", []))
    pool = [x for x in systems if x.get("kind") == kind and x.get("in_service") and x["id"] not in used and x["category"] != "Ammunition"]
    random.shuffle(pool)
    opts = pool[:4]
    if len(opts) < 2:
        print("Not enough unused entries for a vote.")
        return
    q = f"Vote: which {kind} should be our next {kind.title()} of the Day?"
    if dry:
        print("----- DRY RUN (vote) -----\n" + q + "\n" + "\n".join(o["name"] for o in opts))
        return
    if notes:
        bot.tg("sendMessage", {"chat_id": bot.target_chat(), "text": "\n".join(notes) + "\n" + bot.DISCLAIMER, "parse_mode": "HTML"})
    chat = bot.target_chat()
    res = bot.tg("sendPoll", {"chat_id": chat, "question": q, "options": [o["name"][:100] for o in opts], "is_anonymous": True})
    state["vote"] = {"chat": chat, "message_id": res["result"]["message_id"], "kind": kind, "ids": [o["id"] for o in opts]}
    bot.save_state(state)
    print(f"Posted vote ({kind})")


# ---------------------------------------------------------------- on this day in weapons history
NOUNS = re.compile(r"\b(rifle|pistol|revolver|machine gun|submachine gun|firearm|cannon|howitzer|bomb|grenade|missile|rocket|"
                   r"torpedo|cartridge|bullet|ammunition|artillery|tank|bomber|fighter|drone|submarine|aircraft carrier|destroyer|"
                   r"helicopter|warplane|radar)s?\b", re.I)
VERBS = re.compile(r"\b(introduc\w*|adopt\w*|invent\w*|patent\w*|unveil\w*|first (?:flight|test|launch|fired|successful)\w*|"
                   r"test(?:ed|s)?|develop\w*|commission\w*|enter(?:s|ed) service|design\w*|demonstrat\w*|launch\w*|maiden)\b", re.I)
AVOID = re.compile(r"\b(kill\w*|dead|death|died|massacre|attack\w*|invad\w*|invasion|battle|war|bombing|bombed|shot down|crash\w*|"
                   r"sink\w*|sunk|assassinat\w*|siege|explosion|disaster|victims?|executed|captur\w*|surrender\w*|hostage\w*|"
                   r"terror\w*|nuclear|atomic|thermonuclear|hydrogen bomb|chemical|gas)\b", re.I)


def day_events(extract):
    """Lines of the form '1949 – text' from the Events section of a Wikipedia day page."""
    out, on = [], False
    for line in extract.splitlines():
        t = line.strip()
        if re.fullmatch(r"Events", t):
            on = True
            continue
        if on and re.fullmatch(r"(Births|Deaths|Holidays and observances)", t):
            break
        m = re.match(r"^(\d{4})\s*[–—-]\s*(.+)$", t)
        if on and m and int(m.group(1)) >= 1800:
            out.append((int(m.group(1)), m.group(2).strip()))
    return out


def pick_events(events, limit=3):
    ok = [(y, t) for y, t in events if NOUNS.search(t) and VERBS.search(t) and not AVOID.search(t) and len(t) <= 260]
    random.shuffle(ok)
    return sorted(ok[:limit])


def run_thisday(dry):
    import requests
    today = dt.datetime.now(bot.IST)
    title = f"{today.strftime('%B')} {today.day}"
    r = requests.get(bot.WIKI_API, headers=bot.UA, timeout=25, params={
        "action": "query", "redirects": 1, "titles": title, "prop": "extracts|info", "explaintext": 1,
        "exsectionformat": "plain", "inprop": "url", "format": "json", "formatversion": 2})
    r.raise_for_status()
    page = r.json()["query"]["pages"][0]
    picked = pick_events(day_events(page.get("extract", "")))
    if not picked:
        print(f"No weapons-technology events found on the {title} page. Nothing posted.")
        return
    esc = html.escape
    lines = [f"📅 <b>On this day in weapons history</b> ({esc(title)})", ""]
    lines += [f"▪️ <b>{y}</b>: {esc(t)}" for y, t in picked]
    lines += ["", f'🔗 <a href="{esc(page.get("fullurl", ""), quote=True)}">Source: Wikipedia, {esc(title)} (CC BY-SA 4.0)</a>', bot.DISCLAIMER]
    post = "\n".join(lines)
    if dry:
        print("----- DRY RUN (thisday) -----\n" + post)
        return
    bot.tg("sendMessage", {"chat_id": bot.target_chat(), "text": post, "parse_mode": "HTML", "disable_web_page_preview": True})
    state = bot.load_state()
    bot.record(state, "thisday", str(today.date()), f"On this day: {title}", page.get("fullurl", ""), "History")
    bot.save_state(state)
    print("Posted on-this-day")


def selftest():
    box = ("INFOBOX (wikitext):\n{{Infobox firearm cartridge\n| case_length = {{convert|45|mm|in}}\n"
           "| length = 57.4 mm (2.26 in)\n| bullet = {{convert|5.7|mm|in}}\n| base = 9.6 mm\n}}")
    d = parse_dims(box)
    assert d == {"case": 45.0, "oal": 57.4, "bullet": 5.7, "base": 9.6}, d
    assert parse_dims("INFOBOX (wikitext):\n| length = 20 mm\n") is None
    png = render_chart([{"name": "A", **d}, {"name": "B", "case": 51.0, "oal": 69.0, "bullet": 7.8, "base": 11.9},
                        {"name": "C", "case": 18.0, "oal": 29.7, "bullet": 9.0, "base": 9.9}], "TEST")
    assert png[:4] == b"\x89PNG"
    assert pick_winner([{"voter_count": 0}, {"voter_count": 0}]) is None
    assert pick_winner([{"voter_count": 3}, {"voter_count": 9}, {"voter_count": 1}]) == 1
    assert pick_winner([{"voter_count": 5}, {"voter_count": 5}]) is None
    ex = ("Events\n1949 – The AK-47 rifle is adopted by the army.\n1943 – Troops killed in battle with a tank.\n"
          "1970 – The first flight of a new fighter aircraft design takes place.\n1650 – A rifle is invented.\n"
          "1980 – A famous singer releases an album.\nBirths\n1990 – Someone born with a rifle.\n")
    ev = day_events(ex)
    assert [y for y, _ in ev] == [1949, 1943, 1970, 1980], ev
    got = pick_events(ev, 5)
    assert [y for y, _ in got] == [1949, 1970], got
