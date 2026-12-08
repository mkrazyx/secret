import asyncio
import logging
import os
import re
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from html import escape

import aiohttp
import motor.motor_asyncio
from pymongo import UpdateOne
import regex
from bs4 import BeautifulSoup
from pyrogram import enums, filters
from pyrogram.errors import FloodWait, InputUserDeactivated, PeerIdInvalid, UserIsBlocked, UserNotParticipant
from rapidfuzz import fuzz

from info import *

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

def now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)

class Database:
    def __init__(self, uri, database_name):
        self._client = motor.motor_asyncio.AsyncIOMotorClient(uri, maxPoolSize=50, serverSelectionTimeoutMS=8000, connectTimeoutMS=8000, socketTimeoutMS=20000)
        self.db = self._client[database_name]
        self.col = self.db.users
        self.grp = self.db.groups
        self.cache = self.db.bot_cache
        self.premium = self.db.premium_users
        self.intents = self.db.user_payment_intents

    def new_user(self, id, name):
        return {"id": int(id), "name": name, "ban_status": {"is_banned": False, "ban_reason": ""}}

    async def add_user(self, id, name):
        await self.col.update_one({"id": int(id)}, {"$setOnInsert": self.new_user(id, name)}, upsert=True)

    async def is_user_exist(self, id):
        return bool(await self.col.find_one({"id": int(id)}, {"_id": 1}))

    async def total_users_count(self):
        return await self.col.count_documents({})

    async def remove_ban(self, id):
        await self.col.update_one({"id": int(id)}, {"$set": {"ban_status": {"is_banned": False, "ban_reason": ""}}})

    async def ban_user(self, user_id, ban_reason="No Reason"):
        await self.col.update_one({"id": int(user_id)}, {"$set": {"ban_status": {"is_banned": True, "ban_reason": ban_reason}}})

    async def get_ban_status(self, id):
        default = {"is_banned": False, "ban_reason": ""}
        user = await self.col.find_one({"id": int(id)})
        return user.get("ban_status", default) if user else default

    async def get_all_users(self):
        return self.col.find({})

    async def delete_user(self, user_id):
        await self.col.delete_many({"id": int(user_id)})

    async def connect_group(self, chat_id, title):
        await self.grp.update_one({"id": int(chat_id)}, {"$set": {"title": title, "connected": True}, "$setOnInsert": {"settings": {}}}, upsert=True)

    async def disconnect_group(self, chat_id):
        await self.grp.update_one({"id": int(chat_id)}, {"$set": {"connected": False}}, upsert=True)

    async def is_group_connected(self, chat_id):
        group = await self.grp.find_one({"id": int(chat_id)}, {"connected": 1})
        return bool(group and group.get("connected") is True)

    async def get_group_settings(self, chat_id):
        group = await self.grp.find_one({"id": int(chat_id)}, {"settings": 1})
        return group.get("settings", {}) if group else {}

    async def set_group_setting(self, chat_id, key, value):
        await self.grp.update_one({"id": int(chat_id)}, {"$set": {f"settings.{key}": value}}, upsert=True)

    async def remove_group_setting(self, chat_id, key):
        await self.grp.update_one({"id": int(chat_id)}, {"$unset": {f"settings.{key}": ""}}, upsert=True)

    async def total_chat_count(self):
        return await self.grp.count_documents({"connected": True})

    async def get_all_chats(self):
        return self.grp.find({"connected": True})

    async def ensure_cache_indexes(self):
        await self.cache.create_index("expires_at", expireAfterSeconds=0)

    async def set_cache(self, key, data, ttl=600):
        await self.cache.update_one({"_id": key}, {"$set": {"data": data, "expires_at": datetime.utcnow() + timedelta(seconds=ttl)}}, upsert=True)

    async def set_cache_many(self, items, ttl=600):
        """Save many (key, data) pairs in ONE database call."""
        if not items:
            return
        expires = datetime.utcnow() + timedelta(seconds=ttl)
        await self.cache.bulk_write(
            [UpdateOne({"_id": key}, {"$set": {"data": data, "expires_at": expires}}, upsert=True) for key, data in items], ordered=False
        )

    async def get_cache(self, key):
        item = await self.cache.find_one({"_id": key})
        if not item:
            return None
        if item.get("expires_at") and item["expires_at"] <= datetime.utcnow():
            await self.cache.delete_one({"_id": key})
            return None
        return item.get("data")

    async def delete_cache(self, key):
        await self.cache.delete_one({"_id": key})

    async def pop_cache(self, key):
        item = await self.cache.find_one_and_delete({"_id": key})
        if not item or (item.get("expires_at") and item["expires_at"] <= datetime.utcnow()):
            return None
        return item.get("data")

    async def set_restart_flag(self):
        await self.set_cache("__manual_restart__", {"restart": True}, ttl=600)

    async def consume_restart_flag(self):
        data = await self.get_cache("__manual_restart__")
        if data:
            await self.delete_cache("__manual_restart__")
            return True
        return False

    async def get_db_size(self):
        return (await self.db.command("dbstats"))["dataSize"]

