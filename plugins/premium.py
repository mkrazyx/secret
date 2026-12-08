import asyncio
import logging
import time
from datetime import datetime, timedelta
from functools import wraps
from html import escape

from pyrogram import Client, enums, filters
from pyrogram.errors import MessageNotModified, PeerIdInvalid, UserNotParticipant
from pyrogram.types import CallbackQuery, ChatJoinRequest, ChatMemberUpdated, InlineKeyboardButton, InlineKeyboardMarkup

from info import *
from utils import db, delete_later, forget_premium, is_premium_user, now_utc, user_link

logger = logging.getLogger(__name__)

PLANS = {
    "30d": (30, "1 Month", 40),
    "60d": (60, "2 Months", 80),
    "180d": (180, "6 Months", 240),
    "365d": (365, "1 Year", 480),
}
PREMIUMS_PAGE_SIZE = 15
INTENT_TTL = timedelta(days=1)
DOUBLE_APPROVE_WINDOW = timedelta(minutes=10)
PROOF_LOCKS = {}
WARM_INTERVAL = 600
last_warm = None

def plan_lines():
    return "\n".join(
        f"{'🔹' if i % 2 == 0 else '🔸'} ₹{price}{' ' * (7 - 2 * len(str(price)))}– {name}"
        for i, (_, name, price) in enumerate(PLANS.values())
    )

PREMIUM_MENU_TEXT = f"<b>🌟 Choose Your Plan:-\n\n{plan_lines()}</b>"
PAYMENT_TEXT = (
    "<b>📸 Use QR CODE or UPI ID to Pay:\n\n💳 UPI ID:</b>"
    f" <code>{PREMIUM_UPI_ID}</code>\n\n<b><u>🌟 Choose Your Plan:-</u>\n{plan_lines()}</b>"
)
MENU_MARKUP = InlineKeyboardMarkup([[InlineKeyboardButton("🔗 Click Here To Pay", callback_data="click_here_to_pay")]])

def fmt_date(dt):
    return (dt + timedelta(hours=5, minutes=30)).strftime("%d %b, %Y") if isinstance(dt, datetime) else "N/A"

def plan_keyboard(uid):
    buttons = [
        InlineKeyboardButton(f"{name} - ₹{price}", callback_data=f"selplan_{uid}_{key}_{price}")
        for key, (_, name, price) in PLANS.items()
    ]
    return InlineKeyboardMarkup([
        buttons[:2],
        buttons[2:],
        [InlineKeyboardButton("❌ Cancel", callback_data=f"min_rej_{uid}")],
    ])

def is_admin(chat, user_id):
    return chat.id == PREMIUM_LOG or (chat.type == enums.ChatType.PRIVATE and user_id == OWNER)

async def admin_chat_filter(_, __, message):
    return is_admin(message.chat, message.from_user.id if message.from_user else None)

admin_chat = filters.create(admin_chat_filter)

def admin_only(func):
    @wraps(func)
    async def wrapper(client, callback):
        if not callback.message or not is_admin(callback.message.chat, callback.from_user.id):
            return await callback.answer("⛔ Unauthorized", show_alert=True)
        try:
            return await func(client, callback)
        except Exception:
            logger.exception("Premium callback %s failed", callback.data)
            try:
                await callback.answer("❌ Something went wrong, check /logs", show_alert=True)
            except Exception:
                pass
    return wrapper

async def edit_message(message, text, markup=None):
    try:
        if message.media:
            await message.edit_caption(text, reply_markup=markup)
        else:
            await message.edit_text(text, reply_markup=markup)
    except MessageNotModified:
        pass
    except Exception:
        logger.exception("Could not edit the premium message")

async def warm_peer(client, chat_id):
    try:
        await client.get_chat(chat_id)
    except Exception:
        pass

async def warm_members(client, force=False):
    """Reload the premium group's members so their names are clickable and they can be removed.

    The session is lost on every redeploy, and Telegram only links or acts on users the bot currently knows.
    """
    global last_warm
    if not PREMIUM_GROUP_ID or (not force and last_warm is not None and time.monotonic() - last_warm < WARM_INTERVAL):
        return
    last_warm = time.monotonic()
    try:
        await warm_peer(client, PREMIUM_GROUP_ID)
        async for _ in client.get_chat_members(PREMIUM_GROUP_ID):
            pass
    except Exception:
        logger.warning("Could not load the premium group members")

