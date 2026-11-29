import asyncio
import logging
import os
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from html import escape

import aiohttp
import motor.motor_asyncio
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
        self._client = motor.motor_asyncio.AsyncIOMotorClient(uri)
        self.db = self._client[database_name]
        self.col = self.db.users
        self.grp = self.db.groups
        self.cache = self.db.bot_cache
        self.premium = self.db.premium_users
        self.intents = self.db.user_payment_intents
        self.deletes = self.db.auto_deletes

    def new_user(self, id, name):
        return {
            "id": int(id),
            "name": name,
            "ban_status": {"is_banned": False, "ban_reason": ""},
        }

    async def add_user(self, id, name):
        await self.col.update_one(
            {"id": int(id)},
            {"$setOnInsert": self.new_user(id, name)},
            upsert=True,
        )

    async def is_user_exist(self, id):
        return bool(await self.col.find_one({"id": int(id)}, {"_id": 1}))

    async def total_users_count(self):
        return await self.col.count_documents({})

    async def remove_ban(self, id):
        await self.col.update_one(
            {"id": int(id)},
            {"$set": {"ban_status": {"is_banned": False, "ban_reason": ""}}},
        )

    async def ban_user(self, user_id, ban_reason="No Reason"):
        await self.col.update_one(
            {"id": int(user_id)},
            {"$set": {"ban_status": {"is_banned": True, "ban_reason": ban_reason}}},
        )

    async def get_ban_status(self, id):
        default = {"is_banned": False, "ban_reason": ""}
        user = await self.col.find_one({"id": int(id)})
        return user.get("ban_status", default) if user else default

    async def get_all_users(self):
        return self.col.find({})

    async def delete_user(self, user_id):
        await self.col.delete_many({"id": int(user_id)})

    async def connect_group(self, chat_id, title):
        await self.grp.update_one(
            {"id": int(chat_id)},
            {
                "$set": {"title": title, "connected": True},
                "$setOnInsert": {"settings": {}},
            },
            upsert=True,
        )

    async def disconnect_group(self, chat_id):
        await self.grp.update_one(
            {"id": int(chat_id)},
            {"$set": {"connected": False}},
            upsert=True,
        )

    async def is_group_connected(self, chat_id):
        group = await self.grp.find_one({"id": int(chat_id)}, {"connected": 1})
        return bool(group and group.get("connected") is True)

    async def get_group_settings(self, chat_id):
        group = await self.grp.find_one({"id": int(chat_id)}, {"settings": 1})
        return group.get("settings", {}) if group else {}

    async def set_group_setting(self, chat_id, key, value):
        await self.grp.update_one(
            {"id": int(chat_id)},
            {"$set": {f"settings.{key}": value}},
            upsert=True,
        )

    async def remove_group_setting(self, chat_id, key):
        await self.grp.update_one(
            {"id": int(chat_id)},
            {"$unset": {f"settings.{key}": ""}},
            upsert=True,
        )

    async def total_chat_count(self):
        return await self.grp.count_documents({"connected": True})

    async def get_all_chats(self):
        return self.grp.find({"connected": True})

    async def ensure_cache_indexes(self):
        await self.cache.create_index(
            "expires_at",
            expireAfterSeconds=0,
        )

    async def set_cache(self, key, data, ttl=600):
        await self.cache.update_one(
            {"_id": key},
            {"$set": {"data": data, "expires_at": now_utc() + timedelta(seconds=ttl)}},
            upsert=True,
        )

    async def get_cache(self, key):
        item = await self.cache.find_one({"_id": key})
        if not item:
            return None
        if item.get("expires_at") and item["expires_at"] <= now_utc():
            await self.cache.delete_one({"_id": key})
            return None
        return item.get("data")

    async def delete_cache(self, key):
        await self.cache.delete_one({"_id": key})

    async def pop_cache(self, key):
        item = await self.cache.find_one_and_delete({"_id": key})
        if not item or (item.get("expires_at") and item["expires_at"] <= now_utc()):
            return None
        return item.get("data")

    async def set_restart_flag(self):
        await self.set_cache("__manual_restart__", {"restart": True}, ttl=600)

    async def consume_restart_flag(self):
        return bool(await self.pop_cache("__manual_restart__"))

    async def get_db_size(self):
        return (await self.db.command("dbstats"))["dataSize"]

