"""All-in-one Discord server bot. Slash-command based; owner controls who may use it."""
import os, sqlite3, datetime, asyncio, logging, json, re, time
from collections import defaultdict, deque
import discord
from aiohttp import web
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
load_dotenv()
TOKEN = os.getenv('DISCORD_TOKEN')
OWNER_ID = int(os.getenv('OWNER_ID', '0'))
DB = os.getenv('DATABASE_PATH', 'bot.sqlite3')
if not TOKEN or not OWNER_ID:
    raise RuntimeError('Set DISCORD_TOKEN and OWNER_ID environment variables')

intents = discord.Intents.default()
intents.members = True  # Enable Server Members Intent in the Developer Portal.
intents.message_content = True  # Enable Message Content Intent for premium automod.
intents.invites = True  # Enable invite tracking intent and grant Manage Server to the bot.
bot = commands.Bot(command_prefix='!', intents=intents)
invite_cache = {}

def setup_db():
    with sqlite3.connect(DB) as c:
        c.execute('CREATE TABLE IF NOT EXISTS allowed (user_id INTEGER PRIMARY KEY)')
        c.execute('CREATE TABLE IF NOT EXISTS premium (guild_id INTEGER PRIMARY KEY, expires_at TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS user_premium (user_id INTEGER PRIMARY KEY, expires_at TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS panels (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, options_json TEXT NOT NULL DEFAULT \"[]\")')
        cols={r[1] for r in c.execute('PRAGMA table_info(panels)')}
        if 'options_json' not in cols: c.execute('ALTER TABLE panels ADD COLUMN options_json TEXT NOT NULL DEFAULT \"[]\"')
        c.execute('CREATE TABLE IF NOT EXISTS wallets (guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, coins INTEGER NOT NULL DEFAULT 0, last_daily TEXT, PRIMARY KEY(guild_id,user_id))')
        c.execute('CREATE TABLE IF NOT EXISTS config (guild_id INTEGER PRIMARY KEY, welcome_channel INTEGER, welcome_text TEXT)')
        c.execute('CREATE TABLE IF NOT EXISTS invite_counts (guild_id INTEGER, inviter_id INTEGER, uses INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(guild_id, inviter_id))')
        c.execute('CREATE TABLE IF NOT EXISTS join_attribution (guild_id INTEGER NOT NULL, joined_user INTEGER NOT NULL, inviter_id INTEGER, invite_code TEXT, joined_at TEXT NOT NULL, PRIMARY KEY(guild_id,joined_user))')
        c.execute('CREATE TABLE IF NOT EXISTS invite_config (guild_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS warnings (id INTEGER PRIMARY KEY AUTOINCREMENT,guild_id INTEGER NOT NULL,user_id INTEGER NOT NULL,moderator_id INTEGER NOT NULL,reason TEXT NOT NULL,created_at TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS tempbans (guild_id INTEGER NOT NULL,user_id INTEGER NOT NULL,unban_at TEXT NOT NULL,PRIMARY KEY(guild_id,user_id))')
        c.execute('CREATE TABLE IF NOT EXISTS automod (guild_id INTEGER PRIMARY KEY,blocked_words TEXT NOT NULL,block_invites INTEGER NOT NULL,spam_limit INTEGER NOT NULL)')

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
    with sqlite3.connect(DB) as c: user_row=c.execute('SELECT expires_at FROM user_premium WHERE user_id=?',(i.user.id,)).fetchone()
    user_active=bool(user_row and datetime.datetime.fromisoformat(user_row[0])>datetime.datetime.now(datetime.timezone.utc))
    if i.user.id == OWNER_ID or user_active or has_premium(i.guild_id): return True
    await i.response.send_message('This is a premium feature. Ask the bot owner about access, or use the free tier.', ephemeral=True)
    return False

