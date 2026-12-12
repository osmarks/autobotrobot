import re
import asyncio
import os
import datetime
import parsedatetime
import ast
import copy
import random
from dateutil.relativedelta import relativedelta
import json
import discord
import toml
import os.path
from discord.ext import commands
import hashlib
import time
import math
import pytz
import collections
import aiohttp
import string
from pathlib import Path
import sys
import dataclasses
import logging
import prometheus_client

config = {}

config_path = os.path.join(os.path.dirname(__file__), "../config.toml")

# update in place for runtime config reload
def load_config():
    for k, v in toml.load(open(config_path, "r")).items(): config[k] = v

load_config()

def timestamp(): return int(datetime.datetime.now(tz=datetime.timezone.utc).timestamp())
def timestamp_µs(): return int(datetime.datetime.now(tz=datetime.timezone.utc).timestamp() * 1e6)

prefixes = {
    # big SI prefixes
    "Y": 24, "Z": 21, "E": 18, "P": 15, "T": 12, "G": 9, "M": 6, "k": 3, "h": 2, "da": 1,
    # small SI prefixes
    "d": -1, "c": -2, "m": -3, "µ": -6, "μ": -6, "u": -6, "n": -9, "p": -12, "f": -15, "a": -18, "z": -21, "y": -24,
    # highly dubiously useful unofficial prefixes
    "R": 27, "r": -27, "Q": 30, "q": -30, "X": 27, "x": -27, "W": 30, "w": -30
}
number = "(-?[0-9]+(?:\\.[0-9]+)?)(" + "|".join(prefixes.keys()) + ")?"

time_units = (
    ("galacticyears", "cosmicyears", "gy", "[Cc]y"),
    ("years", "y"),
    ("beelifespans", "🐝", "bees?"),
    ("months", "mo"),
    ("semesters",),
    ("fortnights", "ft?n?"),
    ("weeks", "w"),
    ("days", "d"),
    ("hours", "h"),
    # Wikipedia tells me this is a traditional Chinese timekeeping unit
    ("ke",),
    ("minutes", "m"),
    ("seconds", "s"),
    ("helloboiseconds", "hbseconds", "hbs")
)

tu_mappings = {
    # dateutil dislikes fractional years, but this is 250My
    "galacticyears": (7.8892315e15, "seconds"),
    # apparently the average lifespan of a Western honey bee - I'm not very sure whether this is workers/drones/queens or what so TODO
    "beelifespans": lambda: (random.randint(122, 152), "days"),
    "semesters": (18, "weeks"),
    "fortnights": (2, "weeks"),
    "ke": (864, "seconds"),
    "helloboiseconds": (1800, "seconds")
}

fractional_tu_mappings = {
    "years": (365.25, "days"), # Julian year
    "months": (30.4375, "days") # average month length
}

def rpartfor(u):
    if u[0][-1] == "s":
        l = [u[0] + "?"]
        l.extend(u[1:])
    else: l = u
    return f"(?:(?P<{u[0]}>{number})(?:{'|'.join(l)}))?[\t\n\r ]*"

short_timedelta_regex = re.compile("\n".join(map(rpartfor, time_units)), re.VERBOSE)

def parse_prefixed(s):
    match = re.match(number, s)
    if not match: raise ValueError("does not match metric-prefixed integer format - ensure prefix is valid")
    num = float(match.group(1))
    prefix = match.group(2)
    if prefix: num *= (10 ** prefixes[prefix])
    return num

def parse_short_timedelta(text):
    match = short_timedelta_regex.fullmatch(text)
    if match is None or not match.group(0): raise ValueError("parse failed")
    data = { k: parse_prefixed(v) if v else 0 for k, v in match.groupdict().items() }
    for tu, mapping in tu_mappings.items():
        if callable(mapping): mapping = mapping()
        qty, resunit = mapping
        data[resunit] += qty * data[tu]
        del data[tu]
    for tu, (qty, unit) in fractional_tu_mappings.items():
        if tu in data and math.floor(data[tu]) != data[tu]:
            whole = math.floor(data[tu])
            fractional = data[tu] - whole
            data[tu] = whole
            data[unit] += fractional * qty
    return datetime.datetime.now(tz=datetime.timezone.utc) + relativedelta(**data)

cal = parsedatetime.Calendar()
def parse_humantime(text, tz):
    dt_tuple = cal.parseDT(text, tzinfo=tz)
    if dt_tuple: return dt_tuple[0]
    else: raise ValueError("parse failed")

def parse_time(text, tz):
    try: return datetime.datetime.strptime(text, "%Y-%m-%d")
    except: pass
    try: return parse_short_timedelta(text)
    except: pass
    try: return parse_humantime(text, tz)
    except: pass
    raise ValueError("time matches no available format")

