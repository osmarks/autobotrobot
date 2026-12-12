import random
import aiohttp
from collections import defaultdict, deque
import discord.ext.commands as commands
import discord
from datetime import datetime, timedelta, timezone
from pathlib import Path
import asyncio
import logging
import re
import msgpack
import numpy as np
import base64

import util

cleaner = commands.clean_content()
def clean(ctx, text):
    return cleaner.convert(ctx, text)

DISCORD_MESSAGE_LIMIT = 2000

# Modern chat completion endpoints can call tools, so the bot can actually
# schedule a reminder instead of us scraping its prose for a timestamp.
REMINDER_TOOL = {
    "type": "function",
    "function": {
        "name": "set_reminder",
        "description": "Schedule a reminder to be sent in this channel at a given time. Call this rather than merely claiming in text that a reminder has been set.",
        "parameters": {
            "type": "object",
            "properties": {
                "time": {
                    "type": "string",
                    "description": "When to fire the reminder: an absolute 'YYYY-MM-DD HH:MM:SS' time, a relative offset such as '2h30m', or natural language such as 'tomorrow at noon'."
                },
                "reminder": {
                    "type": "string",
                    "description": "What to remind people about."
                }
            },
            "required": ["time", "reminder"],
            "additionalProperties": False
        }
    }
}

REMINDER_REGEX = r"scheduled for (\d+-\d{2}-\d{2} \d{2}:\d{2}:\d{2})"