@bot.event
async def on_ready():
    setup_db()
    cmds = await bot.tree.sync()
    if not expire_tempbans.is_running(): expire_tempbans.start()
    for guild in bot.guilds:
        try:
            invite_cache[guild.id] = {inv.code: (inv.uses or 0) for inv in await guild.invites()}
        except (discord.Forbidden, discord.HTTPException):
            invite_cache[guild.id] = {}
    with sqlite3.connect(DB) as c:
        panels=c.execute('SELECT id,options_json FROM panels').fetchall()
    for pid, options_json in panels:
        try: bot.add_view(TicketPanel(pid,json.loads(options_json)))
        except Exception as exc: logging.exception('Could not restore ticket panel %s: %s',pid,exc)
    bot.add_view(TicketControls())
    print(f'Online as {bot.user}; synced {len(cmds)} slash commands', flush=True)

@bot.tree.command(name='help', description='Show bot commands')
async def help_cmd(i: discord.Interaction):
    if not await gate(i): return
    await i.response.send_message('**Utility:** `/ping`, `/serverinfo`, `/userinfo`, `/avatar`, `/membercount`\n**Moderation:** `/purge`, `/kick`, `/ban`, `/timeout`, `/slowmode`; premium `/mute`, `/tempban`, `/warn`, `/warnings`, `/automod_setup`, `/automod_disable`\n**Community:** `/poll`, `/ticket_setup`, `/welcome_set`, `/invite_setup`, `/invites`, `/inviter`\n**Economy & games:** `/balance`, `/daily`, `/coinflip`, `/slots`\n**Premium:** `/announce`, `/automod_setup`, `/automod_disable`\n**Owner:** `/access days` (server premium), `/premium_user member days` (individual premium), `/panel` (includes owner control button)',ephemeral=True)

class PremiumGrantModal(discord.ui.Modal,title='Grant or revoke user premium'):
    target_id=discord.ui.TextInput(label='Discord user ID',placeholder='Numeric ID',max_length=22)
    days=discord.ui.TextInput(label='Days (0 revokes)',placeholder='For example: 30',max_length=4)
    async def on_submit(self,i:discord.Interaction):
        if i.user.id!=OWNER_ID:
            await i.response.send_message('Owner only.',ephemeral=True); return
        try: uid=int(str(self.target_id.value)); duration=int(str(self.days.value))
        except ValueError:
            await i.response.send_message('Enter a numeric user ID and number of days.',ephemeral=True); return
        if duration<0 or duration>3650:
            await i.response.send_message('Days must be from 0 to 3650.',ephemeral=True); return
        with sqlite3.connect(DB) as c:
            if duration==0:
                c.execute('DELETE FROM user_premium WHERE user_id=?',(uid,)); text=f'Revoked individual premium for <@{uid}>.'
            else:
                exp=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=duration)
                c.execute('INSERT INTO user_premium(user_id,expires_at) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET expires_at=excluded.expires_at',(uid,exp.isoformat()))
                text=f'Granted {duration} days of individual premium to <@{uid}> (until {discord.utils.format_dt(exp,"F")}).'
        await i.response.send_message(text,ephemeral=True)

class OwnerPremiumPanel(discord.ui.View):
    def __init__(self): super().__init__(timeout=300)
    @discord.ui.button(label='Grant / revoke user premium',style=discord.ButtonStyle.success,emoji='⭐')
    async def manage_user_premium(self,i:discord.Interaction,button:discord.ui.Button):
        if i.user.id!=OWNER_ID:
            await i.response.send_message('Owner only.',ephemeral=True); return
        await i.response.send_modal(PremiumGrantModal())

@bot.tree.command(name='premium_user',description='Owner: grant/revoke temporary premium for one user')
@app_commands.describe(member='User who should receive premium',days='Days; enter 0 to revoke')
async def premium_user(i:discord.Interaction,member:discord.Member,days:app_commands.Range[int,0,3650]):
    if i.user.id!=OWNER_ID:
        await i.response.send_message('Owner only.',ephemeral=True); return
    with sqlite3.connect(DB) as c:
        if days==0:
            c.execute('DELETE FROM user_premium WHERE user_id=?',(member.id,)); text=f'Revoked individual premium for {member.mention}.'
        else:
            exp=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=days)
            c.execute('INSERT INTO user_premium(user_id,expires_at) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET expires_at=excluded.expires_at',(member.id,exp.isoformat()))
            text=f'Granted {days} days of individual premium to {member.mention}.'
    await i.response.send_message(text,ephemeral=True)

