# Guild Toolbox — Discord Bot

Python slash-command bot with utilities, moderation, support tickets, invite tracking, welcome messages, economy/games, and a manual premium tier.

## Free and premium features

Basic commands are open to all members. `/access days` is bot-owner-only and grants or revokes temporary premium for the server; `/panel` shows status. Free servers can create up to 3 ticket panels; premium servers up to 10. `/announce` is premium-gated. Premium is currently granted manually—this project does not process payments or automatically unlock purchases.

Commands: `/help`, `/panel`, `/access`, `/ping`, `/serverinfo`, `/userinfo`, `/avatar`, `/membercount`, `/purge`, `/kick`, `/ban`, `/timeout`, `/slowmode`, `/poll`, `/welcome_set`, `/ticket_setup`, `/invites`, `/balance`, `/daily`, `/coinflip`, `/slots`, `/announce`.

## Deploy to Render Free

The included `render.yaml` defines a **Free Web Service** and a health endpoint so Render can build and start the app. Connect the GitHub repo in Render via **New → Blueprint**; enter `DISCORD_TOKEN` and `OWNER_ID` when prompted, then deploy.

**Free-tier limits matter:** Render Free Web Services sleep after inactivity. While asleep, the Discord Gateway connection is down, so commands/events won't be handled until the service wakes; a Discord interaction itself may time out during cold start. Render's free service filesystem is ephemeral, so SQLite data (wallets, premium grants, invite counts and settings) can be lost after restart/redeploy. This free setup is for testing/hobby use, not dependable 24/7 operation. To get continuous availability and preserved local SQLite data, use a paid always-on worker with persistent disk.

The app exposes `/health` on the Render-provided `PORT`; this is a health check, **not** an always-on workaround. Build: `pip install -r requirements.txt`. Start: `python bot.py`.

## Discord setup

1. Create a bot in the Discord Developer Portal and copy its token. Never put the real token in GitHub.
2. Enable **Server Members Intent** under Bot → Privileged Gateway Intents. Grant **Manage Server** for invite tracking.
3. Invite with `bot` and `applications.commands` scopes. Grant only required permissions: View Channels, Send Messages, Read Message History, Add Reactions, Manage Messages, Kick Members, Ban Members, Moderate Members, Manage Channels, and Manage Server. Put the bot role above members it moderates.
4. Set `OWNER_ID` to your numeric Discord user ID. In Render, enter both secrets as environment variables.

Invite attribution is approximate and may miss vanity URLs, temporary/deleted invites, or concurrent joins.

## Local run

Python 3.10+: install `requirements.txt`, copy `.env.example` to `.env`, fill in `DISCORD_TOKEN` and `OWNER_ID`, then run `python bot.py`.
