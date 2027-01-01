"""
Telegram IP-Verified Auto-Cancel Poll Vote Bot (Flask + Multi-Channel Edition)
Developer: @Unkonwn_BMT

Features:
1. Native Telegram Button Colors using `style` ('primary', 'success', 'danger') + Small-Caps UI.
2. Glassmorphism IP Verification Mini App UI served via Flask + Telegram WebApp.
3. Strict Per-Poll Force Join & IP Isolation + Auto IP Wipe on Poll End/Delete.
4. Auto-Cancel Vote if a voter leaves the poll's channel (`chat_member` event) + Cool-Down Lock.
5. Auto-Delete Poll on Result Publish + Winner-Only Result + Sudden Death Tie-Breaker.
6. Creator Poll Voter Ban/Remove & Re-Add/Unban + Random Emojis + Crown on Top Option.
7. Exact Channel Post Link in Share Poll + Custom Buttons Per Row (1-4).
8. Ultimate Admin Panel + Multi-Language (EN/BN).
"""

import hashlib
import json
import logging
import os
import random
import sqlite3
import threading
import time
from typing import List, Optional, Tuple

import requests
from flask import Flask, jsonify, render_template_string, request

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
    WebAppInfo,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# =====================================================================
# CONFIGURATION
# =====================================================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "9154797645:AAFTEoz6b_ReER9b5JcGwEBqAKQG-4jQajo")
ADMIN_IDS = [9121455986,7079833447]
BASE_URL = (
    os.getenv("BASE_URL")
    or os.getenv("RENDER_EXTERNAL_URL")
    or "http://127.0.0.1:8000"
).rstrip("/")
WEB_PORT = int(os.getenv("PORT", "8000"))
DB_PATH = "ip_poll_bot.db"

DEVELOPER_HANDLE = "@Unkonwn_BMT"
VOTER_EMOJIS = ["⚡", "🔥", "💎", "🌟", "🦊", "🦅", "🎯", "🍀", "🚀", "🎭", "🪐", "🔱"]
OPTION_EMOJIS = ["🔥", "⚡", "💎", "🌟", "🎯", "🚀", "🍀", "🦋", "🔱", "🌈", "💥", "✨"]

USERS_PER_PAGE = 8
POLLS_PER_PAGE = 6
VOTERS_PER_PAGE = 10
COOLDOWN_SECONDS = 900  # 15 minutes cool-down after leaving channel with an active vote

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

tg_app: Optional[Application] = None
bot_username: str = ""
flask_app = Flask(__name__)


# =====================================================================
# HELPER: COLORED BUTTONS & KEYBOARDS
# =====================================================================
def color_btn(
    text: str,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
    web_app: Optional[WebAppInfo] = None,
    style: Optional[str] = None,
) -> InlineKeyboardButton:
    """Creates an InlineKeyboardButton with Telegram's native `style` color parameter."""
    api_kwargs = {}
    if style in ("primary", "success", "danger"):
        api_kwargs["style"] = style

    return InlineKeyboardButton(
        text=text,
        callback_data=callback_data,
        url=url,
        web_app=web_app,
        api_kwargs=api_kwargs,
    )


def key_btn(text: str, style: Optional[str] = None) -> KeyboardButton:
    """Creates a Reply KeyboardButton with optional Telegram `style` color."""
    if style in ("primary", "success", "danger"):
        return KeyboardButton(text=text, api_kwargs={"style": style})
    return KeyboardButton(text=text)


def get_user_lang(user_id: int) -> str:
    """Returns 'bn' or 'en' for a given user."""
    try:
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute("SELECT lang FROM users WHERE user_id = ?", (user_id,)).fetchone()
        conn.close()
        return row[0] if row and row[0] in ("bn", "en") else "en"
    except Exception:
        return "en"


def set_user_lang(user_id: int, lang: str):
    """Updates a user's preferred language ('bn' or 'en')."""
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute("UPDATE users SET lang = ? WHERE user_id = ?", (lang, user_id))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"Failed to set language for {user_id}: {e}")


def get_main_reply_keyboard(user_id: int) -> ReplyKeyboardMarkup:
    """Returns the bottom Reply Keyboard with all options and colored styles."""
    lang = get_user_lang(user_id)
    if lang == "bn":
        rows = [
            [
                key_btn("➕ নতুন পোল তৈরি", style="success"),
                key_btn("📊 আমার পোল", style="primary"),
            ],
            [
                key_btn("📈 আমার পরিসংখ্যান", style="primary"),
                key_btn("🌐 EN / BN", style="primary"),
            ],
            [
                key_btn("🛡️ আইপি ভেরিফাই গাইড", style="primary"),
                key_btn("ℹ️ সাহায্য ও নিয়ম", style="primary"),
            ],
        ]
        if user_id in ADMIN_IDS:
            rows.append([key_btn("👑 অ্যাডমিন প্যানেল", style="danger")])
    else:
        rows = [
            [
                key_btn("➕ Cʀᴇᴀᴛᴇ Nᴇᴡ Pᴏʟʟ", style="success"),
                key_btn("📊 Mʏ Pᴏʟʟꜱ", style="primary"),
            ],
            [
                key_btn("📈 Mʏ Sᴛᴀᴛꜱ", style="primary"),
                key_btn("🌐 EN / BN", style="primary"),
            ],
            [
                key_btn("🛡️ IP Vᴇʀɪꜰʏ Gᴜɪᴅᴇ", style="primary"),
                key_btn("ℹ️ Hᴇʟᴘ & Rᴜʟᴇꜱ", style="primary"),
            ],
        ]
        if user_id in ADMIN_IDS:
            rows.append([key_btn("👑 Aᴅᴍɪɴ Pᴀɴᴇʟ", style="danger")])

    return ReplyKeyboardMarkup(rows, resize_keyboard=True, is_persistent=True)


# =====================================================================
# DYNAMIC ADMIN HELPERS
# =====================================================================
def get_all_admin_ids() -> List[int]:
    """Returns combined static super-admins and dynamic admins stored in SQLite."""
    admins = set(ADMIN_IDS)
    try:
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute("SELECT user_id FROM bot_admins").fetchall()
        conn.close()
        for (uid,) in rows:
            admins.add(int(uid))
    except Exception:
        pass
    return sorted(admins)


def is_admin_user(user_id: int) -> bool:
    """Checks whether a user is an admin (either static config admin or dynamic DB admin)."""
    return int(user_id) in set(get_all_admin_ids())


def is_super_admin(user_id: int) -> bool:
    """Checks whether a user is in the primary ADMIN_IDS list."""
    return int(user_id) in set(ADMIN_IDS)