@bot.tree.command(name='panel', description='Show free/premium feature status')
async def panel(i: discord.Interaction):
    with sqlite3.connect(DB) as c: row=c.execute('SELECT expires_at FROM premium WHERE guild_id=?',(i.guild_id,)).fetchone()
    active=has_premium(i.guild_id)
    until=row[0] if row and active else 'not active for this server'
    if i.user.id==OWNER_ID:
        await i.response.send_message(f'**Owner panel**\nServer premium: {until}. Grant per-user premium with `/premium_user` or the button below. `/access days` controls server-wide premium.',view=OwnerPremiumPanel(),ephemeral=True)
    else:
        with sqlite3.connect(DB) as c: ur=c.execute('SELECT expires_at FROM user_premium WHERE user_id=?',(i.user.id,)).fetchone()
        personal=bool(ur and datetime.datetime.fromisoformat(ur[0])>datetime.datetime.now(datetime.timezone.utc))
        await i.response.send_message(f'**Feature panel**\nYour premium: {ur[0] if personal else "not active"}; server premium: {until}. Free servers can create up to 3 ticket panels; premium servers up to 10.',ephemeral=True)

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

class TicketControls(discord.ui.View):
    def __init__(self): super().__init__(timeout=None)
    @discord.ui.button(label='Close ticket',style=discord.ButtonStyle.danger,emoji='🔒',custom_id='allinone:ticket:close')
    async def close_ticket(self,interaction:discord.Interaction,button:discord.ui.Button):
        channel=interaction.channel
        if not isinstance(channel,discord.TextChannel) or not channel.name.startswith('ticket-'):
            await interaction.response.send_message('This is not a ticket channel.',ephemeral=True); return
        is_opener=channel.name.endswith(f'-{interaction.user.id}')
        is_staff=interaction.user.guild_permissions.manage_channels or any(channel.overwrites_for(role).view_channel is True for role in getattr(interaction.user,'roles',[]))
        if not (is_opener or is_staff):
            await interaction.response.send_message('Only the ticket opener, assigned staff, or a moderator can close it.',ephemeral=True); return
        await interaction.response.send_message('Ticket closing in 10 seconds.')
        await asyncio.sleep(10)
        await channel.delete(reason=f'Ticket closed by {interaction.user}')

class TicketOptionButton(discord.ui.Button):
    def __init__(self,panel_id:int,index:int,option):
        if isinstance(option,str): option={'label':option,'role_id':None}
        label=option['label']; role_ids=option.get('role_ids') or ([option['role_id']] if option.get('role_id') else [])
        super().__init__(label=label,style=discord.ButtonStyle.primary,emoji='🎫',custom_id=f'ticket:open:{panel_id}:{index}')
        self.panel_id=panel_id; self.ticket_type=label; self.staff_role_ids=role_ids
    async def callback(self,interaction:discord.Interaction):
        guild=interaction.guild
        if guild is None:
            await interaction.response.send_message('Tickets can only be opened in a server.',ephemeral=True); return
        existing=next((c for c in guild.text_channels if c.name.startswith('ticket-') and c.name.endswith(f'-{interaction.user.id}')),None)
        if existing:
            await interaction.response.send_message(f'You already have an open ticket: {existing.mention}',ephemeral=True); return
        slug=re.sub(r'[^a-z0-9-]+','-',self.ticket_type.lower()).strip('-') or 'ticket'
        overwrites={guild.default_role:discord.PermissionOverwrite(view_channel=False),interaction.user:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)}
        if guild.me: overwrites[guild.me]=discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,manage_channels=True)
        staff_roles=[guild.get_role(int(rid)) for rid in self.staff_role_ids]
        staff_roles=[r for r in staff_roles if r is not None]
        for role in staff_roles: overwrites[role]=discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)
        channel=await guild.create_text_channel(f'ticket-{slug[:24]}-{interaction.user.id}',overwrites=overwrites,topic=f'{self.ticket_type} ticket opened by {interaction.user} ({interaction.user.id})',reason=f'{self.ticket_type} ticket opened by {interaction.user}')
        staff_mentions=', '.join(r.mention for r in staff_roles)
        await channel.send(f'{interaction.user.mention} opened a **{discord.utils.escape_markdown(self.ticket_type)}** ticket. '+(f'{staff_mentions} have been notified. ' if staff_mentions else '')+'Describe your request here.',view=TicketControls())
        await interaction.response.send_message(f'Your **{self.ticket_type}** ticket is ready: {channel.mention}',ephemeral=True)

