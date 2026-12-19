"""All-in-one Discord server bot. Slash-command based; owner controls who may use it."""
import os, sqlite3, datetime, asyncio
import discord
from aiohttp import web
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv('DISCORD_TOKEN')
OWNER_ID = int(os.getenv('OWNER_ID', '0'))
DB = os.getenv('DATABASE_PATH', 'bot.sqlite3')
if not TOKEN or not OWNER_ID:
    raise RuntimeError('Set DISCORD_TOKEN and OWNER_ID environment variables')

intents = discord.Intents.default()
intents.members = True  # Enable Server Members Intent in the Developer Portal.
intents.invites = True  # Enable invite tracking intent and grant Manage Server to the bot.
bot = commands.Bot(command_prefix='!', intents=intents)
invite_cache = {}

def setup_db():
    with sqlite3.connect(DB) as c:
        c.execute('CREATE TABLE IF NOT EXISTS allowed (user_id INTEGER PRIMARY KEY)')
        c.execute('CREATE TABLE IF NOT EXISTS premium (guild_id INTEGER PRIMARY KEY, expires_at TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS panels (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS wallets (guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, coins INTEGER NOT NULL DEFAULT 0, last_daily TEXT, PRIMARY KEY(guild_id,user_id))')
        c.execute('CREATE TABLE IF NOT EXISTS config (guild_id INTEGER PRIMARY KEY, welcome_channel INTEGER, welcome_text TEXT)')
        c.execute('CREATE TABLE IF NOT EXISTS invite_counts (guild_id INTEGER, inviter_id INTEGER, uses INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(guild_id, inviter_id))')

def is_allowed(uid):
    # Basic features are available to everyone; premium is a separate guild subscription.
    return True

def has_premium(guild_id):
    if not guild_id: return False
    with sqlite3.connect(DB) as c:
        row=c.execute('SELECT expires_at FROM premium WHERE guild_id=?',(guild_id,)).fetchone()
    return bool(row and datetime.datetime.fromisoformat(row[0]) > datetime.datetime.now(datetime.timezone.utc))

async def gate(i):
    return True

async def premium_gate(i):
    if i.user.id == OWNER_ID or has_premium(i.guild_id): return True
    await i.response.send_message('This is a premium feature. Ask the bot owner about access, or use the free tier.', ephemeral=True)
    return False

@bot.event
async def on_ready():
    setup_db()
    cmds = await bot.tree.sync()
    for guild in bot.guilds:
        try:
            invite_cache[guild.id] = {inv.code: (inv.uses or 0) for inv in await guild.invites()}
        except (discord.Forbidden, discord.HTTPException):
            invite_cache[guild.id] = {}
    bot.add_view(TicketPanel())
    bot.add_view(TicketControls())
    print(f'Online as {bot.user}; synced {len(cmds)} slash commands')

@bot.tree.command(name='help', description='Show bot commands')
async def help_cmd(i: discord.Interaction):
    if not await gate(i): return
    await i.response.send_message('**Utility:** `/ping`, `/serverinfo`, `/userinfo`, `/avatar`, `/membercount`\n**Moderation:** `/purge`, `/kick`, `/ban`, `/timeout`, `/slowmode`\n**Community:** `/poll`, `/ticket_setup`, `/welcome_set`, `/invites`\n**Economy & games:** `/balance`, `/daily`, `/coinflip`, `/slots`\n**Premium:** `/announce`\n**Owner:** `/access days`, `/panel`',ephemeral=True)

@bot.tree.command(name='panel', description='Show free/premium feature status')
async def panel(i: discord.Interaction):
    with sqlite3.connect(DB) as c: row=c.execute('SELECT expires_at FROM premium WHERE guild_id=?',(i.guild_id,)).fetchone()
    active=has_premium(i.guild_id)
    until=row[0] if row and active else 'not active'
    await i.response.send_message(f'**Feature panel**\nBasic commands are free for everyone. Premium: **{until}**.\nFree servers may create up to 3 ticket panels; premium servers up to 10.',ephemeral=True)