class Sentience(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.timeouts = {}
        self.session = aiohttp.ClientSession()
        self.autopraise_spontaneous_times = {}
        self.autopraise_triggered_times = {}
        self.praise_context_buffers = defaultdict(deque)
        self.vecs = np.stack([ np.frombuffer(base64.b64decode(v), dtype=np.float16) for v in util.config["autoban"]["vecs"] ])
        self.seen_users = defaultdict(lambda: 0)

    async def history_records(self, ctx, n=20):
        """Recent channel history, oldest first, in a form which can be rendered either
        as chat messages or as a flat transcript for text completion backends."""
        PREFIXES = [ ctx.prefix + "ai", ctx.prefix + "ag", ctx.prefix + "autogollark", ctx.prefix + "gollark" ]
        own_name = util.config["ai"]["own_name"]

        records = []
        seen = set()
        length = 0
        async for message in ctx.channel.history(limit=n):
            content = message.content
            for prefix in PREFIXES:
                if content.startswith(prefix):
                    content = content.removeprefix(prefix).lstrip()
            if not content and message.embeds:
                content = message.embeds[0].title
            elif not content and message.attachments:
                content = "[attachments]"
            if not content:
                continue

            is_own = message.author == self.bot.user
            if is_own:
                if content in seen: continue
                seen.add(content)

            reply_note = None
            if message.reference:
                if ref := message.reference.cached_message:
                    ref_name = own_name if ref.author == self.bot.user else ref.author.display_name
                    reply_note = f"[replying to {ref_name} at {util.render_time(ref.created_at)}]"

            records.append({
                "own": is_own,
                "name": own_name if is_own else message.author.display_name,
                "time": util.render_time(message.created_at),
                "text": content,
                "reply_note": reply_note,
                # vision-capable backends get the images; everyone else sees the text
                "images": [] if is_own else [ (a.url, a.content_type) for a in message.attachments
                    if (a.content_type or "").startswith("image/") ]
            })

            length += len(content) + len(records[-1]["name"]) + 10
            if length > util.config["ai"]["max_len"]:
                break
        records.reverse()
        return records

    def chat_messages(self, records):
        """Render history as chat messages: the bot's own lines are assistant turns,
        everyone else's are user turns tagged with who said what and when."""
        system = util.config["ai"].get("system_prompt") or util.config["ai"]["prompt_start"]
        messages = [util.message("system", system.strip())]
        for record in records:
            if record["own"]:
                messages.append(util.message("assistant", record["text"]))
                continue
            header = f"[{record['time']}] {record['name']}:"
            if record["reply_note"]: header = record["reply_note"] + "\n" + header
            parts = [util.text_part(f"{header} {record['text']}")]
            parts.extend(util.image_part(url, mime_type) for url, mime_type in record["images"])
            messages.append(util.message("user", parts, name=record["name"]))
        # some APIs require the last turn to be a user turn
        if not records or records[-1]["own"]:
            messages.append(util.message("user", f"[{util.render_time(datetime.now(timezone.utc))}] (continue)"))
        return messages

    def legacy_prompt(self, records):
        """Render history as the flat transcript text completion backends expect."""
        lines = []
        for record in records:
            if record["reply_note"]: lines.append(record["reply_note"] + "\n")
            lines.append(f"[{record['time']}] {record['name']}: {record['text']}\n")
        lines.append(f'[{util.render_time(datetime.now(timezone.utc))}] {util.config["ai"]["own_name"]}:')
        return util.config["ai"]["prompt_start"] + "\n".join(lines)

    def reminder_tools(self, ctx):
        if not util.config["ai"].get("tools"): return None, None
        reminders_cog = self.bot.get_cog("Reminders")
        if not reminders_cog: return None, None

        async def handle(call):
            if call.name != "set_reminder": return f"error: no such tool {call.name}"
            time = str(call.arguments.get("time", "")).strip()
            reminder = str(call.arguments.get("reminder", "")).strip()
            if not time or not reminder: return "error: both time and reminder are required"
            await reminders_cog.remind(ctx, time=time, reminder=reminder, notify=False)
            return f"reminder scheduled for {time}"

        return [REMINDER_TOOL], handle

    async def send_chunked(self, ctx, text):
        """Discord caps messages at 2000 characters; chat models do not."""
        while text:
            if len(text) <= DISCORD_MESSAGE_LIMIT:
                chunk, text = text, ""
            else:
                split = text.rfind("\n", 0, DISCORD_MESSAGE_LIMIT)
                if split <= 0: split = DISCORD_MESSAGE_LIMIT
                chunk, text = text[:split], text[split:].lstrip("\n")
            await ctx.send(chunk)

    async def scrape_reminder(self, ctx, generation, query):
        """Fallback for backends without tool calling: trust the model's own prose."""
        reminders_cog = self.bot.get_cog("Reminders")
        if not reminders_cog: return
        if reminder_timestamp := re.search(REMINDER_REGEX, generation):
            await reminders_cog.remind(ctx, time=reminder_timestamp.group(1), reminder=query or generation, notify=False)

    @commands.command(help="Highly advanced AI Assistant.")
    async def ai(self, ctx, *, query=None):
        if timeout := self.timeouts.get(ctx.channel.id):
            if timeout > datetime.now():
                return
        records = await self.history_records(ctx)
        tools, tool_handler = self.reminder_tools(ctx)

        async with ctx.typing():
            try:
                generation = await util.generate_chat(self.session, self.chat_messages(records),
                    prompt=self.legacy_prompt(records), stop=["\n\n[", "\n---\n"],
                    assistant_name=util.config["ai"]["own_name"], tools=tools, tool_handler=tool_handler)
            except util.LLMError as e:
                raise ValueError(f"No LLM backend available ({e}).")

        text = generation.text.strip().rstrip("\n[ ")
        if text:
            await self.send_chunked(ctx, text)
            if not generation.tool_calls:
                await self.scrape_reminder(ctx, text, query)
        elif generation.tool_calls:
            await ctx.send("Done.")

        if text.endswith("/quit"):
            await ctx.send("Disconnecting AI as requested.")
            self.timeouts[ctx.channel.id] = datetime.now() + timedelta(seconds=1200)

    @commands.command(help="Search meme library.", aliases=["memes"])
    async def meme(self, ctx, *, query=None):
        search_many = ctx.invoked_with == "memes"
        raw_memes = await util.user_config_lookup(ctx, "enable_raw_memes") == "true"
        async with self.session.post(util.config["memetics"]["meme_search_backend"], json={
            "terms": [{"text": query, "weight": 1}],
            "k": 200
        }) as res:
            results = await res.json()
            mat = results["matches"][:(4 if search_many else 1)]
        if raw_memes:
            o_files = [ discord.File(Path(util.config["memetics"]["memes_local"]) / Path(util.config["memetics"]["meme_base"]) / m[1]) for m in mat ]
        else:
            o_files = [ discord.File(Path(util.config["memetics"]["memes_local"]) / util.meme_thumbnail(results, m)) for m in mat ]
        await ctx.send(files=o_files)

    async def spontaneous_praise(self, target, delay):
        await asyncio.sleep(delay)
        del self.autopraise_spontaneous_times[target["user"]]
        await self.praise(target, target["spontaneous_channel"], util.config["autopraise"]["spontaneous_prompt"])

    async def praise(self, target, channel, prompt):
        chan = self.bot.get_channel(channel)
        if chan:
            context = "\n".join(self.praise_context_buffers[target["user"]])
            try:
                generation = await util.generate_chat(self.session, [
                    util.message("system", prompt),
                    util.message("user", context or "(nothing has been said yet)")
                ], group="chat_completions", max_tokens=util.config["autopraise"].get("max_tokens", 1000))
            except util.LLMError as e:
                logging.warning("Autopraise generation failed: %s", e)
                return
            praise_message = generation.text.strip()
            if praise_message and praise_message != util.config["autopraise"]["no_praise"]:
                await chan.send(praise_message)
                self.praise_context_buffers[target["user"]].append(f"{util.config["ai"]["own_name"]}: {praise_message}")
            else:
                # if no praise occurred, reset the timer
                del self.autopraise_triggered_times[target["user"]]

    @commands.Cog.listener("on_message")
    async def auto_praise(self, msg):
        now = util.timestamp()
        # if anyone uses this, rearrange to dict users → spec, for efficiency
        for target in util.config["autopraise"]["targets"]:
            if msg.guild and target["guild"] == msg.guild.id and target["user"] == msg.author.id:
                if msg.channel.id in target["channels"]:
                    if msg.content and msg.content.strip(): self.praise_context_buffers[msg.author.id].append(f"{msg.author.name}: {msg.content.strip()}")
                    if len(self.praise_context_buffers[msg.author.id]) >= target["context_length"]:
                        self.praise_context_buffers[msg.author.id].popleft()

                    # no spontaneous praise event within window: dispatch
                    if msg.author.id not in self.autopraise_spontaneous_times:
                        spontaneous_praise_delay = random.expovariate(target["spontaneous_interval"] / 2) + target["spontaneous_interval"] / 2
                        logging.info("Scheduling spontaneous praise for %d delay %f", msg.author.id, spontaneous_praise_delay)
                        self.autopraise_spontaneous_times[msg.author.id] = now + spontaneous_praise_delay
                        asyncio.create_task(self.spontaneous_praise(target, spontaneous_praise_delay))

                    may_praise_at = self.autopraise_triggered_times.get(msg.author.id)
                    if may_praise_at is None or may_praise_at < now:
                        logging.info("Triggered praise event for %d", msg.author.id)
                        self.autopraise_triggered_times[msg.author.id] = now + target["triggered_interval"]
                        await self.praise(target, msg.channel.id, util.config["autopraise"]["triggered_prompt"])

    async def encode(self, msg):
        content_blobs = []
        for attachment in msg.attachments:
            if attachment.size < 8_000_000:
                content = await attachment.read()
                content_blobs.append(content)
        if not content_blobs: return
        async with self.session.post(util.config["autoban"]["clip"], headers={"content-type": "application/msgpack"}, data=msgpack.packb({"images": content_blobs})) as res:
            data = await res.read()
            res = msgpack.unpackb(data)
            return np.stack([ np.frombuffer(x, dtype=np.float16) for x in res ])

    @commands.check(util.admin_check)
    @commands.command()
    async def clip_encode(self, ctx):
        data = (await self.encode(ctx.message)).tobytes()
        data = base64.b64encode(data).decode("utf-8")
        print(data)

    @commands.Cog.listener("on_message")
    async def auto_ban_spammers(self, msg):
        if msg.guild and msg.guild.id in util.config["autoban"]["servers"] and self.seen_users[msg.guild.id, msg.author.id] < 4 and msg.author.id != self.bot.user.id:
            logging.info("scanning %d", msg.author.id)
            vecs = await self.encode(msg)
            if vecs is not None and ((mat := vecs @ self.vecs.T) > 0.98).any():
                logging.warning("banning %d", msg.author.id)
                await msg.guild.ban(reason="spam autodetected")
                await msg.channel.send(f"User <@{msg.author.id}> was banned for this post ({repr(mat.tolist())}).")
        if msg.guild:
            self.seen_users[msg.guild.id, msg.author.id] += 1

async def setup(bot):
    await bot.add_cog(Sentience(bot))