db = Database(DATABASE_URI, DATABASE_NAME)

HTTP_SESSION = None
OWNER_ALERT_COOLDOWN = 600
_last_owner_alert = 0.0

async def get_http_session():
    global HTTP_SESSION
    if HTTP_SESSION is None or HTTP_SESSION.closed:
        HTTP_SESSION = aiohttp.ClientSession()
    return HTTP_SESSION

async def close_http_session():
    global HTTP_SESSION
    if HTTP_SESSION is not None and not HTTP_SESSION.closed:
        await HTTP_SESSION.close()
        HTTP_SESSION = None

class temp(object):
    U_NAME = None
    CURRENT = int(os.environ.get("SKIP", 2))
    CANCEL = False
    SAVED = 0
    DUP = 0
    DEL = 0
    GROUP_ACCESS = {}
    SETTINGS = {}

def delete_later(message, seconds=600):
    asyncio.create_task(_delete_after(message, seconds))

async def _delete_after(message, seconds):
    await asyncio.sleep(seconds)
    try:
        await message.delete()
    except FloodWait as e:
        await asyncio.sleep(e.value + 1)
        await message.delete()
    except Exception as e:
        logger.error("Auto-delete failed in chat %s: %s", getattr(getattr(message, "chat", None), "id", "?"), e)

PREMIUM_CACHE = {}

async def is_premium_user(user_id):
    uid = int(user_id)
    if uid == OWNER:
        return True
    now = time.monotonic()
    hit = PREMIUM_CACHE.get(uid)
    if hit and hit[0] > now:
        return hit[1]
    try:
        ok = bool(await db.premium.find_one({"user_id": uid, "active": True, "expires_at": {"$gt": now_utc()}}, {"_id": 1}))
    except Exception:
        logger.exception("Premium check failed for %s", uid)
        return hit[1] if hit else False
    if len(PREMIUM_CACHE) > 5000:
        PREMIUM_CACHE.clear()
    PREMIUM_CACHE[uid] = (now + (300 if ok else 60), ok)
    return ok

def forget_premium(user_id):
    PREMIUM_CACHE.pop(int(user_id), None)

async def is_subscribed(bot, query):
    try:
        user = await bot.get_chat_member(AUTH_CHANNEL, query.from_user.id)
    except UserNotParticipant:
        pass
    except Exception as e:
        logger.exception(e)
    else:
        if user.status != enums.ChatMemberStatus.BANNED:
            return True

    return False

async def broadcast_messages(user_id, message):
    """Copy `message` to `user_id`. Returns (sent, reason).

    reason is one of: Success, Blocked, Deleted, Invalid, Error.
    """
    for _ in range(3):
        try:
            await message.copy(chat_id=user_id)
            return True, "Success"
        except FloodWait as e:
            await asyncio.sleep(e.value + 1)
        except InputUserDeactivated:
            await db.delete_user(int(user_id))
            logger.info("%s removed from database, account deleted.", user_id)
            return False, "Deleted"
        except UserIsBlocked:
            return False, "Blocked"
        except PeerIdInvalid:
            # Not a reason to delete the user: after a redeploy the session has
            # no cached peers, so valid users raise this too.
            return False, "Invalid"
        except Exception:
            logger.exception("Broadcast to %s failed", user_id)
            return False, "Error"
    return False, "Error"