class TicketPanel(discord.ui.View):
    def __init__(self,panel_id:int,options:list):
        super().__init__(timeout=None)
        for idx,option in enumerate(options[:5]): self.add_item(TicketOptionButton(panel_id,idx,option))

@bot.tree.command(name='ticket_setup', description='Post one ticket panel with up to 5 ticket-type buttons')
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(title='Panel heading',description='Instructions shown above the buttons',button1='First ticket type',button1_roles='Role mentions or IDs, comma-separated',button2='Optional second ticket type',button2_roles='One or more staff role mentions/IDs',button3='Optional third ticket type',button3_roles='One or more staff role mentions/IDs',button4='Optional fourth ticket type',button4_roles='One or more staff role mentions/IDs',button5='Optional fifth ticket type',button5_roles='One or more staff role mentions/IDs',channel='Where to post the panel')
async def ticket_setup(i: discord.Interaction,title: app_commands.Range[str,1,80],description: app_commands.Range[str,1,500],button1: app_commands.Range[str,1,80],button1_roles: str=None,button2: app_commands.Range[str,1,80]=None,button2_roles: str=None,button3: app_commands.Range[str,1,80]=None,button3_roles: str=None,button4: app_commands.Range[str,1,80]=None,button4_roles: str=None,button5: app_commands.Range[str,1,80]=None,button5_roles: str=None,channel: discord.TextChannel=None):
    target=channel or i.channel
    if not isinstance(target,discord.TextChannel):
        await i.response.send_message('Choose a text channel.',ephemeral=True); return
    pairs=[(button1,button1_roles),(button2,button2_roles),(button3,button3_roles),(button4,button4_roles),(button5,button5_roles)]
    options=[]
    for label,raw_roles in pairs:
        if not label: continue
        matches=re.findall(r'<@&(\d+)>|(?<!\d)(\d{15,22})(?!\d)',raw_roles or '')
        role_ids=[int(a or b) for a,b in matches]
        roles=[i.guild.get_role(rid) for rid in role_ids]
        roles=[r for r in roles if r is not None]
        options.append({'label':label,'role_ids':[r.id for r in roles]})
    with sqlite3.connect(DB) as c:
        count=c.execute('SELECT COUNT(*) FROM panels WHERE guild_id=?',(i.guild_id,)).fetchone()[0]
        cap=10 if has_premium(i.guild_id) else 3
        if count>=cap:
            await i.response.send_message(f'Ticket panel limit reached ({cap}). '+('' if has_premium(i.guild_id) else 'Premium increases it to 10.'),ephemeral=True); return
        cur=c.execute('INSERT INTO panels(guild_id,channel_id,title,body,options_json) VALUES(?,?,?,?,?)',(i.guild_id,target.id,title,description,json.dumps(options)))
        panel_id=cur.lastrowid
    embed=discord.Embed(title=title,description=description,color=discord.Color.blurple())
    embed.set_footer(text=f'Panel ID: {panel_id}')
    await target.send(embed=embed,view=TicketPanel(panel_id,options))
    await i.response.send_message(f'Panel posted in {target.mention} with {len(options)} options: '+', '.join(o['label'] for o in options),ephemeral=True)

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


def now_utc(): return datetime.datetime.now(datetime.timezone.utc)