db = Database(DATABASE_URI, DATABASE_NAME)

HTTP_SESSION = None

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

async def delete_later(message, seconds=600):
    await asyncio.sleep(seconds)
    try:
        await message.delete()
    except Exception:
        pass

FILE_DELETE_MINUTES = 10

async def schedule_delete(chat_id, message_id):
    try:
        await db.deletes.insert_one({
            "chat_id": chat_id,
            "message_id": message_id,
            "delete_at": now_utc() + timedelta(minutes=FILE_DELETE_MINUTES),
        })
    except Exception:
        logger.exception("Could not schedule the file delete")

async def auto_delete_loop(client):
    while True:
        try:
            async for item in db.deletes.find({"delete_at": {"$lte": now_utc()}}):
                try:
                    await client.delete_messages(item["chat_id"], item["message_id"])
                except Exception as e:
                    logger.warning("Auto delete in %s failed: %s", item["chat_id"], e)
                await db.deletes.delete_one({"_id": item["_id"]})
        except Exception:
            logger.exception("Auto delete loop error")
        await asyncio.sleep(30)

async def is_premium_user(user_id):
    if int(user_id) == OWNER:
        return True
    return bool(await db.premium.find_one(
        {"user_id": int(user_id), "active": True, "expires_at": {"$gt": now_utc()}},
        {"_id": 1},
    ))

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
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    timeout = aiohttp.ClientTimeout(total=8)

    try:
        session = await get_http_session()
        async with session.get(url, headers=headers, timeout=timeout) as response:
            if response.status != 200:
                return []
            html = await response.text()

        soup = BeautifulSoup(html, "html.parser")
        results = []
        for t in soup.find_all("a", class_="result__a")[:20]:
            title = t.get_text(strip=True)
            score = fuzz.token_set_ratio(text.lower(), title.lower())
            if score >= 25:
                results.append((score, title))

        results.sort(reverse=True)
        return [x[1] for x in results[:6]]
    except Exception:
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
    settings = {"spell_check": _as_bool(overrides.get("spell_check"), SPELL_CHECK_REPLY)}
    temp.SETTINGS[group_id] = settings
    return settings

async def save_group_settings(group_id, key, value):
    if key != "spell_check":
        return

    group_id = int(group_id)
    value = _as_bool(value, SPELL_CHECK_REPLY)
    if value == SPELL_CHECK_REPLY:
        await db.remove_group_setting(group_id, key)
    else:
        await db.set_group_setting(group_id, key, value)

    settings = await get_settings(group_id)
    settings[key] = value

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

async def extract_v2(text):
    text = text.lower()

    text = regex.sub(r'\p{So}', '', text)
    text = re.sub(r"[@!$_\-.+:*#⁓(),/?]", " ", text)

    text = re.sub(r'\bseason\s*(\d{1,2})\b', lambda m: f's{m.group(1).zfill(2)}', text)
    text = re.sub(r'\bepisode\s*(\d{1,2})\b', lambda m: f'e{m.group(1).zfill(2)}', text)

    text = re.sub(r'\bs(\d)\b', r's0\1', text)
    text = re.sub(r'\be(\d)\b', r'e0\1', text)
    text = re.sub(r'\bep\s*(\d{1,2})\b', lambda m: f"e{m.group(1).zfill(2)}", text)

    text = re.sub(
        r'season\s*(\d{1,2})\s*(?:episode|ep)\s*(\d{1,2})',
        lambda m: f"s{m.group(1).zfill(2)}e{m.group(2).zfill(2)}",
        text
    )
    text = re.sub(
        r's(\d{1,2})\s*(?:episode|ep)\s*(\d{1,2})',
        lambda m: f"s{m.group(1).zfill(2)}e{m.group(2).zfill(2)}",
        text
    )
    text = re.sub(
        r's(\d{1,2})\s*e(\d{1,2})',
        lambda m: f"s{m.group(1).zfill(2)}e{m.group(2).zfill(2)}",
        text
    )

    text = re.sub(r'\s+', ' ', text).strip()

    if re.search(r'\be\d{2}\b', text) and not re.search(r'\bs\d{2}\b', text):
        text = re.sub(r'\be(\d{2})\b', r's01e\1', text)

    return text
