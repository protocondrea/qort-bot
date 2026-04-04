import discord
from discord import app_commands
import aiohttp
import asyncio
import traceback
from datetime import datetime, timedelta
import json
import os

TOKEN = os.getenv("TOKEN")

ALERT_CHANNEL_ID = 1489771003004321903
GUILD_ID = 348175815822802946
HISTORY_FILE = "history.json"
OWNER_ID = 159382991204777985

intents = discord.Intents.default()
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)

last_alert_time = None
ALERT_COOLDOWN = 900

price_history = []

last_price = None
last_change_pct = None
last_symbol = "➖"

# ---------------- UTIL ---------------- #

def log_error(error_text):
    with open("error.log", "a", encoding="utf-8") as f:
        f.write(f"[{datetime.now()}]\n{error_text}\n\n")


def load_history():
    global price_history

    if not os.path.exists(HISTORY_FILE):
        price_history = []
        return

    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

            price_history = [
                (datetime.fromisoformat(entry["time"]), entry["price"])
                for entry in data
            ]
    except Exception:
        price_history = []


def save_history_to_file():
    try:
        data = [
            {"time": ts.isoformat(), "price": price}
            for ts, price in price_history
        ]

        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    except Exception as e:
        log_error(f"History save failed: {e}")


def get_24h_reference_price():
    if not price_history:
        return None

    now = datetime.now()
    target_time = now - timedelta(hours=24)

    closest = None
    closest_diff = None

    for ts, price in price_history:
        diff = abs((ts - target_time).total_seconds())

        if closest is None or diff < closest_diff:
            closest = price
            closest_diff = diff

    return closest


async def fetch_json(session, url):
    async with session.get(url, timeout=10) as res:
        text = await res.text()

        if res.status != 200:
            raise Exception(f"HTTP {res.status}: {text[:200]}")

        return json.loads(text)


async def get_ltc_price(session):
    url = "https://api.coingecko.com/api/v3/simple/price?ids=litecoin&vs_currencies=usd"
    data = await fetch_json(session, url)
    return data["litecoin"]["usd"]


async def get_qort_ltc(session):
    url = "https://node2.exqlorer.com/crosschain/trades?foreignBlockchain=LITECOIN&reverse=true&limit=100"
    data = await fetch_json(session, url)

    trades = data[:5] if len(data) >= 5 else data

    weighted_sum = 0
    total_weight = 0

    for trade in trades:
        qort = float(trade["qortAmount"])
        ltc = float(trade["foreignAmount"])

        if qort > 0:
            price = ltc / qort
            weighted_sum += price * qort
            total_weight += qort

    return weighted_sum / total_weight


async def get_qort_usd(session):
    ltc_price = await get_ltc_price(session)
    qort_ltc = await get_qort_ltc(session)
    return qort_ltc * ltc_price


async def send_alert(msg):
    global last_alert_time

    now = datetime.now()

    if last_alert_time and (now - last_alert_time).total_seconds() < ALERT_COOLDOWN:
        return

    channel = client.get_channel(ALERT_CHANNEL_ID)
    if channel:
        await channel.send(msg)
        last_alert_time = now


async def save_price_snapshot(price):
    global price_history

    now = datetime.now()

    if not price_history or (now - price_history[-1][0]) >= timedelta(hours=6):
        price_history.append((now, price))

        if len(price_history) > 12:
            price_history.pop(0)

        save_history_to_file()


# ---------------- LOOP ---------------- #

async def price_loop():
    await client.wait_until_ready()

    async with aiohttp.ClientSession() as session:
        while True:
            try:
                price = await get_qort_usd(session)

                reference_price = get_24h_reference_price()

                if reference_price:
                    change_pct = ((price - reference_price) / reference_price) * 100

                    if change_pct > 0:
                        symbol = "▲"
                    elif change_pct < 0:
                        symbol = "▼"
                    else:
                        symbol = "➖"
                else:
                    change_pct = 0
                    symbol = "➖"

                global last_price, last_change_pct, last_symbol
                last_price = price
                last_change_pct = change_pct
                last_symbol = symbol

                await save_price_snapshot(price)

                sleep_time = 300  # normal

            except Exception as e:
                err = traceback.format_exc()
                print(err)
                log_error(err)

                error_text = str(e)

                # 🔇 ignore 429 spam
                if "429" not in error_text:
                    try:
                        await send_alert(f"⚠️ Bot error:\n```{error_text[:1500]}```")
                    except:
                        pass

                if "429" in error_text:
                    sleep_time = 120
                else:
                    sleep_time = 60

                if last_price is None:
                    await asyncio.sleep(sleep_time)
                    continue

                price = last_price
                change_pct = last_change_pct
                symbol = last_symbol

            activity = discord.Activity(
                type=discord.ActivityType.watching,
                name=f"{symbol} QORT: ${price:.4f} ({change_pct:+.2f}% 24h)"
            )

            await client.change_presence(activity=activity)

            await asyncio.sleep(sleep_time)


# ---------------- COMMAND GROUP ---------------- #

class QortGroup(app_commands.Group):
    def __init__(self):
        super().__init__(name="qort", description="QORT commands")


qort_group = QortGroup()


@qort_group.command(name="history", description="Show last 3 days price history")
async def history(interaction: discord.Interaction):

    if not price_history:
        await interaction.response.send_message("No history available yet.", ephemeral=True)
        return

    history_reversed = list(reversed(price_history))[:5]

    lines = []
    for i, (ts, price) in enumerate(history_reversed):
        arrow = "➖"
        change_str = "—"

        if i > 0:
            prev_price = history_reversed[i - 1][1]

            if price > prev_price:
                arrow = "📈"
            elif price < prev_price:
                arrow = "📉"

            change = ((price - prev_price) / prev_price) * 100
            change_str = f"{change:+.2f}%"

        time_str = ts.strftime("%d %b %H:%M")
        lines.append(f"{arrow} `{time_str}`  **${price:.4f}**  ({change_str})")

    embed = discord.Embed(
        title="📊 QORT Price History",
        description="\n".join(lines),
        color=discord.Color.blurple()
    )

    embed.set_footer(text="Snapshots every 6h • Last ~30 hours")

    await interaction.response.send_message(embed=embed)


@qort_group.command(name="help", description="Show available commands")
async def help_cmd(interaction: discord.Interaction):

    description = (
        "\n"
        "**/qort history**\n"
        "Shows recent price snapshots\n\n"
        "**/qort help**\n"
        "Displays this help message"
    )

    embed = discord.Embed(
        title="ℹ️ QORT Bot Help",
        description=description,
        color=discord.Color.blurple()
    )

    embed.set_footer(text="Updates every 5 min")

    await interaction.response.send_message(embed=embed, ephemeral=True)


# ---------------- EVENTS ---------------- #

@client.event
async def on_ready():
    print(f"Logged in as {client.user}")

    load_history()

    guild = discord.Object(id=GUILD_ID)

    try:
        tree.add_command(qort_group, guild=guild)
        await tree.sync(guild=guild)
    except Exception as e:
        print(f"Sync failed: {e}")

    # 👇 ADD THIS BLOCK HERE
    activity = discord.Activity(
        type=discord.ActivityType.watching,
        name="⏳ Loading QORT price..."
    )
    await client.change_presence(activity=activity)

    await send_alert("✅ Bot started successfully")

    asyncio.create_task(price_loop())


client.run(TOKEN)