def format_time(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")

timeparts = (
    ("y", "years"),
    ("mo", "months"),
    ("d", "days"),
    ("h", "hours"),
    ("m", "minutes"),
    ("s", "seconds")
)

def format_timedelta(from_, to):
    d = relativedelta(to, from_)
    out = ""
    for short, attr in timeparts:
        x = getattr(d, attr)
        if x != 0: out += str(x) + short
    return "0s" if out == "" else out

CODEBLOCK_REGEX = "^[^`]*```[a-zA-Z0-9_\\-+]*\n(.+)```$"
CODELINE_REGEX = "^[^`]*`(.*)`$"
def extract_codeblock(s):
    match1 = re.match(CODEBLOCK_REGEX, s, flags=re.DOTALL)
    match2 = re.match(CODELINE_REGEX, s, flags=re.DOTALL)
    if match1: return match1.group(1)
    elif match2: return match2.group(1)
    else: return s.strip()

# from https://github.com/Gorialis/jishaku/blob/master/jishaku/repl/compilation.py
CORO_CODE = """
async def repl_coroutine():
    import asyncio
    import aiohttp
    import discord
    from discord.ext import commands
"""
async def async_exec(code, loc, glob):
    user_code = ast.parse(code, mode='exec')
    wrapper = ast.parse(CORO_CODE, mode='exec')
    funcdef = wrapper.body[-1]
    funcdef.body.extend(user_code.body)
    last_expr = funcdef.body[-1]

    if isinstance(last_expr, ast.Expr):
        funcdef.body.pop()
        funcdef.body.append(ast.Return(last_expr.value))
    ast.fix_missing_locations(wrapper)

    exec(compile(wrapper, "<repl>", "exec"), loc, glob)
    return await (loc.get("repl_coroutine") or glob.get("repl_coroutine"))()

def make_embed(*, fields=(), footer_text=None, **kwargs):
    embed = discord.Embed(**kwargs)
    for field in fields:
        if len(field) > 2:
            embed.add_field(name=field[0], value=field[1], inline=field[2])
        else:
            embed.add_field(name=field[0], value=field[1], inline=False)
    if footer_text:
        embed.set_footer(text=footer_text)
    return embed

def error_embed(msg, title="Error"): return make_embed(color=config["colors"]["error"], description=msg, title=title)
def info_embed(title, msg, fields=()): return make_embed(color=config["colors"]["info"], description=msg, title=title, fields=fields)

# https://github.com/LyricLy/Esobot/blob/bcc9e548c84ea9b23fc832d0b0aaa8288de64886/cogs/general.py
lyrictable_raw = {
            "a": "а",
            "c": "с",
            "e": "е",
            "s": "ѕ",
            "i": "і",
            "j": "ј",
            "o": "о",
            "p": "р",
            "y": "у",
            "x": "х"
        }
lyrictable = str.maketrans({v: k for k, v in lyrictable_raw.items()})

apioinfixes = ["cryo", "pyro", "chrono", "meta", "anarcho", "arachno", "aqua", "accelero", "hydro", "radio", "xeno", "morto", "thanato", "memeto",
    "contra", "umbra", "macrono", "acantho", "acousto", "aceto", "acro", "aeolo", "hexa", "aero", "aesthio", "agro", "ferro", "alumino",
    "ammonio", "anti", "ankylo", "aniso", "annulo", "apo", "abio", "archeo", "argento", "arseno", "arithmo", "astro", "atlo", "auto", "axo",
    "azido", "bacillo", "bario", "balneo", "baryo", "basi", "benzo", "bismuto", "boreo", "biblio", "spatio", "boro", "bromo", "brachio",
    "bryo", "bronto", "calci", "caco", "carbo", "cardio", "cata", "iso", "centi", "ceno", "centro", "cero", "chalco", "chemo", "chloro",
    "chiono", "choano", "choro", "chromato", "chromo", "chryso", "chylo", "cine", "circum", "cirro", "climo", "cobalti", "coeno", "conico",
    "cono", "cortico", "cosmo", "crypto", "crano", "crystallo", "cyano", "cyber", "cyclo", "deca", "dendro", "cyno", "dactylo", "poly", "deutero",
    "dia", "digi", "diplo", "docosa", "disto", "dromo", "duo", "dynamo", "econo", "ecclesio", "echino", "eco", "ecto", "electro", "eigen", "eka",
    "elasto", "eicosa", "enviro", "enantio", "endo", "exo", "oeno", "femto", "ergato", "ergo", "etho", "euryo", "extro", "fluoro", "fructo",
    "galacto", "galvano", "glacio", "gibi", "glosso", "gluco", "glyco", "grammatico", "grapho", "gravi", "gyro", "hadro", "halo", "hapto", "hecto",
    "heli", "helio", "helico", "historio", "holo", "hella", "hemi", "hepta", "herpeto", "hiero", "hippo", "homo", "hoplo", "horo", "hyalo", "hyeto",
    "hygro", "hylo", "hypho", "hypno", "hypso", "iatro", "icthyo", "ichno", "icosa", "ideo", "idio", "imido", "info", "infra", "insta", "inter",
    "intro", "iodo", "iono", "irid", "iri", "iridio", "kilo", "diago", "juxta", "juridico", "bureaucrato", "entropo", "karyo", "kineto", "klepto",
    "konio", "kymo", "lamino", "leipdo", "lepto", "levo", "dextro", "lexico", "cognito", "ligno", "limno", "lipo", "litho", "logo", "magneto",
    "magnesio", "mega", "mento", "mercurio", "metallo", "mechano", "meco", "medio", "melo", "mero", "meso", "meteoro", "metro", "micto",
    "mono", "miso", "mnemo", "morpho", "myco", "myo", "myria", "mytho", "nano", "necro", "neo", "neutro", "neuro", "nitro", "nycto", "nucleo",
    "narco", "noto", "octo", "ochlo", "odonto", "oculo", "oligo", "opto", "organo", "ornitho", "osmio", "oneiro", "onto", "oxalo", "pachy",
    "paleo", "pali", "pallado", "pano", "para", "penta", "per", "patho", "pebi", "peloro", "pene", "petro", "pharma", "pheno", "philo", "pico",
    "piezo", "phono", "photo", "phospho", "physio", "physico", "phyto", "post", "pisci", "placo", "platy", "pleo", "plumbo", "pluto",
    "pneumato", "politico", "proto", "potassio", "proteo", "pseudo", "psycho", "ptero", "pykno", "quasi", "quadri", "recti", "retino", "retro",
    "rheo", "rhino", "rhizo", "rhodo", "roto", "rutheno", "saccharo", "sapo", "sauro", "seismo", "seleno", "septa", "silico", "scoto", "semanto",
    "sialo", "socio", "sodio", "skeleto", "somato", "somno", "sono", "spectro", "speleo", "sphero", "spino", "spiro", "sporo", "stanno", "stato",
    "steno", "stereo", "stegano", "strato", "hyper", "sulpho", "telluro", "stygo", "tachy", "tauto", "taxo", "techno", "tecto", "tele", "teleo",
    "temporo", "tera", "tetra", "thalasso", "thaumato", "thermo", "tephro", "tessera", "thio", "titano", "tomo", "topo", "tono", "tungsto",
    "turbo", "tyranno", "ultra", "undeca", "tribo", "trito", "tropho", "tropo", "uni", "urano", "video", "viro", "visuo", "xantho", "xenna",
    "xeri", "xipho", "xylo", "xyro", "yocto", "yttro", "zepto", "zetta", "zinco", "zirco", "zoo", "zono", "zygo", "templateo", "rustaceo", "mnesto",
    "amnesto", "cetaceo", "anthropo", "ioctlo", "crustaceo", "citrono", "apeiro", "Ægypto", "equi", "anglo", "atto", "ortho", "macro", "micro", "auro",
    "Australo", "dys", "eu", "giga", "Inver", "omni", "semi", "Scando", "sub", "super", "trans", "ur-", "un", "mid", "mis", "ante", "intra"]
apiosuffixes = ["hazard", "form"]

def apioform():
    out = ""
    if random.randint(0, 3) == 0:
        out += random.choice(apioinfixes)
    out += "apio"
    i = 1
    while True:
        out += random.choice(apioinfixes)
        if random.randint(0, i) > 0: break
        i += 1
    out += random.choice(apiosuffixes)
    return out

def unlyric(text):
    return text.translate(lyrictable).replace("\u200b", "")

def gen_codeblock(content):
    return "```\n" + content.replace("```", "\\`\\`\\`")[:1900] + "\n```"

def json_encode(x): return json.dumps(x, separators=(',', ':'))

async def server_mod_check(ctx):
    return ctx.channel.permissions_for(ctx.author).manage_channels or (await extpriv_check(ctx))

async def admin_check(ctx):
    return await ctx.bot.is_owner(ctx.author)

async def extpriv_check(ctx):
    return await ctx.bot.is_owner(ctx.author) or ctx.author.id in config["extpriv_users"]

async def get_asset(bot: commands.Bot, identifier):
    safe_ident = re.sub("[^A-Za-z0-9_.-]", "_", identifier)
    x = await bot.database.execute_fetchone("SELECT * FROM assets WHERE identifier = ?", (safe_ident,))
    if x:
        return x["url"]
    file = discord.File(os.path.join("./assets", identifier), filename=safe_ident)
    message = await (bot.get_channel(config["image_upload_channel"])).send(identifier, file=file)
    url = message.attachments[0].proxy_url
    await bot.database.execute("INSERT INTO assets VALUES (?, ?)", (safe_ident, url))
    return url

def hashbow(thing):
    return int.from_bytes(hashlib.blake2b(thing.encode("utf-8")).digest()[:3], "little")

IDWrapper = collections.namedtuple("IDWrapper", ["id"])
AltCtx = collections.namedtuple("AltCtx", ["author", "guild", "bot"])

async def user_config_lookup(ctx, cfg):
    userdata = ctx.bot.get_cog("Userdata")
    if userdata is None: return
    row = await userdata.get_userdata(ctx.author.id, ctx.guild and ctx.guild.id, cfg)
    if row is None: return
    return row["value"]

async def get_user_timezone(ctx):
    tzname = await user_config_lookup(ctx, "tz")
    if tzname:
        try:
            return pytz.timezone(tzname)
        except pytz.UnknownTimeZoneError:
            raise commands.UserInputError(f"Invalid time zone {tzname}")
    else:
        return pytz.utc
def in_timezone(dt, tz):
    # we already have an aware datetime, so return that and localized version
    if dt.tzinfo is not None: return dt, dt.astimezone(tz)
    else:
        aware = tz.localize(dt)
        return aware, aware.astimezone(pytz.utc)

extensions = (
    "reminders",
    "debug",
    "telephone",
    "achievement",
    "heavserver",
    "voice",
    "commands",
    "userdata",
    "irc_link",
    "search",
    "esoserver",
    "sentience"
)

# https://github.com/SawdustSoftware/simpleflake/blob/master/simpleflake/simpleflake.py

SIMPLEFLAKE_EPOCH = 946702800
#field lengths in bits
SIMPLEFLAKE_TIMESTAMP_LENGTH = 43
SIMPLEFLAKE_RANDOM_LENGTH = 21
#left shift amounts
SIMPLEFLAKE_RANDOM_SHIFT = 0
SIMPLEFLAKE_TIMESTAMP_SHIFT = 21

def random_id():
    second_time = time.time()
    second_time -= SIMPLEFLAKE_EPOCH
    millisecond_time = int(second_time * 1000)
    randomness = random.getrandbits(SIMPLEFLAKE_RANDOM_LENGTH)
    return (millisecond_time << SIMPLEFLAKE_TIMESTAMP_SHIFT) + randomness

def chunks(source, length):
    for i in range(0, len(source), length):
        yield source[i : i+length]

# LLM backends
#
# One canonical request format (a list of chat messages) is translated into
# whatever wire format each configured backend speaks, so a backend can be
# swapped out in config without touching call sites. Supported `kind`s:
#
#   chat       OpenAI-compatible /v1/chat/completions (llama.cpp, vLLM, TabbyAPI,
#              OpenRouter, Together, Groq, DeepSeek, Mistral, xAI, ...)
#   responses  OpenAI /v1/responses
#   anthropic  Anthropic /v1/messages
#   gemini     Google Generative Language :generateContent
#   completion legacy /v1/completions (text completion; messages are rendered
#              into a transcript)
#
# Backends are tried in health-then-priority order, with bounded retries and
# exponential backoff for transient failures (timeouts, 429s, 5xx) and
# immediate failover for everything else.

@dataclasses.dataclass
class BackendStatus:
    consecutive_failures: int = 0
    avoid_until: datetime.datetime | None = None

backend_status = {}
# old name, kept so existing debug/REPL usage keeps working
last_failures = backend_status

backend_successes = prometheus_client.Counter("abr_llm_backend_success", "Number of successful requests to LLM backends", labelnames=["backend"])
backend_failures = prometheus_client.Counter("abr_llm_backend_failure", "Number of failed requests to LLM backends", labelnames=["backend"])
backend_tokens = prometheus_client.Counter("abr_llm_tokens", "Tokens billed by LLM backends", labelnames=["backend", "type"])
backend_latency = prometheus_client.Histogram("abr_llm_latency_seconds", "Latency of LLM backend requests", labelnames=["backend"])

DEFAULT_MAX_TOKENS = 600
DEFAULT_TIMEOUT = 120
MAX_BACKOFF = 30
MAX_AVOID = 600
# 529 is Anthropic's "overloaded"
RETRYABLE_STATUSES = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 529})