async def get_name(client, uid):
    try:
        user = await client.get_users(uid)
        return user.first_name or user.username or "User"
    except Exception:
        logger.warning("Could not fetch user %s", uid)
        return "User"

def user_line(uid, name):
    return f"<b>👤 User: {user_link(uid, name)}</b> (<code>{uid}</code>)"

async def user_display(client, uid):
    return user_line(uid, await get_name(client, uid))

ADMIN_CHATS = [chat_id for chat_id in (PREMIUM_LOG, OWNER) if chat_id]

async def log_premium(client, text):
    for chat_id in ADMIN_CHATS:
        await warm_peer(client, chat_id)
        try:
            return await client.send_message(chat_id, text, disable_web_page_preview=True)
        except Exception:
            logger.exception("Premium log delivery failed to %s", chat_id)

async def remove_member(client, user_id):
    """Ban and unban the user so they leave the premium group. Returns True when they are gone."""
    if not PREMIUM_GROUP_ID:
        return True

    user_disp = await user_display(client, user_id)
    for attempt in (1, 2):
        try:
            await warm_peer(client, PREMIUM_GROUP_ID)
            await client.ban_chat_member(PREMIUM_GROUP_ID, user_id)
            await asyncio.sleep(0.3)
            await client.unban_chat_member(PREMIUM_GROUP_ID, user_id)
        except UserNotParticipant:
            return True
        except PeerIdInvalid:
            await log_premium(
                client,
                f"<b>⚠️ Could Not Remove Expired User\n\n{user_disp}\n"
                "❓ Reason: the bot no longer knows this user, remove them from the premium group manually</b>",
            )
            return True
        except Exception as exc:
            logger.exception("Premium member removal failed (%s) for %s", attempt, user_id)
            if attempt == 1:
                await log_premium(client, f"<b>⚠️ Expired User Kick Failed (1)</b>\n\n{user_disp}\n<b>❓ Reason:</b> {escape(str(exc))}")
                await asyncio.sleep(60)
                continue
            await log_premium(
                client,
                f"<b>⚠️ Expired User Kick Failed (2)</b>\n\n{user_disp}\n<b>❓ Reason:</b> {escape(str(exc))}\n<b>♻ Retrying in Next Loop</b>",
            )
            return False
        if attempt == 2:
            await log_premium(client, f"<b>✅ Expired User Kick Successful</b>\n{user_disp}")
        return True

async def clear_proofs(client, intent, keep_id=None):
    """Delete the user's earlier proof posts from the admin chats; if one cannot be deleted, strip its buttons."""
    for admin_id, msg_id in ((intent or {}).get("admin_msg_ids") or {}).items():
        if keep_id is not None and int(msg_id) == keep_id:
            continue
        try:
            await client.delete_messages(int(admin_id), int(msg_id))
        except Exception:
            try:
                await client.edit_message_reply_markup(int(admin_id), int(msg_id), None)
            except Exception:
                pass

async def plan_dates(uid, key):
    """Returns (existing, plan name, price, new expiry); extends the current plan when it is still active."""
    days, name, price = PLANS[key]
    now = now_utc()
    existing = await db.premium.find_one({"user_id": uid, "active": True})
    current = existing.get("expires_at") if existing else None
    start = current if isinstance(current, datetime) and current > now else now
    return existing, name, price, start + timedelta(days=days)

@Client.on_message(filters.command("premium") & filters.private)
@Client.on_callback_query(filters.regex(r"^buy_premium_start$"))
async def premium_menu(client, update):
    try:
        if isinstance(update, CallbackQuery):
            await update.answer()
            await update.message.edit_text(PREMIUM_MENU_TEXT, reply_markup=MENU_MARKUP)
        else:
            await update.reply_text(PREMIUM_MENU_TEXT, reply_markup=MENU_MARKUP)
    except Exception:
        logger.exception("Premium menu failed")

@Client.on_callback_query(filters.regex(r"^buy_premium_new$"))
async def premium_menu_new(client, callback):
    try:
        await callback.answer()
        await callback.message.reply_text(PREMIUM_MENU_TEXT, reply_markup=MENU_MARKUP)
    except Exception:
        logger.exception("Premium menu (new message) failed")