@bot.tree.command(name='access', description='Bot owner: grant/revoke temporary premium for this server')
@app_commands.describe(days='Premium duration in days; enter 0 to revoke')
async def access(i: discord.Interaction, days: app_commands.Range[int,0,3650]):
    if i.user.id != OWNER_ID:
        await i.response.send_message('Only the bot owner can grant premium.',ephemeral=True); return
    if not i.guild_id:
        await i.response.send_message('Use this in a server.',ephemeral=True); return
    with sqlite3.connect(DB) as c:
        if days == 0:
            c.execute('DELETE FROM premium WHERE guild_id=?',(i.guild_id,)); msg='Premium revoked.'
        else:
            exp=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=days)
            c.execute('INSERT INTO premium(guild_id,expires_at) VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET expires_at=excluded.expires_at',(i.guild_id,exp.isoformat()))
            msg=f'Premium enabled until {discord.utils.format_dt(exp,"F")}.'
    await i.response.send_message(msg,ephemeral=True)

@bot.tree.command(name='ping', description='Check bot latency')
async def ping(i):
    if await gate(i): await i.response.send_message(f'Pong! {round(bot.latency*1000)} ms', ephemeral=True)

@bot.tree.command(name='avatar', description='Show a member avatar')
@app_commands.describe(user='Member (defaults to you)')
async def avatar(i: discord.Interaction, user: discord.Member=None):
    if not await gate(i): return
    m=user or i.user
    embed=discord.Embed(title=f'{m.display_name} avatar', color=discord.Color.blurple())
    embed.set_image(url=m.display_avatar.url)
    await i.response.send_message(embed=embed, ephemeral=True)

@bot.tree.command(name='membercount', description='Show the server member count')
async def membercount(i: discord.Interaction):
    if not await gate(i): return
    await i.response.send_message(f'This server has **{i.guild.member_count}** members.', ephemeral=True)

@bot.tree.command(name='slowmode', description='Set channel slowmode (Manage Channels)')
@app_commands.checks.has_permissions(manage_channels=True)
@app_commands.describe(seconds='Slowmode interval from 0 to 21600 seconds')
async def slowmode(i: discord.Interaction, seconds: app_commands.Range[int,0,21600]):
    if not await gate(i): return
    if not isinstance(i.channel, discord.TextChannel):
        await i.response.send_message('Use this in a text channel.', ephemeral=True); return
    await i.channel.edit(slowmode_delay=seconds, reason=f'Set by {i.user}')
    await i.response.send_message(f'Slowmode set to {seconds} seconds.', ephemeral=True)

@bot.tree.command(name='serverinfo', description='Show server details')
async def serverinfo(i):
    if not await gate(i): return
    g=i.guild
    await i.response.send_message(f'**{g.name}**\nMembers: {g.member_count}\nCreated: <t:{int(g.created_at.timestamp())}:D>\nID: `{g.id}`', ephemeral=True)

@bot.tree.command(name='userinfo', description='Show information about a member')
@app_commands.describe(user='Member (defaults to you)')
async def userinfo(i, user: discord.Member=None):
    if not await gate(i): return
    m=user or i.user
    await i.response.send_message(f'**{m}** · ID `{m.id}`\nJoined: {discord.utils.format_dt(m.joined_at, "R") if m.joined_at else "unknown"}\nAccount created: {discord.utils.format_dt(m.created_at, "D")}', ephemeral=True)

@bot.tree.command(name='purge', description='Delete recent messages (requires Manage Messages)')
@app_commands.checks.has_permissions(manage_messages=True)
@app_commands.describe(amount='Number of messages, 1–100')
async def purge(i, amount: app_commands.Range[int,1,100]):
    if not await gate(i): return
    if not isinstance(i.channel, discord.TextChannel):
        await i.response.send_message('Use this in a text channel.', ephemeral=True); return
    await i.response.defer(ephemeral=True)
    deleted=await i.channel.purge(limit=amount)
    await i.followup.send(f'Deleted {len(deleted)} messages.', ephemeral=True)

@bot.tree.command(name='kick', description='Kick a member (requires Kick Members)')
@app_commands.checks.has_permissions(kick_members=True)
async def kick(i, user: discord.Member, reason: app_commands.Range[str,0,300]='No reason provided'):
    if not await gate(i): return
    if user.id == OWNER_ID or user.id == i.user.id:
        await i.response.send_message('Cannot kick yourself or the bot owner.', ephemeral=True); return
    await user.kick(reason=f'{reason} | by {i.user}')
    await i.response.send_message(f'Kicked {user}. Reason: {reason}', ephemeral=True)