API_PATHS = {
    "chat": "/chat/completions",
    "responses": "/responses",
    "anthropic": "/messages",
    "gemini": "/models/{model}:generateContent",
    "completion": "/completions"
}

class LLMError(Exception):
    def __init__(self, message, *, retryable=False, retry_after=None):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after

@dataclasses.dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict

@dataclasses.dataclass
class Generation:
    text: str = ""
    backend: str | None = None
    finish_reason: str | None = None
    usage: dict = dataclasses.field(default_factory=dict)
    tool_calls: list[ToolCall] = dataclasses.field(default_factory=list)

    # callers which only care about the text can keep treating this as a string-ish
    def __str__(self): return self.text
    def __bool__(self): return bool(self.text.strip() or self.tool_calls)

# message construction helpers (canonical format)
def message(role, content, name=None):
    msg = {"role": role, "content": content}
    if name: msg["name"] = name
    return msg

def text_part(text): return {"type": "text", "text": text}
def image_part(url, mime_type="image/png"): return {"type": "image", "url": url, "mime_type": mime_type}

def content_text(msg):
    content = msg.get("content")
    if content is None: return ""
    if isinstance(content, str): return content
    return "\n".join(part["text"] for part in content if part.get("type") == "text")

def content_parts(msg):
    content = msg.get("content")
    if content is None: return []
    if isinstance(content, str): return [text_part(content)]
    return content