@Client.on_callback_query(filters.regex(r"^buy_premium_start2$"))
async def premium_try_again(client, callback):
    try:
        await callback.answer()
        await callback.message.edit_text(PREMIUM_MENU_TEXT, reply_markup=MENU_MARKUP)
    except Exception:
        logger.exception("Premium Try Again failed for user %s", callback.from_user.id)

@Client.on_callback_query(filters.regex(r"^click_here_to_pay$"))
async def click_here_to_pay_cb(client, callback):
    await callback.answer()
    chat_id = callback.message.chat.id
    if not PREMIUM_UPI_ID and not PREMIUM_QR:
        return await client.send_message(chat_id, "<b>⚠️ Payments are not open yet. Please contact the admin.</b>")
    markup = InlineKeyboardMarkup([[InlineKeyboardButton("✅ I Paid", callback_data="minimal_send_proof")]])
    try:
        await client.send_photo(chat_id, photo=PREMIUM_QR, caption=PAYMENT_TEXT, reply_markup=markup)
    except Exception:
        logger.exception("Could not send the payment QR, check PREMIUM_QR")
        await client.send_message(chat_id, PAYMENT_TEXT, reply_markup=markup)
    try:
        await callback.message.delete()
    except Exception:
        pass

@Client.on_callback_query(filters.regex(r"^minimal_send_proof$"))
async def send_proof_cb(client, callback):
    try:
        await db.intents.update_one(
            {"user_id": callback.from_user.id},
            {"$set": {"action": "i_paid_clicked", "timestamp": now_utc()}, "$setOnInsert": {"admin_msg_ids": {}}},
            upsert=True,
        )
    except Exception:
        logger.exception("Failed to save intent for user %s", callback.from_user.id)

    await callback.answer()
    try:
        await callback.message.delete()
    except Exception:
        pass

    await client.send_message(
        callback.message.chat.id,
        "<b>📸 Send Payment Proof!\n\nPlease upload your transaction screenshot for verification!</b>",
    )

@Client.on_message(filters.private & (filters.photo | filters.document) & ~filters.command(["start", "premium"]))
async def screenshot_handler(client, message):
    user = message.from_user
    if not user:
        return

    async with PROOF_LOCKS.setdefault(user.id, asyncio.Lock()):
        await handle_proof(client, message, user)

async def handle_proof(client, message, user):
    try:
        intent = await db.intents.find_one({"user_id": user.id})
    except Exception:
        logger.exception("Could not read the payment intent of %s", user.id)
        return

    if not intent:
        return

    timestamp = intent.get("timestamp")
    if not isinstance(timestamp, datetime) or now_utc() - timestamp > INTENT_TTL:
        return

    await clear_proofs(client, intent)

    file_id = message.photo.file_id if message.photo else message.document.file_id
    send = client.send_photo if message.photo else client.send_document
    caption = f"<b>🔔 New Payment Verification!</b>\n\n{user_line(user.id, user.first_name)}"
    markup = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Approve", callback_data=f"min_app_{user.id}"),
        InlineKeyboardButton("❌ Reject", callback_data=f"min_rej_{user.id}"),
    ]])

    admin_msg_ids = {}
    for chat_id in ADMIN_CHATS:
        await warm_peer(client, chat_id)
        try:
            sent = await send(chat_id, file_id, caption=caption, reply_markup=markup)
        except Exception:
            logger.exception("Sending the payment proof to %s failed", chat_id)
            continue
        admin_msg_ids[str(chat_id)] = sent.id
        break

    if not admin_msg_ids:
        return await message.reply_text(
            "<b>⚠️ Payment Verification Failed.</b>\n\nPlease try again.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Try Again", callback_data="buy_premium_start2")]]),
        )

    await message.reply_text("<b>✅ Payment proof submitted for verification, Please Wait.</b>")
    try:
        await db.intents.update_one(
            {"user_id": user.id},
            {"$set": {"admin_msg_ids": admin_msg_ids, "action": "screenshot_sent", "timestamp": now_utc()}},
        )
    except Exception:
        logger.exception("Could not save the payment proof of %s", user.id)

@Client.on_message(filters.command("approve") & admin_chat)
async def approve_command(client, message):
    try:
        uid = int(message.command[1])
    except (IndexError, ValueError):
        return await message.reply_text("<b>⚠️ Usage: /approve [user_id]</b>")
    await message.reply_text(
        f"<b>💎 Select Premium Plan</b>\n\n{await user_display(client, uid)}",
        reply_markup=plan_keyboard(uid),
    )

