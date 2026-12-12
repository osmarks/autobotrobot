import discord
import logging
import asyncio
import aiohttp
import random
import prometheus_client
from datetime import datetime, timezone
import discord.ext.commands as commands

import util

config = util.config

intents = discord.Intents.default()
intents.members = True
intents.presences = True
intents.message_content = True

bot = discord.Client(allowed_mentions=discord.AllowedMentions(everyone=False, users=True, roles=True), intents=intents)

cleaner = commands.clean_content()
def clean(ctx, text):
    return cleaner.convert(ctx, text)

AUTOGOLLARK_MARKER = "​"
DISCORD_MESSAGE_LIMIT = 2000

DEFAULT_SYSTEM_PROMPT = """You are {name}, talking in a Discord channel. Write only {name}'s next message, in {name}'s voice, with no narration or quoting of other people's lines.
The following are excerpts from {name}'s past conversations, provided as reference for voice and opinions:"""

async def history_records(ctx, n=20):
    """Recent channel history, oldest first; see sentience.Sentience.history_records."""
    name = config["autogollark"]["name"]
    records = []
    seen = set()
    length = 0
    async for message in ctx.channel.history(limit=n):
        content = message.content
        if not content and message.embeds:
            content = message.embeds[0].title
        elif not content and message.attachments:
            content = "[attachments]"
        if not content:
            continue
        content = content.removeprefix(AUTOGOLLARK_MARKER)

        is_own = message.author == bot.user
        if is_own:
            if content in seen: continue
            seen.add(content)

        reply_note = None
        if message.reference:
            if ref := message.reference.cached_message:
                ref_name = name if ref.author == bot.user else ref.author.display_name
                reply_note = f"[replying to {ref_name} at {util.render_time(ref.created_at)}]"

        records.append({
            "own": is_own,
            "name": name if is_own else message.author.display_name,
            "time": util.render_time(message.created_at),
            "text": content,
            "reply_note": reply_note
        })

        length += len(content) + len(records[-1]["name"]) + 10
        if length > util.config["ai"]["max_len"]:
            break
    records.reverse()
    return records

def legacy_prompt(records, prime=True):
    lines = []
    for record in records:
        if record["reply_note"]: lines.append(record["reply_note"])
        lines.append(f"[{record['time']}] {record['name']}: {record['text']}\n")
    if prime:
        lines.append(f'[{util.render_time(datetime.now(timezone.utc))}] {config["autogollark"]["name"]}:')
    return "".join(lines)

def chat_messages(records, archive):
    name = config["autogollark"]["name"]
    header = config["autogollark"].get("system_prompt", DEFAULT_SYSTEM_PROMPT).format(name=name)
    messages = [util.message("system", f"{header}\n\n{archive}".strip())]
    for record in records:
        if record["own"]:
            messages.append(util.message("assistant", record["text"]))
            continue
        text = f"[{record['time']}] {record['name']}: {record['text']}"
        if record["reply_note"]: text = record["reply_note"] + "\n" + text
        messages.append(util.message("user", text, name=record["name"]))
    if not records or records[-1]["own"]:
        messages.append(util.message("user", f"[{util.render_time(datetime.now(timezone.utc))}] (continue)"))
    return messages

async def retrieve_archive(ctx, session, conversation):
    """Fetch the most relevant chunks of archived messages for this conversation."""
    name = config["autogollark"]["name"]
    gollark_chunks = []
    async with session.post(util.config["autogollark"]["api"], json={"query": conversation}) as res:
        for chunk in (await res.json()):
            gollark_chunk = []
            if sum(len(y) for x in gollark_chunks for y in x) > util.config["autogollark"]["max_context_chars"]: gollark_chunks.pop(0)
            for message in chunk:
                dt = datetime.fromisoformat(message["timestamp"])
                line = f"[{util.render_time(dt)}] {message['author'] or name}: {await clean(ctx, message['contents'])}\n"
                gollark_chunk.append(line)

                # ugly hack to remove duplicates
                ds = []
                for chunk in gollark_chunks:
                    if line in chunk and line != "---\n": ds.append(chunk)
                for d in ds:
                    try:
                        gollark_chunks.remove(d)
                    except ValueError: pass

            gollark_chunk.append("---\n")
            gollark_chunks.append(gollark_chunk)

    return "".join("".join(x) for x in gollark_chunks)

async def send_chunked(ctx, text):
    while text:
        if len(text) <= DISCORD_MESSAGE_LIMIT:
            chunk, text = text, ""
        else:
            split = text.rfind("\n", 0, DISCORD_MESSAGE_LIMIT)
            if split <= 0: split = DISCORD_MESSAGE_LIMIT
            chunk, text = text[:split], text[split:].lstrip("\n")
        await ctx.send(chunk)

async def autogollark(ctx, session):
    name = config["autogollark"]["name"]
    records = await history_records(ctx, n=20)
    conversation = legacy_prompt(records)
    archive = await retrieve_archive(ctx, session, conversation)

    try:
        generation = await util.generate_chat(session, chat_messages(records, archive),
            prompt=archive + conversation, stop=["\n["], assistant_name=name,
            group=config["autogollark"].get("backend_group", "llm_backend"))
    except util.LLMError as e:
        logging.warning("Autogollark generation failed: %s", e)
        return

    text = generation.text
    while True:
        new_text = text.strip().rstrip("[\n ")
        new_text = new_text.removesuffix("---")
        if new_text == text:
            break
        text = new_text
    if text:
        await send_chunked(ctx, text)

@bot.event
async def on_message(message):
    if message.channel.id in util.config["autogollark"]["channels"] and not message.author == bot.user:
        await autogollark(commands.Context(bot=bot, message=message, prefix="", view=None), bot.session)
    elif bot.user.mentioned_in(message) and not message.author == bot.user:
        await autogollark(commands.Context(bot=bot, message=message, prefix="", view=None), bot.session)

async def run_bot():
    bot.session = aiohttp.ClientSession()
    logging.info("Autogollark starting")
    await bot.start(config["autogollark"]["token"])