NAME_SANITIZER = re.compile("[^a-zA-Z0-9_-]")
def sanitize_name(name):
    return NAME_SANITIZER.sub("_", name)[:64] or "user"

def infer_api_kind(url):
    path = url.split("?")[0].rstrip("/")
    if "chat/completions" in path: return "chat"
    if path.endswith("/responses"): return "responses"
    if path.endswith("/messages") or "api.anthropic.com" in path: return "anthropic"
    if ":generatecontent" in path.lower() or "generativelanguage" in path: return "gemini"
    if path.endswith("/completions"): return "completion"
    # modern default: everything new speaks chat completions
    return "chat"

def normalize_backend(raw):
    if isinstance(raw, str): raw = {"url": raw}
    backend = dict(raw)

    kind = backend.get("kind")
    if kind is not None and kind not in API_PATHS:
        raise ValueError(f"unknown LLM backend kind {kind!r} (expected one of {', '.join(API_PATHS)})")
    url = backend.get("url")
    if not url:
        base = backend.get("base_url")
        if not base: raise ValueError("LLM backend needs either url or base_url")
        kind = kind or "chat"
        url = base.rstrip("/") + API_PATHS[kind].format(model=backend.get("model", ""))
    kind = kind or infer_api_kind(url)
    backend["url"] = url
    backend["kind"] = kind
    backend["name"] = backend.get("name") or url

    headers = dict(backend.get("headers", {}))
    headers.setdefault("content-type", "application/json")
    api_key = backend.get("api_key")
    if not api_key and backend.get("api_key_env"):
        api_key = os.environ.get(backend["api_key_env"])
        if not api_key: logging.warning("LLM backend %s: %s is unset", backend["name"], backend["api_key_env"])
    if api_key:
        if kind == "anthropic": headers.setdefault("x-api-key", api_key)
        elif kind == "gemini": headers.setdefault("x-goog-api-key", api_key)
        else: headers.setdefault("authorization", f"Bearer {api_key}")
    if kind == "anthropic": headers.setdefault("anthropic-version", "2023-06-01")
    backend["headers"] = headers

    backend.setdefault("params", {})
    backend.setdefault("priority", 0)
    backend.setdefault("retries", 2)
    backend.setdefault("timeout", DEFAULT_TIMEOUT)
    backend.setdefault("max_tokens", DEFAULT_MAX_TOKENS)
    # some chat endpoints reject a system role, and legacy completion has no roles
    if kind == "completion": backend.setdefault("client", "abr")
    backend.setdefault("supports_system", kind != "completion")
    backend.setdefault("supports_names", kind == "chat")
    backend.setdefault("supports_tools", kind in ("chat", "anthropic"))
    backend.setdefault("supports_images", False)
    return backend