@Client.on_callback_query(filters.regex(r"^min_app_"))
@admin_only
async def approve_button(client, callback):
    uid = int(callback.data.split("_")[-1])
    await callback.answer()
    await edit_message(callback.message, "<b>💎 Select Premium Plan</b>", plan_keyboard(uid))

@Client.on_callback_query(filters.regex(r"^selplan_"))
@admin_only
async def select_plan(client, callback):
    _, uid_text, key, _ = callback.data.split("_")
    uid = int(uid_text)
    if key not in PLANS:
        return await callback.answer("Invalid or expired plan", show_alert=True)
    _, plan, price, exp = await plan_dates(uid, key)
    await callback.answer()
    await edit_message(
        callback.message,
        f"<b>💎 Preview Panel</b>\n\n{await user_display(client, uid)}\n"
        f"<b>✨ Plan:</b> {plan} | ₹{price}\n<b>📆 Expiry:</b> {fmt_date(exp)}",
        InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Confirm", callback_data=f"confact_{uid}_{key}_{price}"),
             InlineKeyboardButton("◀ Back", callback_data=f"min_app_{uid}")],
            [InlineKeyboardButton("❌ Cancel", callback_data=f"min_rej_{uid}")],
        ]),
    )

@Client.on_callback_query(filters.regex(r"^confact_"))
@admin_only
async def confirm_activation(client, callback):
    _, uid_text, key, _ = callback.data.split("_")
    uid = int(uid_text)
    if key not in PLANS:
        return await callback.answer("Invalid or expired plan", show_alert=True)

    existing, plan, price, exp = await plan_dates(uid, key)
    purchased = existing.get("purchased_at") if existing else None
    if isinstance(purchased, datetime) and now_utc() - purchased < DOUBLE_APPROVE_WINDOW:
        await callback.answer("⚠️ Already activated a moment ago, not extending again", show_alert=True)
        return await edit_message(callback.message, f"<b>⚠️ Already Activated</b>\n{await user_display(client, uid)}")
    name = await get_name(client, uid)

    # The database is updated first so the join request handler already sees the new plan.
    await db.premium.update_one({"user_id": uid}, {"$set": {
        "user_id": uid, "username": name, "plan": plan, "price": price,
        "purchased_at": now_utc(), "expires_at": exp, "active": True,
        "reminders": {"1_day": False},
    }}, upsert=True)
    forget_premium(uid)

    if PREMIUM_GROUP_ID:
        try:
            await client.unban_chat_member(PREMIUM_GROUP_ID, uid)
            await client.approve_chat_join_request(PREMIUM_GROUP_ID, uid)
        except Exception as e:
            logger.warning("Premium group activation for user %s: %s", uid, e)

    await clear_proofs(client, await db.intents.find_one({"user_id": uid}), keep_id=callback.message.id)
    await db.intents.delete_one({"user_id": uid})

    markup = InlineKeyboardMarkup([[InlineKeyboardButton("✨ Premium Group", url=PREMIUM_PERMANENT_LINK)]]) if PREMIUM_PERMANENT_LINK else None
    try:
        await client.send_message(
            uid,
            f"<b>{'🌟 Premium Membership Renewed ✅' if existing else '🌟 Premium Membership Active ✅'}</b>\n\n"
            f"<b>💰 Plan:</b> {plan} | ₹{price}\n<b>⌛ Expiry:</b> {fmt_date(exp)}",
            reply_markup=markup,
        )
    except Exception:
        logger.exception("Failed notifying premium user %s about activation", uid)

    await log_premium(
        client,
        f"<b>{'🌟 Premium Renewed ✅' if existing else '🌟 Premium Activated ✅'}</b>\n\n{user_line(uid, name)}\n"
        f"<b>• Plan:</b> {plan} | ₹{price}\n<b>• Expiry:</b> {fmt_date(exp)}",
    )
    await callback.answer("Activated")
    await edit_message(callback.message, f"<b>✅ Activated Successfully</b>\n{user_line(uid, name)}")

