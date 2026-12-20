# Setup for WarTech Daily (@wartechdaily)

Public channel: https://t.me/wartechdaily
Staging (private test) channel id: -1005882923415

## 1. Telegram
1. Create the bot in @BotFather: name "WarTech Daily Bot", username `wartechdaily_bot` (or any free username ending in `bot`). Keep the token private.
2. Add the bot as an admin of BOTH channels with "Post messages" (and "Pin messages" for the public one).
3. Set the public channel to admin-only posting. Paste the description and pinned post from `CHANNEL_DESCRIPTION.md`.
4. For failure alerts: open a chat with your bot, press Start, then get your numeric chat id (open `https://api.telegram.org/bot<TOKEN>/getUpdates` in your own browser, find `"chat":{"id":...}`). Never paste the token in chat messages.

## 2. GitHub repo (Settings > Secrets and variables > Actions)
Secrets:
| Name | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | token from @BotFather |
| `TELEGRAM_CHAT_ID` | `@wartechdaily` |
| `TELEGRAM_STAGING_CHAT_ID` | `-1005882923415` |
| `TELEGRAM_ALERT_CHAT_ID` | your private chat id with the bot (optional) |
| `GEMINI_API_KEY` | your Gemini key |

Variables:
| Name | Value |
|---|---|
| `CHANNEL_NAME` | `WarTech Daily` |
| `CHANNEL_URL` | `https://t.me/wartechdaily` |
| `CHANNEL_MODE` | leave UNSET for now (staging). Set to `live` to post publicly. |
| `TWO_SOURCE_RULE` | optional: `claims` (default), `all`, or `off` |

## 3. First test (staging)
1. Actions > `war-tech-post` > Run workflow, tick "force". Check the post in the staging channel on your phone.
2. Actions > `war-tech-weekly` > Run workflow once for each mode: profile, compare, quiz, digest, glossary, stats.
3. Check the Actions logs for `[feed fail]` lines and fix or remove dead feeds in `feeds.json`.
4. Run `python bot.py --audit 10` locally and verify the posts against their sources.

## 4. Go live (after about a week in staging)
Add the variable `CHANNEL_MODE` = `live`. Remove it to return to staging.

## 5. Archive website (optional)
Settings > Pages > Source: GitHub Actions, then run `war-tech-archive-site` once.