def add_dynamic_admin(user_id: int, added_by: int):
    """Adds a user ID to the dynamic bot_admins table."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "INSERT OR IGNORE INTO bot_admins (user_id, added_by, added_at) VALUES (?, ?, ?)",
        (int(user_id), int(added_by), int(time.time())),
    )
    conn.commit()
    conn.close()


def remove_dynamic_admin(user_id: int) -> bool:
    """Removes a dynamic admin by user_id (static ADMIN_IDS cannot be removed)."""
    if is_super_admin(user_id):
        return False
    conn = sqlite3.connect(DB_PATH)
    cur = conn.execute("DELETE FROM bot_admins WHERE user_id = ?", (int(user_id),))
    conn.commit()
    conn.close()
    return cur.rowcount > 0


# =====================================================================
# DATABASE SETUP & MIGRATIONS
# =====================================================================
def init_db():
    """Initializes SQLite tables, columns, and default settings."""
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        c.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                is_banned INTEGER DEFAULT 0,
                lang TEXT DEFAULT 'en',
                joined_at INTEGER
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('maintenance', '0')")
        c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('vpn_block', '1')")

        c.execute("""
            CREATE TABLE IF NOT EXISTS polls (
                poll_id INTEGER PRIMARY KEY AUTOINCREMENT,
                creator_id INTEGER,
                channel_id INTEGER,
                channel_username TEXT,
                message_id INTEGER,
                question TEXT,
                description TEXT DEFAULT '',
                options_json TEXT,
                option_emojis_json TEXT DEFAULT '[]',
                buttons_per_row INTEGER DEFAULT 2,
                vote_target INTEGER DEFAULT 0,
                blind_vote INTEGER DEFAULT 0,
                allow_switch INTEGER DEFAULT 1,
                switch_count INTEGER DEFAULT 0,
                shield_until INTEGER DEFAULT 0,
                drop_alert_sent INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1,
                created_at INTEGER
            )
        """)

        existing_cols = {row[1] for row in c.execute("PRAGMA table_info(polls)").fetchall()}
        migrations = [
            ("description", "TEXT DEFAULT ''"),
            ("option_emojis_json", "TEXT DEFAULT '[]'"),
            ("buttons_per_row", "INTEGER DEFAULT 2"),
            ("vote_target", "INTEGER DEFAULT 0"),
            ("blind_vote", "INTEGER DEFAULT 0"),
            ("allow_switch", "INTEGER DEFAULT 1"),
            ("switch_count", "INTEGER DEFAULT 0"),
            ("shield_until", "INTEGER DEFAULT 0"),
            ("drop_alert_sent", "INTEGER DEFAULT 0"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                c.execute(f"ALTER TABLE polls ADD COLUMN {col_name} {col_def}")

        user_cols = {row[1] for row in c.execute("PRAGMA table_info(users)").fetchall()}
        if "lang" not in user_cols:
            c.execute("ALTER TABLE users ADD COLUMN lang TEXT DEFAULT 'en'")

        c.execute("""
            CREATE TABLE IF NOT EXISTS poll_verifications (
                poll_id INTEGER,
                user_id INTEGER,
                ip_address TEXT,
                device_hash TEXT,
                verified_at INTEGER,
                PRIMARY KEY (poll_id, user_id),
                UNIQUE (poll_id, ip_address)
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS votes (
                poll_id INTEGER,
                user_id INTEGER,
                option_index INTEGER,
                ip_address TEXT,
                receipt_code TEXT,
                status TEXT DEFAULT 'ACTIVE',
                voted_at INTEGER,
                PRIMARY KEY (poll_id, user_id)
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS leave_cooldowns (
                poll_id INTEGER,
                user_id INTEGER,
                cooldown_until INTEGER,
                PRIMARY KEY (poll_id, user_id)
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS poll_banned_voters (
                poll_id INTEGER,
                user_id INTEGER,
                banned_at INTEGER,
                PRIMARY KEY (poll_id, user_id)
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS bot_admins (
                user_id INTEGER PRIMARY KEY,
                added_by INTEGER,
                added_at INTEGER
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS force_join_channels (
                channel_id TEXT PRIMARY KEY,
                channel_username TEXT,
                title TEXT,
                added_by INTEGER,
                added_at INTEGER
            )
        """)

        conn.commit()
        conn.close()
        logger.info("SQLite database initialized successfully.")
    except Exception as e:
        logger.error(f"Failed to initialize database: {e}")


def wipe_poll_ips(poll_id: int):
    """Permanently deletes stored IP and device verification rows for a poll."""
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute("DELETE FROM poll_verifications WHERE poll_id = ?", (poll_id,))
        conn.commit()
        conn.close()
        logger.info(f"Auto IP Wipe completed for Poll #{poll_id}")
    except Exception as e:
        logger.error(f"Failed to wipe IPs for poll {poll_id}: {e}")


def get_setting(key: str, default: str = "0") -> str:
    """Fetches a setting value from SQLite."""
    try:
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        conn.close()
        return row[0] if row else default
    except Exception:
        return default


def set_setting(key: str, value: str):
    """Saves or updates a setting value in SQLite."""
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"Failed to save setting {key}: {e}")


def get_poll_channel_target_url(poll_id: int) -> Optional[str]:
    """Builds the Telegram channel/message URL to return to after IP verification."""
    try:
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute(
            "SELECT channel_username, message_id FROM polls WHERE poll_id = ?",
            (poll_id,),
        ).fetchone()
        conn.close()
        if not row:
            return None
        channel_username, message_id = row
        clean_uname = (channel_username or "").lstrip("@").strip()
        if clean_uname and not clean_uname.startswith("-"):
            if message_id:
                return f"https://t.me/{clean_uname}/{message_id}"
            return f"https://t.me/{clean_uname}"
        return None
    except Exception:
        return None


def format_owner_label(user_id: int) -> str:
    """Returns '@username' or readable name/ID for the account that already verified an IP."""
    try:
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute(
            "SELECT username, full_name FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        conn.close()
        if row:
            uname, fname = row
            if uname:
                return f"@{uname}"
            if fname:
                return f"{fname} ({user_id})"
        return f"User ID {user_id}"
    except Exception:
        return f"User ID {user_id}"


def register_user(user):
    """Inserts or updates a Telegram user record."""
    if not user:
        return
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            """
            INSERT INTO users (user_id, username, full_name, joined_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                full_name=excluded.full_name
            """,
            (user.id, user.username, user.full_name, int(time.time())),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"Failed to register user {user.id}: {e}")


def schedule_dm(user_id: int, message_html: str):
    """Safely schedules a Telegram DM from Flask worker threads onto the bot event loop."""
    if not tg_app or not user_id:
        return
    try:
        loop = getattr(tg_app, "_loop", None)
        if loop and loop.is_running():
            import asyncio
            asyncio.run_coroutine_threadsafe(notify_user_dm(user_id, message_html), loop)
        else:
            threading.Thread(
                target=lambda: tg_app.create_task(notify_user_dm(user_id, message_html)),
                daemon=True,
            ).start()
    except Exception as e:
        logger.warning(f"Could not schedule DM to {user_id}: {e}")


def is_user_banned(user_id: int) -> bool:
    """Checks whether a user is globally banned from the bot."""
    try:
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute("SELECT is_banned FROM users WHERE user_id = ?", (user_id,)).fetchone()
        conn.close()
        return bool(row and row[0] == 1)
    except Exception:
        return False


def get_force_join_channels() -> List[Tuple[str, str, str]]:
    """Returns all global force-join channels as (channel_id, channel_username, title)."""
    try:
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute(
            "SELECT channel_id, channel_username, title FROM force_join_channels ORDER BY added_at ASC"
        ).fetchall()
        conn.close()
        return rows
    except Exception:
        return []


def add_force_join_channel(channel_id: str, channel_username: str, title: str, added_by: int):
    """Saves a global force-join channel into SQLite."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        INSERT OR REPLACE INTO force_join_channels (channel_id, channel_username, title, added_by, added_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (str(channel_id), channel_username or "", title or str(channel_id), int(added_by), int(time.time())),
    )
    conn.commit()
    conn.close()


def remove_force_join_channel(channel_id: str) -> bool:
    """Removes a global force-join channel from SQLite."""
    conn = sqlite3.connect(DB_PATH)
    cur = conn.execute("DELETE FROM force_join_channels WHERE channel_id = ?", (str(channel_id),))
    conn.commit()
    conn.close()
    return cur.rowcount > 0


async def get_missing_force_join_channels(bot, user_id: int) -> List[Tuple[str, str, str]]:
    """Returns list of global force-join channels the user has not joined yet."""
    if is_admin_user(user_id):
        return []
    channels = get_force_join_channels()
    if not channels:
        return []
    missing = []
    for ch_id, ch_uname, title in channels:
        try:
            chat_ref = int(ch_id) if str(ch_id).lstrip("-").isdigit() else ch_id
            member = await bot.get_chat_member(chat_id=chat_ref, user_id=user_id)
            if member.status in ("left", "kicked"):
                missing.append((ch_id, ch_uname, title))
        except Exception:
            # Skip unreachable channels safely so the bot doesn't lock everyone out
            pass
    return missing


def build_force_join_markup(missing: List[Tuple[str, str, str]]) -> InlineKeyboardMarkup:
    """Builds inline keyboard with Join buttons for missing global force-join channels."""
    kb = []
    for ch_id, ch_uname, title in missing:
        clean = (ch_uname or "").lstrip("@").strip()
        if clean and not clean.startswith("-"):
            kb.append([color_btn(f"📢 Jᴏɪɴ {title or clean}", url=f"https://t.me/{clean}", style="primary")])
    kb.append([color_btn("✅ I Hᴀᴠᴇ Jᴏɪɴᴇᴅ", callback_data="user:check_fjoin", style="success")])
    return InlineKeyboardMarkup(kb)


async def enforce_access_or_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """
    Centralized gatekeeper checking:
    1. Global Ban / Unban
    2. Maintenance mode (non-admins)
    3. Global Force-Join channels (non-admins)
    Returns True if access is ALLOWED, False if blocked and already replied.
    """
    user = update.effective_user
    if not user:
        return False
    register_user(user)
    lang = get_user_lang(user.id)

    if is_user_banned(user.id):
        msg = "🚫 আপনি এই বট থেকে ব্যান হয়েছেন।" if lang == "bn" else "🚫 You are banned from using this bot."
        if update.callback_query:
            await update.callback_query.answer(msg, show_alert=True)
        elif update.message:
            await update.message.reply_text(msg)
        return False

    if get_setting("maintenance", "0") == "1" and not is_admin_user(user.id):
        msg = "🔧 বট বর্তমানে মেইনটেন্যান্সে আছে।" if lang == "bn" else "🔧 Bot is currently under maintenance."
        if update.callback_query:
            await update.callback_query.answer(msg, show_alert=True)
        elif update.message:
            await update.message.reply_text(msg)
        return False

    missing = await get_missing_force_join_channels(context.bot, user.id)
    if missing:
        msg = (
            "📢 <b>বট ব্যবহার করতে নিচের চ্যানেলগুলোতে জয়েন করুন:</b>"
            if lang == "bn"
            else "📢 <b>Please join the required channel(s) below to continue:</b>"
        )
        markup = build_force_join_markup(missing)
        if update.callback_query:
            await update.callback_query.answer("⚠️ Join all required channels first!", show_alert=True)
            try:
                await update.callback_query.message.reply_text(msg, parse_mode="HTML", reply_markup=markup)
            except Exception:
                pass
        elif update.message:
            await update.message.reply_text(msg, parse_mode="HTML", reply_markup=markup)
        return False

    return True


async def notify_user_dm(user_id: int, message_html: str):
    """Sends a DM notification to a user if reachable."""
    if not tg_app:
        return
    try:
        await tg_app.bot.send_message(chat_id=user_id, text=message_html, parse_mode="HTML")
    except Exception:
        pass


# =====================================================================
# POLL RENDERER & RESULT PUBLISHER
# =====================================================================
def get_poll_option_emojis(options_count: int, emojis_json: Optional[str]) -> List[str]:
    """Returns per-option random emojis safely."""
    try:
        parsed = json.loads(emojis_json or "[]")
        if isinstance(parsed, list) and len(parsed) >= options_count:
            return parsed[:options_count]
    except Exception:
        pass
    pool = list(OPTION_EMOJIS)
    random.shuffle(pool)
    while len(pool) < options_count:
        pool.append(random.choice(OPTION_EMOJIS))
    return pool[:options_count]


def build_poll_markup_and_text(poll_id: int) -> Tuple[Optional[str], Optional[InlineKeyboardMarkup]]:
    """Builds the live poll message text and inline keyboard with crown, random emojis, and custom columns."""
    conn = sqlite3.connect(DB_PATH)
    poll = conn.execute(
        """
        SELECT channel_id, channel_username, message_id, question, description,
               options_json, option_emojis_json, buttons_per_row, vote_target,
               blind_vote, switch_count, shield_until, is_active
        FROM polls WHERE poll_id = ?
        """,
        (poll_id,),
    ).fetchone()
    if not poll:
        conn.close()
        return None, None

    (
        channel_id,
        channel_username,
        message_id,
        question,
        description,
        options_json,
        emojis_json,
        buttons_per_row,
        vote_target,
        blind_vote,
        switch_count,
        shield_until,
        is_active,
    ) = poll

    options: List[str] = json.loads(options_json)
    opt_emojis = get_poll_option_emojis(len(options), emojis_json)
    per_row = max(1, min(4, int(buttons_per_row or 2)))

    counts = {i: 0 for i in range(len(options))}
    rows = conn.execute(
        "SELECT option_index, COUNT(*) FROM votes WHERE poll_id = ? AND status = 'ACTIVE' GROUP BY option_index",
        (poll_id,),
    ).fetchall()
    total_votes = 0
    for idx, cnt in rows:
        counts[idx] = cnt
        total_votes += cnt

    cancelled_cnt = conn.execute(
        "SELECT COUNT(*) FROM votes WHERE poll_id = ? AND status = 'CANCELLED'",
        (poll_id,),
    ).fetchone()[0]
    conn.close()

    max_votes = max(counts.values()) if counts else 0
    leader_indices = {i for i, c in counts.items() if c == max_votes and max_votes > 0}
    ranked_indices = sorted(range(len(options)), key=lambda idx: (-counts[idx], idx))
    top5_indices = ranked_indices[:5]

    now = int(time.time())
    shield_active = bool(shield_until and shield_until > now)
    status_badge = "🟢 LIVE" if is_active else "🔴 ENDED"
    tags = [status_badge, f"🗳️ {total_votes}"]
    if vote_target and vote_target > 0:
        goal_pct = min(100.0, (total_votes / vote_target) * 100)
        tags.append(f"🎯 Goal: {total_votes}/{vote_target} ({goal_pct:.0f}%)")
    if blind_vote and is_active:
        tags.append("🎭 BLIND")
    if shield_active:
        tags.append("🛡️ SHIELD")
    if cancelled_cnt > 0:
        tags.append(f"❌ {cancelled_cnt}")
    if (switch_count or 0) > 0:
        tags.append(f"🔄 {switch_count}")

    desc_block = f"<i>{description}</i>\n\n" if description else ""
    text = (
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 <b>{question}</b>\n"
        f"{desc_block}"
        f"{' • '.join(tags)}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
    )
    if blind_vote and is_active:
        for i in top5_indices:
            opt = options[i]
            em = "👑" if i in leader_indices else opt_emojis[i]
            text += f"{em} <b>{opt}</b> — <code>Hidden</code>\n"
    else:
        for rank, i in enumerate(top5_indices, start=1):
            opt = options[i]
            em = "👑" if i in leader_indices else opt_emojis[i]
            c = counts[i]
            pct = (c / total_votes * 100) if total_votes > 0 else 0
            filled = max(0, min(8, int(round(pct / 12.5))))
            bar = "▰" * filled + "▱" * (8 - filled)
            text += f"<b>{rank}.</b> {em} <b>{opt}</b>\n<code>{bar}</code> <b>{c}</b> ({pct:.1f}%)\n"

    if len(options) > 5:
        text += f"\n<i>+ {len(options) - 5} more candidate(s) available in buttons below</i>\n"

    text += (
        f"\n━━━━━━━━━━━━━━━━━━━━\n"
        f"🛡️ <i>Verify IP first • Stay in channel to keep your vote</i>\n"
        f"👨‍💻 <i>Dev: {DEVELOPER_HANDLE}</i>"
    )

    keyboard = []
    if is_active:
        flask_verify_url = f"{BASE_URL}/verify?poll_id={poll_id}"
        if bot_username:
            # Telegram channels do NOT allow `web_app` buttons (causes BUTTON_TYPE_INVALID).
            # Deep-link to bot DM where the WebAppInfo Mini App button opens safely.
            verify_btn = color_btn(
                text="🛡️ Vᴇʀɪꜰʏ IP ᴛᴏ Vᴏᴛᴇ",
                url=f"https://t.me/{bot_username}?start=verify_{poll_id}",
                style="primary",
            )
        elif BASE_URL.startswith("https://"):
            verify_btn = color_btn(
                text="🛡️ Vᴇʀɪꜰʏ IP ᴛᴏ Vᴏᴛᴇ",
                url=flask_verify_url,
                style="primary",
            )
        else:
            verify_btn = color_btn(
                text="🛡️ Vᴇʀɪꜰʏ IP ᴛᴏ Vᴏᴛᴇ",
                callback_data=f"verify_info:{poll_id}",
                style="primary",
            )
        keyboard.append([verify_btn])

        row_btns = []
        for i, opt in enumerate(options):
            em = "👑" if i in leader_indices else opt_emojis[i]
            c = counts[i]
            label = f"{em} {opt} • 🔒" if (blind_vote and is_active) else f"{em} {opt} • {c}"
            row_btns.append(
                color_btn(
                    text=label,
                    callback_data=f"vote:{poll_id}:{i}",
                    style="success",
                )
            )
            if len(row_btns) == per_row:
                keyboard.append(row_btns)
                row_btns = []
        if row_btns:
            keyboard.append(row_btns)

        clean_uname = (channel_username or "").lstrip("@").strip()
        target_post_url = None
        if clean_uname and not clean_uname.startswith("-") and message_id:
            target_post_url = f"https://t.me/{clean_uname}/{message_id}"
        elif clean_uname and not clean_uname.startswith("-"):
            target_post_url = f"https://t.me/{clean_uname}"

        if target_post_url:
            share_url = f"https://t.me/share/url?url={requests.utils.quote(target_post_url)}&text={requests.utils.quote(question)}"
            keyboard.append([color_btn("📤 Sʜᴀʀᴇ Pᴏʟʟ", url=share_url, style="primary")])
    else:
        keyboard.append([
            color_btn(text="🔒 Pᴏʟʟ Eɴᴅᴇᴅ (IPs Wɪᴘᴇᴅ)", callback_data="noop", style="danger")
        ])

    return text, InlineKeyboardMarkup(keyboard)


def get_tied_options(poll_id: int) -> List[Tuple[int, str, int]]:
    """Returns tied top options if two or more options share the highest vote count."""
    conn = sqlite3.connect(DB_PATH)
    poll = conn.execute("SELECT options_json FROM polls WHERE poll_id = ?", (poll_id,)).fetchone()
    if not poll:
        conn.close()
        return []
    options: List[str] = json.loads(poll[0])
    counts = {i: 0 for i in range(len(options))}
    rows = conn.execute(
        "SELECT option_index, COUNT(*) FROM votes WHERE poll_id = ? AND status = 'ACTIVE' GROUP BY option_index",
        (poll_id,),
    ).fetchall()
    conn.close()

    for idx, cnt in rows:
        counts[idx] = cnt

    max_v = max(counts.values()) if counts else 0
    if max_v <= 0:
        return []
    return [(i, options[i], c) for i, c in counts.items() if c == max_v]


def build_winner_only_result_text(poll_id: int) -> Optional[str]:
    """Builds a winner-only announcement (no full breakdown of other options)."""
    conn = sqlite3.connect(DB_PATH)
    poll = conn.execute(
        "SELECT question, description, options_json FROM polls WHERE poll_id = ?",
        (poll_id,),
    ).fetchone()
    if not poll:
        conn.close()
        return None

    question, description, options_json = poll
    options: List[str] = json.loads(options_json)

    counts = {i: 0 for i in range(len(options))}
    rows = conn.execute(
        "SELECT option_index, COUNT(*) FROM votes WHERE poll_id = ? AND status = 'ACTIVE' GROUP BY option_index",
        (poll_id,),
    ).fetchall()
    total_votes = 0
    for idx, cnt in rows:
        counts[idx] = cnt
        total_votes += cnt

    cancelled_cnt = conn.execute(
        "SELECT COUNT(*) FROM votes WHERE poll_id = ? AND status = 'CANCELLED'",
        (poll_id,),
    ).fetchone()[0]
    conn.close()

    max_votes = max(counts.values()) if counts else 0
    winners = [options[i] for i, c in counts.items() if c == max_votes and max_votes > 0]
    if len(winners) > 1:
        winner_line = f"⚖️ <b>Tie:</b> {', '.join(winners)} ({max_votes} votes each)"
    elif len(winners) == 1:
        winner_line = f"👑 <b>Winner:</b> {winners[0]} ({max_votes} votes)"
    else:
        winner_line = "👑 <b>Winner:</b> No valid votes cast"

    desc_line = f"<i>{description}</i>\n\n" if description else ""
    return (
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🏆 <b>Pᴏʟʟ Rᴇꜱᴜʟᴛ</b>\n"
        f"📊 <b>{question}</b>\n"
        f"{desc_line}"
        f"{winner_line}\n"
        f"✅ <b>Valid Votes:</b> {total_votes} • ❌ <b>Cancelled:</b> {cancelled_cnt}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🛡️ <i>All IPs for this poll have been permanently wiped.</i>\n"
        f"👨‍💻 <i>Dev: {DEVELOPER_HANDLE}</i>"
    )


async def update_live_poll_message(poll_id: int):
    """Updates the live poll message in the channel if still active and present."""
    if not tg_app:
        return
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute(
        "SELECT channel_id, message_id, is_active FROM polls WHERE poll_id = ?",
        (poll_id,),
    ).fetchone()
    conn.close()
    if not row or not row[1] or row[2] == 0:
        return

    channel_id, message_id, _ = row
    text, markup = build_poll_markup_and_text(poll_id)
    if text:
        try:
            await tg_app.bot.edit_message_text(
                chat_id=channel_id,
                message_id=message_id,
                text=text,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except Exception as e:
            logger.warning(f"Could not edit poll {poll_id} message: {e}")


# =====================================================================
# FLASK SMART MINI APP SERVER
# =====================================================================
VERIFY_HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>IP Security Check • Poll #{{ poll_id }}</title>
    <script src="https://telegram.org/js/telegram-web-app.js"></script>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            background: #030712;
            color: #f8fafc;
            display: flex;
            align-items: center;
            justify-content: center;
            min-height: 100vh;
            padding: 16px;
            overflow: hidden;
            position: relative;
        }
        .orb {
            position: fixed;
            border-radius: 50%;
            filter: blur(88px);
            opacity: 0.48;
            z-index: 0;
            animation: floatOrb 8s ease-in-out infinite alternate;
        }
        .orb-1 { width: 310px; height: 310px; background: #2563eb; top: -70px; left: -65px; }
        .orb-2 { width: 270px; height: 270px; background: #7c3aed; bottom: -60px; right: -50px; animation-delay: -4s; }
        @keyframes floatOrb {
            0% { transform: translate(0, 0) scale(1); }
            100% { transform: translate(28px, 22px) scale(1.12); }
        }
        .card {
            position: relative;
            z-index: 1;
            background: linear-gradient(160deg, rgba(15, 23, 42, 0.84), rgba(17, 24, 39, 0.72));
            backdrop-filter: blur(26px);
            -webkit-backdrop-filter: blur(26px);
            border: 1px solid rgba(148, 163, 184, 0.22);
            padding: 32px 24px 26px;
            border-radius: 28px;
            max-width: 400px;
            width: 100%;
            box-shadow: 0 28px 64px rgba(0, 0, 0, 0.72), inset 0 1px 0 rgba(255,255,255,0.1);
            text-align: center;
            animation: cardIn 0.5s cubic-bezier(0.22, 1, 0.36, 1);
        }
        .secure-chip {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            font-size: 10.5px;
            letter-spacing: 0.08em;
            text-transform: uppercase;
            font-weight: 700;
            color: #86efac;
            background: rgba(22, 163, 74, 0.14);
            border: 1px solid rgba(34, 197, 94, 0.32);
            padding: 5px 12px;
            border-radius: 999px;
            margin-bottom: 16px;
        }
        @keyframes cardIn {
            from { opacity: 0; transform: translateY(20px) scale(0.96); }
            to { opacity: 1; transform: translateY(0) scale(1); }
        }
        .shield-wrap {
            position: relative;
            width: 82px;
            height: 82px;
            margin: 0 auto 14px;
            display: flex;
            align-items: center;
            justify-content: center;
        }
        .pulse-ring {
            position: absolute;
            inset: 0;
            border-radius: 50%;
            border: 2px solid rgba(59, 130, 246, 0.55);
            animation: pulseRing 2s ease-out infinite;
        }
        @keyframes pulseRing {
            0% { transform: scale(0.88); opacity: 0.9; }
            100% { transform: scale(1.38); opacity: 0; }
        }
        .shield {
            width: 70px;
            height: 70px;
            border-radius: 50%;
            background: linear-gradient(135deg, #3b82f6, #1d4ed8);
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 32px;
            box-shadow: 0 0 30px rgba(59, 130, 246, 0.55);
            transition: all 0.35s ease;
        }
        .shield.ok { background: linear-gradient(135deg, #22c55e, #15803d); box-shadow: 0 0 32px rgba(34, 197, 94, 0.55); transform: scale(1.06); }
        .shield.err { background: linear-gradient(135deg, #ef4444, #b91c1c); box-shadow: 0 0 32px rgba(239, 68, 68, 0.55); }
        h2 { font-size: 22px; font-weight: 700; margin-bottom: 6px; }
        .badge {
            display: inline-block;
            font-size: 11.5px;
            font-weight: 600;
            color: #93c5fd;
            background: rgba(59, 130, 246, 0.14);
            border: 1px solid rgba(59, 130, 246, 0.28);
            padding: 4px 12px;
            border-radius: 999px;
            margin-bottom: 16px;
        }
        .progress-track {
            width: 100%;
            height: 6px;
            background: rgba(51, 65, 85, 0.65);
            border-radius: 999px;
            overflow: hidden;
            margin-bottom: 16px;
        }
        .progress-bar {
            height: 100%;
            width: 15%;
            background: linear-gradient(90deg, #3b82f6, #8b5cf6, #22c55e);
            border-radius: 999px;
            transition: width 0.45s ease;
        }
        .steps {
            text-align: left;
            background: rgba(2, 6, 23, 0.55);
            border: 1px solid rgba(148, 163, 184, 0.12);
            border-radius: 16px;
            padding: 12px 14px;
            margin-bottom: 16px;
            font-size: 13px;
        }
        .step { display: flex; align-items: center; gap: 10px; padding: 5px 0; color: #64748b; }
        .step.active { color: #f8fafc; font-weight: 600; }
        .step.done { color: #86efac; }
        .status {
            padding: 13px 14px;
            border-radius: 14px;
            font-weight: 600;
            font-size: 13.5px;
            background: rgba(30, 41, 59, 0.85);
            color: #cbd5e1;
            border: 1px solid rgba(148, 163, 184, 0.15);
        }
        .status.ok { background: rgba(20, 83, 45, 0.78); color: #86efac; border-color: rgba(134, 239, 172, 0.35); }
        .status.err { background: rgba(127, 29, 29, 0.78); color: #fca5a5; border-color: rgba(252, 165, 165, 0.35); }
        .btn {
            display: block;
            margin-top: 14px;
            width: 100%;
            padding: 13px;
            border: none;
            border-radius: 14px;
            background: linear-gradient(135deg, #2563eb, #4f46e5);
            color: white;
            font-weight: 600;
            font-size: 14px;
            cursor: pointer;
            text-decoration: none;
            box-shadow: 0 10px 24px rgba(37, 99, 235, 0.35);
        }
        .btn.go-channel {
            background: linear-gradient(135deg, #16a34a, #15803d);
            box-shadow: 0 10px 24px rgba(22, 163, 74, 0.35);
        }
        .privacy { margin-top: 14px; font-size: 11px; color: #64748b; }
    </style>
</head>
<body>
    <div class="orb orb-1"></div>
    <div class="orb orb-2"></div>

    <div class="card">
        <div class="secure-chip">● Live Encrypted Gateway</div>
        <div class="shield-wrap">
            <div class="pulse-ring" id="ring"></div>
            <div class="shield" id="shieldIcon">🛡️</div>
        </div>
        <h2>IP Security Check</h2>
        <div class="badge">Poll #{{ poll_id }} • Dev {{ dev_handle }}</div>

        <div class="progress-track">
            <div class="progress-bar" id="pbar"></div>
        </div>

        <div class="steps">
            <div class="step active" id="s1"><span>⚡</span> Connecting to Server...</div>
            <div class="step" id="s2"><span>🔍</span> Checking IP & VPN/Proxy...</div>
            <div class="step" id="s3"><span>🔒</span> Locking Poll Verification...</div>
        </div>

        <div id="status" class="status">Verifying your IP address...</div>
        <a id="channelBtn" class="btn go-channel" style="display:none;" href="#">📢 Go to Channel to Vote</a>
        <button id="closeBtn" class="btn" style="display:none;" onclick="closeView()">Return to Telegram</button>
        <div class="privacy">🛡️ Auto-Wipe Enabled: All IPs are deleted permanently when this poll ends.</div>
    </div>

    <script>
        const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
        if (tg) tg.expand();

        const urlParams = new URLSearchParams(window.location.search);
        const queryUid = parseInt(urlParams.get('uid') || '{{ fallback_uid }}', 10);
        const tgUser = (tg && tg.initDataUnsafe && tg.initDataUnsafe.user) ? tg.initDataUnsafe.user.id : 0;
        const resolvedUid = tgUser || queryUid || 0;

        const s1 = document.getElementById('s1');
        const s2 = document.getElementById('s2');
        const s3 = document.getElementById('s3');
        const pbar = document.getElementById('pbar');
        const statusEl = document.getElementById('status');
        const channelBtn = document.getElementById('channelBtn');
        const closeBtn = document.getElementById('closeBtn');
        const shield = document.getElementById('shieldIcon');
        const ring = document.getElementById('ring');

        const wait = (ms) => new Promise(r => setTimeout(r, ms));

        function computeDeviceHash() {
            const raw = [
                navigator.userAgent || '',
                navigator.language || '',
                screen.width || 0,
                screen.height || 0,
                screen.colorDepth || 0,
                Intl.DateTimeFormat().resolvedOptions().timeZone || ''
            ].join('|');
            let h = 2166136261;
            for (let i = 0; i < raw.length; i++) {
                h ^= raw.charCodeAt(i);
                h = Math.imul(h, 16777619);
            }
            return (h >>> 0).toString(16);
        }

        function openChannel(url) {
            if (!url) return;
            window.location.href = url;
            if (tg && tg.openTelegramLink && url.startsWith('https://t.me/')) {
                setTimeout(() => {
                    try { tg.openTelegramLink(url); } catch (e) {}
                }, 120);
            }
        }

        function closeView() {
            if (tg && tg.initData) {
                tg.close();
            } else {
                window.close();
            }
        }

        async function runVerify() {
            if (!resolvedUid) {
                pbar.style.width = '100%';
                shield.className = 'shield err';
                shield.innerText = '⚠️';
                ring.style.display = 'none';
                statusEl.className = 'status err';
                statusEl.innerText = 'User ID missing! Please open from the Telegram Bot.';
                closeBtn.style.display = 'block';
                return;
            }

            await wait(320);
            pbar.style.width = '45%';
            s1.className = 'step done';
            s2.className = 'step active';

            try {
                const res = await fetch('/api/verify', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        poll_id: {{ poll_id }},
                        user_id: resolvedUid,
                        device_hash: computeDeviceHash()
                    })
                });
                await wait(350);
                pbar.style.width = '85%';
                s2.className = 'step done';
                s3.className = 'step active';

                const data = await res.json();
                await wait(250);
                pbar.style.width = '100%';

                if (data.ok) {
                    s3.className = 'step done';
                    shield.className = 'shield ok';
                    shield.innerText = '✅';
                    ring.style.borderColor = 'rgba(34, 197, 94, 0.55)';
                    statusEl.className = 'status ok';
                    statusEl.innerText = data.message;

                    if (data.channel_url) {
                        channelBtn.href = data.channel_url;
                        channelBtn.style.display = 'block';
                        channelBtn.onclick = (e) => {
                            e.preventDefault();
                            openChannel(data.channel_url);
                        };
                        setTimeout(() => openChannel(data.channel_url), 650);
                    } else {
                        closeBtn.style.display = 'block';
                    }
                } else {
                    shield.className = 'shield err';
                    shield.innerText = '🚫';
                    ring.style.display = 'none';
                    statusEl.className = 'status err';
                    statusEl.innerText = data.message;
                    closeBtn.style.display = 'block';
                }
            } catch (e) {
                pbar.style.width = '100%';
                shield.className = 'shield err';
                shield.innerText = '❌';
                ring.style.display = 'none';
                statusEl.className = 'status err';
                statusEl.innerText = 'Connection error! Make sure the Flask server is running.';
                closeBtn.style.display = 'block';
            }
        }
        runVerify();
    </script>
</body>
</html>
"""


@flask_app.route("/verify")
def flask_verify_page():
    """Serves the IP verification Mini App page."""
    poll_id = int(request.args.get("poll_id", 0))
    fallback_uid = int(request.args.get("uid", 0))
    return render_template_string(
        VERIFY_HTML_TEMPLATE,
        poll_id=poll_id,
        fallback_uid=fallback_uid,
        dev_handle=DEVELOPER_HANDLE,
    )


@flask_app.route("/health")
def flask_health():
    """Health check endpoint for Render deployments."""
    return jsonify({"status": "ok", "base_url": BASE_URL})


def check_vpn_sync(ip: str) -> bool:
    """Checks whether an IP appears to be a VPN, proxy, or hosting datacenter."""
    if not ip or ip in ("127.0.0.1", "localhost", "::1", "unknown"):
        return False
    try:
        resp = requests.get(f"http://ip-api.com/json/{ip}?fields=status,proxy,hosting", timeout=3)
        data = resp.json()
        if data.get("status") == "success":
            return bool(data.get("proxy") or data.get("hosting"))
    except Exception:
        pass
    return False


@flask_app.route("/api/verify", methods=["POST"])
def flask_api_verify():
    """Verifies user IP & device uniqueness for a specific poll and notifies the user via bot DM."""
    try:
        payload = request.get_json(force=True, silent=True) or {}
        poll_id = int(payload.get("poll_id", 0))
        user_id = int(payload.get("user_id", 0))
        raw_dev = str(payload.get("device_hash", ""))[:64]
        device_hash = hashlib.sha256(f"{poll_id}:{raw_dev}".encode()).hexdigest()[:24] if raw_dev else ""
    except Exception:
        return jsonify({"ok": False, "message": "Invalid verification payload."})

    forwarded = request.headers.get("X-Forwarded-For")
    client_ip = forwarded.split(",")[0].strip() if forwarded else (request.remote_addr or "unknown")
    channel_url = get_poll_channel_target_url(poll_id)

    if is_user_banned(user_id):
        schedule_dm(user_id, "🚫 <b>IP Verification Failed:</b> You are banned from using this bot.")
        return jsonify({"ok": False, "message": "You are banned from using this bot."})

    conn = sqlite3.connect(DB_PATH)
    poll_banned = conn.execute(
        "SELECT 1 FROM poll_banned_voters WHERE poll_id = ? AND user_id = ?",
        (poll_id, user_id),
    ).fetchone()
    if poll_banned:
        conn.close()
        return jsonify({"ok": False, "message": "You have been removed/banned from this poll by the creator."})

    poll = conn.execute("SELECT is_active FROM polls WHERE poll_id = ?", (poll_id,)).fetchone()
    if not poll or poll[0] == 0:
        conn.close()
        return jsonify({"ok": False, "message": "This poll has ended."})

    if get_setting("vpn_block", "1") == "1" and check_vpn_sync(client_ip):
        conn.close()
        schedule_dm(
            user_id,
            f"🚫 <b>VPN / Proxy Detected</b> on Poll #{poll_id}. Please disable VPN/Proxy and try again.",
        )
        return jsonify({"ok": False, "message": "VPN / Proxy detected! Please turn it off and retry."})

    existing_user = conn.execute(
        "SELECT ip_address FROM poll_verifications WHERE poll_id = ? AND user_id = ?",
        (poll_id, user_id),
    ).fetchone()
    if existing_user:
        if client_ip != "unknown" and existing_user[0] != client_ip:
            ip_taken = conn.execute(
                "SELECT user_id FROM poll_verifications WHERE poll_id = ? AND ip_address = ?",
                (poll_id, client_ip),
            ).fetchone()
            if ip_taken and ip_taken[0] != user_id:
                owner_label = format_owner_label(ip_taken[0])
                conn.close()
                schedule_dm(
                    user_id,
                    f"⚠️ <b>IP Already Used</b> on Poll #{poll_id} by <b>{owner_label}</b>! Your previous verification remains tied to your account.",
                )
                return jsonify({
                    "ok": False,
                    "message": f"This IP is already verified by {owner_label} in this poll!",
                })
            conn.execute(
                "UPDATE poll_verifications SET ip_address = ?, verified_at = ? WHERE poll_id = ? AND user_id = ?",
                (client_ip, int(time.time()), poll_id, user_id),
            )
            conn.commit()
        conn.close()
        schedule_dm(
            user_id,
            f"🛡️ <b>Already Verified!</b> Your IP is already verified for Poll #{poll_id}. Redirecting you to the channel to vote.",
        )
        return jsonify({
            "ok": True,
            "message": "IP already verified! Redirecting to channel...",
            "channel_url": channel_url,
        })

    existing_ip = conn.execute(
        "SELECT user_id FROM poll_verifications WHERE poll_id = ? AND ip_address = ?",
        (poll_id, client_ip),
    ).fetchone()
    if existing_ip and existing_ip[0] != user_id:
        owner_label = format_owner_label(existing_ip[0])
        conn.close()
        schedule_dm(
            user_id,
            f"⚠️ <b>Duplicate IP Detected:</b> This IP has already been verified on Poll #{poll_id} by <b>{owner_label}</b>.",
        )
        return jsonify({"ok": False, "message": f"This IP was already verified on this account: {owner_label}"})

    if device_hash:
        existing_dev = conn.execute(
            "SELECT user_id FROM poll_verifications WHERE poll_id = ? AND device_hash = ?",
            (poll_id, device_hash),
        ).fetchone()
        if existing_dev and existing_dev[0] != user_id:
            owner_label = format_owner_label(existing_dev[0])
            conn.close()
            schedule_dm(
                user_id,
                f"⚠️ <b>Device Already Used:</b> This device was already verified on Poll #{poll_id} by <b>{owner_label}</b>.",
            )
            return jsonify({"ok": False, "message": f"This device was already verified by {owner_label}!"})

    conn.execute(
        """
        INSERT INTO poll_verifications (poll_id, user_id, ip_address, device_hash, verified_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (poll_id, user_id, client_ip, device_hash, int(time.time())),
    )
    conn.commit()
    conn.close()

    schedule_dm(
        user_id,
        f"✅ <b>IP Verified for Poll #{poll_id}!</b> Heading back to the channel so you can cast your vote.",
    )

    return jsonify({
        "ok": True,
        "message": "IP Verified! Redirecting you to the channel...",
        "channel_url": channel_url,
    })


# =====================================================================
# TELEGRAM BOT COMMANDS & PANELS
# =====================================================================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles /start and /start verify_<poll_id> deep links."""
    user = update.effective_user
    register_user(user)
    lang = get_user_lang(user.id)

    if not await enforce_access_or_reply(update, context):
        return

    if context.args and context.args[0].startswith("verify_"):
        try:
            pid = int(context.args[0].split("_", 1)[1])
            verify_link = f"{BASE_URL}/verify?poll_id={pid}&uid={user.id}"
            btn = (
                color_btn("🛡️ Oᴘᴇɴ IP Vᴇʀɪꜰɪᴄᴀᴛɪᴏɴ Mɪɴɪ Aᴘᴘ", web_app=WebAppInfo(url=verify_link), style="primary")
                if verify_link.startswith("https://")
                else color_btn("🛡️ Oᴘᴇɴ IP Vᴇʀɪꜰɪᴄᴀᴛɪᴏɴ Pᴀɢᴇ", url=verify_link, style="primary")
            )
            msg = (
                f"🛡️ <b>পোল #{pid} আইপি ভেরিফিকেশন</b>\n\nনিচের বাটনে ক্লিক করে আইপি ভেরিফাই করুন:"
                if lang == "bn"
                else f"🛡️ <b>Poll #{pid} IP Verification</b>\n\nTap the button below to verify your IP:"
            )
            await update.message.reply_text(
                msg,
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[btn]]),
            )
            return
        except Exception:
            pass

    if is_user_banned(user.id):
        await update.message.reply_text(
            "🚫 আপনি এই বট থেকে ব্যান হয়েছেন।" if lang == "bn" else "🚫 You are banned from using this bot."
        )
        return

    if get_setting("maintenance", "0") == "1" and not is_admin_user(user.id):
        await update.message.reply_text(
            "🔧 বট বর্তমানে মেইনটেন্যান্সে আছে।" if lang == "bn" else "🔧 Bot is currently under maintenance."
        )
        return

    if lang == "bn":
        text = (
            f"👋 স্বাগতম <b>{user.first_name}</b>!\n\n"
            f"আমি <b>আইপি-ভেরিফায়েড পোল বট</b>।\n"
            f"• চ্যানেলে বটকে <b>অ্যাডমিন</b> করলে ফোর্স জয়েন অটো লক হবে।\n"
            f"• চ্যানেল ছাড়লে ভোট অটো ক্যান্সেল হবে।\n"
            f"• রেজাল্ট পাবলিশ করলে পোল অটো ডিলিট হয়ে বিজয়ী ঘোষণা হবে।\n"
            f"• ডেভেলপার: <b>{DEVELOPER_HANDLE}</b>\n\n"
            f"👇 নিচের কিবোর্ড থেকে অপশন বেছে নিন:"
        )
    else:
        text = (
            f"👋 Welcome <b>{user.first_name}</b>!\n\n"
            f"I am the <b>IP-Verified Auto-Cancel Poll Bot</b>.\n"
            f"• Make the bot <b>Admin</b> in your channel to lock Force Join automatically.\n"
            f"• Votes auto-cancel if a voter leaves the channel.\n"
            f"• Publishing results auto-deletes the poll and posts the <b>Winner</b>.\n"
            f"• Developer: <b>{DEVELOPER_HANDLE}</b>\n\n"
            f"👇 Choose an option from the keyboard below:"
        )

    await update.message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=get_main_reply_keyboard(user.id),
    )


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Opens the Admin Panel for configured or dynamic admins."""
    if not is_admin_user(update.effective_user.id):
        return
    await show_admin_panel(update.message, is_edit=False)


async def verify_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Provides a clickable verification button for a specific poll ID."""
    user = update.effective_user
    if not await enforce_access_or_reply(update, context):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("🛡️ Use: <code>/verify &lt;poll_id&gt;</code>", parse_mode="HTML")
        return
    pid = int(context.args[0])
    verify_url = f"{BASE_URL}/verify?poll_id={pid}&uid={user.id}"
    btn = (
        color_btn("🛡️ Oᴘᴇɴ IP Vᴇʀɪꜰɪᴄᴀᴛɪᴏɴ Mɪɴɪ Aᴘᴘ", web_app=WebAppInfo(url=verify_url), style="primary")
        if verify_url.startswith("https://")
        else color_btn("🛡️ Oᴘᴇɴ IP Vᴇʀɪꜰɪᴄᴀᴛɪᴏɴ Pᴀɢᴇ", url=verify_url, style="primary")
    )
    await update.message.reply_text(
        f"🛡️ <b>Poll #{pid} Verification</b>\nTap the button below:",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([[btn]]),
    )


async def show_user_stats(message, user_id: int, lang: str = "en"):
    """Displays personal poll and vote statistics for a user."""
    conn = sqlite3.connect(DB_PATH)
    created_cnt = conn.execute("SELECT COUNT(*) FROM polls WHERE creator_id = ?", (user_id,)).fetchone()[0]
    active_votes = conn.execute(
        "SELECT COUNT(*) FROM votes WHERE user_id = ? AND status = 'ACTIVE'", (user_id,)
    ).fetchone()[0]
    cancelled_votes = conn.execute(
        "SELECT COUNT(*) FROM votes WHERE user_id = ? AND status = 'CANCELLED'", (user_id,)
    ).fetchone()[0]
    conn.close()

    if lang == "bn":
        text = (
            f"📈 <b>আপনার পরিসংখ্যান</b>\n\n"
            f"📊 তৈরি করা পোল: <b>{created_cnt}</b>\n"
            f"✅ সক্রিয় ভোট: <b>{active_votes}</b>\n"
            f"❌ বাতিল হওয়া ভোট: <b>{cancelled_votes}</b>\n"
            f"👨‍💻 ডেভেলপার: <b>{DEVELOPER_HANDLE}</b>"
        )
    else:
        text = (
            f"📈 <b>Yᴏᴜʀ Sᴛᴀᴛꜱ</b>\n\n"
            f"📊 Polls Created: <b>{created_cnt}</b>\n"
            f"✅ Active Votes: <b>{active_votes}</b>\n"
            f"❌ Cancelled Votes: <b>{cancelled_votes}</b>\n"
            f"👨‍💻 Developer: <b>{DEVELOPER_HANDLE}</b>"
        )
    await message.reply_text(text, parse_mode="HTML")


async def show_admin_panel(target, is_edit: bool = True):
    """Renders the Admin Panel dashboard."""
    conn = sqlite3.connect(DB_PATH)
    total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    total_polls = conn.execute("SELECT COUNT(*) FROM polls").fetchone()[0]
    active_polls = conn.execute("SELECT COUNT(*) FROM polls WHERE is_active = 1").fetchone()[0]
    active_votes = conn.execute("SELECT COUNT(*) FROM votes WHERE status = 'ACTIVE'").fetchone()[0]
    cancelled_votes = conn.execute("SELECT COUNT(*) FROM votes WHERE status = 'CANCELLED'").fetchone()[0]
    conn.close()

    vpn_status = "ON 🟢" if get_setting("vpn_block", "1") == "1" else "OFF 🔴"
    maint_status = "ON 🔴" if get_setting("maintenance", "0") == "1" else "OFF 🟢"
    admin_count = len(get_all_admin_ids())
    fjoin_count = len(get_force_join_channels())

    text = (
        f"👑 <b>Aᴅᴍɪɴ Pᴀɴᴇʟ</b>\n\n"
        f"👥 Total Users: <b>{total_users}</b> • 👑 Admins: <b>{admin_count}</b>\n"
        f"📢 Force-Join Channels: <b>{fjoin_count}</b>\n"
        f"📊 Polls: <b>{active_polls}</b> Active / <b>{total_polls}</b> Total\n"
        f"✅ Active Votes: <b>{active_votes}</b>\n"
        f"❌ Cancelled (Left): <b>{cancelled_votes}</b>\n\n"
        f"🛡️ VPN Block: <b>{vpn_status}</b>\n"
        f"🔧 Maintenance: <b>{maint_status}</b>\n"
        f"👨‍💻 Dev: <b>{DEVELOPER_HANDLE}</b>"
    )
    keyboard = [
        [
            color_btn("📊 Aʟʟ Pᴏʟʟꜱ", callback_data="admin:polls:0", style="primary"),
            color_btn("👥 Aʟʟ Uꜱᴇʀꜱ", callback_data="admin:users:0", style="primary"),
        ],
        [
            color_btn("👑 Mᴀɴᴀɢᴇ Aᴅᴍɪɴꜱ", callback_data="admin:admins", style="primary"),
            color_btn(f"📢 Fᴏʀᴄᴇ Jᴏɪɴ ({fjoin_count})", callback_data="admin:fjoin", style="primary"),
        ],
        [
            color_btn("🚫 Bᴀɴ ʙʏ ID", callback_data="admin:ban_id_prompt", style="danger"),
            color_btn("✅ Uɴʙᴀɴ ʙʏ ID", callback_data="admin:unban_id_prompt", style="success"),
        ],
        [
            color_btn("📢 Bʀᴏᴀᴅᴄᴀꜱᴛ", callback_data="admin:broadcast", style="success"),
        ],
        [
            color_btn(f"🛡️ VPN ({vpn_status})", callback_data="admin:toggle_vpn", style="primary"),
            color_btn(f"🔧 Maint ({maint_status})", callback_data="admin:toggle_maint", style="danger"),
        ],
        [
            color_btn("🔄 Rᴇꜰʀᴇꜱʜ", callback_data="admin:home", style="primary"),
        ],
    ]
    markup = InlineKeyboardMarkup(keyboard)
    if is_edit:
        await target.edit_text(text, parse_mode="HTML", reply_markup=markup)
    else:
        await target.reply_text(text, parse_mode="HTML", reply_markup=markup)


async def show_force_join_manager(message):
    """Displays global force-join channels with Add and Remove buttons."""
    channels = get_force_join_channels()
    lines = ["📢 <b>Gʟᴏʙᴀʟ Fᴏʀᴄᴇ-Jᴏɪɴ Cʜᴀɴɴᴇʟꜱ</b>\n"]
    kb = []
    if not channels:
        lines.append("<i>No force-join channels configured yet.</i>")
    else:
        for ch_id, ch_uname, title in channels:
            handle = f"@{ch_uname.lstrip('@')}" if ch_uname and not ch_uname.startswith("-") else ch_id
            lines.append(f"• <b>{title}</b> ({handle})")
            kb.append([
                color_btn(f"🗑️ Rᴇᴍᴏᴠᴇ {title[:18]}", callback_data=f"admin:del_fjoin:{ch_id}", style="danger")
            ])
    kb.append([color_btn("➕ Aᴅᴅ Fᴏʀᴄᴇ-Jᴏɪɴ Cʜᴀɴɴᴇʟ", callback_data="admin:add_fjoin_prompt", style="success")])
    kb.append([color_btn("⬅️ Bᴀᴄᴋ ᴛᴏ Aᴅᴍɪɴ Pᴀɴᴇʟ", callback_data="admin:home", style="primary")])
    await message.edit_text("\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


async def show_poll_manage(message, poll_id: int, is_admin_view: bool = False):
    """Renders the poll management menu for the creator or an admin."""
    conn = sqlite3.connect(DB_PATH)
    poll = conn.execute(
        """
        SELECT creator_id, channel_id, channel_username, message_id, question,
               buttons_per_row, blind_vote, is_active
        FROM polls WHERE poll_id = ?
        """,
        (poll_id,),
    ).fetchone()
    if not poll:
        conn.close()
        return

    creator_id, channel_id, channel_username, message_id, question, per_row, blind_vote, is_active = poll
    active_votes = conn.execute(
        "SELECT COUNT(*) FROM votes WHERE poll_id = ? AND status = 'ACTIVE'", (poll_id,)
    ).fetchone()[0]
    cancelled_votes = conn.execute(
        "SELECT COUNT(*) FROM votes WHERE poll_id = ? AND status = 'CANCELLED'", (poll_id,)
    ).fetchone()[0]
    banned_voters_cnt = conn.execute(
        "SELECT COUNT(*) FROM poll_banned_voters WHERE poll_id = ?", (poll_id,)
    ).fetchone()[0]
    ip_count = conn.execute(
        "SELECT COUNT(*) FROM poll_verifications WHERE poll_id = ?", (poll_id,)
    ).fetchone()[0]
    conn.close()

    status_txt = "🟢 ACTIVE" if is_active else "🔴 ENDED / DELETED"
    blind_txt = "ON" if blind_vote else "OFF"
    ch_display = f"@{channel_username}" if channel_username and not channel_username.startswith("-") else str(channel_id)

    text = (
        f"⚙️ <b>Mᴀɴᴀɢᴇ Pᴏʟʟ #{poll_id}</b>\n\n"
        f"📊 <b>{question}</b>\n"
        f"📢 Channel: <b>{ch_display}</b>\n"
        f"👤 Creator ID: <code>{creator_id}</code>\n"
        f"📌 Status: <b>{status_txt}</b>\n"
        f"🎭 Blind Vote: <b>{blind_txt}</b> • 📐 Cols: <b>{per_row or 2}</b>\n"
        f"✅ Active: <b>{active_votes}</b> • ❌ Cancelled: <b>{cancelled_votes}</b> • 🚫 Poll-Banned: <b>{banned_voters_cnt}</b>\n"
        f"🛡️ Stored IPs: <b>{ip_count}</b>"
    )
    kb = []
    if is_active:
        kb.append([color_btn("📢 Pᴜʙʟɪꜱʜ Wɪɴɴᴇʀ & Aᴜᴛᴏ-Dᴇʟᴇᴛᴇ", callback_data=f"poll:publish:{poll_id}", style="success")])
        kb.append([
            color_btn("🎭 Tᴏɢɢʟᴇ Bʟɪɴᴅ", callback_data=f"poll:blind:{poll_id}:{'1' if is_admin_view else '0'}", style="primary"),
            color_btn("📌 Pɪɴ / Uɴᴘɪɴ", callback_data=f"poll:pin:{poll_id}", style="primary"),
        ])
    elif message_id is None and len(get_tied_options(poll_id)) >= 2:
        kb.append([color_btn("🎯 Sᴜᴅᴅᴇɴ Dᴇᴀᴛʜ Tɪᴇ-Bʀᴇᴀᴋᴇʀ", callback_data=f"poll:tiebreaker:{poll_id}", style="success")])

    kb.append([
        color_btn("🚫 Bᴀɴ / Rᴇᴍᴏᴠᴇ Vᴏᴛᴇʀ", callback_data=f"poll:ban_voter_prompt:{poll_id}:{'1' if is_admin_view else '0'}", style="danger"),
        color_btn("➕ Aᴅᴅ / Uɴʙᴀɴ Vᴏᴛᴇʀ", callback_data=f"poll:add_voter_prompt:{poll_id}:{'1' if is_admin_view else '0'}", style="success"),
    ])
    kb.append([
        color_btn("➕ Aᴅᴅ Cᴀɴᴅɪᴅᴀᴛᴇ", callback_data=f"poll:add_opt_prompt:{poll_id}:{'1' if is_admin_view else '0'}", style="success"),
        color_btn("➖ Rᴇᴍᴏᴠᴇ Cᴀɴᴅɪᴅᴀᴛᴇ", callback_data=f"poll:del_opt_menu:{poll_id}:{'1' if is_admin_view else '0'}", style="danger"),
    ])

    if is_admin_view:
        kb.append([color_btn("👥 Vɪᴇᴡ Vᴏᴛᴇʀꜱ Lɪꜱᴛ", callback_data=f"admin:voters:{poll_id}:0", style="primary")])
    kb.append([color_btn("🗑️ Dᴇʟᴇᴛᴇ Pᴏʟʟ & Wɪᴘᴇ IPs", callback_data=f"poll:delete:{poll_id}", style="danger")])
    back_cb = "admin:polls:0" if is_admin_view else "user:my_polls:0"
    kb.append([
        color_btn("🔄 Rᴇꜰʀᴇꜱʜ", callback_data=f"poll:manage:{poll_id}:{'1' if is_admin_view else '0'}", style="primary"),
        color_btn("⬅️ Bᴀᴄᴋ", callback_data=back_cb, style="primary"),
    ])
    await message.edit_text(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


# =====================================================================
# CALLBACK QUERY HANDLER
# =====================================================================
async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles inline button clicks for voting, poll management, and admin panel."""
    query = update.callback_query
    user = query.from_user
    data = query.data

    if data == "noop":
        await query.answer()
        return

    if data == "user:check_fjoin":
        missing = await get_missing_force_join_channels(context.bot, user.id)
        if missing:
            await query.answer("⚠️ You still haven't joined all required channels!", show_alert=True)
        else:
            await query.answer("✅ Verified! You can now use the bot.", show_alert=True)
            try:
                await query.message.delete()
            except Exception:
                pass
        return

    # Always check global Ban/Unban and Force-Join on every callback action (except admin self-checks)
    if not data.startswith("admin:") and not await enforce_access_or_reply(update, context):
        return

    if data.startswith("verify_info:"):
        pid = int(data.split(":")[1])
        await query.answer(f"Verify URL: {BASE_URL}/verify?poll_id={pid}", show_alert=True)
        return

    if data.startswith("vote:"):
        _, poll_id_s, opt_idx_s = data.split(":")
        poll_id, opt_idx = int(poll_id_s), int(opt_idx_s)

        if is_user_banned(user.id):
            await query.answer("🚫 You are banned from using this bot!", show_alert=True)
            return

        conn = sqlite3.connect(DB_PATH)
        poll_banned = conn.execute(
            "SELECT 1 FROM poll_banned_voters WHERE poll_id = ? AND user_id = ?",
            (poll_id, user.id),
        ).fetchone()
        if poll_banned:
            conn.close()
            await query.answer("🚫 You have been removed/banned from this poll by the creator!", show_alert=True)
            return

        now = int(time.time())
        cd = conn.execute(
            "SELECT cooldown_until FROM leave_cooldowns WHERE poll_id = ? AND user_id = ?",
            (poll_id, user.id),
        ).fetchone()
        if cd and cd[0] > now:
            rem = cd[0] - now
            conn.close()
            await query.answer(f"🧊 Cool-down active! Try again in {rem // 60}m {rem % 60}s.", show_alert=True)
            return

        poll = conn.execute(
            "SELECT channel_id, is_active, allow_switch, shield_until FROM polls WHERE poll_id = ?",
            (poll_id,),
        ).fetchone()
        if not poll or poll[1] == 0:
            conn.close()
            await query.answer("🔒 This poll has ended!", show_alert=True)
            return

        channel_id, _, allow_switch, _ = poll

        try:
            member = await context.bot.get_chat_member(chat_id=channel_id, user_id=user.id)
            if member.status in ("left", "kicked"):
                conn.close()
                await query.answer("⚠️ Join the poll channel first before voting!", show_alert=True)
                return
        except Exception:
            conn.close()
            await query.answer("⚠️ Please make the bot an Admin in the channel!", show_alert=True)
            return

        ver = conn.execute(
            "SELECT ip_address FROM poll_verifications WHERE poll_id = ? AND user_id = ?",
            (poll_id, user.id),
        ).fetchone()
        if not ver:
            conn.close()
            await query.answer(
                "🛡️ Tap 'Verify IP to Vote' at the top of the poll first!",
                show_alert=True,
            )
            return

        ip_address = ver[0]
        existing_vote = conn.execute(
            "SELECT option_index, status, receipt_code FROM votes WHERE poll_id = ? AND user_id = ?",
            (poll_id, user.id),
        ).fetchone()

        if existing_vote and existing_vote[1] == "ACTIVE":
            if existing_vote[0] == opt_idx:
                conn.close()
                await query.answer("⚠️ You have already voted for this option!", show_alert=True)
                return
            if not allow_switch:
                conn.close()
                await query.answer("🔒 Vote switching is disabled for this poll!", show_alert=True)
                return
            receipt = existing_vote[2] or f"RCP-{random.randint(1000,9999)}-P{poll_id}"
            conn.execute(
                """
                UPDATE votes
                SET option_index = ?, ip_address = ?, status = 'ACTIVE', voted_at = ?
                WHERE poll_id = ? AND user_id = ?
                """,
                (opt_idx, ip_address, now, poll_id, user.id),
            )
            conn.execute(
                "UPDATE polls SET switch_count = COALESCE(switch_count, 0) + 1 WHERE poll_id = ?",
                (poll_id,),
            )
            conn.commit()
            conn.close()
            await query.answer(f"🔄 Vote switched! Receipt: {receipt}", show_alert=True)
            await update_live_poll_message(poll_id)
            return

        receipt = f"RCP-{random.randint(1000, 9999)}-P{poll_id}"
        conn.execute(
            """
            INSERT INTO votes (poll_id, user_id, option_index, ip_address, receipt_code, status, voted_at)
            VALUES (?, ?, ?, ?, ?, 'ACTIVE', ?)
            ON CONFLICT(poll_id, user_id) DO UPDATE SET
                option_index=excluded.option_index,
                ip_address=excluded.ip_address,
                receipt_code=excluded.receipt_code,
                status='ACTIVE',
                voted_at=excluded.voted_at
            """,
            (poll_id, user.id, opt_idx, ip_address, receipt, now),
        )
        conn.commit()
        conn.close()

        await query.answer(f"✅ Vote recorded! Receipt: {receipt}", show_alert=True)
        await update_live_poll_message(poll_id)
        return

    await query.answer()

    if data.startswith("user:my_polls:"):
        page = int(data.split(":")[2])
        offset = page * POLLS_PER_PAGE
        conn = sqlite3.connect(DB_PATH)
        total = conn.execute("SELECT COUNT(*) FROM polls WHERE creator_id = ?", (user.id,)).fetchone()[0]
        polls = conn.execute(
            "SELECT poll_id, question, is_active FROM polls WHERE creator_id = ? ORDER BY poll_id DESC LIMIT ? OFFSET ?",
            (user.id, POLLS_PER_PAGE, offset),
        ).fetchall()
        conn.close()

        if not polls:
            await query.message.reply_text("📭 You haven't created any polls yet.")
            return

        kb = []
        for pid, q, active in polls:
            badge = "🟢" if active else "🔴"
            kb.append([color_btn(f"{badge} #{pid} • {q[:28]}", callback_data=f"poll:manage:{pid}:0", style="primary")])

        nav = []
        if page > 0:
            nav.append(color_btn("⬅️ Prev", callback_data=f"user:my_polls:{page-1}", style="primary"))
        if offset + POLLS_PER_PAGE < total:
            nav.append(color_btn("Next ➡️", callback_data=f"user:my_polls:{page+1}", style="primary"))
        if nav:
            kb.append(nav)

        await query.message.edit_text(
            f"📊 <b>Yᴏᴜʀ Pᴏʟʟꜱ ({total}):</b>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb),
        )

    elif data.startswith("poll:manage:"):
        _, _, pid_s, is_adm = data.split(":")
        pid = int(pid_s)
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute("SELECT creator_id FROM polls WHERE poll_id = ?", (pid,)).fetchone()
        conn.close()
        if row and (row[0] == user.id or is_admin_user(user.id)):
            await show_poll_manage(query.message, pid, is_admin_view=(is_adm == "1" and is_admin_user(user.id)))

    elif data.startswith("poll:ban_voter_prompt:"):
        _, _, pid_s, is_adm = data.split(":")
        pid = int(pid_s)
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute("SELECT creator_id FROM polls WHERE poll_id = ?", (pid,)).fetchone()
        conn.close()
        if row and (row[0] == user.id or is_admin_user(user.id)):
            context.user_data["state"] = "poll_ban_voter"
            context.user_data["target_poll_id"] = pid
            context.user_data["target_is_admin_view"] = (is_adm == "1")
            await query.message.reply_text(
                f"🚫 Send the <b>Telegram User ID</b> to remove/ban from Poll #{pid}:",
                parse_mode="HTML",
            )

    elif data.startswith("poll:add_voter_prompt:"):
        _, _, pid_s, is_adm = data.split(":")
        pid = int(pid_s)
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute("SELECT creator_id FROM polls WHERE poll_id = ?", (pid,)).fetchone()
        conn.close()
        if row and (row[0] == user.id or is_admin_user(user.id)):
            context.user_data["state"] = "poll_add_voter"
            context.user_data["target_poll_id"] = pid
            context.user_data["target_is_admin_view"] = (is_adm == "1")
            await query.message.reply_text(
                f"➕ Send the <b>Telegram User ID</b> to allow/unban in Poll #{pid}:",
                parse_mode="HTML",
            )

    elif data.startswith("poll:add_opt_prompt:"):
        _, _, pid_s, is_adm = data.split(":")
        pid = int(pid_s)
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute("SELECT creator_id FROM polls WHERE poll_id = ?", (pid,)).fetchone()
        conn.close()
        if row and (row[0] == user.id or is_admin_user(user.id)):
            context.user_data["state"] = "poll_add_option"
            context.user_data["target_poll_id"] = pid
            context.user_data["target_is_admin_view"] = (is_adm == "1")
            await query.message.reply_text(
                f"➕ Send the new <b>Candidate / Option name</b> to add to Poll #{pid}:",
                parse_mode="HTML",
            )

    elif data.startswith("poll:del_opt_menu:"):
        _, _, pid_s, is_adm = data.split(":")
        pid = int(pid_s)
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute(
            "SELECT creator_id, options_json FROM polls WHERE poll_id = ?",
            (pid,),
        ).fetchone()
        conn.close()
        if not row or (row[0] != user.id and not is_admin_user(user.id)):
            return
        options = json.loads(row[1])
        if len(options) <= 2:
            await query.message.reply_text("⚠️ A poll must have at least 2 candidates/options.")
            return
        kb = [
            [color_btn(f"🗑️ {opt[:28]}", callback_data=f"poll:del_opt:{pid}:{i}:{is_adm}", style="danger")]
            for i, opt in enumerate(options)
        ]
        kb.append([color_btn("⬅️ Bᴀᴄᴋ", callback_data=f"poll:manage:{pid}:{is_adm}", style="primary")])
        await query.message.edit_text(
            f"➖ <b>Rᴇᴍᴏᴠᴇ Cᴀɴᴅɪᴅᴀᴛᴇ • Pᴏʟʟ #{pid}</b>\n\nSelect a candidate to remove:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb),
        )

    elif data.startswith("poll:del_opt:"):
        _, _, pid_s, opt_idx_s, is_adm = data.split(":")
        pid, opt_idx = int(pid_s), int(opt_idx_s)
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute(
            "SELECT creator_id, options_json, option_emojis_json FROM polls WHERE poll_id = ?",
            (pid,),
        ).fetchone()
        if not row or (row[0] != user.id and not is_admin_user(user.id)):
            conn.close()
            return
        options = json.loads(row[1])
        emojis = get_poll_option_emojis(len(options), row[2])
        if len(options) <= 2 or opt_idx < 0 or opt_idx >= len(options):
            conn.close()
            await query.message.reply_text("⚠️ Cannot remove candidate (minimum 2 required).")
            return

        removed_name = options.pop(opt_idx)
        emojis.pop(opt_idx)
        conn.execute("UPDATE votes SET status = 'CANCELLED' WHERE poll_id = ? AND option_index = ?", (pid, opt_idx))
        conn.execute(
            "UPDATE votes SET option_index = option_index - 1 WHERE poll_id = ? AND option_index > ?",
            (pid, opt_idx),
        )
        conn.execute(
            "UPDATE polls SET options_json = ?, option_emojis_json = ? WHERE poll_id = ?",
            (json.dumps(options), json.dumps(emojis), pid),
        )
        conn.commit()
        conn.close()
        await update_live_poll_message(pid)
        await query.message.reply_text(f"🗑️ Removed candidate <b>{removed_name}</b> from Poll #{pid}.", parse_mode="HTML")
        await show_poll_manage(query.message, pid, is_admin_view=(is_adm == "1" and is_admin_user(user.id)))

    elif data.startswith("poll:blind:"):
        _, _, pid_s, is_adm = data.split(":")
        pid = int(pid_s)
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute("SELECT creator_id, blind_vote FROM polls WHERE poll_id = ?", (pid,)).fetchone()
        if row and (row[0] == user.id or is_admin_user(user.id)):
            new_b = 0 if row[1] == 1 else 1
            conn.execute("UPDATE polls SET blind_vote = ? WHERE poll_id = ?", (new_b, pid))
            conn.commit()
        conn.close()
        await update_live_poll_message(pid)
        await show_poll_manage(query.message, pid, is_admin_view=(is_adm == "1" and is_admin_user(user.id)))

    elif data.startswith("poll:pin:"):
        pid = int(data.split(":")[2])
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute("SELECT creator_id, channel_id, message_id FROM polls WHERE poll_id = ?", (pid,)).fetchone()
        conn.close()
        if row and (row[0] == user.id or is_admin_user(user.id)) and row[2]:
            try:
                await context.bot.pin_chat_message(chat_id=row[1], message_id=row[2], disable_notification=True)
                await query.message.reply_text("📌 Poll pinned in channel!")
            except Exception as e:
                await query.message.reply_text(f"⚠️ Could not pin message: <code>{e}</code>", parse_mode="HTML")

    elif data.startswith("poll:publish:"):
        pid = int(data.split(":")[2])
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute(
            "SELECT creator_id, channel_id, message_id, is_active FROM polls WHERE poll_id = ?",
            (pid,),
        ).fetchone()
        if not row or (row[0] != user.id and not is_admin_user(user.id)):
            conn.close()
            return
        creator_id, channel_id, message_id, is_active = row
        if is_active == 0:
            conn.close()
            await query.message.reply_text("ℹ️ Result has already been published for this poll.")
            return

        conn.execute("UPDATE polls SET is_active = 0, message_id = NULL WHERE poll_id = ?", (pid,))
        conn.commit()
        conn.close()

        result_text = build_winner_only_result_text(pid)
        if result_text:
            try:
                await context.bot.send_message(chat_id=channel_id, text=result_text, parse_mode="HTML")
            except Exception as e:
                logger.warning(f"Failed to post result to channel {channel_id}: {e}")

        if message_id:
            try:
                await context.bot.delete_message(chat_id=channel_id, message_id=message_id)
            except Exception as e:
                logger.warning(f"Could not auto-delete poll {pid} message {message_id}: {e}")

        wipe_poll_ips(pid)
        await show_poll_manage(query.message, pid, is_admin_view=(is_admin_user(user.id) and creator_id != user.id))

    elif data.startswith("poll:tiebreaker:"):
        pid = int(data.split(":")[2])
        tied = get_tied_options(pid)
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute(
            "SELECT creator_id, channel_id, channel_username, question FROM polls WHERE poll_id = ?",
            (pid,),
        ).fetchone()
        conn.close()
        if not row or (row[0] != user.id and not is_admin_user(user.id)) or len(tied) < 2:
            return

        _, channel_id, channel_username, question = row
        tb_options = [name for _, name, _ in tied]
        tb_question = f"SUDDEN DEATH: {question}"

        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO polls (creator_id, channel_id, channel_username, question, description, options_json, option_emojis_json, buttons_per_row, is_active, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 2, 1, ?)
            """,
            (
                user.id,
                channel_id,
                channel_username,
                tb_question,
                f"Tie-breaker round for Poll #{pid}",
                json.dumps(tb_options),
                json.dumps(get_poll_option_emojis(len(tb_options), None)),
                int(time.time()),
            ),
        )
        new_pid = cur.lastrowid
        conn.commit()
        conn.close()

        msg_text, markup = build_poll_markup_and_text(new_pid)
        sent = await context.bot.send_message(chat_id=channel_id, text=msg_text, parse_mode="HTML", reply_markup=markup)
        conn = sqlite3.connect(DB_PATH)
        conn.execute("UPDATE polls SET message_id = ? WHERE poll_id = ?", (sent.message_id, new_pid))
        conn.commit()
        conn.close()
        await query.message.reply_text(f"🎯 Sudden Death Tie-Breaker Poll #{new_pid} posted!")

    elif data.startswith("poll:delete:"):
        pid = int(data.split(":")[2])
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute("SELECT creator_id, channel_id, message_id FROM polls WHERE poll_id = ?", (pid,)).fetchone()
        if not row or (row[0] != user.id and not is_admin_user(user.id)):
            conn.close()
            return
        creator_id, channel_id, message_id = row
        conn.close()

        if message_id:
            try:
                await context.bot.delete_message(chat_id=channel_id, message_id=message_id)
            except Exception as e:
                logger.warning(f"Could not delete poll {pid} message {message_id}: {e}")

        conn = sqlite3.connect(DB_PATH)
        conn.execute("UPDATE polls SET is_active = 0, message_id = NULL WHERE poll_id = ?", (pid,))
        conn.commit()
        conn.close()
        wipe_poll_ips(pid)

        back_cb = "admin:polls:0" if (is_admin_user(user.id) and creator_id != user.id) else "user:my_polls:0"
        await query.message.edit_text(
            f"🗑️ Poll #{pid} deleted and all IPs wiped.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[color_btn("⬅️ Bᴀᴄᴋ", callback_data=back_cb, style="primary")]]),
        )

    elif data.startswith("admin:") and is_admin_user(user.id):
        parts = data.split(":")
        action = parts[1]

        if action == "home":
            await show_admin_panel(query.message, is_edit=True)
        elif action == "admins":
            await show_admins_manager(query.message)
        elif action == "fjoin":
            await show_force_join_manager(query.message)
        elif action == "add_fjoin_prompt":
            context.user_data["state"] = "admin_add_fjoin"
            await query.message.reply_text(
                "📢 Send the channel <b>@username</b> or <b>Channel ID</b> to add as Force-Join.\n"
                "<i>(Make sure the bot is an Admin in that channel.)</i>",
                parse_mode="HTML",
            )
        elif action == "del_fjoin":
            ch_id = ":".join(parts[2:])
            remove_force_join_channel(ch_id)
            await show_force_join_manager(query.message)
        elif action == "ban_id_prompt":
            context.user_data["state"] = "admin_ban_id"
            await query.message.reply_text("🚫 Send the <b>Telegram User ID</b> to Ban globally:", parse_mode="HTML")
        elif action == "unban_id_prompt":
            context.user_data["state"] = "admin_unban_id"
            await query.message.reply_text("✅ Send the <b>Telegram User ID</b> to Unban globally:", parse_mode="HTML")
        elif action == "add_admin_prompt":
            context.user_data["state"] = "admin_add_admin"
            await query.message.reply_text(
                "➕ Send the <b>Telegram User ID</b> to promote as Admin:",
                parse_mode="HTML",
            )
        elif action == "del_admin_prompt":
            context.user_data["state"] = "admin_del_admin"
            await query.message.reply_text(
                "🗑️ Send the <b>Telegram User ID</b> of the dynamic Admin to remove:",
                parse_mode="HTML",
            )
        elif action == "del_admin":
            target_admin_id = int(parts[2])
            removed = remove_dynamic_admin(target_admin_id)
            if not removed:
                await query.message.reply_text("⚠️ Primary Super Admins cannot be removed here.")
            await show_admins_manager(query.message)
        elif action == "toggle_vpn":
            set_setting("vpn_block", "0" if get_setting("vpn_block", "1") == "1" else "1")
            await show_admin_panel(query.message, is_edit=True)
        elif action == "toggle_maint":
            set_setting("maintenance", "0" if get_setting("maintenance", "0") == "1" else "1")
            await show_admin_panel(query.message, is_edit=True)
        elif action == "broadcast":
            context.user_data["state"] = "admin_broadcast"
            await query.message.reply_text("📢 Send the broadcast message:")
        elif action == "polls":
            page = int(parts[2])
            offset = page * POLLS_PER_PAGE
            conn = sqlite3.connect(DB_PATH)
            total = conn.execute("SELECT COUNT(*) FROM polls").fetchone()[0]
            polls = conn.execute(
                "SELECT poll_id, question, is_active FROM polls ORDER BY poll_id DESC LIMIT ? OFFSET ?",
                (POLLS_PER_PAGE, offset),
            ).fetchall()
            conn.close()

            kb = [[color_btn(f"{'🟢' if active else '🔴'} #{pid} | {q[:24]}", callback_data=f"poll:manage:{pid}:1", style="primary")] for pid, q, active in polls]
            nav = []
            if page > 0:
                nav.append(color_btn("⬅️ Prev", callback_data=f"admin:polls:{page-1}", style="primary"))
            if offset + POLLS_PER_PAGE < total:
                nav.append(color_btn("Next ➡️", callback_data=f"admin:polls:{page+1}", style="primary"))
            if nav:
                kb.append(nav)
            kb.append([color_btn("🏠 Aᴅᴍɪɴ Hᴏᴍᴇ", callback_data="admin:home", style="primary")])
            await query.message.edit_text(f"📊 <b>Aʟʟ Pᴏʟʟꜱ ({total})</b> • Page {page+1}", parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

        elif action == "users":
            page = int(parts[2])
            offset = page * USERS_PER_PAGE
            conn = sqlite3.connect(DB_PATH)
            total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            users = conn.execute(
                "SELECT user_id, full_name, is_banned FROM users ORDER BY joined_at DESC LIMIT ? OFFSET ?",
                (USERS_PER_PAGE, offset),
            ).fetchall()
            conn.close()

            kb = []
            for uid, fname, banned in users:
                safe_name = (fname or f"User {uid}")[:16]
                kb.append([
                    color_btn(f"{'🚫' if banned else '👤'} {safe_name} ({uid})", callback_data="noop", style="primary"),
                    color_btn("Unban" if banned else "Ban", callback_data=f"admin:toggle_ban:{uid}:{page}", style="success" if banned else "danger"),
                ])
            nav = []
            if page > 0:
                nav.append(color_btn("⬅️ Prev", callback_data=f"admin:users:{page-1}", style="primary"))
            if offset + USERS_PER_PAGE < total:
                nav.append(color_btn("Next ➡️", callback_data=f"admin:users:{page+1}", style="primary"))
            if nav:
                kb.append(nav)
            kb.append([color_btn("🏠 Aᴅᴍɪɴ Hᴏᴍᴇ", callback_data="admin:home", style="primary")])
            await query.message.edit_text(f"👥 <b>Aʟʟ Uꜱᴇʀꜱ ({total})</b> • Page {page+1}", parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

        elif action == "toggle_ban":
            uid = int(parts[2])
            page = int(parts[3])
            conn = sqlite3.connect(DB_PATH)
            row = conn.execute("SELECT is_banned FROM users WHERE user_id = ?", (uid,)).fetchone()
            if row:
                new_val = 0 if row[0] == 1 else 1
                conn.execute("UPDATE users SET is_banned = ? WHERE user_id = ?", (new_val, uid))
                conn.commit()
            conn.close()
            query.data = f"admin:users:{page}"
            await callback_handler(update, context)

        elif action == "voters":
            pid = int(parts[2])
            page = int(parts[3])
            offset = page * VOTERS_PER_PAGE
            conn = sqlite3.connect(DB_PATH)
            total = conn.execute("SELECT COUNT(*) FROM votes WHERE poll_id = ?", (pid,)).fetchone()[0]
            rows = conn.execute(
                """
                SELECT v.user_id, u.full_name, u.username, v.status, v.option_index
                FROM votes v LEFT JOIN users u ON v.user_id = u.user_id
                WHERE v.poll_id = ?
                ORDER BY v.voted_at DESC LIMIT ? OFFSET ?
                """,
                (pid, VOTERS_PER_PAGE, offset),
            ).fetchall()
            conn.close()

            text = f"👥 <b>Vᴏᴛᴇʀꜱ • Pᴏʟʟ #{pid} ({total})</b> • Page {page+1}\n\n"
            if not rows:
                text += "<i>No votes yet.</i>"
            else:
                for uid, fname, uname, st, opt_i in rows:
                    rand_em = random.choice(VOTER_EMOJIS)
                    status_icon = "✅" if st == "ACTIVE" else "❌"
                    name = fname or f"User {uid}"
                    handle = f"@{uname}" if uname else f"ID:{uid}"
                    text += f"{status_icon} {rand_em} <b>{name}</b> ({handle}) — Opt #{opt_i+1}\n"

            kb = []
            nav = []
            if page > 0:
                nav.append(color_btn("⬅️ Prev", callback_data=f"admin:voters:{pid}:{page-1}", style="primary"))
            if offset + VOTERS_PER_PAGE < total:
                nav.append(color_btn("Next ➡️", callback_data=f"admin:voters:{pid}:{page+1}", style="primary"))
            if nav:
                kb.append(nav)
            kb.append([color_btn("⬅️ Bᴀᴄᴋ", callback_data=f"poll:manage:{pid}:1", style="primary")])
            await query.message.edit_text(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))


# =====================================================================
# TEXT & KEYBOARD HANDLER
# =====================================================================
async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles bottom keyboard buttons and multi-step poll creation / admin states."""
    user = update.effective_user
    register_user(user)
    lang = get_user_lang(user.id)
    text = update.message.text.strip()

    if not await enforce_access_or_reply(update, context):
        return

    if text in ("➕ Cʀᴇᴀᴛᴇ Nᴇᴡ Pᴏʟʟ", "➕ নতুন পোল তৈরি"):
        context.user_data["state"] = "await_channel"
        msg = (
            "📢 <b>ধাপ ১/৪:</b> চ্যানেলের <b>@username</b> বা <b>Channel ID</b> পাঠান।\n<i>(বট অবশ্যই চ্যানেলে অ্যাডমিন হতে হবে।)</i>"
            if lang == "bn"
            else "📢 <b>Step 1/4:</b> Send your channel's <b>@username</b> or <b>Channel ID</b>.\n<i>(Make sure the bot is an Admin in that channel.)</i>"
        )
        await update.message.reply_text(msg, parse_mode="HTML")
        return

    if text in ("📊 Mʏ Pᴏʟʟꜱ", "📊 আমার পোল"):
        context.user_data.pop("state", None)
        conn = sqlite3.connect(DB_PATH)
        total = conn.execute("SELECT COUNT(*) FROM polls WHERE creator_id = ?", (user.id,)).fetchone()[0]
        polls = conn.execute(
            "SELECT poll_id, question, is_active FROM polls WHERE creator_id = ? ORDER BY poll_id DESC LIMIT ?",
            (user.id, POLLS_PER_PAGE),
        ).fetchall()
        conn.close()
        if not polls:
            await update.message.reply_text("📭 আপনি এখনো কোনো পোল তৈরি করেননি।" if lang == "bn" else "📭 You haven't created any polls yet.")
            return
        kb = [[color_btn(f"{'🟢' if active else '🔴'} #{pid} • {q[:28]}", callback_data=f"poll:manage:{pid}:0", style="primary")] for pid, q, active in polls]
        if total > POLLS_PER_PAGE:
            kb.append([color_btn("Next ➡️", callback_data="user:my_polls:1", style="primary")])
        await update.message.reply_text(
            f"📊 <b>আপনার পোলসমূহ ({total}):</b>" if lang == "bn" else f"📊 <b>Yᴏᴜʀ Pᴏʟʟꜱ ({total}):</b>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb),
        )
        return

    if text in ("📈 Mʏ Sᴛᴀᴛꜱ", "📈 আমার পরিসংখ্যান"):
        context.user_data.pop("state", None)
        await show_user_stats(update.message, user.id, lang=lang)
        return

    if text == "🌐 EN / BN":
        context.user_data.pop("state", None)
        new_lang = "bn" if lang == "en" else "en"
        set_user_lang(user.id, new_lang)
        confirm = "🌐 ভাষা <b>বাংলা</b> করা হয়েছে।" if new_lang == "bn" else "🌐 Language switched to <b>English</b>."
        await update.message.reply_text(confirm, parse_mode="HTML", reply_markup=get_main_reply_keyboard(user.id))
        return

    if text in ("🛡️ IP Vᴇʀɪꜰʏ Gᴜɪᴅᴇ", "🛡️ আইপি ভেরিফাই গাইড"):
        context.user_data.pop("state", None)
        guide_txt = (
            f"🛡️ <b>আইপি ভেরিফিকেশন গাইড</b>\n\n"
            f"পোলের ওপরের <b>Verify IP to Vote</b> বাটনে চাপ দিন অথবা <code>/verify &lt;poll_id&gt;</code> ব্যবহার করুন।\n"
            f"ভেরিফাই হলে অটো চ্যানেলে নিয়ে যাবে।\n"
            f"ডেভেলপার: <b>{DEVELOPER_HANDLE}</b>"
            if lang == "bn"
            else f"🛡️ <b>IP Vᴇʀɪꜰɪᴄᴀᴛɪᴏɴ Gᴜɪᴅᴇ</b>\n\n"
            f"Tap <b>Verify IP to Vote</b> on the poll or use <code>/verify &lt;poll_id&gt;</code>.\n"
            f"Once verified, you will be redirected back to the channel.\n"
            f"Developer: <b>{DEVELOPER_HANDLE}</b>"
        )
        await update.message.reply_text(guide_txt, parse_mode="HTML")
        return

    if text in ("ℹ️ Hᴇʟᴘ & Rᴜʟᴇꜱ", "ℹ️ সাহায্য ও নিয়ম"):
        context.user_data.pop("state", None)
        help_msg = (
            f"ℹ️ <b>সাহায্য ও নিয়মাবলী</b>\n\n"
            f"১. বটকে চ্যানেলে <b>অ্যাডমিন</b> করুন।\n"
            f"২. পোল তৈরি করার সময় টাইটেল, ডেসক্রিপশন, অপশন ও প্রতি লাইনে কয়টি বাটন থাকবে তা দিন।\n"
            f"৩. রেজাল্ট পাবলিশ করলে পোল অটো ডিলিট হয়ে বিজয়ী ঘোষণা হবে।\n"
            f"৪. ডেভেলপার: <b>{DEVELOPER_HANDLE}</b>"
            if lang == "bn"
            else f"ℹ️ <b>Hᴇʟᴘ & Rᴜʟᴇꜱ</b>\n\n"
            f"1. Make the bot an <b>Admin</b> in your channel.\n"
            f"2. Provide the poll title, description, options, and buttons per row (1–4).\n"
            f"3. Publishing results auto-deletes the poll and posts the winner.\n"
            f"4. Developer: <b>{DEVELOPER_HANDLE}</b>"
        )
        await update.message.reply_text(help_msg, parse_mode="HTML")
        return

    if text in ("👑 Aᴅᴍɪɴ Pᴀɴᴇʟ", "👑 অ্যাডমিন প্যানেল") and is_admin_user(user.id):
        context.user_data.pop("state", None)
        await show_admin_panel(update.message, is_edit=False)
        return

    state = context.user_data.get("state")
    if not state:
        return

    if state == "await_channel":
        try:
            chat = await context.bot.get_chat(text)
            bot_member = await context.bot.get_chat_member(chat.id, context.bot.id)
            if bot_member.status not in ("administrator", "creator"):
                await update.message.reply_text("⚠️ Make the bot an <b>Admin</b> in that channel first!", parse_mode="HTML")
                return
            context.user_data["poll_channel_id"] = chat.id
            context.user_data["poll_channel_username"] = chat.username or str(chat.id)
            context.user_data["state"] = "await_title"
            await update.message.reply_text(
                "✅ Channel verified!\n\n<b>Step 2/4:</b> Enter the <b>Poll Title</b>:",
                parse_mode="HTML",
            )
        except Exception:
            await update.message.reply_text("❌ Channel not found or bot is not an admin. Send a valid @username or ID.")

    elif state == "await_title":
        context.user_data["poll_title"] = text
        context.user_data["state"] = "await_description"
        await update.message.reply_text(
            "<b>Step 3/4:</b> Enter the <b>Poll Description</b> (or send <code>-</code> to skip):",
            parse_mode="HTML",
        )

    elif state == "await_description":
        context.user_data["poll_description"] = "" if text == "-" else text
        context.user_data["state"] = "await_options"
        await update.message.reply_text(
            "<b>Step 4/4:</b> Send the poll options separated by commas (<code>,</code>), then optionally <code>| cols</code> (1–4).\n"
            "Example: <code>Option A, Option B, Option C, Option D | 2</code>",
            parse_mode="HTML",
        )

    elif state == "await_options":
        per_row = 2
        vote_target = 0
        raw_opts = text
        if "|" in text:
            parts = text.split("|")
            raw_opts = parts[0]
            if len(parts) >= 2 and parts[1].strip().isdigit():
                per_row = max(1, min(4, int(parts[1].strip())))
            if len(parts) >= 3 and parts[2].strip().isdigit():
                vote_target = max(0, int(parts[2].strip()))

        options = [o.strip() for o in raw_opts.split(",") if o.strip()]
        if len(options) < 2:
            await update.message.reply_text("⚠️ Please enter at least 2 options separated by commas.")
            return

        channel_id = context.user_data["poll_channel_id"]
        channel_username = context.user_data["poll_channel_username"]
        question = context.user_data["poll_title"]
        description = context.user_data.get("poll_description", "")
        opt_emojis = get_poll_option_emojis(len(options), None)

        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO polls (
                creator_id, channel_id, channel_username, question, description,
                options_json, option_emojis_json, buttons_per_row, vote_target, is_active, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                user.id,
                channel_id,
                channel_username,
                question,
                description,
                json.dumps(options),
                json.dumps(opt_emojis),
                per_row,
                vote_target,
                int(time.time()),
            ),
        )
        poll_id = cur.lastrowid
        conn.commit()
        conn.close()

        msg_text, markup = build_poll_markup_and_text(poll_id)
        try:
            sent = await context.bot.send_message(
                chat_id=channel_id,
                text=msg_text,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except Exception as e:
            await update.message.reply_text(f"❌ Failed to post poll to channel: <code>{e}</code>", parse_mode="HTML")
            context.user_data.clear()
            return

        conn = sqlite3.connect(DB_PATH)
        conn.execute("UPDATE polls SET message_id = ? WHERE poll_id = ?", (sent.message_id, poll_id))
        conn.commit()
        conn.close()

        context.user_data.clear()
        await update.message.reply_text(
            f"🎉 Poll #{poll_id} posted to your channel ({per_row} buttons per row)!"
            if lang == "en"
            else f"🎉 পোল #{poll_id} চ্যানেলে পোস্ট হয়েছে (প্রতি লাইনে {per_row}টি বাটন)!"
        )

    elif state == "poll_ban_voter":
        pid = context.user_data.get("target_poll_id")
        context.user_data.clear()
        if not text.isdigit() or not pid:
            await update.message.reply_text("⚠️ Please send a valid numeric Telegram User ID.")
            return
        target_uid = int(text)
        conn = sqlite3.connect(DB_PATH)
        poll_row = conn.execute("SELECT creator_id FROM polls WHERE poll_id = ?", (pid,)).fetchone()
        if not poll_row or (poll_row[0] != user.id and not is_admin_user(user.id)):
            conn.close()
            return
        conn.execute(
            "INSERT OR REPLACE INTO poll_banned_voters (poll_id, user_id, banned_at) VALUES (?, ?, ?)",
            (pid, target_uid, int(time.time())),
        )
        conn.execute(
            "UPDATE votes SET status = 'CANCELLED' WHERE poll_id = ? AND user_id = ?",
            (pid, target_uid),
        )
        conn.commit()
        conn.close()
        await update_live_poll_message(pid)
        await update.message.reply_text(
            f"🚫 User <code>{target_uid}</code> removed/banned from Poll #{pid} and their vote was cancelled.",
            parse_mode="HTML",
        )

    elif state == "poll_add_voter":
        pid = context.user_data.get("target_poll_id")
        context.user_data.clear()
        if not text.isdigit() or not pid:
            await update.message.reply_text("⚠️ Please send a valid numeric Telegram User ID.")
            return
        target_uid = int(text)
        conn = sqlite3.connect(DB_PATH)
        poll_row = conn.execute("SELECT creator_id FROM polls WHERE poll_id = ?", (pid,)).fetchone()
        if not poll_row or (poll_row[0] != user.id and not is_admin_user(user.id)):
            conn.close()
            return
        conn.execute("DELETE FROM poll_banned_voters WHERE poll_id = ? AND user_id = ?", (pid, target_uid))
        conn.execute("DELETE FROM leave_cooldowns WHERE poll_id = ? AND user_id = ?", (pid, target_uid))
        conn.commit()
        conn.close()
        await update.message.reply_text(
            f"➕ User <code>{target_uid}</code> is now allowed/unbanned in Poll #{pid}.",
            parse_mode="HTML",
        )

    elif state == "poll_add_option":
        pid = context.user_data.get("target_poll_id")
        context.user_data.clear()
        new_opt = text.strip()
        if not new_opt or not pid:
            await update.message.reply_text("⚠️ Please send a valid candidate name.")
            return
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute(
            "SELECT creator_id, options_json, option_emojis_json FROM polls WHERE poll_id = ?",
            (pid,),
        ).fetchone()
        if not row or (row[0] != user.id and not is_admin_user(user.id)):
            conn.close()
            return
        options = json.loads(row[1])
        emojis = get_poll_option_emojis(len(options), row[2])
        options.append(new_opt)
        emojis.append(random.choice(OPTION_EMOJIS))
        conn.execute(
            "UPDATE polls SET options_json = ?, option_emojis_json = ? WHERE poll_id = ?",
            (json.dumps(options), json.dumps(emojis), pid),
        )
        conn.commit()
        conn.close()
        await update_live_poll_message(pid)
        await update.message.reply_text(
            f"➕ Added candidate <b>{new_opt}</b> to Poll #{pid}!",
            parse_mode="HTML",
        )

    elif state == "admin_add_admin" and is_admin_user(user.id):
        context.user_data.clear()
        if not text.isdigit():
            await update.message.reply_text("⚠️ Please send a valid numeric Telegram User ID.")
            return
        new_admin_id = int(text)
        add_dynamic_admin(new_admin_id, user.id)
        await update.message.reply_text(
            f"👑 User <code>{new_admin_id}</code> has been added as an Admin!",
            parse_mode="HTML",
        )

    elif state == "admin_del_admin" and is_admin_user(user.id):
        context.user_data.clear()
        if not text.isdigit():
            await update.message.reply_text("⚠️ Please send a valid numeric Telegram User ID.")
            return
        target_admin_id = int(text)
        if is_super_admin(target_admin_id):
            await update.message.reply_text("⚠️ Primary Super Admins cannot be removed.")
            return
        if remove_dynamic_admin(target_admin_id):
            await update.message.reply_text(
                f"🗑️ Admin <code>{target_admin_id}</code> has been removed successfully!",
                parse_mode="HTML",
            )
        else:
            await update.message.reply_text(
                f"⚠️ User <code>{target_admin_id}</code> is not in the dynamic Admin list.",
                parse_mode="HTML",
            )

    elif state == "admin_add_fjoin" and is_admin_user(user.id):
        context.user_data.clear()
        try:
            chat = await context.bot.get_chat(text)
            bot_member = await context.bot.get_chat_member(chat.id, context.bot.id)
            if bot_member.status not in ("administrator", "creator"):
                await update.message.reply_text("⚠️ Make the bot an <b>Admin</b> in that channel first!", parse_mode="HTML")
                return
            add_force_join_channel(str(chat.id), chat.username or "", chat.title or str(chat.id), user.id)
            await update.message.reply_text(
                f"✅ Added Force-Join channel: <b>{chat.title or chat.id}</b>",
                parse_mode="HTML",
            )
        except Exception as e:
            await update.message.reply_text(f"❌ Could not add channel: <code>{e}</code>", parse_mode="HTML")

    elif state == "admin_ban_id" and is_admin_user(user.id):
        context.user_data.clear()
        if not text.isdigit():
            await update.message.reply_text("⚠️ Please send a valid numeric Telegram User ID.")
            return
        target_uid = int(text)
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            "INSERT INTO users (user_id, is_banned, joined_at) VALUES (?, 1, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET is_banned = 1",
            (target_uid, int(time.time())),
        )
        conn.commit()
        conn.close()
        await update.message.reply_text(f"🚫 User <code>{target_uid}</code> has been globally banned.", parse_mode="HTML")

    elif state == "admin_unban_id" and is_admin_user(user.id):
        context.user_data.clear()
        if not text.isdigit():
            await update.message.reply_text("⚠️ Please send a valid numeric Telegram User ID.")
            return
        target_uid = int(text)
        conn = sqlite3.connect(DB_PATH)
        conn.execute("UPDATE users SET is_banned = 0 WHERE user_id = ?", (target_uid,))
        conn.commit()
        conn.close()
        await update.message.reply_text(f"✅ User <code>{target_uid}</code> has been globally unbanned.", parse_mode="HTML")

    elif state == "admin_broadcast" and is_admin_user(user.id):
        context.user_data.clear()
        conn = sqlite3.connect(DB_PATH)
        users = conn.execute("SELECT user_id FROM users").fetchall()
        conn.close()
        sent_cnt = 0
        for (uid,) in users:
            try:
                await context.bot.send_message(chat_id=uid, text=text)
                sent_cnt += 1
            except Exception:
                pass
        await update.message.reply_text(f"📢 Broadcast sent to <b>{sent_cnt}</b> users.", parse_mode="HTML")


# =====================================================================
# AUTO VOTE CANCEL ON CHANNEL LEAVE
# =====================================================================
async def track_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Automatically cancels a voter's active vote and sets a cool-down if they leave the channel."""
    result = update.chat_member
    if not result:
        return

    new_status = result.new_chat_member.status
    old_status = result.old_chat_member.status
    user_id = result.new_chat_member.user.id
    channel_id = result.chat.id

    if old_status in ("member", "administrator", "creator") and new_status in ("left", "kicked"):
        now = int(time.time())
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute(
            """
            SELECT v.poll_id FROM votes v
            JOIN polls p ON v.poll_id = p.poll_id
            WHERE p.channel_id = ? AND v.user_id = ? AND v.status = 'ACTIVE' AND p.is_active = 1
            """,
            (channel_id, user_id),
        ).fetchall()

        if rows:
            for (poll_id,) in rows:
                conn.execute(
                    "UPDATE votes SET status = 'CANCELLED' WHERE poll_id = ? AND user_id = ?",
                    (poll_id, user_id),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO leave_cooldowns (poll_id, user_id, cooldown_until) VALUES (?, ?, ?)",
                    (poll_id, user_id, now + COOLDOWN_SECONDS),
                )
            conn.commit()
            conn.close()

            for (poll_id,) in rows:
                await update_live_poll_message(poll_id)
                logger.info(f"Auto-cancelled vote for user {user_id} in poll {poll_id}")

            try:
                await context.bot.send_message(
                    chat_id=user_id,
                    text="⚠️ Your vote was <b>automatically cancelled</b> because you left the poll channel (15m cool-down applied).",
                    parse_mode="HTML",
                )
            except Exception:
                pass
        else:
            conn.close()


async def post_init(application: Application):
    """Fetches bot username on startup for deep-link verification buttons."""
    global bot_username
    me = await application.bot.get_me()
    bot_username = me.username or ""


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    """Logs unhandled bot exceptions cleanly."""
    logger.error("Exception while handling Telegram update:", exc_info=context.error)


# =====================================================================
# MAIN RUNNER
# =====================================================================
def run_flask_server():
    """Runs Flask on port 8000 in a background daemon thread."""
    log = logging.getLogger("werkzeug")
    log.setLevel(logging.ERROR)
    logger.info(f"Flask IP Verification Server running on port {WEB_PORT}")
    flask_app.run(host="0.0.0.0", port=WEB_PORT, debug=False, use_reloader=False)


def main():
    """Initializes database, starts Flask background server, and runs Telegram polling."""
    global tg_app
    init_db()

    threading.Thread(target=run_flask_server, daemon=True).start()

    tg_app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    tg_app.add_handler(CommandHandler("start", start_cmd))
    tg_app.add_handler(CommandHandler("admin", admin_cmd))
    tg_app.add_handler(CommandHandler("verify", verify_cmd))
    tg_app.add_handler(CallbackQueryHandler(callback_handler))
    tg_app.add_handler(ChatMemberHandler(track_chat_member, ChatMemberHandler.CHAT_MEMBER))
    tg_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))
    tg_app.add_error_handler(error_handler)

    logger.info("Telegram IP Poll Bot started...")
    tg_app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