@Client.on_callback_query(filters.regex(r"^min_rej_"))
@admin_only
async def reject_payment(client, callback):
    uid = int(callback.data.split("_")[-1])
    await clear_proofs(client, await db.intents.find_one({"user_id": uid}), keep_id=callback.message.id)
    await db.intents.delete_one({"user_id": uid})
    await callback.answer("Rejected.")
    try:
        await client.send_message(
            uid,
            "<b>⚠️ Payment Verification Failed.</b>\n\nPlease Pay and send a valid screenshot.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Try Again", callback_data="buy_premium_start2")]]),
        )
    except Exception:
        logger.exception("Failed notifying rejected premium payment for user %s", uid)
    await edit_message(callback.message, f"<b>❌ Status: REJECTED</b>\n\n{await user_display(client, uid)}")

@Client.on_message(filters.command("revoke") & admin_chat)
async def revoke_premium(client, message):
    try:
        uid = int(message.command[1])
    except (IndexError, ValueError):
        return await message.reply_text("<b>⚠️ Usage: /revoke [user_id]</b>")

    if not await remove_member(client, uid):
        return await message.reply_text("<b>❌ Revocation halted because group removal failed.</b>")
    await db.premium.delete_one({"user_id": uid})
    forget_premium(uid)
    try:
        await client.send_message(uid, "<b>❌ Your Premium Membership has been revoked by administration.</b>")
    except Exception:
        logger.exception("Failed notifying revoked premium user %s", uid)

    display = await user_display(client, uid)
    await log_premium(client, f"<b>❌ Premium Revoked</b>\n\n{display}")
    await message.reply_text(f"<b>✅ Premium Revoked</b>\n{display}")

async def build_premiums_page(page):
    skip = page * PREMIUMS_PAGE_SIZE
    total = await db.premium.count_documents({"active": True})
    if total == 0:
        return "<b>❌ No active premium users found.</b>", None

    lines = ["<b>💎 Active Premium Members</b>", ""]
    count = skip
    async for doc in db.premium.find({"active": True}).skip(skip).limit(PREMIUMS_PAGE_SIZE):
        count += 1
        lines += [
            f"<b>{count}.</b> {user_line(doc.get('user_id'), doc.get('username', 'User'))}",
            f"<b>• Plan:</b> {doc.get('plan', 'N/A')}",
            f"<b>• Expires:</b> {fmt_date(doc.get('expires_at'))}",
            "",
        ]

    total_pages = (total + PREMIUMS_PAGE_SIZE - 1) // PREMIUMS_PAGE_SIZE
    lines.append(f"<i>Page {page + 1}/{total_pages} • {total} total</i>")

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀ Prev", callback_data=f"premlist_{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton("Next ▶", callback_data=f"premlist_{page + 1}"))
    return "\n".join(lines), InlineKeyboardMarkup([nav]) if nav else None

@Client.on_message(filters.command("premiums") & admin_chat)
async def premiums_list(client, message):
    await warm_members(client)
    text, markup = await build_premiums_page(0)
    await message.reply_text(text, reply_markup=markup)

@Client.on_callback_query(filters.regex(r"^premlist_"))
@admin_only
async def premiums_list_page(client, callback):
    await warm_members(client)
    text, markup = await build_premiums_page(int(callback.data.split("_")[-1]))
    await callback.answer()
    await edit_message(callback.message, text, markup)

@Client.on_message(filters.command("myplan") & filters.private)
async def my_plan(client, message):
    user = message.from_user
    doc = await db.premium.find_one({"user_id": user.id, "active": True, "expires_at": {"$gt": now_utc()}})
    if not doc:
        return await message.reply_text(
            "<b>❌ No active Premium subscription.</b>",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🌟 Click Here To Buy Premium", callback_data="buy_premium_start")]]),
        )
    exp = doc["expires_at"]
    rem = exp - now_utc()
    remaining = f"{rem.days} Days" if rem.days > 0 else f"{rem.seconds // 3600} Hours"
    await message.reply_text(
        f"<b>🌟 Premium Membership Active ✅</b>\n\n{user_line(user.id, user.first_name)}\n"
        f"<b>💰 Plan:</b> {doc.get('plan')} | ₹{doc.get('price')}\n"
        f"<b>⌛ Expiry:</b> {fmt_date(exp)}\n<b>⏳ Remaining:</b> {remaining}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Renew Now", callback_data="buy_premium_start")]]),
    )