@bot.tree.command(name='ban', description='Ban a member (requires Ban Members)')
@app_commands.checks.has_permissions(ban_members=True)
async def ban(i, user: discord.Member, reason: app_commands.Range[str,0,300]='No reason provided'):
    if not await gate(i): return
    if user.id == OWNER_ID or user.id == i.user.id:
        await i.response.send_message('Cannot ban yourself or the bot owner.', ephemeral=True); return
    await user.ban(reason=f'{reason} | by {i.user}')
    await i.response.send_message(f'Banned {user}. Reason: {reason}', ephemeral=True)

@bot.tree.command(name='timeout', description='Timeout a member for up to 28 days')
@app_commands.checks.has_permissions(moderate_members=True)
@app_commands.describe(minutes='Duration in minutes (1–40320)', reason='Why the timeout was applied')
async def timeout(i, user: discord.Member, minutes: app_commands.Range[int,1,40320], reason: app_commands.Range[str,0,300]='No reason provided'):
    if not await gate(i): return
    if user.id == OWNER_ID or user.id == i.user.id:
        await i.response.send_message('Cannot timeout yourself or the bot owner.', ephemeral=True); return
    until=discord.utils.utcnow()+datetime.timedelta(minutes=minutes)
    await user.timeout(until, reason=f'{reason} | by {i.user}')
    await i.response.send_message(f'Timed out {user} for {minutes} minutes.', ephemeral=True)

@bot.tree.command(name='poll', description='Create a simple yes/no poll')
@app_commands.describe(question='Poll question')
async def poll(i, question: app_commands.Range[str,1,250]):
    if not await gate(i): return
    await i.response.send_message(f'📊 **Poll:** {question}\n👍 Yes   👎 No')
    msg=await i.original_response()
    await msg.add_reaction('👍'); await msg.add_reaction('👎')

@bot.tree.command(name='welcome_set', description='Owner: set welcome channel and message; use {user} for mention')
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(channel='Where join messages go', message='Welcome text; {user} becomes the new member mention')
async def welcome_set(i, channel: discord.TextChannel, message: app_commands.Range[str,1,400]):
    if not await gate(i): return
    with sqlite3.connect(DB) as c:
        c.execute('INSERT INTO config(guild_id,welcome_channel,welcome_text) VALUES(?,?,?) ON CONFLICT(guild_id) DO UPDATE SET welcome_channel=excluded.welcome_channel,welcome_text=excluded.welcome_text',(i.guild_id,channel.id,message))
    await i.response.send_message(f'Welcome message configured in {channel.mention}.', ephemeral=True)

class TicketPanel(discord.ui.View):
    def __init__(self): super().__init__(timeout=None)
    @discord.ui.button(label='Create a support ticket', style=discord.ButtonStyle.primary, emoji='🎫', custom_id='allinone:ticket:create')
    async def create_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild=interaction.guild
        if guild is None:
            await interaction.response.send_message('Tickets can only be opened in a server.', ephemeral=True); return
        panel_id=None
        if interaction.message and interaction.message.embeds and interaction.message.embeds[0].footer.text:
            try: panel_id=int(interaction.message.embeds[0].footer.text.replace('Panel ID: ',''))
            except ValueError: pass
        existing=discord.utils.get(guild.text_channels, name=f'ticket-{interaction.user.id}')
        if existing:
            await interaction.response.send_message(f'You already have a ticket: {existing.mention}', ephemeral=True); return
        overwrites={guild.default_role: discord.PermissionOverwrite(view_channel=False), interaction.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)}
        if guild.me: overwrites[guild.me]=discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, manage_channels=True)
        channel=await guild.create_text_channel(f'ticket-{interaction.user.id}', overwrites=overwrites, reason=f'Ticket opened by {interaction.user}')
        await channel.send(f'{interaction.user.mention} Support ticket opened. Describe your issue here.', view=TicketControls())
        await interaction.response.send_message(f'Created your private ticket: {channel.mention}', ephemeral=True)

class TicketControls(discord.ui.View):
    def __init__(self): super().__init__(timeout=None)
    @discord.ui.button(label='Close ticket', style=discord.ButtonStyle.danger, emoji='🔒', custom_id='allinone:ticket:close')
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel=interaction.channel
        if not isinstance(channel, discord.TextChannel) or not channel.name.startswith('ticket-'):
            await interaction.response.send_message('This is not a ticket channel.', ephemeral=True); return
        if not (interaction.user.guild_permissions.manage_channels or channel.name == f'ticket-{interaction.user.id}'):
            await interaction.response.send_message('Only the ticket opener or a moderator can close this ticket.', ephemeral=True); return
        await interaction.response.send_message('Ticket closed. This channel will be deleted in 10 seconds.')
        await asyncio.sleep(10)
        await channel.delete(reason=f'Ticket closed by {interaction.user}')

