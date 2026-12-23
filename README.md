# War-Tech Telegram Channel Bot

Posts worldwide news about weapons technology and systems (guns, rockets, missiles, jets, drones, naval, air defense). No politics, casualties or battlefield reporting.

## Setup
1. Create a new public channel in Telegram and a private staging channel for tests.
2. Create a bot with @BotFather and add it to the channel as admin (post permission only). Set the channel to admin-only posting.
3. Create a GitHub repo and push this folder to it.
4. Add repo secrets (Settings > Secrets and variables > Actions):
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID` (e.g. `@yourchannel`, or the numeric id of the staging channel while testing)
   - `GEMINI_API_KEY`
5. Run the workflow manually (Actions > war-tech-post > Run workflow, tick "force") to test, then point `TELEGRAM_CHAT_ID` at the public channel.

## Accuracy rules built in
- Gemini sees only the fetched article text and must not add outside facts.
- Every number in the headline, summary and specs must appear in the article, or the item is skipped (or the spec dropped).
- Anything the article describes as unconfirmed is labelled "Claimed / unconfirmed".
- Every post carries the source link.

## Staging first (default)
The bot posts to the PRIVATE staging channel until you switch to live.
- Add secret `TELEGRAM_STAGING_CHAT_ID` (your private test channel).
- To go public: Settings > Secrets and variables > Actions > Variables > add `CHANNEL_MODE` = `live` (and make sure `TELEGRAM_CHAT_ID` is the public channel). Remove the variable to return to staging.
- With staging mode and no staging chat id, the bot refuses to post.

## Photos
For each news item, Gemini names the weapon and components the article mentions (rifle model, cartridge, missile). The bot searches Wikimedia Commons for those names and keeps only freely licensed photos (CC BY, CC BY-SA, CC0, public domain) whose file title matches. Credits are added to the post. No photos are copied from news sites.

## Weekly schedule (IST)
| Day | Post | Command |
|---|---|---|
| Daily, about 5 | News with photos | `python bot.py` |
| Wed 18:00 | Comparison, e.g. Rafale vs F-35 | `python bot.py --compare` |
| Fri 18:00 | Quiz poll | `python bot.py --quiz` |
| Sat 10:00 | Weekly digest | `python bot.py --digest` |
| Sun 10:30 | Weapon profile | `python bot.py --profile` |

The `war-tech-weekly` workflow runs these; use "Run workflow" to post any of them on demand. Comparisons and quizzes use only Wikipedia text, with the same number check as news posts. The digest is not pinned; the channel keeps one pinned post, the archive link.

## More posts and tools
| What | When | Command |
|---|---|---|
| Tech term explainer (CIWS, AESA, CEP...) from `glossary.json` | Tue and Thu 12:00 IST | `python bot.py --glossary` |
| Private stats report (posts per category and source, rejection reasons) | Mon 09:00 IST | `python bot.py --stats` |
| Archive website (GitHub Pages) | daily | `python site_build.py` |

### Archive website
Settings > Pages > Source: "GitHub Actions". Workflow `war-tech-archive-site` publishes headlines with links to the original sources, by category and country, plus search. It copies no article text or photos. Set repo variables `CHANNEL_NAME` and `CHANNEL_URL` (your t.me link). Needs a public repo, or a paid GitHub plan for private ones.

### Two-source rule
Variable `TWO_SOURCE_RULE`:
- `claims` (default): an item the article calls unconfirmed or a claim is posted only if another outlet in the feeds reports the same story.
- `all`: every post needs a second outlet (safest, fewer posts).
- `off`: no check.
When a second outlet is found the post says "Also reported by: ...".

### Image safety
Photos whose title, description or categories mention casualties, wreckage, aftermath, prisoners and similar are never used. Neutral shots (museum, parade, test, exercise, launch) rank first.

## Discussion group (optional, decide before launch)
A linked comments group lifts engagement but weapons topics can get heated. If you add one: turn on slow mode (30 seconds), pin written rules (no politics, no threats, no sales, no build instructions), add a moderator, and report or remove violations quickly. Skipping the group is a safe default.

## Backup plan
- Reserve a second channel name now (for example the main name plus `_backup`) and keep it private.
- `posted.json` in git is your post history, and the archive website keeps a public copy of the headlines.
- If the channel is ever restricted, point the archive site and the backup channel to the same bot by changing `TELEGRAM_CHAT_ID`.

## Spec card fallback
When no free photo is found, the bot posts its own branded graphic (name, category, key specs) instead of a plain text post. Set the repo variable `CHANNEL_NAME` to put your channel name on it.

## Failure alerts
Create a private chat with your bot (press Start), then add its chat id as secret `TELEGRAM_ALERT_CHAT_ID`. You get a private message when most feeds fail, Gemini errors out, or a run crashes (one alert per problem every 6 hours).

## Cross-promotion
The weekly digest ends with a line pointing to AI Drop. Change it with the repo variable `CROSSPROMO_LINE`. Pinned-post text for both channels is in `CHANNEL_DESCRIPTION.md`.

## Auditing accuracy
`python bot.py --audit 10` prints 10 random posts from the last 30 days with their source links. Open each source and confirm every claim and number. Do this daily in week one, then about 10 a month.

## No sales links
The bot never adds affiliate or shop links. Keep it that way: weapon and ammunition sales links break Telegram and ad-network rules.

## Weekly weapon profile
`python bot.py --profile` (workflow `war-tech-weekly-profile`, Sundays 10:30 IST) posts one system from `systems.json` with a photo album. Text and specs come only from the system's Wikipedia article and infobox, with the same number check as news posts. Each system is covered once before any repeats. Add systems by editing `systems.json`. Test: `python bot.py --profile --system tejas --dry-run`.

## Safety rules
- Posts about building, modifying, 3D-printing or reloading weapons or ammunition are filtered out (keyword filter plus Gemini rule).
- The same weapon system is not posted twice within 3 days.
- Channel description and pinned post text are in `CHANNEL_DESCRIPTION.md`.

## Tuning
- `POST_PROBABILITY` (default 0.3) with hourly runs over 17 active hours gives about 5 posts a day.
- `feeds.json`: add or remove sources. Dead feeds are skipped automatically.
- `GEMINI_MODEL` env var changes the model (default `gemini-3.8-flash`, with automatic fallback if a model is retired).

## Local test
    pip install -r requirements.txt
    python bot.py --selftest
    GEMINI_API_KEY=... python bot.py --force --dry-run

## WhatsApp channel (whatsapp.py)
WhatsApp has no official API for posting to Channels, so the last step is manual. After a news post goes live, the bot also sends you (`TELEGRAM_ALERT_CHAT_ID`) an image card with WhatsApp-formatted text. Tap the text to copy it, share the image to your WhatsApp channel and paste the text as its caption.
- Up to 3 a day: one news story each from the morning, afternoon and evening. Change it with the variable `WHATSAPP_PER_DAY` (`0` turns it off).
- No extra Gemini calls, nothing in staging mode, and a failed copy never affects the Telegram post.
- Test: run the `war-tech-post` workflow with `whatsapp_test` ticked.
