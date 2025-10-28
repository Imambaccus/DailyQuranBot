# file: daily_quran_bot.py
# --- SSL fix first (macOS Python 3.13) ---
import truststore
truststore.inject_into_ssl()

import os, json, random, requests
from datetime import datetime
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from dotenv import load_dotenv

# ---------- Config ----------
load_dotenv()

# Fallback certs for Requests if needed
import certifi, os as _os
_os.environ.setdefault("SSL_CERT_FILE", certifi.where())
_os.environ.setdefault("REQUESTS_CA_BUNDLE", _os.environ["SSL_CERT_FILE"])

TOKEN = os.getenv("DISCORD_TOKEN")
DATA_FILE = "daily_quran_channels.json"
TZ = ZoneInfo("Europe/London")  # UK time

INTENTS = discord.Intents.default()
BOT = commands.Bot(command_prefix="!", intents=INTENTS)

# ---------- Quran API helpers (AlQuran.cloud) ----------
API_BASE = "https://api.alquran.cloud/v1"
_surah_meta_cache = None

def get_surah_meta():
    global _surah_meta_cache
    if _surah_meta_cache:
        return _surah_meta_cache
    r = requests.get(f"{API_BASE}/meta", timeout=15)
    r.raise_for_status()
    refs = r.json()["data"]["surahs"]["references"]
    _surah_meta_cache = [
        {"num": s["number"], "name": s["name"], "english": s["englishName"], "ayahs": s["numberOfAyahs"]}
        for s in refs
    ]
    return _surah_meta_cache

def pick_random_ayah():
    s_meta = random.choice(get_surah_meta())
    ayah = random.randint(1, s_meta["ayahs"])
    return s_meta["num"], ayah, s_meta["name"], s_meta["english"]

def get_ayah_bundle(surah:int, ayah:int, editions=("quran-uthmani","en.sahih")):
    url = f"{API_BASE}/ayah/{surah}:{ayah}/editions/{','.join(editions)}"
    r = requests.get(url, timeout=20)
    r.raise_for_status()
    data = r.json()["data"]
    return {item["edition"]["identifier"]: item for item in data}

def audio_url_for_ayah(surah:int, ayah:int, reciter="ar.alafasy"):
    try:
        r = requests.get(f"{API_BASE}/ayah/{surah}:{ayah}/{reciter}", timeout=15)
        r.raise_for_status()
        return r.json()["data"]["audio"]
    except Exception:
        return None

# ---------- Storage: multiple channels ----------
def _migrate_single_to_multi(obj: dict) -> list[int]:
    if isinstance(obj, dict) and "channel_id" in obj:
        try: return [int(obj["channel_id"])]
        except Exception: return []
    return []

def load_channels() -> list[int]:
    if not os.path.exists(DATA_FILE):
        old = "daily_quran_channel.json"
        if os.path.exists(old):
            try:
                with open(old, "r", encoding="utf-8") as f: prev = json.load(f)
                chans = _migrate_single_to_multi(prev)
                if chans: save_channels(chans); return chans
            except Exception: pass
        return []
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        out = []
        if isinstance(data, list):
            for x in data:
                try: out.append(int(x))
                except Exception: pass
        return out
    except Exception:
        return []

def save_channels(channels: list[int]) -> None:
    uniq = sorted(set(int(x) for x in channels))
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(uniq, f, ensure_ascii=False, indent=2)

def add_channel(channel_id: int) -> None:
    chans = load_channels(); chans.append(int(channel_id)); save_channels(chans)

def remove_channel(channel_id: int) -> bool:
    chans = load_channels(); new = [c for c in chans if c != int(channel_id)]
    save_channels(new); return len(new) != len(chans)

# ---------- Message builder ----------
def build_ayah_embed(ar_text:str, en_text:str, surah_num:int, ayah_num:int, surah_name_ar:str, surah_name_en:str, audio_url:str|None):
    # Title — with colon after the reference
    title = f"﴿ آية اليوم ﴾ — {surah_name_ar} ({surah_name_en}) {surah_num}:{ayah_num}:"
    e = discord.Embed(title=title)

    # Arabic first, larger via field name; English translation below it
    if len(ar_text) <= 256:
        # Arabic in field name (renders large)
        e.add_field(name=ar_text, value=f"**English (Sahih International):**\n{en_text}", inline=False)
    else:
        # Fallback for long verses
        e.description = f"{ar_text}\n\n**English (Sahih International):**\n{en_text}"

    # Audio section + reciter small print
    if audio_url:
        e.add_field(name="Audio", value=f"[▶️ Listen]({audio_url})\n*Reciter: Mishary Alafasy*", inline=False)

    # Quran.com link
    e.add_field(name="Read on Quran.com", value=f"https://quran.com/{surah_num}/{ayah_num}", inline=False)

    # Footer with date
    e.set_footer(text=f"Posted {datetime.now(TZ).strftime('%Y-%m-%d')}")
    return e