@bot.tree.command(name='ticket_setup', description='Create a ticket panel (up to 3 free; 10 with premium)')
@app_commands.checks.has_permissions(manage_guild=True)
async def ticket_setup(i: discord.Interaction, title: app_commands.Range[str,1,80]='Support', description: app_commands.Range[str,1,500]='Click the button below to open a private ticket.'):
    if not await gate(i): return
    with sqlite3.connect(DB) as c:
        count=c.execute('SELECT COUNT(*) FROM panels WHERE guild_id=?',(i.guild_id,)).fetchone()[0]
        cap=10 if has_premium(i.guild_id) else 3
        if count >= cap:
            await i.response.send_message(f'Ticket panel limit reached ({cap}). '+('' if has_premium(i.guild_id) else 'Premium raises the limit to 10.'),ephemeral=True); return
        cur=c.execute('INSERT INTO panels(guild_id,channel_id,title,body) VALUES(?,?,?,?)',(i.guild_id,i.channel_id,title,description))
        panel_id=cur.lastrowid
    embed=discord.Embed(title=title,description=description,color=discord.Color.blurple())
    embed.set_footer(text=f'Panel ID: {panel_id}')
    await i.channel.send(embed=embed,view=TicketPanel())
    await i.response.send_message(f'Ticket panel #{panel_id} posted. Panels: {count+1}/{cap}.',ephemeral=True)

def wallet(guild_id,user_id):
    with sqlite3.connect(DB) as c:
        c.execute('INSERT OR IGNORE INTO wallets(guild_id,user_id,coins) VALUES(?,?,0)',(guild_id,user_id))
        return c.execute('SELECT coins,last_daily FROM wallets WHERE guild_id=? AND user_id=?',(guild_id,user_id)).fetchone()

@bot.tree.command(name='balance',description='Check your server coin balance')
async def balance(i: discord.Interaction,user: discord.Member=None):
    if not await gate(i): return
    m=user or i.user; row=wallet(i.guild_id,m.id)
    await i.response.send_message(f'{m.mention} has **{row[0]}** coins.',ephemeral=True)

@bot.tree.command(name='daily',description='Collect your daily server coins')
async def daily(i: discord.Interaction):
    if not await gate(i): return
    today=datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    with sqlite3.connect(DB) as c:
        c.execute('INSERT OR IGNORE INTO wallets(guild_id,user_id,coins) VALUES(?,?,0)',(i.guild_id,i.user.id))
        row=c.execute('SELECT coins,last_daily FROM wallets WHERE guild_id=? AND user_id=?',(i.guild_id,i.user.id)).fetchone()
        if row[1]==today:
            await i.response.send_message('You already claimed today. Try again tomorrow!',ephemeral=True); return
        amount=100
        c.execute('UPDATE wallets SET coins=coins+?,last_daily=? WHERE guild_id=? AND user_id=?',(amount,today,i.guild_id,i.user.id))
    await i.response.send_message(f'You collected **{amount} coins**! Use `/balance` to check your wallet.',ephemeral=True)

@bot.tree.command(name='coinflip',description='Wager coins on heads or tails')
@app_commands.choices(side=[app_commands.Choice(name='Heads',value='heads'),app_commands.Choice(name='Tails',value='tails')])
async def coinflip(i: discord.Interaction,side: str,bet: app_commands.Range[int,1,500]):
    import random
    if not await gate(i): return
    row=wallet(i.guild_id,i.user.id)
    if row[0]<bet:
        await i.response.send_message(f'Not enough coins. Balance: {row[0]}',ephemeral=True); return
    won=random.choice([True,False]); delta=bet if won else -bet
    with sqlite3.connect(DB) as c: c.execute('UPDATE wallets SET coins=coins+? WHERE guild_id=? AND user_id=?',(delta,i.guild_id,i.user.id))
    await i.response.send_message(f'{"You won" if won else "You lost"} **{bet} coins**! Balance: **{row[0]+delta}**.',ephemeral=True)

