"""WhatsApp-ready copies of WarTech Daily's news posts, sent privately to the owner on Telegram.

WhatsApp has no official API for posting to Channels, so the last step (paste into the channel) stays manual.
No Gemini calls, no WhatsApp account access. A failure here never affects the Telegram channel.
The image is always the bot's own card, so no Wikimedia photo credits need to be carried over.
"""
import html
import os
import re

import requests

DAYPARTS = (13, 18)      # hours IST: before 13:00 / 13:00-18:00 / after 18:00, one story from each
CHANNEL_URL = os.getenv("CHANNEL_URL") or "https://t.me/wartechdaily"


def per_day():
    """Repo variable WHATSAPP_PER_DAY (default 3, 0 = off)."""
    try:
        return max(0, int(os.getenv("WHATSAPP_PER_DAY") or 3))
    except ValueError:
        return 3


def daypart(now):
    return sum(now.hour >= h for h in DAYPARTS)


def sent_today(state, now):
    w = state.get("whatsapp") or {}
    return w.get("sent", []) if w.get("date") == now.strftime("%Y-%m-%d") else []


def wanted(state, now):
    sent = sent_today(state, now)
    return len(sent) < per_day() and (per_day() > 3 or daypart(now) not in sent)


def plain(s):
    """Drop characters WhatsApp would read as formatting."""
    return re.sub(r"\s+", " ", re.sub(r"[*~`]", "", s or "")).strip()


def build_text(bot, review, c, also=None):
    emoji = bot.CATEGORY_EMOJI.get(review.get("category"), bot.CATEGORY_EMOJI["Other"])
    lines = [] if review.get("confirmed", True) else ["⚠️ _Claimed / unconfirmed_"]
    lines += [f"{emoji} *{plain(review['headline'])}*", "", plain(review["summary"])]
    if review.get("specs"):
        lines += [""] + [f"▪️ {plain(s)}" for s in review["specs"][:4]]
    lines += ["", f"🔗 Source: {plain(c['source'])}", c["link"]]
    if also:
        lines.append("🗞 Also reported by: " + plain(", ".join(also[:3])))
    lines += ["ℹ️ _Educational purposes only_", "", f"📢 More on Telegram: {CHANNEL_URL}"]
    return "\n".join(lines)


def send(text, image):
    """DM the owner: card + text in a code block, so one tap copies the whole text."""
    chat, tok = os.getenv("TELEGRAM_ALERT_CHAT_ID"), os.getenv("TELEGRAM_BOT_TOKEN")
    if not (chat and tok):
        print("[whatsapp] skipped: TELEGRAM_ALERT_CHAT_ID is not set")
        return False
    body = f"<pre>{html.escape(text, quote=False)}</pre>"
    api = f"https://api.telegram.org/bot{tok}/"
    fits = len(text) <= 1000
    if image:
        data = {"chat_id": chat}
        if fits:
            data.update({"caption": body, "parse_mode": "HTML"})
        r = requests.post(api + "sendPhoto", timeout=60, data=data, files={"photo": ("card.png", image, "image/png")})
        if fits and r.ok:
            return True
    r = requests.post(api + "sendMessage", timeout=30, json={
        "chat_id": chat, "text": body, "parse_mode": "HTML", "disable_web_page_preview": True})
    if not r.ok:
        print(f"[whatsapp] copy failed: {r.status_code} {r.text[:200]}")
    return bool(r.ok)


def offer(bot, state, review, c, also, now=None):
    """Called right after a news post went out. Uses a daily place only if the DM was delivered."""
    try:
        now = now or bot.dt.datetime.now(bot.IST)
        if (os.getenv("CHANNEL_MODE") or "staging").lower() != "live" or not wanted(state, now):
            return
        text = build_text(bot, review, c, also)
        card = bot.make_card(review["headline"], review.get("category", "Other"), review.get("specs", []))
        if send(text, card):
            state["whatsapp"] = {"date": now.strftime("%Y-%m-%d"), "sent": sent_today(state, now) + [daypart(now)],
                                 "last": {"text": text, "headline": review["headline"],
                                          "category": review.get("category", "Other"), "specs": review.get("specs", [])}}
            print("[whatsapp] copy sent to you")
    except Exception as ex:      # a bonus; the Telegram post is already out
        print(f"[whatsapp] skipped: {type(ex).__name__}")