# ---------- Scheduler job ----------
async def send_daily_ayah():
    channels = load_channels()
    if not channels:
        print(f"[{datetime.now(TZ)}] No channels configured; skipping daily dispatch.")
        return
    try:
        s, a, s_ar, s_en = pick_random_ayah()
        editions = get_ayah_bundle(s, a)
        ar = editions["quran-uthmani"]["text"]
        en = editions["en.sahih"]["text"]
        audio = audio_url_for_ayah(s, a)
        embed = build_ayah_embed(ar, en, s, a, s_ar, s_en, audio)
    except Exception as e:
        print(f"[{datetime.now(TZ)}] ERROR fetching ayah -> {type(e).__name__}: {e}")
        return

    for channel_id in channels:
        try:
            channel = BOT.get_channel(channel_id) or await BOT.fetch_channel(channel_id)
            if hasattr(channel, "guild"):
                me = channel.guild.me
                perms = channel.permissions_for(me)
                if not (perms.send_messages and perms.embed_links):
                    print(f"[{datetime.now(TZ)}] SKIP channel {channel_id}: missing Send Messages or Embed Links.")
                    continue
            await channel.send(embed=embed)
            print(f"[{datetime.now(TZ)}] Sent daily āyah to channel {channel_id}: {s_ar} {s}:{a}")
        except Exception as e:
            print(f"[{datetime.now(TZ)}] ERROR sending to channel {channel_id}: {type(e).__name__}: {e}")

SCHEDULER = AsyncIOScheduler(timezone=TZ)
SCHEDULER.add_job(send_daily_ayah, CronTrigger(hour=23, minute=00))  # 23:00 UK

# ---------- Slash Commands ----------
class QuranDailyCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="add_daily_channel", description="Add THIS channel to the daily āyah list")
    async def add_daily_channel(self, interaction: discord.Interaction):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("You need Manage Server permission.", ephemeral=True); return
        await interaction.response.defer(ephemeral=True)
        add_channel(interaction.channel_id)
        await interaction.followup.send("Added this channel to the daily list ✅", ephemeral=True)

    @app_commands.command(name="remove_daily_channel", description="Remove THIS channel from the daily āyah list")
    async def remove_daily_channel(self, interaction: discord.Interaction):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("You need Manage Server permission.", ephemeral=True); return
        await interaction.response.defer(ephemeral=True)
        removed = remove_channel(interaction.channel_id)
        msg = "Removed this channel from the daily list ✅" if removed else "This channel was not in the daily list."
        await interaction.followup.send(msg, ephemeral=True)

    @app_commands.command(name="list_daily_channels", description="List channel IDs configured for daily posts")
    async def list_daily_channels(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        chans = load_channels()
        text = "No daily channels configured." if not chans else "Daily channels:\n" + "\n".join(f"- {c}" for c in chans)
        await interaction.followup.send(text, ephemeral=True)

    @app_commands.command(name="ayah_now", description="Post a random āyah in THIS channel right now")
    async def ayah_now(self, interaction: discord.Interaction):
        await interaction.response.defer()
        s, a, s_ar, s_en = pick_random_ayah()
        editions = get_ayah_bundle(s, a)
        ar = editions["quran-uthmani"]["text"]
        en = editions["en.sahih"]["text"]
        audio = audio_url_for_ayah(s, a)
        embed = build_ayah_embed(ar, en, s, a, s_ar, s_en, audio)
        await interaction.followup.send(embed=embed)
        print(f"[{datetime.now(TZ)}] Manual /ayah_now in {interaction.channel_id}: {s_ar} {s}:{a}")

    @app_commands.command(name="broadcast_now", description="Send the current daily āyah to ALL configured channels (admin only)")
    async def broadcast_now(self, interaction: discord.Interaction):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("Admin only.", ephemeral=True); return
        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send("Broadcasting to all configured channels…", ephemeral=True)
        await send_daily_ayah()

async def setup_bot():
    await BOT.add_cog(QuranDailyCog(BOT))
    # Force-refresh global commands so new ones (broadcast_now) appear faster
    await BOT.tree.sync()

@BOT.event
async def on_ready():
    await setup_bot()
    if not SCHEDULER.running:
        SCHEDULER.start()
    print(f"Logged in as {BOT.user} (ID: {BOT.user.id})")
    print(f"[{datetime.now(TZ)}] Scheduler active: daily at 22:40 UK")

if __name__ == "__main__":
    if not TOKEN:
        raise RuntimeError("DISCORD_TOKEN is missing in .env")
    BOT.run(TOKEN)