def get_backends(group="llm_backend"):
    ai = config.get("ai", {})
    raw = ai.get(group)
    if raw is None and group == "llm_backend": raw = ai.get("backends")
    if raw is None: return []
    if not isinstance(raw, list): raw = [raw]
    return [normalize_backend(b) for b in raw]

def render_messages_as_prompt(messages, assistant_name=None):
    """Flatten chat messages into a transcript for legacy completion endpoints."""
    parts = []
    for msg in messages:
        text = content_text(msg)
        role = msg["role"]
        if role == "tool":
            parts.append(f"[{msg.get('name', 'tool')} returned: {text}]")
            continue
        for call in msg.get("tool_calls", []):
            parts.append(f"[{assistant_name or 'assistant'} called {call.name}({json_encode(call.arguments)})]")
        if not text: continue
        if role == "system": parts.append(text)
        elif role == "assistant": parts.append(f"{assistant_name}: {text}" if assistant_name else text)
        else:
            name = msg.get("name")
            parts.append(f"{name}: {text}" if name else text)
    prompt = "\n".join(parts)
    if assistant_name: prompt += f"\n{assistant_name}:"
    return prompt

def collapse_system(messages):
    """Fold system messages into the first user message, for backends without a system role."""
    system = [content_text(m) for m in messages if m["role"] == "system"]
    rest = [m for m in messages if m["role"] != "system"]
    if not system: return rest
    preamble = "\n\n".join(filter(None, system))
    for i, msg in enumerate(rest):
        if msg["role"] == "user":
            rest[i] = dict(msg, content=[text_part(preamble)] + content_parts(msg))
            return rest
    return [message("user", preamble)] + rest

def split_system(messages):
    system = "\n\n".join(filter(None, (content_text(m) for m in messages if m["role"] == "system")))
    return system, [m for m in messages if m["role"] != "system"]

def convert_parts(parts, kind, images):
    out = []
    for part in parts:
        if part.get("type") == "text":
            if not part["text"]: continue
            if kind == "chat": out.append({"type": "text", "text": part["text"]})
            elif kind == "responses": out.append({"type": "input_text", "text": part["text"]})
            elif kind == "anthropic": out.append({"type": "text", "text": part["text"]})
            elif kind == "gemini": out.append({"text": part["text"]})
        elif part.get("type") == "image":
            if not images: continue
            if kind == "chat": out.append({"type": "image_url", "image_url": {"url": part["url"]}})
            elif kind == "responses": out.append({"type": "input_image", "image_url": part["url"]})
            elif kind == "anthropic": out.append({"type": "image", "source": {"type": "url", "url": part["url"]}})
            elif kind == "gemini": out.append({"file_data": {"mime_type": part.get("mime_type", "image/png"), "file_uri": part["url"]}})
    return out

def convert_tools(tools, kind):
    """Tools are declared in OpenAI format and translated for other backends."""
    if kind == "anthropic":
        return [{
            "name": t["function"]["name"],
            "description": t["function"].get("description", ""),
            "input_schema": t["function"].get("parameters", {"type": "object", "properties": {}})
        } for t in tools]
    return tools