def resend_latest(bot, dry):
    """--whatsapp-test: send the last copy again (or the newest headline if none was made yet)."""
    state = bot.load_state()
    last = (state.get("whatsapp") or {}).get("last")
    if not last:
        news = [v for v in state["items"].values() if v.get("status") == "posted" and v.get("kind", "news") == "news"
                and v.get("headline") and v.get("link")]
        if not news:
            print("[whatsapp] no news post yet")
            return
        v = max(news, key=lambda v: v["t"])
        rev = {"headline": v["headline"], "category": v.get("category", "Other"),
               "summary": "(Test copy: real copies include the summary and specs here.)"}
        last = {"text": build_text(bot, rev, {"source": v.get("source", "Source"), "link": v["link"]}),
                "headline": v["headline"], "category": rev["category"], "specs": []}
    if dry:
        print("----- DRY RUN (WhatsApp copy) -----\n" + last["text"])
        return
    if not send(last["text"], bot.make_card(last["headline"], last["category"], last["specs"])):
        raise RuntimeError("WhatsApp test copy was not delivered. Check TELEGRAM_ALERT_CHAT_ID and that you pressed Start.")


def announce(bot, dry):
    """--whatsapp-announce: post the WhatsApp channel link once in the Telegram channel and pin it."""
    text = ("💬 <b>WarTech Daily is now on WhatsApp!</b>\nGet the day's top weapons technology stories there, up to 3 a "
            f"day. Educational purposes only.\n👉 {bot.WHATSAPP_URL}")
    if dry:
        print("----- DRY RUN (announcement) -----\n" + text)
        return
    chat = bot.target_chat()
    mid = bot.tg("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML"})["result"]["message_id"]
    try:
        bot.tg("pinChatMessage", {"chat_id": chat, "message_id": mid, "disable_notification": True})
        print(f"Announcement posted and pinned: message {mid}")
    except Exception as ex:
        print(f"Announcement posted (message {mid}) but NOT pinned (give the bot 'Pin messages'): {ex}")


def selftest():
    global send
    import bot
    at = lambda h: bot.dt.datetime(2026, 12, 21, h, 0, tzinfo=bot.IST)
    rev = {"headline": "AK-203 *trials* & tests", "summary": "It ran < 5 days.", "category": "Small Arms",
           "specs": ["Calibre: 7.62 mm"], "confirmed": False}
    c = {"source": "Example", "link": "https://x.test/a_b?c=1&d=2"}
    t = build_text(bot, rev, c, ["B"])
    assert "*AK-203 trials & tests*" in t and c["link"] in t and "Claimed / unconfirmed" in t
    assert "Educational purposes only" in t and "Also reported by: B" in t and "7.62 mm" in t
    keep, env, card = send, {k: os.environ.get(k) for k in ("CHANNEL_MODE", "WHATSAPP_PER_DAY")}, bot.make_card
    calls = []
    try:
        bot.make_card = lambda *a: b"img"
        send = lambda text, image: calls.append(text) or True
        os.environ.pop("WHATSAPP_PER_DAY", None)
        st = {"items": {}}
        os.environ["CHANNEL_MODE"] = "staging"
        offer(bot, st, rev, c, None, at(9))
        assert not calls and "whatsapp" not in st                      # staging: no copies
        os.environ["CHANNEL_MODE"] = "live"
        for h in (9, 10, 14, 15, 19, 20):
            offer(bot, st, rev, c, None, at(h))
        assert len(calls) == 3 and st["whatsapp"]["sent"] == [0, 1, 2]  # one per part of the day
        assert wanted(st, at(9) + bot.dt.timedelta(days=1))            # resets next day
        os.environ["WHATSAPP_PER_DAY"] = "0"
        assert not wanted({}, at(9))
        os.environ.pop("WHATSAPP_PER_DAY")
        send = lambda *a: 1 / 0
        st2 = {"items": {}}
        offer(bot, st2, rev, c, None, at(9))                           # a failure never raises
        assert "whatsapp" not in st2
    finally:
        send, bot.make_card = keep, card
        for k, v in env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    print("whatsapp selftest OK")