@tasks.loop(seconds=60)
async def expire_tempbans():
    now=now_utc().isoformat()
    with sqlite3.connect(DB) as c:
        rows=c.execute('SELECT guild_id,user_id FROM tempbans WHERE unban_at<=?',(now,)).fetchall()
    for gid,uid in rows:
        guild=bot.get_guild(gid)
        if not guild: continue
        try:
            await guild.unban(discord.Object(id=uid),reason='Temporary ban expired')
        except discord.NotFound: pass
        except discord.HTTPException: logging.exception('Could not expire tempban for %s',uid); continue
        with sqlite3.connect(DB) as c: c.execute('DELETE FROM tempbans WHERE guild_id=? AND user_id=?',(gid,uid))

@bot.tree.command(name='mute',description='Premium: temporarily mute a member with a Discord timeout')
@app_commands.checks.has_permissions(moderate_members=True)
@app_commands.describe(minutes='1–40320 minutes (up to 28 days)',reason='Reason for the mute')
async def mute(i:discord.Interaction,member:discord.Member,minutes:app_commands.Range[int,1,40320],reason:app_commands.Range[str,1,300]='No reason provided'):
    if not await premium_gate(i): return
    await member.timeout(datetime.timedelta(minutes=minutes),reason=f'{reason} | by {i.user}')
    await i.response.send_message(f'Timed out {member.mention} for {minutes} minutes.',ephemeral=True)

@bot.tree.command(name='tempban',description='Premium: ban a member for a limited time')
@app_commands.checks.has_permissions(ban_members=True)
@app_commands.describe(hours='Duration from 1 to 720 hours',reason='Reason for the ban')
async def tempban(i:discord.Interaction,member:discord.Member,hours:app_commands.Range[int,1,720],reason:app_commands.Range[str,1,300]='No reason provided'):
    if not await premium_gate(i): return
    expires=now_utc()+datetime.timedelta(hours=hours)
    await member.ban(reason=f'Temporary {hours}h ban: {reason} | by {i.user}')
    with sqlite3.connect(DB) as c: c.execute('INSERT INTO tempbans(guild_id,user_id,unban_at) VALUES(?,?,?) ON CONFLICT(guild_id,user_id) DO UPDATE SET unban_at=excluded.unban_at',(i.guild_id,member.id,expires.isoformat()))
    await i.response.send_message(f'Banned {member} for {hours} hours; scheduled to unban {discord.utils.format_dt(expires,"R")}.',ephemeral=True)

@bot.tree.command(name='warn',description='Premium: issue a recorded warning')
@app_commands.checks.has_permissions(moderate_members=True)
async def warn(i:discord.Interaction,member:discord.Member,reason:app_commands.Range[str,1,300]):
    if not await premium_gate(i): return
    with sqlite3.connect(DB) as c:
        c.execute('INSERT INTO warnings(guild_id,user_id,moderator_id,reason,created_at) VALUES(?,?,?,?,?)',(i.guild_id,member.id,i.user.id,reason,now_utc().isoformat()))
        count=c.execute('SELECT COUNT(*) FROM warnings WHERE guild_id=? AND user_id=?',(i.guild_id,member.id)).fetchone()[0]
    await i.response.send_message(f'Warned {member.mention}. They now have {count} recorded warnings. Reason: {reason}',ephemeral=True)

@bot.tree.command(name='warnings',description='Premium: view a member’s recent warnings')
@app_commands.checks.has_permissions(moderate_members=True)
async def warnings(i:discord.Interaction,member:discord.Member):
    if not await premium_gate(i): return
    with sqlite3.connect(DB) as c: rows=c.execute('SELECT reason,moderator_id,created_at FROM warnings WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 10',(i.guild_id,member.id)).fetchall()
    if not rows: await i.response.send_message(f'{member.mention} has no recorded warnings.',ephemeral=True); return
    text='\n'.join(f'• {r[0]} — <@{r[1]}> · <t:{int(datetime.datetime.fromisoformat(r[2]).timestamp())}:R>' for r in rows)[:1800]
    await i.response.send_message(f'**Recent warnings for {member}:**\n{text}',ephemeral=True)