def build_messages(messages, backend):
    kind, images = backend["kind"], backend["supports_images"]
    out = []
    for msg in messages:
        role = msg["role"]
        if kind == "chat":
            if role == "tool":
                out.append({"role": "tool", "tool_call_id": msg["tool_call_id"], "content": content_text(msg)})
                continue
            entry = {"role": role}
            parts = convert_parts(content_parts(msg), kind, images)
            # plain text stays a bare string: some endpoints only accept that form
            if len(parts) == 1 and parts[0]["type"] == "text": entry["content"] = parts[0]["text"]
            elif parts: entry["content"] = parts
            else: entry["content"] = None if msg.get("tool_calls") else ""
            if msg.get("name") and backend["supports_names"]: entry["name"] = sanitize_name(msg["name"])
            if msg.get("tool_calls"):
                entry["tool_calls"] = [{
                    "id": c.id, "type": "function",
                    "function": {"name": c.name, "arguments": json_encode(c.arguments)}
                } for c in msg["tool_calls"]]
            out.append(entry)
        elif kind == "responses":
            if role == "tool":
                out.append({"type": "function_call_output", "call_id": msg["tool_call_id"], "output": content_text(msg)})
                continue
            for call in msg.get("tool_calls", []):
                out.append({"type": "function_call", "call_id": call.id, "name": call.name, "arguments": json_encode(call.arguments)})
            parts = convert_parts(content_parts(msg), kind, images)
            if parts:
                if role == "assistant": out.append({"role": "assistant", "content": content_text(msg)})
                else: out.append({"role": role, "content": parts})
        elif kind == "anthropic":
            if role == "tool":
                out.append({"role": "user", "content": [{
                    "type": "tool_result", "tool_use_id": msg["tool_call_id"], "content": content_text(msg)
                }]})
                continue
            blocks = convert_parts(content_parts(msg), kind, images)
            blocks += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments} for c in msg.get("tool_calls", [])]
            if blocks: out.append({"role": role, "content": blocks})
        elif kind == "gemini":
            if role == "tool":
                out.append({"role": "user", "parts": [{"functionResponse": {"name": msg.get("name", "tool"), "response": {"result": content_text(msg)}}}]})
                continue
            parts = convert_parts(content_parts(msg), kind, images)
            parts += [{"functionCall": {"name": c.name, "args": c.arguments}} for c in msg.get("tool_calls", [])]
            if parts: out.append({"role": "model" if role == "assistant" else "user", "parts": parts})
    # Anthropic and Gemini require strict user/assistant alternation starting with user
    if kind in ("anthropic", "gemini"):
        key = "role"
        merged = []
        for entry in out:
            if merged and merged[-1][key] == entry[key]:
                field = "content" if kind == "anthropic" else "parts"
                merged[-1][field] = merged[-1][field] + entry[field]
            else: merged.append(entry)
        first_user = "user"
        while merged and merged[0]["role"] != first_user: merged.pop(0)
        out = merged
    return out

def build_body(backend, messages, *, prompt, max_tokens, stop, tools):
    kind = backend["kind"]
    max_tokens = max_tokens or backend["max_tokens"]
    extra = backend["params"]
    tools = tools if tools and backend["supports_tools"] else None

    if kind == "completion":
        if prompt is None: prompt = render_messages_as_prompt(messages, backend.get("assistant_name"))
        body = {"prompt": prompt, "max_tokens": max_tokens}
        if stop: body["stop"] = stop
    elif kind == "chat":
        if not backend["supports_system"]: messages = collapse_system(messages)
        body = {"messages": build_messages(messages, backend), "max_tokens": max_tokens}
        if stop: body["stop"] = stop
        if tools: body["tools"] = convert_tools(tools, kind)
    elif kind == "responses":
        system, rest = split_system(messages)
        body = {"input": build_messages(rest, backend), "max_output_tokens": max_tokens}
        if system: body["instructions"] = system
        if tools: body["tools"] = [dict(t["function"], type="function") for t in tools]
    elif kind == "anthropic":
        system, rest = split_system(messages)
        body = {"messages": build_messages(rest, backend), "max_tokens": max_tokens}
        if system: body["system"] = system
        if stop: body["stop_sequences"] = stop
        if tools: body["tools"] = convert_tools(tools, kind)
    elif kind == "gemini":
        system, rest = split_system(messages)
        generation_config = {"maxOutputTokens": max_tokens}
        if stop: generation_config["stopSequences"] = stop
        body = {"contents": build_messages(rest, backend), "generationConfig": generation_config}
        if system: body["systemInstruction"] = {"parts": [{"text": system}]}
        if tools: body["tools"] = [{"functionDeclarations": [
            {"name": t["function"]["name"], "description": t["function"].get("description", ""),
             "parameters": t["function"].get("parameters", {"type": "object", "properties": {}})}
            for t in tools]}]

    if backend.get("model"): body["model"] = backend["model"]
    # strict endpoints (OpenAI, Anthropic, ...) reject unknown body fields, so the
    # client tag only goes out where it is wanted
    if backend.get("client"): body["client"] = backend["client"]
    for key, value in extra.items():
        if kind == "gemini" and key in ("temperature", "top_p", "top_k"):
            body["generationConfig"][{"top_p": "topP", "top_k": "topK"}.get(key, key)] = value
        else: body[key] = value
    return body