@Client.on_message(filters.command("text") & admin_chat)
async def send_text_to_user(client, message):
    parts = message.text.split(None, 2)
    if len(parts) < 3:
        return await message.reply_text("<b>⚠️ Usage: /text [user_id] [message]</b>")

    try:
        target = int(parts[1])
        await client.send_message(target, f"<b>📩 Message from Administration:</b>\n\n{parts[2]}")
        await message.reply_text(f"<b>✅ Message sent to <code>{target}</code>!</b>")
    except Exception as e:
        await message.reply_text(f"<b>❌ Failed: {escape(str(e))}</b>")

@Client.on_chat_join_request()
async def premium_join_request(client, request: ChatJoinRequest):
    if request.chat.id != PREMIUM_GROUP_ID:
        return
    try:
        if await is_premium_user(request.from_user.id):
            await client.approve_chat_join_request(request.chat.id, request.from_user.id)
    except Exception:
        logger.exception("Failed processing premium join request for %s", request.from_user.id)

@Client.on_chat_member_updated()
async def premium_member_update(client, update: ChatMemberUpdated):
    if update.chat.id != PREMIUM_GROUP_ID:
        return

    member = update.new_chat_member.user if update.new_chat_member else None
    if not member or member.is_bot:
        return

    old_status = update.old_chat_member.status if update.old_chat_member else None
    if update.new_chat_member.status != enums.ChatMemberStatus.MEMBER or old_status == enums.ChatMemberStatus.MEMBER:
        return

    try:
        doc = await db.premium.find_one({"user_id": member.id, "active": True})
        if doc:
            await asyncio.sleep(2)
            sent = await client.send_message(
                update.chat.id,
                f"<b>🎉 Welcome to Premium Group!</b>\n\n{user_link(member.id, member.first_name)}\n"
                f"<b>⌛ Expires On:</b> {fmt_date(doc.get('expires_at'))}",
            )
            delete_later(sent, 300)
        elif member.id != OWNER:
            await remove_member(client, member.id)
    except Exception:
        logger.exception("Premium member update processing failed")

async def expire_user(client, doc):
    uid = doc["user_id"]
    if not await remove_member(client, uid):
        return
    await db.premium.delete_one({"user_id": uid})
    forget_premium(uid)
    try:
        await client.send_message(
            uid,
            "<b>⚠️ Premium Membership Expired.</b>\n\nRenew your plan to restore access.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Renew Plan", callback_data="buy_premium_start")]]),
        )
    except Exception:
        logger.exception("Failed notifying expired premium user %s", uid)

    await log_premium(
        client,
        f"<b>❌ Premium Membership Expired & Ejected</b>\n\n{await user_display(client, uid)}\n"
        f"<b>• Plan:</b> {doc.get('plan', 'N/A')}\n<b>• Expired On:</b> {fmt_date(doc.get('expires_at'))}",
    )

async def remind_user(client, doc):
    uid = doc["user_id"]
    try:
        await client.send_message(
            uid,
            "<b>⚠️ Your Premium Membership expires in 1 day.</b>\n\nRenew now to keep access.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Renew Now", callback_data="buy_premium_start")]]),
        )
        await db.premium.update_one({"user_id": uid}, {"$set": {"reminders.1_day": True}})
    except Exception:
        logger.exception("Failed sending premium expiry reminder to %s", uid)

async def premium_expiry_loop(client):
    await asyncio.sleep(10)
    while True:
        try:
            await warm_members(client, force=True)
            now = now_utc()
            result = await db.intents.delete_many({"timestamp": {"$lt": now - INTENT_TTL}})
            if result.deleted_count:
                logger.info("Removed %s expired payment intents", result.deleted_count)

            async for doc in db.premium.find({"active": True}):
                exp = doc.get("expires_at")
                if not doc.get("user_id") or not isinstance(exp, datetime):
                    continue
                if now >= exp:
                    await expire_user(client, doc)
                elif not doc.get("reminders", {}).get("1_day") and exp - now <= timedelta(days=1):
                    await remind_user(client, doc)
        except Exception:
            logger.exception("Premium expiry loop error")

        await asyncio.sleep(3600)

background_tasks = set()

async def start_premium_tasks(client):
    task = asyncio.create_task(premium_expiry_loop(client))
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)