@bot.tree.command(name='automod_setup',description='Premium: configure blocked words, invites, and spam detection')
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.describe(blocked_words='Comma-separated words (leave blank for none)',block_invites='Delete Discord invite links?',spam_limit='Messages per 10 seconds before timeout (3–10)')
async def automod_setup(i:discord.Interaction,blocked_words:app_commands.Range[str,0,500]='',block_invites:bool=True,spam_limit:app_commands.Range[int,3,10]=5):
    if not await premium_gate(i): return
    words=[w.strip().lower() for w in blocked_words.split(',') if w.strip()]
    with sqlite3.connect(DB) as c: c.execute('INSERT INTO automod(guild_id,blocked_words,block_invites,spam_limit) VALUES(?,?,?,?) ON CONFLICT(guild_id) DO UPDATE SET blocked_words=excluded.blocked_words,block_invites=excluded.block_invites,spam_limit=excluded.spam_limit',(i.guild_id,json.dumps(words),int(block_invites),spam_limit))
    await i.response.send_message(f'Premium automod enabled. Blocked words: {len(words)}; invite links: {"blocked" if block_invites else "allowed"}; spam threshold: {spam_limit} messages/10s.',ephemeral=True)

@bot.tree.command(name='automod_disable',description='Premium: disable automod in this server')
@app_commands.checks.has_permissions(manage_guild=True)
async def automod_disable(i:discord.Interaction):
    if not await premium_gate(i): return
    with sqlite3.connect(DB) as c: c.execute('DELETE FROM automod WHERE guild_id=?',(i.guild_id,))
    await i.response.send_message('Automod disabled.',ephemeral=True)

spam_events=defaultdict(deque)
@bot.event
async def on_message(message:discord.Message):
    if not message.guild or message.author.bot: return
    with sqlite3.connect(DB) as c: cfg=c.execute('SELECT blocked_words,block_invites,spam_limit FROM automod WHERE guild_id=?',(message.guild.id,)).fetchone()
    if not cfg: return
    content=message.content.lower()
    blocked=json.loads(cfg[0])
    reason=None
    if any(word in content for word in blocked): reason='Blocked word'
    if cfg[1] and re.search(r'(discord\.gg/|discord(?:app)?\.com/invite/)',content): reason='Invite link'
    bucket=spam_events[(message.guild.id,message.author.id)]
    stamp=time.monotonic(); bucket.append(stamp)
    while bucket and stamp-bucket[0]>10: bucket.popleft()
    if len(bucket)>=cfg[2]:
        reason='Spam'; bucket.clear()
    if reason:
        try:
            await message.delete()
            if reason=='Spam' and isinstance(message.author,discord.Member):
                await message.author.timeout(datetime.timedelta(minutes=1),reason='Premium automod: spam')
            await message.channel.send(f'{message.author.mention}, your message was removed: {reason}.',delete_after=6)
        except discord.Forbidden: logging.warning('Automod lacks permission in channel %s',message.channel.id)
        except discord.HTTPException: logging.exception('Automod action failed')

@bot.tree.command(name='announce',description='Premium: post an announcement embed')
@app_commands.checks.has_permissions(manage_guild=True)
async def announce(i: discord.Interaction,channel: discord.TextChannel,title: app_commands.Range[str,1,100],message: app_commands.Range[str,1,1500]):
    if not await premium_gate(i): return
    embed=discord.Embed(title=title,description=message,color=discord.Color.gold())
    await channel.send(embed=embed)
    await i.response.send_message(f'Announcement sent to {channel.mention}.',ephemeral=True)

@bot.tree.command(name='invite_setup',description='Set the channel for live invite-join announcements')
@app_commands.checks.has_permissions(manage_guild=True)
async def invite_setup(i: discord.Interaction,channel: discord.TextChannel):
    with sqlite3.connect(DB) as c:
        c.execute('INSERT INTO invite_config(guild_id,channel_id) VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id',(i.guild_id,channel.id))
    await i.response.send_message(f'Live invite announcements will be posted in {channel.mention}.',ephemeral=True)