def parse_tool_arguments(raw):
    if isinstance(raw, dict): return raw
    if not raw: return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        logging.warning("LLM returned unparseable tool arguments: %r", raw)
        return {}
    return parsed if isinstance(parsed, dict) else {"value": parsed}

def parse_response(backend, data):
    kind = backend["kind"]
    gen = Generation(backend=backend["name"])

    if kind == "completion":
        choice = data["choices"][0]
        gen.text = choice.get("text") or ""
        gen.finish_reason = choice.get("finish_reason")
    elif kind == "chat":
        choice = data["choices"][0]
        msg = choice.get("message") or {}
        content = msg.get("content")
        # some endpoints return content as a list of parts, and reasoning models
        # expose their thinking separately - which we deliberately drop
        if isinstance(content, list):
            gen.text = "".join(p.get("text", "") for p in content if p.get("type") in ("text", "output_text"))
        else: gen.text = content or ""
        gen.finish_reason = choice.get("finish_reason")
        for call in msg.get("tool_calls") or []:
            function = call.get("function", {})
            gen.tool_calls.append(ToolCall(call.get("id") or random_id_str(), function.get("name", ""), parse_tool_arguments(function.get("arguments"))))
    elif kind == "responses":
        texts = []
        for item in data.get("output", []):
            if item.get("type") == "function_call":
                gen.tool_calls.append(ToolCall(item.get("call_id") or random_id_str(), item.get("name", ""), parse_tool_arguments(item.get("arguments"))))
            for part in item.get("content", []) or []:
                if part.get("type") in ("output_text", "text"): texts.append(part.get("text", ""))
        gen.text = data.get("output_text") or "".join(texts)
        gen.finish_reason = data.get("status")
    elif kind == "anthropic":
        texts = []
        for block in data.get("content", []):
            if block.get("type") == "text": texts.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                gen.tool_calls.append(ToolCall(block.get("id") or random_id_str(), block.get("name", ""), block.get("input") or {}))
        gen.text = "".join(texts)
        gen.finish_reason = data.get("stop_reason")
    elif kind == "gemini":
        candidates = data.get("candidates") or []
        if not candidates: raise LLMError(f"no candidates returned (promptFeedback: {data.get('promptFeedback')})")
        candidate = candidates[0]
        texts = []
        for part in candidate.get("content", {}).get("parts", []) or []:
            if "text" in part: texts.append(part["text"])
            elif "functionCall" in part:
                call = part["functionCall"]
                gen.tool_calls.append(ToolCall(random_id_str(), call.get("name", ""), call.get("args") or {}))
        gen.text = "".join(texts)
        gen.finish_reason = candidate.get("finishReason")

    usage = data.get("usage") or data.get("usageMetadata") or {}
    for ours, theirs in (("prompt", ("prompt_tokens", "input_tokens", "promptTokenCount")),
                         ("completion", ("completion_tokens", "output_tokens", "candidatesTokenCount"))):
        for field in theirs:
            if isinstance(usage.get(field), int):
                gen.usage[ours] = usage[field]
                backend_tokens.labels(backend["name"], ours).inc(usage[field])
                break
    return gen

def random_id_str(): return f"call_{random_id():x}"

def parse_retry_after(value):
    try:
        return max(0.0, min(float(value), MAX_BACKOFF))
    except (TypeError, ValueError):
        return None

def api_error_message(data):
    if not isinstance(data, dict): return None
    error = data.get("error")
    if isinstance(error, dict): return error.get("message") or json_encode(error)
    if isinstance(error, str): return error
    return None

async def request_backend(sess: aiohttp.ClientSession, backend, messages, *, prompt=None, max_tokens=None, stop=None, tools=None):
    body = build_body(backend, messages, prompt=prompt, max_tokens=max_tokens, stop=stop, tools=tools)
    started = time.monotonic()
    try:
        async with sess.post(backend["url"], json=body, headers=backend["headers"],
                             timeout=aiohttp.ClientTimeout(total=backend["timeout"])) as res:
            raw = await res.text()
            if res.status >= 400:
                raise LLMError(f"HTTP {res.status}: {raw[:500]}",
                    retryable=res.status in RETRYABLE_STATUSES,
                    retry_after=parse_retry_after(res.headers.get("retry-after")))
            try:
                data = json.loads(raw)
            except ValueError:
                raise LLMError(f"non-JSON response: {raw[:200]}", retryable=True) from None
    except asyncio.TimeoutError:
        raise LLMError(f"timed out after {backend['timeout']}s", retryable=True) from None
    except aiohttp.ClientError as e:
        raise LLMError(f"connection error: {e}", retryable=True) from e
    finally:
        backend_latency.labels(backend["name"]).observe(time.monotonic() - started)

    # several providers return errors with a 200
    if error := api_error_message(data): raise LLMError(f"API error: {error}")
    try:
        return parse_response(backend, data)
    except LLMError:
        raise
    except (KeyError, IndexError, TypeError) as e:
        raise LLMError(f"unexpected response shape ({e}): {json_encode(data)[:300]}") from e