async def search_gagala(text):

    query = urllib.parse.quote_plus(text)

    url = f"https://html.duckduckgo.com/html/?q={query}"

    headers = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64)")}

    timeout = aiohttp.ClientTimeout(total=8)

    try:
        session = await get_http_session()
        async with session.get(url, headers=headers, timeout=timeout) as response:
            if response.status != 200:
                return []
            html = await response.text()

        soup = BeautifulSoup(html, "html.parser")

        titles = soup.find_all("a", class_="result__a")

        results = []

        for t in titles[:20]:

            title = t.get_text(strip=True)

            score = fuzz.token_set_ratio(text.lower(), title.lower())

            if score >= 25:
                results.append((score, title))

        results.sort(reverse=True)

        return [x[1] for x in results[:6]]

    except asyncio.TimeoutError:
        logger.error("Spell-check search timed out")
        return []

    except Exception as e:
        logger.error("Spell-check search failed: %s", e)
        return []

def _as_bool(value, default):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        value = value.strip().lower()
        if value in {"true", "yes", "1", "on", "enable"}:
            return True
        if value in {"false", "no", "0", "off", "disable"}:
            return False
    return default

async def get_settings(group_id):
    group_id = int(group_id)
    settings = temp.SETTINGS.get(group_id)
    if settings is not None:
        return settings

    overrides = await db.get_group_settings(group_id)
    settings = {
        "spell_check": _as_bool(overrides.get("spell_check"), SPELL_CHECK_REPLY),
        "is_shortlink": _as_bool(overrides.get("is_shortlink"), IS_SHORTLINK),
        "shortlink": overrides.get("shortlink") or SHORT1_URL,
        "shortlink_api": overrides.get("shortlink_api") or SHORT1_API,
        "second_shortlink": overrides.get("second_shortlink") or SHORT2_URL,
        "second_shortlink_api": overrides.get("second_shortlink_api") or SHORT2_API,
    }
    temp.SETTINGS[group_id] = settings
    return settings

async def save_group_settings(group_id, key, value):
    allowed = {"spell_check", "is_shortlink", "shortlink", "shortlink_api", "second_shortlink", "second_shortlink_api"}
    if key not in allowed:
        return

    group_id = int(group_id)
    settings = await get_settings(group_id)

    if key == "spell_check":
        default = SPELL_CHECK_REPLY
        value = _as_bool(value, default)
        if value == default:
            await db.remove_group_setting(group_id, key)
        else:
            await db.set_group_setting(group_id, key, value)
        settings[key] = value
        return

    if key == "is_shortlink":
        default = IS_SHORTLINK
        value = _as_bool(value, default)
        if value == default:
            await db.remove_group_setting(group_id, key)
        else:
            await db.set_group_setting(group_id, key, value)
        settings[key] = value
        return

    defaults = {"shortlink": SHORT1_URL, "shortlink_api": SHORT1_API, "second_shortlink": SHORT2_URL, "second_shortlink_api": SHORT2_API}
    value = str(value).strip()
    if value == str(defaults[key]):
        await db.remove_group_setting(group_id, key)
    else:
        await db.set_group_setting(group_id, key, value)
    settings[key] = value or defaults[key]

async def is_group_connected(chat_id):
    chat_id = int(chat_id)
    cached = temp.GROUP_ACCESS.get(chat_id)
    if cached is not None:
        return cached
    connected = await db.is_group_connected(chat_id)
    temp.GROUP_ACCESS[chat_id] = connected
    return connected

