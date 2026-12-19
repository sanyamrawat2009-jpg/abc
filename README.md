# Guild Toolbox — Discord Bot

Python slash-command bot with utilities, moderation, support tickets, invite tracking, welcome messages, economy/games, and a manual premium tier.

## Free and premium features

Basic commands are open to all members. `/access days` is bot-owner-only and grants/revokes temporary server-wide premium. `/premium_user member days` grants/revokes individual user premium; `/panel` gives the bot owner a button to open a grant/revoke form. `/ticket_setup` posts one panel with up to five ticket buttons; use `button1_roles`, `button2_roles`, etc. for multiple staff role mentions or IDs separated by commas. Free servers can create up to 3 panels; server-wide premium raises this to 10. Each button opens a private, category-named ticket visible to the opener, bot, and assigned staff roles. Premium moderation includes `/mute`, `/tempban`, `/warn`, `/warnings`, `/automod_setup`, and `/automod_disable`. Automod can delete configured blocked words and invite links, and remove spam; it can timeout spammers. `/announce` is also premium-gated. Premium is granted manually; payment processing is not included.

Commands: `/help`, `/panel`, `/access`, `/premium_user`, `/ping`, `/serverinfo`, `/userinfo`, `/avatar`, `/membercount`, `/purge`, `/kick`, `/ban`, `/timeout`, `/slowmode`, `/mute`, `/tempban`, `/warn`, `/warnings`, `/automod_setup`, `/automod_disable`, `/poll`, `/welcome_set`, `/ticket_setup`, `/invite_setup`, `/invites`, `/inviter`, `/balance`, `/daily`, `/coinflip`, `/slots`, `/announce`.

`/ticket_setup` accepts `title`, `description`, up to five `buttonN` ticket types, matching `buttonN_roles` fields, and an optional destination `channel`. Put multiple role mentions or IDs in each `buttonN_roles`, separated by commas. `/invite_setup channel` enables live join announcements showing the invitee, inviter, and inviter's updated tracked count. `/invites [user]` checks a member's total, and `/inviter member` looks up a member's recorded inviter. Invite attribution is best-effort and only records joins while the bot is online with invite access.

## Deploy to Render Free

The included `render.yaml` defines a **Free Web Service** and a health endpoint so Render can build and start the app. Connect the GitHub repo in Render via **New → Blueprint**; enter `DISCORD_TOKEN` and `OWNER_ID` when prompted, then deploy.

**Free-tier limits matter:** Render Free Web Services sleep after inactivity. While asleep, the Discord Gateway connection is down, so commands/events won't be handled until the service wakes; a Discord interaction itself may time out during cold start. Render's free service filesystem is ephemeral, so SQLite data (wallets, premium grants, invite counts and settings) can be lost after restart/redeploy. This free setup is for testing/hobby use, not dependable 24/7 operation. To get continuous availability and preserved local SQLite data, use a paid always-on worker with persistent disk.

The app exposes `/health` on the Render-provided `PORT`; this is a health check, **not** an always-on workaround. Build: `pip install -r requirements.txt`. Start: `python bot.py`.

## Discord setup

1. Create a bot in the Discord Developer Portal and copy its token. Never put the real token in GitHub.
2. Enable **Server Members Intent** and **Message Content Intent** under Bot → Privileged Gateway Intents. Message Content is needed for premium automod to inspect words/invite links/spam. Grant **Manage Server** for invite tracking.
3. Invite with `bot` and `applications.commands` scopes. Grant only required permissions: View Channels, Send Messages, Read Message History, Add Reactions, Manage Messages, Kick Members, Ban Members, Moderate Members, Manage Channels, Manage Server, and Embed Links. Put the bot role above members it moderates.
4. Set `OWNER_ID` to your numeric Discord user ID. In Render, enter both secrets as environment variables.

Invite attribution is approximate and may miss vanity URLs, temporary/deleted invites, or concurrent joins.

## Local run

Python 3.10+: install `requirements.txt`, copy `.env.example` to `.env`, fill in `DISCORD_TOKEN` and `OWNER_ID`, then run `python bot.py`.