@bot.tree.command(name='invites',description='Check tracked invite totals')
@app_commands.describe(user='Member to check; defaults to you')
async def invites(i: discord.Interaction,user: discord.Member=None):
    member=user or i.user
    with sqlite3.connect(DB) as c:
        row=c.execute('SELECT uses FROM invite_counts WHERE guild_id=? AND inviter_id=?',(i.guild_id,member.id)).fetchone()
    await i.response.send_message(f'{member.mention} has **{row[0] if row else 0}** tracked joins.',ephemeral=True)

@bot.tree.command(name='inviter',description='Check which member invited someone')
@app_commands.describe(member='Member whose inviter you want to check')
async def inviter(i: discord.Interaction,member: discord.Member):
    with sqlite3.connect(DB) as c:
        row=c.execute('SELECT inviter_id,invite_code,joined_at FROM join_attribution WHERE guild_id=? AND joined_user=?',(i.guild_id,member.id)).fetchone()
    if not row or not row[0]:
        await i.response.send_message(f"I don't have a reliable invite record for {member.mention} (they may have joined before tracking was enabled).",ephemeral=True); return
    inv=i.guild.get_member(row[0])
    await i.response.send_message(f'{member.mention} was invited by {inv.mention if inv else f"<@{row[0]}>"} using invite `{row[1]}`. Join time: <t:{int(datetime.datetime.fromisoformat(row[2]).timestamp())}:R>.',ephemeral=True)

@bot.event
async def on_invite_create(invite):
    try: invite_cache.setdefault(invite.guild.id,{})[invite.code]=invite.uses
    except Exception: pass

@bot.event
async def on_invite_delete(invite):
    invite_cache.setdefault(invite.guild.id,{}).pop(invite.code,None)

@bot.event
async def on_member_join(member):
    used=None
    try:
        invites_now=await member.guild.invites()
        current={inv.code:(inv.uses or 0) for inv in invites_now}
        previous=invite_cache.get(member.guild.id,{})
        used=next((inv for inv in invites_now if (inv.uses or 0)>previous.get(inv.code,0)),None)
        invite_cache[member.guild.id]=current
        if used and used.inviter:
            now=datetime.datetime.now(datetime.timezone.utc).isoformat()
            with sqlite3.connect(DB) as c:
                c.execute('INSERT INTO invite_counts(guild_id,inviter_id,uses) VALUES(?,?,1) ON CONFLICT(guild_id,inviter_id) DO UPDATE SET uses=uses+1',(member.guild.id,used.inviter.id))
                c.execute('INSERT OR REPLACE INTO join_attribution(guild_id,joined_user,inviter_id,invite_code,joined_at) VALUES(?,?,?,?,?)',(member.guild.id,member.id,used.inviter.id,used.code,now))
            with sqlite3.connect(DB) as c:
                cfg=c.execute('SELECT channel_id FROM invite_config WHERE guild_id=?',(member.guild.id,)).fetchone()
                total=c.execute('SELECT uses FROM invite_counts WHERE guild_id=? AND inviter_id=?',(member.guild.id,used.inviter.id)).fetchone()[0]
            channel=member.guild.get_channel(cfg[0]) if cfg else None
            if channel:
                await channel.send(f'🎉 {member.mention} joined! Invited by {used.inviter.mention}; they now have **{total}** tracked invites.')
    except (discord.Forbidden,discord.HTTPException):
        logging.exception('Invite attribution failed for guild %s',member.guild.id)
    with sqlite3.connect(DB) as c:
        row=c.execute('SELECT welcome_channel,welcome_text FROM config WHERE guild_id=?',(member.guild.id,)).fetchone()
    if row:
        channel=member.guild.get_channel(row[0])
        if channel:
            try: await channel.send(row[1].replace('{user}',member.mention))
            except discord.Forbidden: logging.exception('Missing permission to send welcome message')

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