async def connected_group_filter(_, __, update):
    chat = getattr(update, "chat", None)
    if chat is None and getattr(update, "message", None):
        chat = update.message.chat
    if chat is None:
        return True
    if chat.type not in (enums.ChatType.GROUP, enums.ChatType.SUPERGROUP):
        return True
    return await is_group_connected(chat.id)

connected_group = filters.create(connected_group_filter)

def get_size(size):

    units = ["Bytes", "KB", "MB", "GB", "TB", "PB", "EB"]
    size = float(size)
    i = 0
    while size >= 1024.0 and i < len(units) - 1:
        i += 1
        size /= 1024.0
    return "%.2f %s" % (size, units[i])

def user_link(user_id, name):
    return f'<a href="tg://user?id={user_id}">{escape(str(name or "User"))}</a>'

def field(label, value):
    return f"<b>{label}:</b> <code>{escape(str(value))}</code>"

_WORD_RE = re.compile(r"(?<![\w'])[^\W\d_][\w']*")
_EPISODE_RE = re.compile(r"s\d{1,2}(?:e\d{1,3})?", re.I)
_YEAR_RE = re.compile(r"(?<![\w(\[])(?<!\d-)((?:19|20)\d{2})(?![\w)\]]|-\d)")
_WRAPPED_YEAR_RE = re.compile(r"[(\[](?:19|20)\d{2}[)\]]")

_SEASON_EPISODE_RE = re.compile(r"\b(?:season\s*|s)(\d{1,2})\s*(?:episode|ep|e)\s*(\d{1,3})\b", re.I)
_SEASON_ONLY_RE = re.compile(r"\b(?:season\s*|s)(\d{1,2})\b", re.I)
_EPISODE_ONLY_RE = re.compile(r"\b(?:(?:episode|ep)\s*|e)(\d{1,3})\b", re.I)

def fix_episodes(text):
    text = _SEASON_EPISODE_RE.sub(lambda m: f"s{int(m[1]):02d}e{int(m[2]):02d}", text)
    text = _SEASON_ONLY_RE.sub(lambda m: f"s{int(m[1]):02d}", text)
    text = _EPISODE_ONLY_RE.sub(lambda m: f"e{int(m[1]):02d}", text)
    return re.sub(r"\s+", " ", text).strip()

def pretty_name(name):

    def capitalise(m):
        word = m.group(0)
        if _EPISODE_RE.fullmatch(word):
            return word.upper()
        if any(ch.isdigit() for ch in word):
            return word
        return word[0].upper() + word[1:]

    text = _WORD_RE.sub(capitalise, name or "")

    hits = [] if _WRAPPED_YEAR_RE.search(text) else list(_YEAR_RE.finditer(text))
    if hits:
        last = hits[-1]
        lone_title = len(hits) == 1 and not text[: last.start()].strip()
        if not lone_title:
            text = f"{text[:last.start()]}({last.group(1)}){text[last.end():]}"
    return text

SHORT_TIMEOUT = aiohttp.ClientTimeout(total=6, connect=3)
SHORT_CACHE = {}
SITE_DOWN_UNTIL = {}
SITE_ALERT_AT = {}