@bot.tree.command(name='slots',description='Play the server slot machine')
@app_commands.describe(bet='Coins to wager (1–200)')
async def slots(i: discord.Interaction,bet: app_commands.Range[int,1,200]):
    import random
    if not await gate(i): return
    row=wallet(i.guild_id,i.user.id)
    if row[0]<bet:
        await i.response.send_message(f'Not enough coins. Balance: {row[0]}',ephemeral=True); return
    icons=[random.choice(['🍒','🍋','🔔','⭐','💎']) for _ in range(3)]
    multiplier=5 if len(set(icons))==1 else (2 if len(set(icons))==2 else 0)
    delta=bet*(multiplier-1)
    with sqlite3.connect(DB) as c: c.execute('UPDATE wallets SET coins=coins+? WHERE guild_id=? AND user_id=?',(delta,i.guild_id,i.user.id))
    await i.response.send_message(f'**[ {" | ".join(icons)} ]**\n{"Jackpot!" if multiplier==5 else "Nice match!" if multiplier==2 else "No match."} Net: {delta:+} coins.',ephemeral=True)

@bot.tree.command(name='announce',description='Premium: post an announcement embed')
@app_commands.checks.has_permissions(manage_guild=True)
async def announce(i: discord.Interaction,channel: discord.TextChannel,title: app_commands.Range[str,1,100],message: app_commands.Range[str,1,1500]):
    if not await premium_gate(i): return
    embed=discord.Embed(title=title,description=message,color=discord.Color.gold())
    await channel.send(embed=embed)
    await i.response.send_message(f'Announcement sent to {channel.mention}.',ephemeral=True)

@bot.tree.command(name='invites', description='Show your tracked invite count')
@app_commands.describe(user='Member to check; defaults to you')
async def invites(i: discord.Interaction, user: discord.Member=None):
    if not await gate(i): return
    member=user or i.user
    with sqlite3.connect(DB) as c:
        row=c.execute('SELECT uses FROM invite_counts WHERE guild_id=? AND inviter_id=?',(i.guild_id,member.id)).fetchone()
    await i.response.send_message(f'{member.mention} has **{row[0] if row else 0}** tracked joins.', ephemeral=True)

@bot.event
async def on_invite_create(invite):
    try: invite_cache.setdefault(invite.guild.id,{})[invite.code]=invite.uses
    except Exception: pass

@bot.event
async def on_invite_delete(invite):
    invite_cache.setdefault(invite.guild.id,{}).pop(invite.code,None)

@bot.event
async def on_member_join(member):
    try:
        invites_now=await member.guild.invites()
        current={inv.code: (inv.uses or 0) for inv in invites_now}
        previous=invite_cache.get(member.guild.id,{})
        used=next((inv for inv in invites_now if (inv.uses or 0) > previous.get(inv.code,0)),None)
        invite_cache[member.guild.id]=current
        if used and used.inviter:
            with sqlite3.connect(DB) as c:
                c.execute('INSERT INTO invite_counts(guild_id,inviter_id,uses) VALUES(?,?,1) ON CONFLICT(guild_id,inviter_id) DO UPDATE SET uses=uses+1',(member.guild.id,used.inviter.id))
    except (discord.Forbidden, discord.HTTPException):
        pass
    with sqlite3.connect(DB) as c:
        row=c.execute('SELECT welcome_channel,welcome_text FROM config WHERE guild_id=?',(member.guild.id,)).fetchone()
    if row:
        channel=member.guild.get_channel(row[0])
        if channel:
            try: await channel.send(row[1].replace('{user}',member.mention))
            except discord.Forbidden: print('Missing permission to send welcome message')

@bot.tree.error
async def on_app_command_error(i, error):
    msg='You lack the required Discord permission for that command.' if isinstance(error, app_commands.MissingPermissions) else 'Command failed. Check the bot permissions and logs.'
    if isinstance(error, app_commands.CommandInvokeError): print(repr(error.original))
    if i.response.is_done(): await i.followup.send(msg, ephemeral=True)
    else: await i.response.send_message(msg, ephemeral=True)

async def health(_request):
    return web.json_response({'ok': True, 'bot_connected': not bot.is_closed(), 'service': 'guild-toolbox'})

async def main():
    # Render Free requires a web server bound to 0.0.0.0:$PORT. This health endpoint
    # does not keep the free service awake; it only makes the app deployable there.
    app=web.Application()
    app.router.add_get('/', health)
    app.router.add_get('/health', health)
    runner=web.AppRunner(app)
    await runner.setup()
    site=web.TCPSite(runner,'0.0.0.0',int(os.getenv('PORT','10000')))
    await site.start()
    try:
        await bot.start(TOKEN)
    finally:
        await runner.cleanup()

if __name__ == '__main__':
    asyncio.run(main())