async def run_tool_loop(sess, backend, messages, *, prompt, max_tokens, stop, tools, tool_handler, max_tool_rounds):
    """Single-backend generation, running up to max_tool_rounds rounds of tool calls."""
    messages = list(messages)
    for _ in range(max_tool_rounds + 1):
        gen = await request_backend(sess, backend, messages, prompt=prompt, max_tokens=max_tokens, stop=stop, tools=tools)
        if not gen.tool_calls or not tool_handler: return gen
        messages.append({"role": "assistant", "content": gen.text, "tool_calls": gen.tool_calls})
        for call in gen.tool_calls:
            logging.info("LLM tool call %s(%s)", call.name, json_encode(call.arguments))
            try:
                result = await tool_handler(call)
            except Exception as e:
                logging.exception("LLM tool %s failed", call.name)
                result = f"error: {e}"
            messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": str(result)})
        # a model which only called tools gets another turn to say something
        prompt = None
    return gen

async def generate_chat(sess: aiohttp.ClientSession, messages, *, prompt=None, stop=None, max_tokens=None,
                        tools=None, tool_handler=None, max_tool_rounds=2, backends=None, group="llm_backend",
                        assistant_name=None):
    """Generate a response from the first configured backend which manages it.

    `messages` is the canonical form; `prompt` optionally overrides the rendered
    transcript for legacy completion backends.
    """
    if backends is None: backends = get_backends(group)
    else: backends = [normalize_backend(b) for b in backends]
    if not backends: raise LLMError(f"no LLM backends configured in ai.{group}")

    now = datetime.datetime.now(datetime.UTC)
    for backend in backends:
        backend_status.setdefault(backend["name"], BackendStatus())
        if assistant_name: backend.setdefault("assistant_name", assistant_name)

    # healthy first, then least-recently-failing, then by configured priority
    def sort_key(backend):
        status = backend_status[backend["name"]]
        currently_ok = status.avoid_until is None or status.avoid_until < now
        return currently_ok, -(0 if currently_ok else status.consecutive_failures), backend["priority"]

    errors = []
    for backend in sorted(backends, key=sort_key, reverse=True):
        status = backend_status[backend["name"]]
        attempts = max(1, int(backend["retries"]) + 1)
        for attempt in range(attempts):
            try:
                gen = await run_tool_loop(sess, backend, messages, prompt=prompt, max_tokens=max_tokens, stop=stop,
                    tools=tools, tool_handler=tool_handler, max_tool_rounds=max_tool_rounds)
                if not gen: raise LLMError("empty generation", retryable=True)
                backend_successes.labels(backend["name"]).inc()
                status.consecutive_failures = 0
                status.avoid_until = None
                return gen
            except LLMError as e:
                backend_failures.labels(backend["name"]).inc()
                logging.warning("LLM backend %s failed (attempt %d/%d): %s", backend["name"], attempt + 1, attempts, e)
                errors.append(f"{backend['name']}: {e}")
                if e.retryable and attempt + 1 < attempts:
                    await asyncio.sleep(e.retry_after if e.retry_after is not None
                        else min(0.5 * 2 ** attempt + random.uniform(0, 0.5), MAX_BACKOFF))
                    continue
                status.consecutive_failures += 1
                status.avoid_until = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
                    seconds=min(2 ** status.consecutive_failures, MAX_AVOID))
                break

    raise LLMError("all LLM backends failed: " + "; ".join(errors))

async def generate(sess: aiohttp.ClientSession, prompt, stop=["\n"], **kwargs):
    """Legacy text-completion entry point: returns the generated text, or None if everything failed."""
    try:
        return (await generate_chat(sess, [message("user", prompt)], prompt=prompt, stop=stop, **kwargs)).text
    except LLMError as e:
        logging.warning("generation failed: %s", e)
        return None

async def generate_raw_chatcompletion(sess: aiohttp.ClientSession, backend, prompt, **kwargs):
    """Legacy single-backend chat completion entry point."""
    kwargs.setdefault("max_tokens", 4000)
    return (await generate_chat(sess, [message("user", prompt)], backends=[backend], **kwargs)).text

filesafe_charset = string.ascii_letters + string.digits + "-"

TARGET_FORMAT = "jpegh"
def meme_thumbnail(results, result):
    try:
        format_id = results["formats"].index(TARGET_FORMAT)
    except ValueError:
        format_id = None

    if not format_id:
        return Path(config["memetics"]["meme_base"]) / result[1]
    else:
        format_id = 1 << format_id
        if result[3] & format_id != 0:
            return Path(config["memetics"]["thumb_base"]) / f"{result[2]}{TARGET_FORMAT}.{results['extensions'][TARGET_FORMAT]}"
        else:
            return Path(config["memetics"]["meme_base"]) / result[1]

def render_time(dt: datetime.datetime):
    return f"{dt.hour:02}:{dt.minute:02}"