async def get_shortlink(chat_id, link, client=None):
    settings = await get_settings(chat_id)
    primary_site = settings.get("shortlink") or SHORT1_URL
    primary_api = settings.get("shortlink_api") or SHORT1_API
    secondary_site = settings.get("second_shortlink") or SHORT2_URL
    secondary_api = settings.get("second_shortlink_api") or SHORT2_API

    async def _request_shorten(base_site, api_key):
        if not base_site or not api_key:
            raise RuntimeError("Shortener is not configured")
        now = time.monotonic()
        hit = SHORT_CACHE.get((base_site, link))
        if hit and now - hit[0] < 21600:
            return hit[1]
        if SITE_DOWN_UNTIL.get(base_site, 0) > now:
            raise RuntimeError("Skipped (failed a moment ago)")
        session = await get_http_session()
        try:
            if base_site == "api.shareus.io":
                async with session.get(f"https://{base_site}/api", params={"key": api_key, "link": link}, timeout=SHORT_TIMEOUT) as response:
                    response.raise_for_status()
                    short = (await response.text()).strip()
            else:
                params = {"api": api_key, "url": link, "alias": "", "format": "json"}
                async with session.get(f"https://{base_site}/api", params=params, timeout=SHORT_TIMEOUT) as response:
                    response.raise_for_status()
                    data = await response.json(content_type=None)
                short = str(data.get("shortenedUrl") or "") if isinstance(data, dict) else ""
            if not short.startswith("http"):
                raise RuntimeError("Provider sent no short link")
        except Exception as e:
            SITE_DOWN_UNTIL[base_site] = time.monotonic() + 90
            raise RuntimeError((str(e) or type(e).__name__).replace(api_key, "***")) from None
        if len(SHORT_CACHE) > 3000:
            SHORT_CACHE.clear()
        SHORT_CACHE[(base_site, link)] = (now, short)
        return short

    async def notify_admin(error_msg, shortener_name):
        now = time.monotonic()
        if not client or not LOG_CHANNEL or error_msg.startswith("Skipped") or now - SITE_ALERT_AT.get(shortener_name, -999) < 300:
            return
        SITE_ALERT_AT[shortener_name] = now
        try:
            await client.send_message(LOG_CHANNEL, f"⚠️ **Shortener Warning**\nProvider: `{shortener_name}`\nError: `{error_msg}`\nChat ID: `{chat_id}`")
        except Exception as notify_error:
            logger.error("Failed to send admin notification: %s", notify_error)

    async def notify_owner_all_down(primary_err, secondary_err):
        global _last_owner_alert
        now = asyncio.get_running_loop().time()
        if not client or now - _last_owner_alert < OWNER_ALERT_COOLDOWN:
            return
        _last_owner_alert = now

        primary_err = " ".join(primary_err.split())[:200] or "Unknown error"
        secondary_err = " ".join(secondary_err.split())[:200] or "Unknown error"

        chat_line = field('💬 Chat', chat_id)
        try:
            chat = await client.get_chat(chat_id)
            title = escape(str(chat.title or chat_id))
            if chat.username:
                url = f"https://t.me/{chat.username}"
            elif str(chat_id).startswith("-100"):
                url = f"https://t.me/c/{str(chat_id)[4:]}/1"
            else:
                url = None
            if url:
                chat_line = f'<b>💬 Chat:</b> <a href="{url}">{title}</a>'
            else:
                chat_line = f'<b>💬 Chat:</b> {title}'
        except Exception as e:
            logger.error("Could not build chat link for alert: %s", e)

        try:
            await client.send_message(
                OWNER_ID,
                "<b>🚨 Both Shorteners Failed\n━━━━━━━━━━━━━━</b>\n"
                f"{field('🗃 Primary', primary_site)}\n"
                f"{field('❗ Error', primary_err)}\n"
                f"{field('🗃 Backup', secondary_site)}\n"
                f"{field('❗ Error', secondary_err)}\n"
                f"{chat_line}",
                parse_mode=enums.ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except Exception as e:
            logger.error("Failed to notify owner: %s", e)

    primary_error = ""
    try:
        return await _request_shorten(primary_site, primary_api)
    except Exception as first_error:
        primary_error = str(first_error)
        if not primary_error.startswith("Skipped"):
            logger.warning("Primary shortener failed: %s", first_error)
        await notify_admin(primary_error, primary_site)

    try:
        return await _request_shorten(secondary_site, secondary_api)
    except Exception as second_error:
        if not str(second_error).startswith("Skipped"):
            logger.error("Secondary shortener failed: %s", second_error)
        await notify_admin(str(second_error), secondary_site)
        await notify_owner_all_down(primary_error, str(second_error))
        raise RuntimeError("All shorteners are down.") from second_error

async def extract_v2(text):
    text = text.lower()
    text = regex.sub(r'\p{So}', '', text)
    text = re.sub(r"[@!$_\-.+:*#⁓(),/?]", " ", text)
    return fix_episodes(text)
