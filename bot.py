import csv
import io
import os
import random
import re
import sqlite3
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import telebot
from telebot import apihelper, types

# ============================================================================
# CONFIGURATION
# ============================================================================

BOT_TOKEN = os.environ.get("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")

TARGET_CHAT_ID = "-1001777924360"
GROUP_NAME = "MONEY DUST 515 (MD515)"
GROUP_HANDLE = "@moneyydust"
PFP_BOT_HANDLE = "@MD515_PFPbot"
EVENT_TITLE = "🎄 MD515 XMAS EVENT: Top Inviter Category 🎄"

# Super Admins (Strict UID access)
SUPER_ADMINS = {5650622895, 8652264136}

# Invite & Duck Race Constants
MIN_TOP_INVITER_QUALIFICATION = 26
GRAND_PRIZE = "₱500"
DUCK_ENTRY_STEP = 5  # 5 valid member adds = 1 Duck Entry


# Event Dates (Asia/Manila)
TIMEZONE = ZoneInfo("Asia/Manila")
EVENT_START_DT = datetime(2026, 12, 6, 0, 0, 0, tzinfo=TIMEZONE)
EVENT_END_DT = datetime(2026, 12, 25, 18, 0, 0, tzinfo=TIMEZONE)

# Persistent Volume Path on Railway
DB_PATH = "/data/md515_event.db" if os.path.isdir("/data") else "md515_event.db"
CLOSING_BANNER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "closing_banner.jpg")

if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
    raise ValueError("BOT_TOKEN is missing! Set it in Railway Variables.")

bot = telebot.TeleBot(BOT_TOKEN, parse_mode=None)
BOT_INFO = bot.get_me()
BOT_USERNAME = BOT_INFO.username

db_lock = threading.RLock()
conn = sqlite3.connect(DB_PATH, check_same_thread=False)
conn.row_factory = sqlite3.Row


# Winner Categories & Prize Tiers (LOWEST -> HIGHEST)
WINNER_CATEGORIES = {
    "md_frame": {
        "title": "MD FRAME (Xmas Profile Challenge)",
        "short": "MD Frame",
        "prizes": [50, 50, 50, 100, 250, 500],
        "pool": 1000,
        "aliases": ["md frame", "mdframe", "frame", "xmas profile", "xmas profile challenge", "profile challenge", "profile"],
    },
    "xmas_carol": {
        "title": "XMAS CAROL",
        "short": "Xmas Carol",
        "prizes": [200, 300, 500],
        "pool": 1000,
        "aliases": ["xmas carol", "carol", "xmascarol"],
    },
    "duck_race": {
        "title": "DUCK RACE",
        "short": "Duck Race",
        "prizes": [50, 50, 50, 50, 100, 100, 100],
        "pool": 500,
        "aliases": ["duck race", "duckrace", "duck", "ducks"],
    },
    "top_invite": {
        "title": "TOP INVITER",
        "short": "Top Inviter",
        "prizes": [500],
        "pool": 500,
        "aliases": ["top invite", "top inviter", "topinvite", "topinviter", "invite"],
    },
    "most_active": {
        "title": "MOST ACTIVE MEMBERS (SURPRISE CATEGORY)",
        "short": "Most Active",
        "prizes": [150, 150],
        "pool": 300,
        "aliases": ["most active", "mostactive", "active", "active members", "surprise", "most active members"],
    },
}

WINNER_CATEGORY_ORDER = ["md_frame", "xmas_carol", "duck_race", "top_invite", "most_active"]

DEFAULT_WINNERS_SEED = {
    "xmas_carol": ["@Caity120", "@jeromezzzs", "@Medsbalanquit"],
    "top_invite": ["@bluueenasaging"],
    "most_active": ["@ekaaay20", "@xxgdxxb011"],
}

# ============================================================================
# DATABASE INITIALIZATION & ZERO-LOSS MIGRATION
# ============================================================================

def init_db():
    with db_lock:
        cur = conn.cursor()

        # Core Invite Tables
        cur.execute("""
            CREATE TABLE IF NOT EXISTS events (
                chat_id TEXT PRIMARY KEY,
                is_active INTEGER NOT NULL DEFAULT 1,
                finalized_at TEXT DEFAULT ''
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS user_links (
                chat_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                username TEXT NOT NULL,
                display_name TEXT DEFAULT '',
                invite_link TEXT NOT NULL,
                is_disqualified INTEGER NOT NULL DEFAULT 0,
                disqualify_reason TEXT DEFAULT '',
                bonus_invites INTEGER NOT NULL DEFAULT 0,
                alerted_5 INTEGER NOT NULL DEFAULT 0,
                alerted_26 INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS referrals (
                chat_id TEXT NOT NULL,
                invitee_id TEXT NOT NULL,
                invitee_name TEXT NOT NULL,
                inviter_id TEXT NOT NULL,
                status TEXT NOT NULL,
                joined_at INTEGER NOT NULL,
                PRIMARY KEY (chat_id, invitee_id)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS pending_adjustments (
                chat_id TEXT NOT NULL,
                username_lower TEXT NOT NULL,
                display_username TEXT NOT NULL,
                bonus_invites INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (chat_id, username_lower)
            )
        """)

        # Safe column migration for existing user_links table
        cur.execute("PRAGMA table_info(user_links)")
        existing_cols = {row["name"] for row in cur.fetchall()}
        migrations = [
            ("display_name", "TEXT DEFAULT ''"),
            ("bonus_invites", "INTEGER NOT NULL DEFAULT 0"),
            ("alerted_5", "INTEGER NOT NULL DEFAULT 0"),
            ("alerted_26", "INTEGER NOT NULL DEFAULT 0"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                cur.execute(f"ALTER TABLE user_links ADD COLUMN {col_name} {col_def}")

        cur.execute("""
            UPDATE user_links
            SET display_name = username
            WHERE display_name IS NULL OR display_name = ''
        """)

        # User Directory & Regular Admins
        cur.execute("""
            CREATE TABLE IF NOT EXISTS user_directory (
                user_id TEXT PRIMARY KEY,
                username TEXT DEFAULT '',
                display_name TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS bot_admins (
                user_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                added_by TEXT NOT NULL,
                added_at INTEGER NOT NULL
            )
        """)

        # Points, Check-In & Promo Codes

        # Event Winners & GCash Payout Tracking (old points/raffle/redeem tables left untouched for zero-loss safety)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS event_winners (
                category TEXT NOT NULL,
                rank_order INTEGER NOT NULL,
                prize_amount INTEGER NOT NULL,
                username TEXT DEFAULT '',
                username_lower TEXT DEFAULT '',
                updated_by TEXT DEFAULT '',
                updated_at INTEGER NOT NULL DEFAULT 0,
                is_paid INTEGER NOT NULL DEFAULT 0,
                paid_by TEXT DEFAULT '',
                paid_at INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (category, rank_order)
            )
        """)
        # Zero-loss migration for existing event_winners tables
        cur.execute("PRAGMA table_info(event_winners)")
        ew_cols = {row["name"] for row in cur.fetchall()}
        for col_name, col_def in [
            ("is_paid", "INTEGER NOT NULL DEFAULT 0"),
            ("paid_by", "TEXT DEFAULT ''"),
            ("paid_at", "INTEGER NOT NULL DEFAULT 0"),
        ]:
            if col_name not in ew_cols:
                cur.execute(f"ALTER TABLE event_winners ADD COLUMN {col_name} {col_def}")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS winner_payouts (
                username_lower TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                user_id TEXT DEFAULT '',
                wallet_type TEXT NOT NULL DEFAULT 'GCash/Maya',
                gcash_name TEXT NOT NULL,
                gcash_number TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)
        # Zero-loss migration for existing winner_payouts tables
        cur.execute("PRAGMA table_info(winner_payouts)")
        wp_cols = {row["name"] for row in cur.fetchall()}
        if "wallet_type" not in wp_cols:
            cur.execute("ALTER TABLE winner_payouts ADD COLUMN wallet_type TEXT NOT NULL DEFAULT 'GCash/Maya'")

        # Seed category slots once without overwriting existing entries
        now_ts = int(time.time())
        for cat_key in WINNER_CATEGORY_ORDER:
            meta = WINNER_CATEGORIES[cat_key]
            cur.execute("SELECT COUNT(*) AS cnt FROM event_winners WHERE category = ?", (cat_key,))
            if cur.fetchone()["cnt"] == 0:
                seeded = DEFAULT_WINNERS_SEED.get(cat_key, [])
                for idx, prize in enumerate(meta["prizes"]):
                    uname = seeded[idx] if idx < len(seeded) else ""
                    uname_lower = uname.lstrip("@").lower() if uname else ""
                    cur.execute("""
                        INSERT INTO event_winners (category, rank_order, prize_amount, username, username_lower, updated_by, updated_at)
                        VALUES (?, ?, ?, ?, ?, 'seed', ?)
                    """, (cat_key, idx + 1, prize, uname, uname_lower, now_ts))


        # Ensure event row exists
        cur.execute("SELECT chat_id FROM events WHERE chat_id = ?", (TARGET_CHAT_ID,))
        if cur.fetchone() is None:
            is_live = 1 if datetime.now(TIMEZONE) < EVENT_END_DT else 0
            cur.execute(
                "INSERT INTO events (chat_id, is_active, finalized_at) VALUES (?, ?, '')",
                (TARGET_CHAT_ID, is_live),
            )

        conn.commit()


# ============================================================================
# USER DIRECTORY & ROLE HELPERS
# ============================================================================

def format_full_name(user) -> str:
    parts = [getattr(user, "first_name", None), getattr(user, "last_name", None)]
    name = " ".join(p for p in parts if p).strip()
    return name or f"User {user.id}"


def format_user_label(user) -> str:
    """Returns 'Display Name (@username)' if username exists, else 'Display Name'."""
    full_name = format_full_name(user)
    if getattr(user, "username", None):
        return f"{full_name} (@{user.username})"
    return full_name


def format_short_handle(user) -> str:
    return f"@{user.username}" if getattr(user, "username", None) else format_full_name(user)


def record_user_profile(user):
    if not user or getattr(user, "is_bot", False):
        return
    uid = str(user.id)
    uname = f"@{user.username}" if getattr(user, "username", None) else ""
    dname = format_user_label(user)
    now_ts = int(time.time())
    claimed_pending = False

    with db_lock:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO user_directory (user_id, username, display_name, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                display_name = excluded.display_name,
                updated_at = excluded.updated_at
        """, (uid, uname, dname, now_ts))
        cur.execute("""
            UPDATE user_links
            SET display_name = ?, username = COALESCE(NULLIF(?, ''), username)
            WHERE chat_id = ? AND user_id = ?
        """, (dname, uname, TARGET_CHAT_ID, uid))

        # Auto-claim any pending @username invite adjustment
        if uname:
            uname_lower = uname.lower()
            cur.execute(
                "SELECT bonus_invites FROM pending_adjustments WHERE chat_id = ? AND username_lower = ?",
                (TARGET_CHAT_ID, uname_lower),
            )
            prow = cur.fetchone()
            if prow:
                pending_bonus = int(prow["bonus_invites"] or 0)
                cur.execute(
                    "SELECT 1 FROM user_links WHERE chat_id = ? AND user_id = ?",
                    (TARGET_CHAT_ID, uid),
                )
                if cur.fetchone():
                    cur.execute(
                        "UPDATE user_links SET bonus_invites = bonus_invites + ? WHERE chat_id = ? AND user_id = ?",
                        (pending_bonus, TARGET_CHAT_ID, uid),
                    )
                else:
                    cur.execute("""
                        INSERT INTO user_links (chat_id, user_id, username, display_name, invite_link, is_disqualified, disqualify_reason, bonus_invites)
                        VALUES (?, ?, ?, ?, '', 0, '', ?)
                    """, (TARGET_CHAT_ID, uid, uname, dname, pending_bonus))
                cur.execute(
                    "DELETE FROM pending_adjustments WHERE chat_id = ? AND username_lower = ?",
                    (TARGET_CHAT_ID, uname_lower),
                )
                claimed_pending = True

        conn.commit()

    if claimed_pending:
        check_and_send_milestone_alerts(uid)


def is_super_admin(user_id: int) -> bool:
    return int(user_id) in SUPER_ADMINS


def is_regular_or_super_admin(user_id: int) -> bool:
    uid = int(user_id)
    if uid in SUPER_ADMINS or uid == 1087968824:
        return True
    with db_lock:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM bot_admins WHERE user_id = ?", (str(uid),))
        if cur.fetchone():
            return True
    try:
        member = bot.get_chat_member(TARGET_CHAT_ID, uid)
        return member.status in ("administrator", "creator")
    except Exception:
        return False


def notify_super_admins(text: str):
    for sa_id in SUPER_ADMINS:
        try:
            bot.send_message(sa_id, text)
        except Exception as err:
            print(f"Could not DM Super Admin {sa_id}: {err}")


def is_status_member(member_obj) -> bool:
    if not member_obj:
        return False
    if member_obj.status in ("member", "administrator", "creator"):
        return True
    if member_obj.status == "restricted" and getattr(member_obj, "is_member", False):
        return True
    return False


def check_still_in_group(user_id: str) -> bool:
    try:
        member = bot.get_chat_member(TARGET_CHAT_ID, int(user_id))
        return is_status_member(member)
    except Exception:
        return False


# ============================================================================
# INVITE, POINTS & STANDINGS HELPERS
# ============================================================================

def get_event_state():
    with db_lock:
        cur = conn.cursor()
        cur.execute("SELECT is_active, finalized_at FROM events WHERE chat_id = ?", (TARGET_CHAT_ID,))
        row = cur.fetchone()
        if not row:
            return {"is_active": False, "finalized_at": ""}
        return {"is_active": bool(row["is_active"]), "finalized_at": row["finalized_at"] or ""}


def get_user_link(user_id: str):
    with db_lock:
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM user_links WHERE chat_id = ? AND user_id = ?",
            (TARGET_CHAT_ID, str(user_id)),
        )
        return cur.fetchone()


def upsert_user_link(user_id: str, username: str, display_name: str, invite_link: str, is_disqualified: int = 0, reason: str = ""):
    with db_lock:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO user_links (chat_id, user_id, username, display_name, invite_link, is_disqualified, disqualify_reason)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                username = excluded.username,
                display_name = excluded.display_name,
                invite_link = excluded.invite_link,
                is_disqualified = excluded.is_disqualified,
                disqualify_reason = excluded.disqualify_reason
        """, (TARGET_CHAT_ID, str(user_id), username, display_name, invite_link, int(is_disqualified), reason))
        conn.commit()


def get_referral_counts(inviter_id: str):
    counts = {"active": 0, "left": 0, "disqualified": 0, "bonus": 0, "total_valid": 0}
    with db_lock:
        cur = conn.cursor()
        cur.execute("""
            SELECT status, COUNT(*) AS cnt
            FROM referrals
            WHERE chat_id = ? AND inviter_id = ?
            GROUP BY status
        """, (TARGET_CHAT_ID, str(inviter_id)))
        for row in cur.fetchall():
            st = row["status"]
            if st in counts:
                counts[st] = row["cnt"]
        cur.execute(
            "SELECT bonus_invites FROM user_links WHERE chat_id = ? AND user_id = ?",
            (TARGET_CHAT_ID, str(inviter_id)),
        )
        link_row = cur.fetchone()
        if link_row:
            counts["bonus"] = int(link_row["bonus_invites"] or 0)
    counts["total_valid"] = max(0, counts["active"] + counts["bonus"])
    return counts


def compute_standings():
    with db_lock:
        cur = conn.cursor()
        cur.execute("""
            SELECT
                u.user_id,
                u.username,
                COALESCE(NULLIF(u.display_name, ''), u.username) AS full_label,
                u.bonus_invites,
                COUNT(r.invitee_id) AS active_count,
                (COUNT(r.invitee_id) + u.bonus_invites) AS valid_count,
                COALESCE(MIN(r.joined_at), 9999999999) AS first_join_at
            FROM user_links u
            LEFT JOIN referrals r
                ON u.chat_id = r.chat_id
               AND u.user_id = r.inviter_id
               AND r.status = 'active'
            WHERE u.chat_id = ?
              AND u.is_disqualified = 0
            GROUP BY u.user_id, u.username, u.display_name, u.bonus_invites
            HAVING valid_count > 0
        """, (TARGET_CHAT_ID,))
        results = [dict(row) for row in cur.fetchall()]

        cur.execute("""
            SELECT username_lower, display_username, bonus_invites, updated_at
            FROM pending_adjustments
            WHERE chat_id = ? AND bonus_invites > 0
        """, (TARGET_CHAT_ID,))
        for prow in cur.fetchall():
            results.append({
                "user_id": f"pending:{prow['username_lower']}",
                "username": prow["display_username"],
                "full_label": prow["display_username"],
                "bonus_invites": int(prow["bonus_invites"]),
                "active_count": 0,
                "valid_count": int(prow["bonus_invites"]),
                "first_join_at": int(prow["updated_at"]),
            })

    results.sort(key=lambda r: (-int(r["valid_count"]), int(r["first_join_at"])))
    return results


def format_duration(seconds_left: float) -> str:
    total_mins = max(1, int(seconds_left // 60))
    days = total_mins // 1440
    hours = (total_mins % 1440) // 60
    mins = total_mins % 60
    if days > 0:
        return f"{days}d {hours}h {mins}m"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{mins}m"


def format_countdown(now_dt: datetime) -> str:
    if now_dt < EVENT_START_DT:
        diff = (EVENT_START_DT - now_dt).total_seconds()
        return f"Starts Dec 6, 12:00 AM PHT ({format_duration(diff)})"
    if now_dt < EVENT_END_DT:
        diff = (EVENT_END_DT - now_dt).total_seconds()
        return f"Ends Dec 25, 6:00 PM PHT ({format_duration(diff)} left)"
    return "Ended Dec 25, 2026 at 6:00 PM PHT"


def build_leaderboard_text(is_final: bool) -> str:
    standings = compute_standings()[:15]
    now_dt = datetime.now(TIMEZONE)

    if is_final:
        header = (
            f"🏆 FINAL VERIFIED LEADERBOARD 🏆\n"
            f"{EVENT_TITLE}\n"
            f"🗓 Ended: Dec 25, 2026 • 6:00 PM PHT"
        )
    else:
        header = (
            f"📊 TOP INVITER LEADERBOARD\n"
            f"{EVENT_TITLE}\n"
            f"⏳ {format_countdown(now_dt)}"
        )

    if not standings:
        return (
            f"{header}\n\n"
            f"No verified invites yet. Send /invitelink to get your personal link in DM or /mechanics for rules!"
        )

    medals = ["🥇", "🥈", "🥉"]
    lines = [header, ""]

    for idx, row in enumerate(standings):
        prefix = medals[idx] if idx < 3 else f"{idx + 1}."
        valid = row["valid_count"]
        qual_badge = " ✅" if valid >= MIN_TOP_INVITER_QUALIFICATION else ""
        ducks = valid // DUCK_ENTRY_STEP
        duck_badge = f" • 🦆 {ducks}" if ducks > 0 else ""
        lines.append(f"{prefix} {row['full_label']} — {valid} valid invite(s){qual_badge}{duck_badge}")

    lines.append(
        f"\n✅ = Qualified for {GRAND_PRIZE} Grand Prize (Min. {MIN_TOP_INVITER_QUALIFICATION}) | "
        f"🦆 = Duck Entries ({DUCK_ENTRY_STEP} adds = 1 duck)"
    )
    if not is_final:
        lines.append("⚠️ Invites only count if retained in MD515 until Dec 25, 6:00 PM PHT. Type /mechanics for details.")

    return "\n".join(lines)


def check_and_send_milestone_alerts(inviter_id: str):
    counts = get_referral_counts(inviter_id)
    valid = counts["total_valid"]
    link_row = get_user_link(inviter_id)
    if not link_row or link_row["is_disqualified"]:
        return

    alerted_5 = int(link_row["alerted_5"] or 0)
    alerted_26 = int(link_row["alerted_26"] or 0)
    display_name = link_row["display_name"] or link_row["username"]

    if valid >= DUCK_ENTRY_STEP and not alerted_5:
        with db_lock:
            cur = conn.cursor()
            cur.execute(
                "UPDATE user_links SET alerted_5 = 1 WHERE chat_id = ? AND user_id = ?",
                (TARGET_CHAT_ID, inviter_id),
            )
            conn.commit()
        try:
            bot.send_message(
                int(inviter_id),
                f"🦆 MILESTONE UNLOCKED, {display_name}!\n\n"
                f"You just reached {valid} valid invites in {GROUP_NAME} and unlocked your 1st Duck Race entry!\n"
                f"• Every {DUCK_ENTRY_STEP} valid invites = 1 Duck Entry.\n"
                f"• Keep inviting to reach {MIN_TOP_INVITER_QUALIFICATION} valid invites and qualify for the {GRAND_PRIZE} Grand Prize!\n\n"
                f"Check /mystats anytime to track your progress.",
            )
        except Exception:
            pass

    if valid >= MIN_TOP_INVITER_QUALIFICATION and not alerted_26:
        with db_lock:
            cur = conn.cursor()
            cur.execute(
                "UPDATE user_links SET alerted_26 = 1 WHERE chat_id = ? AND user_id = ?",
                (TARGET_CHAT_ID, inviter_id),
            )
            conn.commit()
        try:
            bot.send_message(
                int(inviter_id),
                f"🏆 GRAND PRIZE QUALIFIED, {display_name}!\n\n"
                f"Congratulations! You have reached {valid} valid invites and officially qualified for the {GRAND_PRIZE} Top Inviter Grand Prize!\n"
                f"• Reminder: Keep your invited members active in {GROUP_NAME} until Dec 25, 2026 at 6:00 PM PHT.\n"
                f"• Check /leaderboard anytime to see your rank!",
            )
        except Exception:
            pass


# ============================================================================
# PERSONAL LINK & FINAL AUDIT
# ============================================================================

def get_or_create_personal_link(user):
    record_user_profile(user)
    now_dt = datetime.now(TIMEZONE)
    if now_dt >= EVENT_END_DT:
        return None, f"🏁 {EVENT_TITLE} ended on Dec 25, 2026 at 6:00 PM PHT."

    ev = get_event_state()
    if not ev["is_active"]:
        return None, "The invite event is not active right now. Type /mechanics or /help for details."

    user_id = str(user.id)
    existing = get_user_link(user_id)

    if existing and existing["is_disqualified"]:
        reason = f" Reason: {existing['disqualify_reason']}" if existing["disqualify_reason"] else ""
        return None, f"🚫 You have been disqualified from this invite event.{reason}"

    short_handle = format_short_handle(user)
    full_label = format_user_label(user)

    if existing and existing["invite_link"]:
        return existing["invite_link"], None

    try:
        created = bot.create_chat_invite_link(
            chat_id=TARGET_CHAT_ID,
            name=f"MD515_{user_id}"[:32],
            expire_date=int(EVENT_END_DT.timestamp()),
        )
        link = created.invite_link
        upsert_user_link(user_id, short_handle, full_label, link, 0, "")
        return link, None
    except Exception as err:
        print(f"create_chat_invite_link error for {user_id}: {err}")
        return None, "⚠️ Could not generate invite link right now. Please contact Admin Bree (@xo_BREE)."


def format_dm_link_message(user, link: str) -> str:
    display_name = format_user_label(user)
    return (
        f"🔗 {display_name}, here is your personal MD515 invite link:\n"
        f"{link}\n\n"
        f"📜 REMINDERS:\n"
        f"• Share this link to invite friends to {GROUP_NAME} ({GROUP_HANDLE}).\n"
        f"• Invited members MUST stay in the group until Dec 25, 2026 at 6:00 PM PHT to count.\n"
        f"• Top Inviter Grand Prize ({GRAND_PRIZE}): Minimum of {MIN_TOP_INVITER_QUALIFICATION} valid invites.\n"
        f"• Duck Race: Every {DUCK_ENTRY_STEP} valid member adds = 1 Duck Entry.\n\n"
        f"🖼 Show your holiday spirit! Use the official MD515 Xmas 2026 Frame via {PFP_BOT_HANDLE} (Turn any selfie, avatar, or image into a X-mas Edition framed PFP in seconds).\n\n"
        f"📊 Send /mystats anytime to check your progress!"
    )


def run_retention_sweep() -> tuple[int, int]:
    with db_lock:
        cur = conn.cursor()
        cur.execute(
            "SELECT invitee_id FROM referrals WHERE chat_id = ? AND status = 'active'",
            (TARGET_CHAT_ID,),
        )
        active_rows = cur.fetchall()

    left_ids = []
    for row in active_rows:
        inv_id = row["invitee_id"]
        if not check_still_in_group(inv_id):
            left_ids.append(inv_id)

    if left_ids:
        with db_lock:
            cur = conn.cursor()
            for inv_id in left_ids:
                cur.execute(
                    "UPDATE referrals SET status = 'left' WHERE chat_id = ? AND invitee_id = ?",
                    (TARGET_CHAT_ID, inv_id),
                )
            conn.commit()

    return len(active_rows), len(left_ids)


def finalize_event(is_automatic: bool = False):
    run_retention_sweep()
    now_stamp = datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M:%S PHT")
    with db_lock:
        cur = conn.cursor()
        cur.execute(
            "UPDATE events SET is_active = 0, finalized_at = ? WHERE chat_id = ?",
            (now_stamp, TARGET_CHAT_ID),
        )
        conn.commit()

    prefix = "⏰ Event Ended Automatically (Dec 25, 6:00 PM PHT)!\n\n" if is_automatic else ""
    bot.send_message(TARGET_CHAT_ID, prefix + build_leaderboard_text(is_final=True))


def schedule_deadline_audit():
    now_dt = datetime.now(TIMEZONE)
    delay = (EVENT_END_DT - now_dt).total_seconds() + 10
    if delay <= 0:
        ev = get_event_state()
        if ev["is_active"]:
            finalize_event(is_automatic=True)
        return

    def _timer_task():
        ev = get_event_state()
        if ev["is_active"]:
            finalize_event(is_automatic=True)

    timer = threading.Timer(delay, _timer_task)
    timer.daemon = True
    timer.start()



# ============================================================================
# WINNERS & PAYOUT HELPERS
# ============================================================================

def normalize_handle(raw: str) -> str:
    clean = raw.strip().lstrip("@")
    clean = re.sub(r"\s+", "", clean)
    if not clean:
        return ""
    return "@" + clean


def match_category_header(line: str):
    cleaned = re.sub(r"[^a-z0-9\s]", " ", line.lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return None
    for cat_key, meta in WINNER_CATEGORIES.items():
        for alias in meta["aliases"]:
            if cleaned == alias or cleaned.startswith(alias + " "):
                # Ignore lines that look like a single "@user" handle
                if line.strip().startswith("@"):
                    return None
                return cat_key
    return None


def parse_winners_bulk_input(raw_text: str):
    """
    Parse one or more category blocks pasted in a single /setwinners message.
    Returns (parsed_dict, warnings_list).
    parsed_dict maps category_key -> list of normalized '@username' strings.
    """
    body = re.sub(r"^/setwinners(?:@[A-Za-z0-9_]+)?\s*", "", raw_text, flags=re.IGNORECASE).strip()
    if not body:
        return {}, ["No winner lines found."]

    parsed = {}
    warnings = []
    current_cat = None

    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        cat = match_category_header(line)
        if cat:
            current_cat = cat
            parsed.setdefault(current_cat, [])
            continue

        if current_cat is None:
            warnings.append(f"Skipped line before any category header: {line}")
            continue

        # Strip optional leading numbering/bullets ("1.", "2)", "-", "•") and trailing prize text ("₱500", "500php")
        item = re.sub(r"^(?:[-•*]+|\d+[.):])\s*", "", line).strip()
        # If there's an @handle anywhere on the line, prefer that token
        m_handle = re.search(r"@([A-Za-z0-9_]{3,})", item)
        if m_handle:
            handle = "@" + m_handle.group(1)
        else:
            first_token = item.split()[0] if item.split() else ""
            first_token = re.sub(r"[,;:|]+$", "", first_token)
            if not first_token:
                continue
            handle = normalize_handle(first_token)

        if handle:
            parsed[current_cat].append(handle)

    return parsed, warnings


def parse_payout_input(raw_text: str):
    """
    Parse /payout submission into (wallet_type, account_name, account_number).
    Supports:
      /payout GCash | Juan Dela Cruz | 09171234567
      /payout Maya | Juan Dela Cruz | 09171234567
      /payout Juan Dela Cruz | 09171234567  (defaults to GCash/Maya)
      /payout Juan Dela Cruz, +63 917 123 4567
    """
    body = re.sub(r"^/payout(?:@[A-Za-z0-9_]+)?\s*", "", raw_text, flags=re.IGNORECASE).strip()
    if not body:
        return None, None, None

    # Detect optional GCash / Maya / PayMaya label
    wallet_type = "GCash/Maya"
    if re.search(r"\b(?:pay\s*)?maya\b", body, flags=re.IGNORECASE) and not re.search(r"\bgcash\b", body, flags=re.IGNORECASE):
        wallet_type = "Maya"
    elif re.search(r"\bgcash\b", body, flags=re.IGNORECASE) and not re.search(r"\b(?:pay\s*)?maya\b", body, flags=re.IGNORECASE):
        wallet_type = "GCash"

    digits_match = re.search(r"(?:\+?63[\s-]*|0)9[\d\s-]{9,14}", body)
    if not digits_match:
        return None, None, None

    raw_num = digits_match.group(0)
    digits = re.sub(r"\D", "", raw_num)
    if digits.startswith("63") and len(digits) == 12:
        digits = "0" + digits[2:]
    if not re.fullmatch(r"09\d{9}", digits):
        return None, None, None

    name_part = (body[: digits_match.start()] + " " + body[digits_match.end() :]).strip()
    name_part = re.sub(r"\b(?:g\s*cash|pay\s*maya|maya|wallet|account\s*name|gcash\s*name|name)\b", " ", name_part, flags=re.IGNORECASE)
    name_part = re.sub(r"[|,\n\r:/-]+", " ", name_part)
    name_part = re.sub(r"\s+", " ", name_part).strip(" -|,.")

    if len(name_part) < 2:
        return None, None, None

    return wallet_type, name_part, digits


def save_category_winners(cat_key: str, handles: list, admin_user_id: str):
    meta = WINNER_CATEGORIES[cat_key]
    prizes = meta["prizes"]
    now_ts = int(time.time())
    with db_lock:
        cur = conn.cursor()
        for idx, prize in enumerate(prizes):
            uname = handles[idx] if idx < len(handles) else ""
            uname_lower = uname.lstrip("@").lower() if uname else ""
            cur.execute(
                "SELECT username_lower, is_paid, paid_by, paid_at FROM event_winners WHERE category = ? AND rank_order = ?",
                (cat_key, idx + 1),
            )
            existing = cur.fetchone()
            if existing and (existing["username_lower"] or "") == uname_lower:
                is_paid = int(existing["is_paid"] or 0)
                paid_by = existing["paid_by"] or ""
                paid_at = int(existing["paid_at"] or 0)
            else:
                is_paid, paid_by, paid_at = 0, "", 0
            cur.execute("""
                INSERT INTO event_winners (category, rank_order, prize_amount, username, username_lower, updated_by, updated_at, is_paid, paid_by, paid_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(category, rank_order) DO UPDATE SET
                    prize_amount = excluded.prize_amount,
                    username = excluded.username,
                    username_lower = excluded.username_lower,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at,
                    is_paid = excluded.is_paid,
                    paid_by = excluded.paid_by,
                    paid_at = excluded.paid_at
            """, (cat_key, idx + 1, prize, uname, uname_lower, str(admin_user_id), now_ts, is_paid, paid_by, paid_at))
        conn.commit()


def set_paid_status(paid_flag: int, admin_user_id: str, mode: str, category_key=None, handles=None) -> int:
    """
    Update is_paid flag on event_winners.
    mode:
      - 'all': all assigned winner slots
      - 'category': all assigned slots in category_key
      - 'users': all assigned slots matching handles (across all categories)
      - 'category_users': assigned slots in category_key matching handles
    Returns number of rows updated.
    """
    paid_flag = 1 if paid_flag else 0
    now_ts = int(time.time()) if paid_flag else 0
    paid_by = str(admin_user_id) if paid_flag else ""
    handles_lower = [h.lstrip("@").lower() for h in (handles or []) if h.strip()]

    with db_lock:
        cur = conn.cursor()
        if mode == "all":
            cur.execute("""
                UPDATE event_winners
                SET is_paid = ?, paid_by = ?, paid_at = ?
                WHERE username_lower != ''
            """, (paid_flag, paid_by, now_ts))
        elif mode == "category" and category_key:
            cur.execute("""
                UPDATE event_winners
                SET is_paid = ?, paid_by = ?, paid_at = ?
                WHERE category = ? AND username_lower != ''
            """, (paid_flag, paid_by, now_ts, category_key))
        elif mode == "users" and handles_lower:
            placeholders = ",".join("?" for _ in handles_lower)
            cur.execute(f"""
                UPDATE event_winners
                SET is_paid = ?, paid_by = ?, paid_at = ?
                WHERE username_lower IN ({placeholders})
            """, [paid_flag, paid_by, now_ts] + handles_lower)
        elif mode == "category_users" and category_key and handles_lower:
            placeholders = ",".join("?" for _ in handles_lower)
            cur.execute(f"""
                UPDATE event_winners
                SET is_paid = ?, paid_by = ?, paid_at = ?
                WHERE category = ? AND username_lower IN ({placeholders})
            """, [paid_flag, paid_by, now_ts, category_key] + handles_lower)
        else:
            return 0
        updated = cur.rowcount
        conn.commit()
        return updated


def parse_paid_command_input(raw_text: str, cmd_name: str):
    """
    Parse /markpaid or /unmarkpaid input into a list of actions:
    Each action is dict: {mode, category_key, handles}.
    """
    body = re.sub(rf"^/{cmd_name}(?:@[A-Za-z0-9_]+)?\s*", "", raw_text, flags=re.IGNORECASE).strip()
    if not body:
        return []

    if body.lower() == "all":
        return [{"mode": "all", "category_key": None, "handles": []}]

    # Multi-line mode
    if "\n" in body:
        actions = []
        current_cat = None
        cat_handles = {}
        loose_handles = []
        for raw_line in body.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.lower() == "all":
                return [{"mode": "all", "category_key": None, "handles": []}]
            line_handles = re.findall(r"@[A-Za-z0-9_]{3,}", line)
            cat = match_category_header(line)
            if cat and not line_handles:
                current_cat = cat
                cat_handles.setdefault(current_cat, [])
                continue
            if cat and line_handles:
                actions.append({"mode": "category_users", "category_key": cat, "handles": line_handles})
                continue
            if line_handles:
                if current_cat:
                    cat_handles.setdefault(current_cat, []).extend(line_handles)
                else:
                    loose_handles.extend(line_handles)
        for cat_key, hs in cat_handles.items():
            if hs:
                actions.append({"mode": "category_users", "category_key": cat_key, "handles": hs})
            else:
                actions.append({"mode": "category", "category_key": cat_key, "handles": []})
        if loose_handles:
            actions.append({"mode": "users", "category_key": None, "handles": loose_handles})
        return actions

    # Single-line mode
    handles = re.findall(r"@[A-Za-z0-9_]{3,}", body)
    cat = match_category_header(body)
    if cat and handles:
        return [{"mode": "category_users", "category_key": cat, "handles": handles}]
    if cat and not handles:
        return [{"mode": "category", "category_key": cat, "handles": []}]
    if handles:
        return [{"mode": "users", "category_key": None, "handles": handles}]
    return []


def get_winners_by_category():
    grouped = {k: [] for k in WINNER_CATEGORY_ORDER}
    with db_lock:
        cur = conn.cursor()
        cur.execute("SELECT * FROM event_winners ORDER BY category, rank_order ASC")
        for row in cur.fetchall():
            cat = row["category"]
            if cat in grouped:
                grouped[cat].append(dict(row))
    return grouped


def get_payouts_map():
    with db_lock:
        cur = conn.cursor()
        cur.execute("SELECT * FROM winner_payouts")
        return {row["username_lower"]: dict(row) for row in cur.fetchall()}


def get_summarized_winners():
    """
    Aggregate unique winners across all categories.
    Returns list of dicts sorted by total prize desc, then username asc.
    """
    grouped = get_winners_by_category()
    payouts = get_payouts_map()
    agg = {}

    for cat_key in WINNER_CATEGORY_ORDER:
        short_label = WINNER_CATEGORIES[cat_key]["short"]
        for row in grouped.get(cat_key, []):
            uname_lower = (row.get("username_lower") or "").strip()
            if not uname_lower:
                continue
            entry = agg.setdefault(uname_lower, {
                "username_lower": uname_lower,
                "username": row["username"] or ("@" + uname_lower),
                "total_prize": 0,
                "paid_total": 0,
                "unpaid_total": 0,
                "paid_count": 0,
                "total_count": 0,
                "all_paid": False,
                "wins": [],
                "paid_wins": [],
                "unpaid_wins": [],
                "payout": payouts.get(uname_lower),
            })
            prize = int(row["prize_amount"])
            is_paid = int(row.get("is_paid") or 0) == 1
            entry["total_prize"] += prize
            entry["total_count"] += 1
            label = f"{short_label} (₱{prize})"
            entry["wins"].append(label)
            if is_paid:
                entry["paid_total"] += prize
                entry["paid_count"] += 1
                entry["paid_wins"].append(label)
            else:
                entry["unpaid_total"] += prize
                entry["unpaid_wins"].append(label)

    result = list(agg.values())
    for item in result:
        item["all_paid"] = item["total_count"] > 0 and item["paid_count"] == item["total_count"]
    result.sort(key=lambda x: (-x["total_prize"], x["username_lower"]))
    return result


def get_winner_record_for_user(user):
    uname_lower = (getattr(user, "username", None) or "").lower().strip()
    if not uname_lower:
        return None
    for item in get_summarized_winners():
        if item["username_lower"] == uname_lower:
            return item
    return None


def resolve_winner_dm_target_id(username_lower: str):
    """Best-effort lookup of a winner's numeric Telegram user_id for DMs."""
    u = (username_lower or "").lstrip("@").lower().strip()
    if not u:
        return None
    at_u = "@" + u
    with db_lock:
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM winner_payouts WHERE username_lower = ? AND user_id != ''", (u,))
        r = cur.fetchone()
        if r and str(r["user_id"]).isdigit():
            return int(r["user_id"])

        cur.execute("SELECT user_id FROM user_directory WHERE LOWER(username) = ?", (at_u,))
        r = cur.fetchone()
        if r and str(r["user_id"]).isdigit():
            return int(r["user_id"])

        cur.execute("SELECT user_id FROM user_links WHERE chat_id = ? AND LOWER(username) = ?", (TARGET_CHAT_ID, at_u))
        r = cur.fetchone()
        if r and str(r["user_id"]).isdigit():
            return int(r["user_id"])
    return None


def get_duck_race_roster():
    """Return (eligible_users_count, list_of_duck_entry_labels, list_of_plain_names)."""
    standings = compute_standings()
    duck_lines = []
    plain_lines = []
    eligible_users = 0

    for row in standings:
        valid = int(row["valid_count"])
        ducks = valid // DUCK_ENTRY_STEP
        if ducks > 0:
            eligible_users += 1
            entry_name = row["full_label"]
            raw_handle = row["username"] or row["full_label"]
            plain_name = re.sub(r"[\r\n]+", " ", raw_handle).strip()
            for _ in range(ducks):
                duck_lines.append(entry_name)
                plain_lines.append(plain_name)

    return eligible_users, duck_lines, plain_lines


def draw_unique_duck_winners(plain_lines: list, count: int = 7) -> list:
    """Fairly shuffle duck entries and pick up to `count` unique winner handles (lowest->highest)."""
    pool = list(plain_lines)
    random.shuffle(pool)
    picked = []
    seen = set()
    for name in pool:
        key = name.lstrip("@").lower().strip()
        if key in seen:
            continue
        seen.add(key)
        picked.append(normalize_handle(name) if "@" not in name and " " not in name else name)
        if len(picked) >= count:
            break
    return picked


def format_wallet_label(payout_row: dict) -> str:
    wtype = (payout_row.get("wallet_type") or "GCash/Maya").strip()
    return f"{wtype}: {payout_row['gcash_name']} | {payout_row['gcash_number']}"


def send_chunked(chat_id, text: str, reply_to_msg=None):
    max_len = 3800
    chunks = []
    current = ""
    for line in text.splitlines(True):
        if len(current) + len(line) > max_len and current:
            chunks.append(current.rstrip())
            current = line
        else:
            current += line
    if current.strip():
        chunks.append(current.rstrip())
    for i, chunk in enumerate(chunks):
        if i == 0 and reply_to_msg is not None:
            bot.reply_to(reply_to_msg, chunk)
        else:
            bot.send_message(chat_id, chunk)


def build_winners_detailed_text(for_announcement: bool = False) -> str:
    grouped = get_winners_by_category()
    header = (
        "🎄✨ MD515 XMAS EVENT — OFFICIAL WINNERS ✨🎄"
        if for_announcement
        else "🏆 MD515 XMAS EVENT — WINNERS BY CATEGORY"
    )
    lines = [
        header,
        f"Group: {GROUP_NAME} ({GROUP_HANDLE})",
        "Prizes listed lowest to highest.",
        "",
    ]

    total_pool = 0
    total_assigned = 0
    total_slots = 0

    for cat_key in WINNER_CATEGORY_ORDER:
        meta = WINNER_CATEGORIES[cat_key]
        rows = grouped.get(cat_key, [])
        total_pool += meta["pool"]
        lines.append(f"🎁 {meta['title']} (₱{meta['pool']:,})")
        for row in rows:
            total_slots += 1
            uname = row["username"]
            prize = int(row["prize_amount"])
            if uname:
                total_assigned += 1
                lines.append(f"  • ₱{prize} — {uname}")
            else:
                lines.append(f"  • ₱{prize} — Pending")
        lines.append("")

    if for_announcement:
        lines.append("🎉 Congratulations to all our winners! Thank you for celebrating the holidays with MD515!")
        lines.append(f"📩 Winners: Please DM @{BOT_USERNAME} and send /payout GCash | Full Name | 09XXXXXXXXX (or Maya) to submit your payout details.")
    else:
        lines.append(f"Filled Slots: {total_assigned}/{total_slots} | Total Prize Pool: ₱{total_pool:,}")
        lines.append("Use /winners_summary for the combined list per winner.")

    return "\n".join(lines)


def build_winners_summary_text() -> str:
    summary = get_summarized_winners()
    grouped = get_winners_by_category()
    pending_slots = sum(
        1
        for cat_key in WINNER_CATEGORY_ORDER
        for r in grouped.get(cat_key, [])
        if not r.get("username_lower")
    )

    lines = [
        "📋 MD515 XMAS EVENT — WINNERS SUMMARY",
        f"Group: {GROUP_NAME} ({GROUP_HANDLE})",
        "",
    ]

    if not summary:
        lines.append("No winners recorded yet.")
    else:
        total_awarded = 0
        for idx, item in enumerate(summary, start=1):
            total_awarded += item["total_prize"]
            cats = ", ".join(item["wins"])
            lines.append(f"{idx}. {item['username']} — ₱{item['total_prize']:,} ({cats})")
        lines.append("")
        lines.append(f"Unique Winners: {len(summary)} | Assigned Total: ₱{total_awarded:,}")

    if pending_slots > 0:
        lines.append(f"Pending Slots Remaining: {pending_slots}")

    lines.append(f"📩 Winners: DM @{BOT_USERNAME} with /payout GCash | Full Name | 09XXXXXXXXX (or Maya).")
    return "\n".join(lines)


def build_payouts_summary_text() -> str:
    summary = get_summarized_winners()
    lines = [
        "💸 ADMIN PAYOUT SUMMARY (ALL WINNERS)",
        f"Group: {GROUP_NAME}",
        "",
    ]

    if not summary:
        lines.append("No winners recorded yet.")
        return "\n".join(lines)

    paid_total = 0
    ready_total = 0
    pending_gcash_total = 0
    paid_users = 0
    ready_users = 0
    pending_users = 0

    for idx, item in enumerate(summary, start=1):
        payout = item["payout"]
        paid_total += item["paid_total"]
        gcash_str = format_wallet_label(payout) if payout else "No GCash/Maya yet"

        if item["all_paid"]:
            paid_users += 1
            status = "💸"
            detail = f"PAID ({gcash_str})" if payout else "PAID"
        elif item["paid_count"] > 0:
            if payout:
                ready_total += item["unpaid_total"]
                ready_users += 1
                detail = f"PARTIAL (Paid ₱{item['paid_total']:,}, Left ₱{item['unpaid_total']:,}) | {gcash_str}"
            else:
                pending_gcash_total += item["unpaid_total"]
                pending_users += 1
                detail = f"PARTIAL (Paid ₱{item['paid_total']:,}, Left ₱{item['unpaid_total']:,}) | No GCash/Maya yet"
            status = "🔄"
        elif payout:
            ready_total += item["unpaid_total"]
            ready_users += 1
            status = "✅"
            detail = gcash_str
        else:
            pending_gcash_total += item["unpaid_total"]
            pending_users += 1
            status = "⏳"
            detail = "No GCash/Maya submitted yet"

        lines.append(f"{idx}. {status} {item['username']} — ₱{item['total_prize']:,} | {detail}")

    lines.append("")
    lines.append(f"💸 Paid: ₱{paid_total:,} ({paid_users} fully paid)")
    lines.append(f"✅ Ready to Pay (GCash in): ₱{ready_total:,} ({ready_users} winner(s))")
    lines.append(f"⏳ Pending GCash/Maya: ₱{pending_gcash_total:,} ({pending_users} winner(s))")
    lines.append("Use /payouts_breakdown for category-by-category view or /markpaid to mark sent prizes.")
    return "\n".join(lines)


def build_payouts_breakdown_text() -> str:
    grouped = get_winners_by_category()
    payouts = get_payouts_map()
    lines = [
        "📑 ADMIN PAYOUT BREAKDOWN (BY CATEGORY)",
        f"Group: {GROUP_NAME}",
        "Prizes listed lowest to highest.",
        "",
    ]

    for cat_key in WINNER_CATEGORY_ORDER:
        meta = WINNER_CATEGORIES[cat_key]
        rows = grouped.get(cat_key, [])
        lines.append(f"🎁 {meta['title']} (₱{meta['pool']:,})")
        for row in rows:
            prize = int(row["prize_amount"])
            uname = row["username"]
            uname_lower = row["username_lower"]
            if not uname_lower:
                lines.append(f"  • ₱{prize} — Pending winner")
                continue
            payout = payouts.get(uname_lower)
            is_paid = int(row.get("is_paid") or 0) == 1
            if is_paid:
                gcash_note = f" ({format_wallet_label(payout)})" if payout else ""
                lines.append(f"  • ₱{prize} — {uname} | 💸 PAID{gcash_note}")
            elif payout:
                lines.append(f"  • ₱{prize} — {uname} | ✅ {format_wallet_label(payout)}")
            else:
                lines.append(f"  • ₱{prize} — {uname} | ⏳ GCash/Maya pending")
        lines.append("")

    return "\n".join(lines)


# ============================================================================
# PARTICIPANT & PUBLIC COMMANDS
# ============================================================================

@bot.message_handler(commands=["start", "help"])
def handle_start_or_help(msg):
    record_user_profile(msg.from_user)
    if str(msg.chat.id) != TARGET_CHAT_ID and msg.chat.type != "private":
        return

    text = (
        f"🎄 {EVENT_TITLE} 🎄\n"
        f"Group: {GROUP_NAME} ({GROUP_HANDLE})\n"
        f"Event Window: Dec 6, 12:00 AM – Dec 25, 6:00 PM PHT\n\n"
        f"📌 INVITE & EVENT COMMANDS\n"
        f"• /invitelink — Get your personal tracking invite link (DM)\n"
        f"• /mystats — View your rank, valid invites & Duck Race entries\n"
        f"• /leaderboard — View live Top Inviter standings\n"
        f"• /mechanics — View Top Inviter ({GRAND_PRIZE}) & Duck Race rules\n\n"
        f"🏆 WINNERS & PAYOUT\n"
        f"• /winners — View winners by category & prizes\n"
        f"• /winners_summary — View summarized winner list across all categories\n"
        f"• /payout GCash | Name | 09XXXXXXXXX — (Winners, DM Only) Submit GCash/Maya details\n\n"
        f"🛠 ADMIN SUPPORT\n"
        f"• Bot issues: @xo_BREE\n"
        f"• Event questions: @juanabeatutubi, @KristineAmore & @RealRedxxx"
    )
    bot.reply_to(msg, text)


@bot.message_handler(commands=["mechanics"])
def handle_mechanics(msg):
    record_user_profile(msg.from_user)
    if str(msg.chat.id) != TARGET_CHAT_ID and msg.chat.type != "private":
        return

    text = (
        f"📜 MD515 XMAS EVENT MECHANICS & PRIZE POOL 📜\n\n"
        f"🗓 DURATION\n"
        f"• Starts: December 6, 2026 at 12:00 AM PHT\n"
        f"• Ends: December 25, 2026 at 6:00 PM PHT\n\n"
        f"🏆 TOP INVITER ({GRAND_PRIZE})\n"
        f"• Highest valid invites wins {GRAND_PRIZE} (min {MIN_TOP_INVITER_QUALIFICATION} valid invites).\n\n"
        f"🦆 DUCK RACE (₱500)\n"
        f"• Every {DUCK_ENTRY_STEP} valid member adds = 1 Duck Entry.\n"
        f"• Prizes: ₱50 × 4, ₱100 × 3 (7 winners)\n\n"
        f"🎁 OTHER CATEGORIES\n"
        f"• MD Frame (₱1,000): ₱50 × 3, ₱100, ₱250, ₱500\n"
        f"• Xmas Carol (₱1,000): ₱200, ₱300, ₱500\n"
        f"• Most Active Members (₱300): ₱150 × 2\n"
        f"• Plus impromptu free cash-ins / free deposits!\n\n"
        f"⚠️ FAIR PLAY\n"
        f"• Invited members must join via your /invitelink and stay until event end.\n"
        f"• Self-invites, bots, and dummy/duplicate accounts are disqualified."
    )
    bot.reply_to(msg, text)

@bot.message_handler(commands=["invitelink"])
def handle_invitelink(msg):
    record_user_profile(msg.from_user)
    is_private = msg.chat.type == "private"
    is_target_group = str(msg.chat.id) == TARGET_CHAT_ID
    if not is_private and not is_target_group:
        return

    user = msg.from_user
    link, err = get_or_create_personal_link(user)
    if err:
        bot.reply_to(msg, err)
        return

    dm_text = format_dm_link_message(user, link)
    if is_private:
        bot.reply_to(msg, dm_text)
        return

    display_name = format_user_label(user)
    try:
        bot.send_message(user.id, dm_text)
        bot.reply_to(
            msg,
            f"📩 {display_name}, your personal MD515 invite link has been sent to your DM!",
        )
    except apihelper.ApiTelegramException:
        markup = types.InlineKeyboardMarkup()
        markup.add(
            types.InlineKeyboardButton(
                text="📩 Open DM & Get Invite Link",
                url=f"https://t.me/{BOT_USERNAME}?start=invitelink",
            )
        )
        bot.reply_to(
            msg,
            f"⚠️ {display_name}, I can't DM you yet because you haven't started our chat.\n"
            f"Tap the button below and press Start to receive your invite link!",
            reply_markup=markup,
        )



@bot.message_handler(commands=["mystats"])
def handle_mystats(msg):
    record_user_profile(msg.from_user)
    if str(msg.chat.id) != TARGET_CHAT_ID and msg.chat.type != "private":
        return

    user_id = str(msg.from_user.id)
    row = get_user_link(user_id)
    handle = format_user_label(msg.from_user)

    if row and row["is_disqualified"] == 1:
        reason = f" ({row['disqualify_reason']})" if row["disqualify_reason"] else ""
        bot.reply_to(msg, f"🚫 Status: DISQUALIFIED from {EVENT_TITLE}.{reason}")
        return

    counts = get_referral_counts(user_id)
    active_count = counts["total_valid"]
    standings = compute_standings()
    rank = next((idx + 1 for idx, item in enumerate(standings) if item["user_id"] == user_id), None)

    if active_count == 0:
        rank_line = "Unranked (0 valid invites)"
    elif rank == 1:
        rank_line = "#1 (Currently Leading)"
    else:
        leader_count = standings[0]["valid_count"] if standings else 0
        gap = max(0, leader_count - active_count)
        rank_line = f"#{rank} ({gap} behind #1)" if gap > 0 else f"#{rank} (Tied for #1)"

    if active_count >= MIN_TOP_INVITER_QUALIFICATION:
        qual_line = f"✅ QUALIFIED for {GRAND_PRIZE} Top Inviter Prize!"
    else:
        needed = MIN_TOP_INVITER_QUALIFICATION - active_count
        qual_line = f"⏳ Need {needed} more valid invite(s) for {GRAND_PRIZE} Top Inviter qualification"

    duck_entries = active_count // DUCK_ENTRY_STEP
    needed_next_duck = DUCK_ENTRY_STEP - (active_count % DUCK_ENTRY_STEP)
    if duck_entries > 0:
        duck_line = f"🦆 {duck_entries} Duck Entry/Entries earned ({needed_next_duck} more for next duck)"
    else:
        duck_line = f"🦆 0 Duck Entries ({needed_next_duck} more valid invite(s) for 1st duck)"

    bonus_note = f" (Organic: {counts['active']} | Admin Adj: {counts['bonus']:+d})" if counts["bonus"] != 0 else ""

    text = (
        f"📊 STATS FOR {handle}\n\n"
        f"🏅 Rank: {rank_line}\n"
        f"✅ Valid Invites: {active_count}{bonus_note}\n"
        f"📈 Active: {counts['active']} | Left: {counts['left']} | Disqualified: {counts['disqualified']}\n\n"
        f"🎯 Top Inviter ({MIN_TOP_INVITER_QUALIFICATION} min): {qual_line}\n"
        f"🦆 Duck Race ({DUCK_ENTRY_STEP} adds = 1 duck): {duck_line}"
    )
    bot.reply_to(msg, text)


@bot.message_handler(commands=["winners"])
def handle_winners(msg):
    record_user_profile(msg.from_user)
    if str(msg.chat.id) != TARGET_CHAT_ID and msg.chat.type != "private":
        return
    bot.reply_to(msg, build_winners_detailed_text(for_announcement=False))


@bot.message_handler(commands=["winners_summary"])
def handle_winners_summary(msg):
    record_user_profile(msg.from_user)
    if str(msg.chat.id) != TARGET_CHAT_ID and msg.chat.type != "private":
        return
    bot.reply_to(msg, build_winners_summary_text())


@bot.message_handler(commands=["payout"])
def handle_payout(msg):
    record_user_profile(msg.from_user)
    # Keep GCash numbers private — redirect group chat usage to DM
    if msg.chat.type != "private":
        bot.reply_to(
            msg,
            f"🔒 For your privacy, please DM @{BOT_USERNAME} directly to send your GCash or Maya details:\n"
            f"/payout GCash | Full Name | 09XXXXXXXXX\n"
            f"/payout Maya | Full Name | 09XXXXXXXXX",
        )
        return

    uname = getattr(msg.from_user, "username", None)
    if not uname:
        bot.reply_to(
            msg,
            "⚠️ Your Telegram account doesn't have a @username set, so I can't match you automatically against the winner list. "
            "Please set a username or contact an admin (@xo_BREE, @juanabeatutubi, @KristineAmore, @RealRedxxx).",
        )
        return

    winner = get_winner_record_for_user(msg.from_user)
    if not winner:
        bot.reply_to(
            msg,
            f"⚠️ @{uname} is not currently listed in the recorded winners. "
            "If you just won a category, please wait until admins save it with /setwinners or message an admin.",
        )
        return

    if winner["all_paid"]:
        bot.reply_to(
            msg,
            f"💸 Hi {winner['username']}! All of your recorded prizes "
            f"(₱{winner['total_prize']:,}: {', '.join(winner['paid_wins'])}) have already been marked as PAID.\n"
            "No GCash submission needed—if anything looks wrong, please message an admin.",
        )
        return

    wallet_type, gcash_name, gcash_number = parse_payout_input(msg.text or "")
    if not gcash_name or not gcash_number:
        partial_note = ""
        if winner["paid_wins"]:
            partial_note = (
                f"\n💸 Already paid: {', '.join(winner['paid_wins'])}"
                f"\n⏳ Remaining (₱{winner['unpaid_total']:,}): {', '.join(winner['unpaid_wins'])}\n"
            )
        bot.reply_to(
            msg,
            f"🎉 Hi {winner['username']}! Total prize recorded: ₱{winner['total_prize']:,} ({', '.join(winner['wins'])}).{partial_note}\n"
            "Send your GCash or Maya details in one message like this:\n"
            "/payout GCash | Juan Dela Cruz | 09171234567\n"
            "/payout Maya | Juan Dela Cruz | 09171234567",
        )
        return

    now_ts = int(time.time())
    with db_lock:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO winner_payouts (username_lower, username, user_id, wallet_type, gcash_name, gcash_number, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(username_lower) DO UPDATE SET
                username = excluded.username,
                user_id = excluded.user_id,
                wallet_type = excluded.wallet_type,
                gcash_name = excluded.gcash_name,
                gcash_number = excluded.gcash_number,
                updated_at = excluded.updated_at
        """, (winner["username_lower"], winner["username"], str(msg.from_user.id), wallet_type, gcash_name, gcash_number, now_ts))
        conn.commit()

    bot.reply_to(
        msg,
        f"✅ Payout details saved!\n\n"
        f"Winner: {winner['username']}\n"
        f"Total Prize: ₱{winner['total_prize']:,} ({', '.join(winner['wins'])})\n"
        f"Wallet: {wallet_type}\n"
        f"Account Name: {gcash_name}\n"
        f"Account Number: {gcash_number}\n\n"
        "You can send /payout again anytime to update these details.",
    )

@bot.message_handler(commands=["leaderboard"])
def handle_leaderboard(msg):
    record_user_profile(msg.from_user)
    is_private = msg.chat.type == "private"
    is_target_group = str(msg.chat.id) == TARGET_CHAT_ID
    if not is_private and not is_target_group:
        return

    ev = get_event_state()
    bot.reply_to(msg, build_leaderboard_text(is_final=not ev["is_active"]))


# ============================================================================
# TARGET USER RESOLUTION HELPER FOR ADMIN COMMANDS
# ============================================================================

def resolve_target_user(msg, args):
    if msg.reply_to_message and msg.reply_to_message.from_user:
        t = msg.reply_to_message.from_user
        record_user_profile(t)
        return str(t.id), format_user_label(t), 0

    if not args:
        return None, None, 0

    raw = args[0].strip()
    with db_lock:
        cur = conn.cursor()
        if raw.isdigit():
            cur.execute("SELECT display_name FROM user_directory WHERE user_id = ?", (raw,))
            drow = cur.fetchone()
            if drow:
                return raw, drow["display_name"], 1
            cur.execute(
                "SELECT COALESCE(NULLIF(display_name, ''), username) AS lbl FROM user_links WHERE chat_id = ? AND user_id = ?",
                (TARGET_CHAT_ID, raw),
            )
            row = cur.fetchone()
            if row:
                return raw, row["lbl"], 1
            cur.execute(
                "SELECT invitee_name FROM referrals WHERE chat_id = ? AND invitee_id = ?",
                (TARGET_CHAT_ID, raw),
            )
            row2 = cur.fetchone()
            return raw, (row2["invitee_name"] if row2 else f"User {raw}"), 1

        normalized = (raw if raw.startswith("@") else f"@{raw}").lower()
        cur.execute(
            "SELECT user_id, display_name FROM user_directory WHERE LOWER(username) = ?",
            (normalized,),
        )
        drow = cur.fetchone()
        if drow:
            return drow["user_id"], drow["display_name"], 1

        cur.execute(
            "SELECT user_id, COALESCE(NULLIF(display_name, ''), username) AS lbl FROM user_links WHERE chat_id = ? AND LOWER(username) = ?",
            (TARGET_CHAT_ID, normalized),
        )
        row = cur.fetchone()
        if row:
            return row["user_id"], row["lbl"], 1

        cur.execute(
            "SELECT invitee_id, invitee_name FROM referrals WHERE chat_id = ? AND LOWER(invitee_name) LIKE ?",
            (TARGET_CHAT_ID, f"%{normalized}%"),
        )
        row2 = cur.fetchone()
        if row2:
            return row2["invitee_id"], row2["invitee_name"], 1

    # Fallback: query Telegram API directly for @username
    try:
        chat_obj = bot.get_chat(normalized)
        if chat_obj and getattr(chat_obj, "type", "") == "private":
            record_user_profile(chat_obj)
            return str(chat_obj.id), format_user_label(chat_obj), 1
    except Exception:
        pass

    return None, None, 1


# ============================================================================
# SUPER ADMIN COMMANDS (UID 5650622895 & 8652264136 ONLY)
# ============================================================================

@bot.message_handler(commands=["addadmin"])
def handle_addadmin(msg):
    record_user_profile(msg.from_user)
    if not is_super_admin(msg.from_user.id):
        bot.reply_to(msg, "⛔ Only Super Admins can add regular admins.")
        return

    args = (msg.text or "").split()[1:]
    target_id, label, _ = resolve_target_user(msg, args)
    if not target_id:
        bot.reply_to(msg, "Usage: Reply to a user with /addadmin, or run /addadmin @username or /addadmin UID")
        return

    if int(target_id) in SUPER_ADMINS:
        bot.reply_to(msg, f"{label} is already a Super Admin.")
        return

    with db_lock:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO bot_admins (user_id, display_name, added_by, added_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                display_name = excluded.display_name,
                added_by = excluded.added_by,
                added_at = excluded.added_at
        """, (target_id, label, str(msg.from_user.id), int(time.time())))
        conn.commit()

    bot.reply_to(msg, f"✅ Added {label} (ID: {target_id}) as a Regular Bot Admin.")


@bot.message_handler(commands=["deladmin"])
def handle_deladmin(msg):
    record_user_profile(msg.from_user)
    if not is_super_admin(msg.from_user.id):
        bot.reply_to(msg, "⛔ Only Super Admins can remove regular admins.")
        return

    args = (msg.text or "").split()[1:]
    target_id, label, _ = resolve_target_user(msg, args)
    if not target_id:
        bot.reply_to(msg, "Usage: Reply to a user with /deladmin, or run /deladmin @username or /deladmin UID")
        return

    with db_lock:
        cur = conn.cursor()
        cur.execute("DELETE FROM bot_admins WHERE user_id = ?", (target_id,))
        deleted = cur.rowcount
        conn.commit()

    if deleted:
        bot.reply_to(msg, f"🗑 Removed {label} (ID: {target_id}) from Regular Bot Admins.")
    else:
        bot.reply_to(msg, "That user is not in the Regular Bot Admins list.")


@bot.message_handler(commands=["admins"])
def handle_admins(msg):
    record_user_profile(msg.from_user)
    if not is_super_admin(msg.from_user.id):
        bot.reply_to(msg, "⛔ Only Super Admins can view the admin roster.")
        return

    with db_lock:
        cur = conn.cursor()
        cur.execute("SELECT user_id, display_name FROM bot_admins ORDER BY added_at ASC")
        rows = cur.fetchall()

    sa_lines = [f"• UID {sa_id}" for sa_id in sorted(SUPER_ADMINS)]
    reg_lines = [f"• {r['display_name']} (ID: {r['user_id']})" for r in rows] if rows else ["• None added yet"]

    bot.reply_to(
        msg,
        "👑 SUPER ADMINS:\n" + "\n".join(sa_lines) + "\n\n🛡 REGULAR BOT ADMINS:\n" + "\n".join(reg_lines),
    )


@bot.message_handler(commands=["adjust"])
def handle_adjust(msg):
    record_user_profile(msg.from_user)
    if not is_super_admin(msg.from_user.id):
        bot.reply_to(msg, "⛔ Only Super Admins can adjust invite counts.")
        return

    args = (msg.text or "").split()[1:]
    target_id, label, next_idx = resolve_target_user(msg, args)

    # Support direct @username adjustment even before the user interacts with the bot
    if not target_id and not (msg.reply_to_message and msg.reply_to_message.from_user) and len(args) >= 2:
        raw_user = args[0].strip()
        if not raw_user.isdigit():
            try:
                delta = int(args[1])
            except ValueError:
                bot.reply_to(msg, "Please provide a valid whole number like +15 or -1.")
                return

            disp_u = raw_user if raw_user.startswith("@") else f"@{raw_user}"
            lower_u = disp_u.lower()
            now_ts = int(time.time())

            with db_lock:
                cur = conn.cursor()
                cur.execute(
                    "SELECT bonus_invites FROM pending_adjustments WHERE chat_id = ? AND username_lower = ?",
                    (TARGET_CHAT_ID, lower_u),
                )
                prow = cur.fetchone()
                cur_bonus = int(prow["bonus_invites"]) if prow else 0
                new_bonus = max(0, cur_bonus + delta)
                if new_bonus > 0:
                    cur.execute("""
                        INSERT INTO pending_adjustments (chat_id, username_lower, display_username, bonus_invites, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(chat_id, username_lower) DO UPDATE SET
                            display_username = excluded.display_username,
                            bonus_invites = excluded.bonus_invites,
                            updated_at = excluded.updated_at
                    """, (TARGET_CHAT_ID, lower_u, disp_u, new_bonus, now_ts))
                else:
                    cur.execute(
                        "DELETE FROM pending_adjustments WHERE chat_id = ? AND username_lower = ?",
                        (TARGET_CHAT_ID, lower_u),
                    )
                conn.commit()

            ducks = new_bonus // DUCK_ENTRY_STEP
            bot.reply_to(
                msg,
                f"✅ Adjusted {disp_u} by {delta:+d} invite(s)!\n"
                f"• Live Leaderboard Invites: {new_bonus}\n"
                f"• Duck Entries: {ducks}\n"
                f"• Auto-links to their Telegram UID the moment they chat in {GROUP_NAME} or DM the bot.",
            )
            return

    if not target_id or len(args) <= next_idx:
        bot.reply_to(
            msg,
            "Usage: Reply to a user with /adjust +2 (or -1), or run:\n"
            "/adjust @username +15\n"
            "/adjust 123456789 -1",
        )
        return

    try:
        delta = int(args[next_idx])
    except ValueError:
        bot.reply_to(msg, "Please provide a valid whole number like +2 or -1.")
        return

    existing = get_user_link(target_id)
    if not existing:
        upsert_user_link(target_id, label, label, "", 0, "")

    with db_lock:
        cur = conn.cursor()
        cur.execute(
            "UPDATE user_links SET bonus_invites = bonus_invites + ? WHERE chat_id = ? AND user_id = ?",
            (delta, TARGET_CHAT_ID, target_id),
        )
        conn.commit()

    counts = get_referral_counts(target_id)
    ducks = counts["total_valid"] // DUCK_ENTRY_STEP
    check_and_send_milestone_alerts(target_id)
    bot.reply_to(
        msg,
        f"✅ Adjusted {label} (ID: {target_id}) by {delta:+d} invite(s).\n"
        f"• New Valid Invites: {counts['total_valid']} (Organic: {counts['active']}, Adj: {counts['bonus']:+d})\n"
        f"• Duck Entries: {ducks}",
    )



@bot.message_handler(commands=["start_event"])
def handle_start_event(msg):
    record_user_profile(msg.from_user)
    if str(msg.chat.id) != TARGET_CHAT_ID:
        return
    if not is_super_admin(msg.from_user.id):
        bot.reply_to(msg, "⛔ Only Super Admins can reset and restart the invite event.")
        return
    if datetime.now(TIMEZONE) >= EVENT_END_DT:
        bot.reply_to(msg, "⛔ The scheduled event deadline (Dec 25, 2026 at 6:00 PM PHT) has already passed.")
        return

    with db_lock:
        cur = conn.cursor()
        cur.execute("DELETE FROM referrals WHERE chat_id = ?", (TARGET_CHAT_ID,))
        cur.execute("DELETE FROM user_links WHERE chat_id = ?", (TARGET_CHAT_ID,))
        cur.execute("DELETE FROM pending_adjustments WHERE chat_id = ?", (TARGET_CHAT_ID,))
        cur.execute("""
            INSERT INTO events (chat_id, is_active, finalized_at)
            VALUES (?, 1, '')
            ON CONFLICT(chat_id) DO UPDATE SET is_active = 1, finalized_at = ''
        """, (TARGET_CHAT_ID,))
        conn.commit()

    intro = (
        f"🚀 {EVENT_TITLE} IS NOW LIVE!\n"
        f"🏠 Group: {GROUP_NAME} ({GROUP_HANDLE})\n"
        f"🗓 Window: Dec 6, 12:00 AM – Dec 25, 6:00 PM PHT\n"
        f"🏆 Top Inviter Grand Prize: {GRAND_PRIZE} (Min. {MIN_TOP_INVITER_QUALIFICATION} valid invites)\n"
        f"🦆 Duck Race: {DUCK_ENTRY_STEP} valid member adds = 1 Duck Entry\n\n"
        f"🖼 Wear the Official MD515 Xmas 2026 Frame via {PFP_BOT_HANDLE} (Turn any selfie, avatar, or image into a X-mas Edition framed PFP in seconds)!\n\n"
        f"• Use /invitelink to get your personal invite link in DM\n"
        f"• Use /mystats to check your score, qualification & ducks\n"
        f"• Use /leaderboard to check the current standings"
    )
    bot.send_message(TARGET_CHAT_ID, intro)


# ============================================================================
# REGULAR + SUPER ADMIN COMMANDS
# ============================================================================


@bot.message_handler(commands=["audit"])
def handle_audit(msg):
    record_user_profile(msg.from_user)
    if not is_regular_or_super_admin(msg.from_user.id):
        bot.reply_to(msg, f"Only {GROUP_NAME} admins can run retention audits.")
        return

    bot.reply_to(msg, "⏳ Auditing active referrals against group membership...")
    checked, removed = run_retention_sweep()
    bot.reply_to(
        msg,
        f"✅ Mid-Event Retention Audit Complete!\n"
        f"• Checked: {checked} active referral(s)\n"
        f"• Deducted (Left/Kicked): {removed} referral(s)\n"
        f"• Event remains live.",
    )


@bot.message_handler(commands=["ducklist"])
def handle_ducklist(msg):
    record_user_profile(msg.from_user)
    if not is_regular_or_super_admin(msg.from_user.id):
        bot.reply_to(msg, f"Only {GROUP_NAME} admins can generate the Duck Race roster.")
        return

    eligible_users, duck_lines, plain_lines = get_duck_race_roster()
    if not duck_lines:
        bot.reply_to(msg, f"No participants have reached {DUCK_ENTRY_STEP} valid invites yet.")
        return

    header = (
        f"🦆 MD515 DUCK RACE ROSTER\n"
        f"• Qualified Participants: {eligible_users}\n"
        f"• Total Duck Entries: {len(duck_lines)}\n"
        f"• Tip: Copy the plain block below straight into your Duck Race tool (or run /duck_draw preview for the built-in backup draw)."
    )
    plain_body = "\n".join(plain_lines)

    target_dm = msg.from_user.id
    try:
        bot.send_message(target_dm, header)
        if len(plain_body) <= 3800:
            bot.send_message(target_dm, plain_body)
        else:
            bio = io.BytesIO(plain_body.encode("utf-8"))
            bio.name = "md515_ducklist.txt"
            bot.send_document(target_dm, bio, caption="Copy-paste Duck Race entry list (1 duck per line)")

        if msg.chat.type != "private":
            bot.reply_to(msg, "📩 Duck Race copy-paste roster sent to your DM!")
    except apihelper.ApiTelegramException:
        bot.reply_to(msg, f"⚠️ Please start @{BOT_USERNAME} in DM first so I can send you the Duck Race list.")


@bot.message_handler(commands=["duck_draw"])
def handle_duck_draw(msg):
    """
    Automated backup Duck Race draw (picks 7 unique winners, lowest->highest: ₱50x4, ₱100x3).
    Usage:
      /duck_draw preview  -> Test shuffle without saving
      /duck_draw save     -> Run draw and save winners into Duck Race slots
      /duck_draw post     -> (Super Admin) Post saved Duck Race winners to the group chat
    """
    record_user_profile(msg.from_user)
    if str(msg.chat.id) != TARGET_CHAT_ID and msg.chat.type != "private":
        return
    if not is_regular_or_super_admin(msg.from_user.id):
        bot.reply_to(msg, f"Only {GROUP_NAME} admins can run the backup Duck Race draw.")
        return

    parts = (msg.text or "").split()
    mode = parts[1].lower().strip() if len(parts) > 1 else "preview"

    if mode == "post":
        if not is_super_admin(msg.from_user.id):
            bot.reply_to(msg, "Only Super Admins can post the Duck Race winners to the group chat.")
            return
        rows = get_winners_by_category().get("duck_race", [])
        filled = [r for r in rows if r.get("username")]
        if not filled:
            bot.reply_to(msg, "No Duck Race winners saved yet. Run /duck_draw save or /setwinners first.")
            return
        lines = [
            "🦆🏁 MD515 DUCK RACE — OFFICIAL WINNERS 🏁🦆",
            f"Group: {GROUP_NAME} ({GROUP_HANDLE})",
            "Prizes listed lowest to highest:",
            "",
        ]
        for r in rows:
            lines.append(f"  • ₱{int(r['prize_amount'])} — {r['username'] or 'Pending'}")
        lines.append("")
        lines.append(f"📩 Winners: Please DM @{BOT_USERNAME} with /payout GCash | Full Name | 09XXXXXXXXX (or Maya).")
        bot.send_message(TARGET_CHAT_ID, "\n".join(lines))
        bot.reply_to(msg, "📢 Duck Race winners posted to the group chat!")
        return

    eligible_users, _, plain_lines = get_duck_race_roster()
    if not plain_lines:
        bot.reply_to(msg, f"No participants have reached {DUCK_ENTRY_STEP} valid invites yet.")
        return

    prizes = WINNER_CATEGORIES["duck_race"]["prizes"]
    picked = draw_unique_duck_winners(plain_lines, count=len(prizes))

    if mode == "save":
        save_category_winners("duck_race", picked, str(msg.from_user.id))
        title = "🦆✅ BACKUP DUCK RACE DRAW SAVED (LOWEST → HIGHEST)"
        footer = (
            "Saved directly to the Duck Race winner slots!\n"
            "• Check /winners or /winners_summary\n"
            "• Super Admin can run /duck_draw post to announce in the group chat."
        )
    else:
        title = "🦆🎲 BACKUP DUCK RACE DRAW — PREVIEW (NOT SAVED)"
        footer = (
            "Nothing was saved yet.\n"
            "• Run /duck_draw save to lock in a fresh official draw.\n"
            "• Or use your co-admin's manual draw and paste winners with /setwinners."
        )

    lines = [
        title,
        f"• Qualified Participants: {eligible_users} | Total Ducks: {len(plain_lines)}",
        "",
    ]
    for idx, prize in enumerate(prizes):
        uname = picked[idx] if idx < len(picked) else "No more unique participants"
        lines.append(f"  • ₱{prize} — {uname}")
    lines.append("")
    lines.append(footer)
    bot.reply_to(msg, "\n".join(lines))



@bot.message_handler(commands=["backup"])
def handle_backup(msg):
    record_user_profile(msg.from_user)
    if not is_regular_or_super_admin(msg.from_user.id):
        bot.reply_to(msg, f"Only {GROUP_NAME} admins can export backups.")
        return

    target_dm = msg.from_user.id
    try:
        # 1. Standings CSV
        standings_buf = io.StringIO()
        writer = csv.writer(standings_buf)
        writer.writerow(["User ID", "Display Name", "Handle", "Organic Active", "Admin Bonus", "Total Valid", "Duck Entries", "26+ Qualified"])
        with db_lock:
            cur = conn.cursor()
            cur.execute("SELECT * FROM user_links WHERE chat_id = ?", (TARGET_CHAT_ID,))
            links = cur.fetchall()
            cur.execute("SELECT * FROM pending_adjustments WHERE chat_id = ?", (TARGET_CHAT_ID,))
            pending_rows = cur.fetchall()

        for row in links:
            uid = row["user_id"]
            counts = get_referral_counts(uid)
            valid = counts["total_valid"]
            writer.writerow([
                uid,
                row["display_name"] or row["username"],
                row["username"],
                counts["active"],
                counts["bonus"],
                valid,
                valid // DUCK_ENTRY_STEP,
                "YES" if valid >= MIN_TOP_INVITER_QUALIFICATION else "NO",
            ])

        for p in pending_rows:
            valid = int(p["bonus_invites"])
            writer.writerow([
                f"pending:{p['username_lower']}",
                p["display_username"],
                p["display_username"],
                0,
                valid,
                valid,
                valid // DUCK_ENTRY_STEP,
                "YES" if valid >= MIN_TOP_INVITER_QUALIFICATION else "NO",
            ])

        s_bytes = io.BytesIO(standings_buf.getvalue().encode("utf-8"))
        s_bytes.name = "md515_standings.csv"

        # 2. Referrals CSV
        ref_buf = io.StringIO()
        rwriter = csv.writer(ref_buf)
        rwriter.writerow(["Invitee ID", "Invitee Name", "Inviter ID", "Status", "Joined At (PHT)"])
        with db_lock:
            cur = conn.cursor()
            cur.execute("SELECT * FROM referrals WHERE chat_id = ? ORDER BY joined_at DESC", (TARGET_CHAT_ID,))
            refs = cur.fetchall()
        for r in refs:
            dt_str = datetime.fromtimestamp(r["joined_at"], tz=TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")
            rwriter.writerow([r["invitee_id"], r["invitee_name"], r["inviter_id"], r["status"], dt_str])
        r_bytes = io.BytesIO(ref_buf.getvalue().encode("utf-8"))
        r_bytes.name = "md515_referrals.csv"

        # 3. Winners & Payouts CSV
        win_buf = io.StringIO()
        wwriter = csv.writer(win_buf)
        wwriter.writerow(["Category", "Rank (Low->High)", "Prize (PHP)", "Username", "Wallet", "Account Name", "Account Number", "Payout Info Status", "Paid Status", "Paid At (PHT)"])
        grouped = get_winners_by_category()
        payouts = get_payouts_map()
        for cat_key in WINNER_CATEGORY_ORDER:
            short = WINNER_CATEGORIES[cat_key]["short"]
            for row in grouped.get(cat_key, []):
                uname = row["username"]
                payout = payouts.get(row["username_lower"]) if row["username_lower"] else None
                wwriter.writerow([
                    short,
                    row["rank_order"],
                    row["prize_amount"],
                    uname or "PENDING",
                    (payout.get("wallet_type") or "GCash/Maya") if payout else "",
                    payout["gcash_name"] if payout else "",
                    payout["gcash_number"] if payout else "",
                    "SUBMITTED" if payout else ("PENDING" if uname else "NO WINNER"),
                    "PAID" if int(row.get("is_paid") or 0) == 1 else "UNPAID",
                    datetime.fromtimestamp(int(row["paid_at"]), tz=TIMEZONE).strftime("%Y-%m-%d %H:%M:%S") if int(row.get("paid_at") or 0) > 0 else "",
                ])
        w_bytes = io.BytesIO(win_buf.getvalue().encode("utf-8"))
        w_bytes.name = "md515_winners_payouts.csv"

        bot.send_document(target_dm, s_bytes, caption="📊 MD515 Standings CSV")
        bot.send_document(target_dm, r_bytes, caption="📋 MD515 Full Referral Logs CSV")
        bot.send_document(target_dm, w_bytes, caption="🏆 MD515 Winners & GCash Payouts CSV")
        if os.path.exists(DB_PATH):
            with open(DB_PATH, "rb") as db_file:
                bot.send_document(target_dm, db_file, caption="🗄 MD515 SQLite Database Backup")

        if msg.chat.type != "private":
            bot.reply_to(msg, "📩 Database and CSV backups have been sent to your DM!")
    except apihelper.ApiTelegramException:
        bot.reply_to(msg, f"⚠️ Please start @{BOT_USERNAME} in DM first so I can send your backup files.")

@bot.message_handler(commands=["end_event"])
def handle_end_event(msg):
    record_user_profile(msg.from_user)
    if str(msg.chat.id) != TARGET_CHAT_ID and msg.chat.type != "private":
        return
    if not is_regular_or_super_admin(msg.from_user.id):
        bot.reply_to(msg, f"Only {GROUP_NAME} admins can end the invite event.")
        return

    bot.reply_to(msg, "⏳ Auditing all invited members to verify retention...")
    finalize_event(is_automatic=False)


@bot.message_handler(commands=["inspect_user"])
def handle_inspect_user(msg):
    record_user_profile(msg.from_user)
    if str(msg.chat.id) != TARGET_CHAT_ID and msg.chat.type != "private":
        return
    if not is_regular_or_super_admin(msg.from_user.id):
        bot.reply_to(msg, f"Only {GROUP_NAME} admins can inspect users.")
        return

    args = (msg.text or "").split()[1:]
    target_id, label, _ = resolve_target_user(msg, args)
    if not target_id:
        bot.reply_to(
            msg,
            "Usage: Reply to a user's message with /inspect_user, or run:\n"
            "/inspect_user @username\n"
            "/inspect_user 123456789",
        )
        return

    link_row = get_user_link(target_id)
    counts = get_referral_counts(target_id)

    with db_lock:
        cur = conn.cursor()
        cur.execute(
            "SELECT inviter_id, status FROM referrals WHERE chat_id = ? AND invitee_id = ?",
            (TARGET_CHAT_ID, target_id),
        )
        invited_by_row = cur.fetchone()

        cur.execute("""
            SELECT invitee_id, invitee_name, status, joined_at
            FROM referrals
            WHERE chat_id = ? AND inviter_id = ?
            ORDER BY joined_at ASC
        """, (TARGET_CHAT_ID, target_id))
        all_referred = cur.fetchall()

    invited_by_text = "Direct / Organic (Not via event link)"
    if invited_by_row:
        inv_link = get_user_link(invited_by_row["inviter_id"])
        inv_name = (inv_link["display_name"] or inv_link["username"]) if inv_link else f"User {invited_by_row['inviter_id']}"
        invited_by_text = f"{inv_name} ({invited_by_row['inviter_id']}) — status: {invited_by_row['status']}"

    display_name = ((link_row["display_name"] or link_row["username"]) if link_row else None) or label or f"User {target_id}"
    if link_row and link_row["is_disqualified"]:
        status_banner = f"🚫 DISQUALIFIED (Reason: {link_row['disqualify_reason'] or 'N/A'})"
    else:
        status_banner = "✅ Eligible"

    # Suspicious Account Flag Analysis
    flags = []
    active_refs = [r for r in all_referred if r["status"] == "active"]
    no_username_cnt = sum(1 for r in active_refs if "@" not in (r["invitee_name"] or ""))
    if no_username_cnt >= 3:
        flags.append(f"⚠️ {no_username_cnt} active referrals have no @username")

    join_times = [int(r["joined_at"]) for r in all_referred]
    rapid_cluster = False
    for i in range(len(join_times) - 2):
        if join_times[i + 2] - join_times[i] <= 120:
            rapid_cluster = True
            break
    if rapid_cluster:
        flags.append("⚠️ Rapid cluster joins detected (3+ joins within 2 mins)")

    total_refs = len(all_referred)
    if total_refs >= 4 and (counts["left"] / total_refs) > 0.5:
        flags.append(f"⚠️ High drop-off rate ({counts['left']}/{total_refs} left group)")

    duck_entries = counts["total_valid"] // DUCK_ENTRY_STEP
    qual_badge = "Qualified (26+)" if counts["total_valid"] >= MIN_TOP_INVITER_QUALIFICATION else "Not Qualified (<26)"

    lines = [
        f"🔍 MD515 ADMIN AUDIT — {display_name} (ID: {target_id})",
        f"Account Status: {status_banner}",
        f"Top Inviter: {qual_badge} | Duck Entries: {duck_entries}",
        f"Invited By: {invited_by_text}",
        f"Invite Link: {link_row['invite_link'] if (link_row and link_row['invite_link']) else 'None generated'}",
    ]

    if flags:
        lines.append("\n🚩 SUSPICIOUS FLAGS:")
        lines.extend(flags)

    lines.extend([
        "",
        "Referral Breakdown:",
        f"• Active: {counts['active']} | Admin Bonus: {counts['bonus']:+d} | Total Valid: {counts['total_valid']}",
        f"• Left/Kicked: {counts['left']} | Disqualified: {counts['disqualified']}",
    ])

    latest_15 = list(reversed(all_referred))[:15]
    if latest_15:
        lines.append("\nLatest Referred Members (up to 15):")
        icons = {"active": "✅", "left": "❌", "disqualified": "⛔"}
        for item in latest_15:
            icon = icons.get(item["status"], "•")
            dt_str = datetime.fromtimestamp(item["joined_at"], tz=TIMEZONE).strftime("%m-%d %H:%M PHT")
            lines.append(f"{icon} {item['invitee_name']} ({item['invitee_id']}) — {item['status']} [{dt_str}]")
    else:
        lines.append("\nNo referrals recorded for this user.")

    bot.reply_to(msg, "\n".join(lines))


@bot.message_handler(commands=["disqualify"])
def handle_disqualify(msg):
    record_user_profile(msg.from_user)
    if str(msg.chat.id) != TARGET_CHAT_ID and msg.chat.type != "private":
        return
    if not is_regular_or_super_admin(msg.from_user.id):
        bot.reply_to(msg, f"Only {GROUP_NAME} admins can disqualify users.")
        return

    args = (msg.text or "").split()[1:]
    target_id, label, next_idx = resolve_target_user(msg, args)
    if not target_id:
        bot.reply_to(
            msg,
            "Usage: Reply to a user's message with /disqualify [reason], or run:\n"
            "/disqualify @username [reason]\n"
            "/disqualify 123456789 [reason]",
        )
        return

    if is_regular_or_super_admin(int(target_id)):
        bot.reply_to(msg, f"Cannot disqualify a {GROUP_NAME} administrator.")
        return

    reason = " ".join(args[next_idx:]).strip() if len(args) > next_idx else "Violation of MD515 Xmas Event rules"
    existing = get_user_link(target_id)
    short_u = existing["username"] if existing else label
    display_name = ((existing["display_name"] or existing["username"]) if existing else None) or label or f"User {target_id}"
    old_link = existing["invite_link"] if existing else ""

    upsert_user_link(target_id, short_u, display_name, "", 1, reason)

    with db_lock:
        cur = conn.cursor()
        cur.execute("""
            UPDATE referrals
            SET status = 'disqualified'
            WHERE chat_id = ? AND inviter_id = ? AND status = 'active'
        """, (TARGET_CHAT_ID, target_id))
        invalidated = cur.rowcount
        conn.commit()

    revoked_note = ""
    if old_link:
        try:
            bot.revoke_chat_invite_link(TARGET_CHAT_ID, old_link)
            revoked_note = " and revoked their invite link"
        except Exception:
            revoked_note = " (invite link already inactive)"

    bot.reply_to(
        msg,
        f"⛔ Disqualified {display_name} (ID: {target_id}).\n"
        f"• Invalidated {invalidated} referral(s){revoked_note}.\n"
        f"• Reason: {reason}",
    )


@bot.message_handler(commands=["undisqualify"])
def handle_undisqualify(msg):
    record_user_profile(msg.from_user)
    if str(msg.chat.id) != TARGET_CHAT_ID and msg.chat.type != "private":
        return
    if not is_regular_or_super_admin(msg.from_user.id):
        bot.reply_to(msg, f"Only {GROUP_NAME} admins can reinstate users.")
        return

    args = (msg.text or "").split()[1:]
    target_id, label, _ = resolve_target_user(msg, args)
    if not target_id:
        bot.reply_to(
            msg,
            "Usage: Reply to a user's message with /undisqualify, or run:\n"
            "/undisqualify @username\n"
            "/undisqualify 123456789",
        )
        return

    existing = get_user_link(target_id)
    if not existing or not existing["is_disqualified"]:
        bot.reply_to(msg, "That user is not currently disqualified.")
        return

    display_name = existing["display_name"] or existing["username"] or label or f"User {target_id}"
    upsert_user_link(target_id, existing["username"], display_name, "", 0, "")

    with db_lock:
        cur = conn.cursor()
        cur.execute(
            "SELECT invitee_id FROM referrals WHERE chat_id = ? AND inviter_id = ? AND status = 'disqualified'",
            (TARGET_CHAT_ID, target_id),
        )
        dq_rows = cur.fetchall()

    restored = 0
    with db_lock:
        cur = conn.cursor()
        for r in dq_rows:
            inv_id = r["invitee_id"]
            new_status = "active" if check_still_in_group(inv_id) else "left"
            cur.execute(
                "UPDATE referrals SET status = ? WHERE chat_id = ? AND invitee_id = ?",
                (new_status, TARGET_CHAT_ID, inv_id),
            )
            if new_status == "active":
                restored += 1
        conn.commit()

    bot.reply_to(
        msg,
        f"✅ Reinstated {display_name} (ID: {target_id}).\n"
        f"• Restored {restored} verified retained referral(s).\n"
        f"• They can run /invitelink to generate a fresh invite link.",
    )



# ============================================================================
# ADMIN WINNER & PAYOUT COMMANDS
# ============================================================================

@bot.message_handler(commands=["setwinners"])
def handle_setwinners(msg):
    record_user_profile(msg.from_user)
    if str(msg.chat.id) != TARGET_CHAT_ID and msg.chat.type != "private":
        return
    if not is_regular_or_super_admin(msg.from_user.id):
        bot.reply_to(msg, f"Only {GROUP_NAME} admins can set winners.")
        return

    parsed, warnings = parse_winners_bulk_input(msg.text or "")
    if not parsed:
        guide = (
            "Paste winners in ONE message (lowest prize to highest):\n\n"
            "/setwinners\n"
            "MD FRAME\n"
            "@winner_50_1\n"
            "@winner_50_2\n"
            "@winner_50_3\n"
            "@winner_100\n"
            "@winner_250\n"
            "@winner_500\n\n"
            "DUCK RACE\n"
            "@duck_50_1\n"
            "@duck_50_2\n"
            "@duck_50_3\n"
            "@duck_50_4\n"
            "@duck_100_1\n"
            "@duck_100_2\n"
            "@duck_100_3\n\n"
            "Tip: You can paste just one category at a time without overwriting the others."
        )
        bot.reply_to(msg, guide)
        return

    confirm_lines = ["✅ WINNERS UPDATED (LOWEST → HIGHEST)", ""]
    for cat_key, handles in parsed.items():
        meta = WINNER_CATEGORIES[cat_key]
        expected = len(meta["prizes"])
        save_category_winners(cat_key, handles, str(msg.from_user.id))
        confirm_lines.append(f"🎁 {meta['title']} ({min(len(handles), expected)}/{expected} filled):")
        for idx, prize in enumerate(meta["prizes"]):
            uname = handles[idx] if idx < len(handles) else "Pending"
            confirm_lines.append(f"  • ₱{prize} — {uname}")
        if len(handles) > expected:
            confirm_lines.append(f"  ⚠️ Ignored {len(handles) - expected} extra line(s) beyond {expected} slots.")
        confirm_lines.append("")

    if warnings:
        confirm_lines.append("⚠️ Warnings:")
        for w in warnings[:5]:
            confirm_lines.append(f"  • {w}")

    confirm_lines.append("Use /winners to view all, /winners_summary for summary, or /announce_winners to post in GC.")
    bot.reply_to(msg, "\n".join(confirm_lines))


@bot.message_handler(commands=["announce_winners"])
def handle_announce_winners(msg):
    record_user_profile(msg.from_user)
    if not is_super_admin(msg.from_user.id):
        bot.reply_to(msg, "Only Super Admins can post the grand winner announcement to the group.")
        return

    text = build_winners_detailed_text(for_announcement=True)
    try:
        bot.send_message(TARGET_CHAT_ID, text)
        bot.reply_to(msg, "📢 Grand winner announcement posted to the group!")
    except apihelper.ApiTelegramException as e:
        bot.reply_to(msg, f"⚠️ Failed to post announcement: {e}")


@bot.message_handler(commands=["payouts"])
def handle_payouts_summary(msg):
    record_user_profile(msg.from_user)
    if not is_regular_or_super_admin(msg.from_user.id):
        bot.reply_to(msg, f"Only {GROUP_NAME} admins can view payout details.")
        return

    text = build_payouts_summary_text()
    try:
        send_chunked(msg.from_user.id, text, reply_to_msg=msg if msg.chat.type == "private" else None)
        if msg.chat.type != "private":
            bot.reply_to(msg, "📩 Payout summary (with GCash details) sent privately to your DM!")
    except apihelper.ApiTelegramException:
        bot.reply_to(msg, f"⚠️ Please start @{BOT_USERNAME} in DM first so I can send GCash payout details privately.")


@bot.message_handler(commands=["payouts_breakdown"])
def handle_payouts_breakdown(msg):
    record_user_profile(msg.from_user)
    if not is_regular_or_super_admin(msg.from_user.id):
        bot.reply_to(msg, f"Only {GROUP_NAME} admins can view payout details.")
        return

    text = build_payouts_breakdown_text()
    try:
        send_chunked(msg.from_user.id, text, reply_to_msg=msg if msg.chat.type == "private" else None)
        if msg.chat.type != "private":
            bot.reply_to(msg, "📩 Category-by-category payout breakdown sent privately to your DM!")
    except apihelper.ApiTelegramException:
        bot.reply_to(msg, f"⚠️ Please start @{BOT_USERNAME} in DM first so I can send GCash payout details privately.")

def _run_paid_flag_command(msg, cmd_name: str, paid_flag: int):
    record_user_profile(msg.from_user)
    if str(msg.chat.id) != TARGET_CHAT_ID and msg.chat.type != "private":
        return
    if not is_regular_or_super_admin(msg.from_user.id):
        bot.reply_to(msg, f"Only {GROUP_NAME} admins can update payout status.")
        return

    actions = parse_paid_command_input(msg.text or "", cmd_name)
    if not actions:
        label = "paid" if paid_flag else "unpaid"
        guide = (
            f"Mark prizes as {label} using any of these:\n\n"
            f"• /{cmd_name} all — Mark ALL winners\n"
            f"• /{cmd_name} xmas carol — Mark entire category\n"
            f"• /{cmd_name} xmas carol @user1 @user2 — Specific winners in a category\n"
            f"• /{cmd_name} @user1 @user2 — Specific winners (all their prizes)\n\n"
            f"Or paste multiple categories:\n"
            f"/{cmd_name}\n"
            f"MD FRAME\n"
            f"@user1\n"
            f"DUCK RACE\n"
            f"@user2"
        )
        bot.reply_to(msg, guide)
        return

    # Snapshot which slots are currently unpaid so auto-receipts only fire on newly paid slots
    pre_unpaid_slots = []
    if paid_flag:
        with db_lock:
            cur = conn.cursor()
            cur.execute("""
                SELECT category, prize_amount, username, username_lower
                FROM event_winners
                WHERE username_lower != '' AND is_paid = 0
            """)
            pre_unpaid_slots = [dict(r) for r in cur.fetchall()]

    total_updated = 0
    lines = ["💸 MARKED AS PAID:" if paid_flag else "↩️ REVERTED TO UNPAID:", ""]
    for act in actions:
        count = set_paid_status(
            paid_flag=paid_flag,
            admin_user_id=str(msg.from_user.id),
            mode=act["mode"],
            category_key=act["category_key"],
            handles=act["handles"],
        )
        total_updated += count
        if act["mode"] == "all":
            lines.append(f"• ALL winners — {count} slot(s) updated")
        elif act["mode"] == "category":
            cat_title = WINNER_CATEGORIES[act["category_key"]]["short"]
            lines.append(f"• {cat_title} (entire category) — {count} slot(s) updated")
        elif act["mode"] == "category_users":
            cat_title = WINNER_CATEGORIES[act["category_key"]]["short"]
            lines.append(f"• {cat_title}: {', '.join(act['handles'])} — {count} slot(s) updated")
        else:
            lines.append(f"• {', '.join(act['handles'])} (all categories) — {count} slot(s) updated")

    lines.append("")
    lines.append(f"Total slots updated: {total_updated}")
    if total_updated == 0:
        lines.append("⚠️ No matching assigned winner slots found. Check usernames or run /winners first.")
    # Auto-send payment receipt DM to winners newly marked as PAID
    if paid_flag and total_updated > 0 and pre_unpaid_slots:
        with db_lock:
            cur = conn.cursor()
            cur.execute("""
                SELECT category, prize_amount, username, username_lower
                FROM event_winners
                WHERE username_lower != '' AND is_paid = 1
            """)
            now_paid_set = {(r["category"], r["username_lower"], int(r["prize_amount"])) for r in cur.fetchall()}

        newly_paid_by_user = {}
        for slot in pre_unpaid_slots:
            key = (slot["category"], slot["username_lower"], int(slot["prize_amount"]))
            if key in now_paid_set:
                newly_paid_by_user.setdefault(slot["username_lower"], {
                    "username": slot["username"],
                    "items": [],
                    "total": 0,
                })
                cat_short = WINNER_CATEGORIES[slot["category"]]["short"]
                prize = int(slot["prize_amount"])
                newly_paid_by_user[slot["username_lower"]]["items"].append(f"{cat_short} (₱{prize})")
                newly_paid_by_user[slot["username_lower"]]["total"] += prize

        dm_sent = 0
        dm_failed = []
        for uname_lower, info in newly_paid_by_user.items():
            uid = resolve_winner_dm_target_id(uname_lower)
            if not uid:
                dm_failed.append(info["username"])
                continue
            receipt_text = (
                f"💸 PAYMENT SENT — {GROUP_NAME}\n\n"
                f"Hi {info['username']}! Your prize has been marked as PAID:\n"
                f"• {', '.join(info['items'])}\n"
                f"• Total Sent: ₱{info['total']:,}\n\n"
                "Thank you for joining the MD515 Xmas Event! Merry Christmas & Happy New Year! 🎄✨"
            )
            try:
                bot.send_message(uid, receipt_text)
                dm_sent += 1
            except Exception:
                dm_failed.append(info["username"])

        lines.append(f"📩 Auto-receipt DMs: {dm_sent} sent" + (f" | {len(dm_failed)} unreachable ({', '.join(dm_failed)})" if dm_failed else ""))

    lines.append("Use /payouts or /payouts_breakdown to verify.")
    bot.reply_to(msg, "\n".join(lines))


@bot.message_handler(commands=["markpaid"])
def handle_markpaid(msg):
    _run_paid_flag_command(msg, "markpaid", 1)


@bot.message_handler(commands=["unmarkpaid"])
def handle_unmarkpaid(msg):
    _run_paid_flag_command(msg, "unmarkpaid", 0)


@bot.message_handler(commands=["dm_congrats"])
def handle_dm_congrats(msg):
    record_user_profile(msg.from_user)
    if not is_super_admin(msg.from_user.id):
        bot.reply_to(msg, "⛔ Only Super Admins can send congratulatory DMs to all winners.")
        return

    parts = (msg.text or "").split()
    is_preview = len(parts) > 1 and parts[1].lower() == "preview"
    winners = get_summarized_winners()
    if not winners:
        bot.reply_to(msg, "No winners recorded yet.")
        return

    reachable = []
    unreachable = []
    for w in winners:
        uid = resolve_winner_dm_target_id(w["username_lower"])
        if uid:
            reachable.append((w, uid))
        else:
            unreachable.append(w["username"])

    if is_preview:
        sample = reachable[0][0] if reachable else winners[0]
        payout_note = (
            ""
            if sample["all_paid"]
            else f"\n\n📩 To claim your prize, reply here with:\n/payout GCash | Full Name | 09XXXXXXXXX\n(or replace GCash with Maya)"
        )
        preview_lines = [
            "👀 /dm_congrats PREVIEW (no DMs sent yet)",
            f"• Total winners: {len(winners)}",
            f"• Reachable via DM: {len(reachable)}",
            f"• Haven't started bot yet: {len(unreachable)}" + (f" ({', '.join(unreachable)})" if unreachable else ""),
            "",
            "Sample message:",
            f"🎄🎉 Congratulations, {sample['username']}! You won ₱{sample['total_prize']:,} ({', '.join(sample['wins'])}) in the {GROUP_NAME} Xmas Event!{payout_note}",
            "",
            "Send /dm_congrats (without 'preview') to blast these DMs.",
        ]
        bot.reply_to(msg, "\n".join(preview_lines))
        return

    sent = []
    failed = list(unreachable)
    for w, uid in reachable:
        if w["all_paid"]:
            payout_line = "\n\n💸 Your prize has already been marked as PAID—enjoy! If anything looks off, just message an admin."
        else:
            payout_line = (
                f"\n\n📩 To receive your prize (₱{w['unpaid_total']:,} remaining), please reply here with your GCash or Maya details:\n"
                "/payout GCash | Full Name | 09XXXXXXXXX\n"
                "/payout Maya | Full Name | 09XXXXXXXXX"
            )
        dm_text = (
            f"🎄🎉 Congratulations, {w['username']}!\n\n"
            f"Thank you for being part of the {GROUP_NAME} Xmas Event 2026! Here are your recorded winnings:\n"
            f"• {', '.join(w['wins'])}\n"
            f"• Total Prize: ₱{w['total_prize']:,}{payout_line}\n\n"
            "Merry Christmas and a winning 2026! ✨"
        )
        try:
            bot.send_message(uid, dm_text)
            sent.append(w["username"])
            time.sleep(0.08)
        except Exception:
            failed.append(w["username"])

    report = [
        "📨 /dm_congrats COMPLETE",
        f"✅ Sent: {len(sent)}",
        f"⚠️ Could not DM: {len(failed)}" + (f"\n  {', '.join(failed)}" if failed else ""),
    ]
    if failed:
        report.append("\nTip: Run /tag_pending to get one compact GC tag list for unpaid winners who couldn't be DMed.")
    bot.reply_to(msg, "\n".join(report))


@bot.message_handler(commands=["dm_followup"])
def handle_dm_followup(msg):
    record_user_profile(msg.from_user)
    if not is_super_admin(msg.from_user.id):
        bot.reply_to(msg, "⛔ Only Super Admins can send payout follow-up DMs.")
        return

    parts = (msg.text or "").split()
    is_preview = len(parts) > 1 and parts[1].lower() == "preview"
    targets = [w for w in get_summarized_winners() if not w["all_paid"] and not w["payout"]]
    if not targets:
        bot.reply_to(msg, "✅ No unpaid winners are missing GCash/Maya details!")
        return

    reachable = []
    unreachable = []
    for w in targets:
        uid = resolve_winner_dm_target_id(w["username_lower"])
        if uid:
            reachable.append((w, uid))
        else:
            unreachable.append(w["username"])

    if is_preview:
        lines = [
            "👀 /dm_followup PREVIEW (no DMs sent yet)",
            f"• Unpaid winners missing GCash/Maya: {len(targets)}",
            f"• Reachable via DM: {len(reachable)}",
            f"• Haven't started bot yet: {len(unreachable)}" + (f" ({', '.join(unreachable)})" if unreachable else ""),
            "",
            "Send /dm_followup (without 'preview') to send the reminder DMs.",
        ]
        bot.reply_to(msg, "\n".join(lines))
        return

    sent = []
    failed = list(unreachable)
    for w, uid in reachable:
        dm_text = (
            f"⏰ Friendly reminder, {w['username']}!\n\n"
            f"We're wrapping up payouts for the {GROUP_NAME} Xmas Event and still need your GCash or Maya details "
            f"for your remaining prize (₱{w['unpaid_total']:,}: {', '.join(w['unpaid_wins'])}).\n\n"
            "Please reply right here with:\n"
            "/payout GCash | Full Name | 09XXXXXXXXX\n"
            "or\n"
            "/payout Maya | Full Name | 09XXXXXXXXX\n\n"
            "Thank you! 🎄"
        )
        try:
            bot.send_message(uid, dm_text)
            sent.append(w["username"])
            time.sleep(0.08)
        except Exception:
            failed.append(w["username"])

    report = [
        "📨 /dm_followup COMPLETE",
        f"✅ Sent: {len(sent)}",
        f"⚠️ Could not DM: {len(failed)}" + (f"\n  {', '.join(failed)}" if failed else ""),
    ]
    if failed:
        report.append("\nTip: Run /tag_pending for a single GC-ready tag message.")
    bot.reply_to(msg, "\n".join(report))


@bot.message_handler(commands=["tag_pending"])
def handle_tag_pending(msg):
    record_user_profile(msg.from_user)
    if not is_regular_or_super_admin(msg.from_user.id):
        bot.reply_to(msg, f"Only {GROUP_NAME} admins can generate the pending payout tag list.")
        return

    targets = [w for w in get_summarized_winners() if not w["all_paid"] and not w["payout"]]
    if not targets:
        bot.reply_to(msg, "✅ All unpaid winners have already submitted GCash/Maya details!")
        return

    tags = " ".join(w["username"] for w in targets)
    text = (
        f"📩 Reminder for our remaining unpaid MD515 Xmas Event winners!\n\n"
        f"{tags}\n\n"
        f"Please DM @{BOT_USERNAME} (tap Start first) and send your GCash or Maya details:\n"
        f"/payout GCash | Full Name | 09XXXXXXXXX\n"
        f"/payout Maya | Full Name | 09XXXXXXXXX"
    )
    bot.reply_to(msg, text)


@bot.message_handler(commands=["closing_recap"])
def handle_closing_recap(msg):
    record_user_profile(msg.from_user)
    if not is_super_admin(msg.from_user.id):
        bot.reply_to(msg, "⛔ Only Super Admins can post the closing recap banner to the group chat.")
        return

    grouped = get_winners_by_category()
    standings = compute_standings()
    total_valid_invites = sum(int(r["valid_count"]) for r in standings)

    # Compact caption (stays safely under Telegram's 1,024-char photo caption limit; intentionally omits total prize pool)
    cat_lines = []
    for cat_key in WINNER_CATEGORY_ORDER:
        meta = WINNER_CATEGORIES[cat_key]
        rows = [r["username"] for r in grouped.get(cat_key, []) if r.get("username")]
        if rows:
            cat_lines.append(f"• {meta['short']}: {', '.join(rows)}")
        else:
            cat_lines.append(f"• {meta['short']}: To be announced")

    caption = (
        f"🎄✨ THANK YOU, {GROUP_NAME}! ✨🎄\n"
        "That's a wrap on our MD515 Xmas Event 2026!\n\n"
        f"📈 Total Verified Invites: {total_valid_invites}\n"
        "🎁 Categories Covered:\n"
        + "\n".join(cat_lines)
        + "\n• Plus our impromptu free cash-ins / free deposits throughout the season!\n\n"
        "Thank you to everyone who invited friends, joined the challenges, sang, raced, and kept the energy alive. "
        "Wishing you and your loved ones a Merry Christmas and a winning 2026! 🥂🎁"
    )

    try:
        if os.path.exists(CLOSING_BANNER_PATH) and len(caption) <= 1024:
            with open(CLOSING_BANNER_PATH, "rb") as photo:
                bot.send_photo(TARGET_CHAT_ID, photo, caption=caption)
        else:
            if os.path.exists(CLOSING_BANNER_PATH):
                with open(CLOSING_BANNER_PATH, "rb") as photo:
                    bot.send_photo(TARGET_CHAT_ID, photo)
            bot.send_message(TARGET_CHAT_ID, caption)
        bot.reply_to(msg, "🎉 Closing recap banner posted to the group chat!")
    except apihelper.ApiTelegramException as e:
        bot.reply_to(msg, f"⚠️ Failed to post closing recap: {e}")

# ============================================================================
# MEMBER JOIN & LEAVE TRACKING
# ============================================================================

@bot.chat_member_handler()
def handle_chat_member_update(update: types.ChatMemberUpdated):
    if str(update.chat.id) != TARGET_CHAT_ID:
        return

    target_user = update.new_chat_member.user
    if not target_user or target_user.is_bot:
        return

    record_user_profile(target_user)

    ev = get_event_state()
    if not ev["is_active"]:
        return

    now_dt = datetime.now(TIMEZONE)
    if now_dt >= EVENT_END_DT:
        finalize_event(is_automatic=True)
        return

    was_member = is_status_member(update.old_chat_member)
    now_member = is_status_member(update.new_chat_member)
    invitee_id = str(target_user.id)

    if not was_member and now_member and update.invite_link:
        if now_dt < EVENT_START_DT:
            return

        used_link = update.invite_link.invite_link
        inviter_to_alert = None

        with db_lock:
            cur = conn.cursor()
            cur.execute(
                "SELECT user_id, is_disqualified FROM user_links WHERE chat_id = ? AND invite_link = ?",
                (TARGET_CHAT_ID, used_link),
            )
            owner = cur.fetchone()

            if not owner or owner["user_id"] == invitee_id or owner["is_disqualified"]:
                return

            cur.execute(
                "SELECT 1 FROM referrals WHERE chat_id = ? AND invitee_id = ?",
                (TARGET_CHAT_ID, invitee_id),
            )
            if cur.fetchone():
                return

            invitee_label = format_user_label(target_user)
            cur.execute("""
                INSERT INTO referrals (chat_id, invitee_id, invitee_name, inviter_id, status, joined_at)
                VALUES (?, ?, ?, ?, 'active', ?)
            """, (TARGET_CHAT_ID, invitee_id, invitee_label, owner["user_id"], int(now_dt.timestamp())))
            conn.commit()
            inviter_to_alert = owner["user_id"]

        if inviter_to_alert:
            check_and_send_milestone_alerts(inviter_to_alert)

    elif was_member and not now_member:
        with db_lock:
            cur = conn.cursor()
            cur.execute("""
                UPDATE referrals
                SET status = 'left'
                WHERE chat_id = ? AND invitee_id = ? AND status = 'active'
            """, (TARGET_CHAT_ID, invitee_id))
            conn.commit()


# ============================================================================
# PASSIVE PROFILE CACHE LISTENER (MUST REMAIN LAST MESSAGE HANDLER)
# ============================================================================

@bot.message_handler(
    func=lambda m: True,
    content_types=[
        "text", "photo", "video", "sticker", "animation",
        "document", "voice", "audio", "contact", "location",
    ],
)
def handle_passive_activity(msg):
    if msg.from_user and not msg.from_user.is_bot:
        record_user_profile(msg.from_user)


# ============================================================================
# BOT STARTUP
# ============================================================================


def register_commands():
    private_cmds = [
        types.BotCommand("invitelink", "Get your personal MD515 invite link"),
        types.BotCommand("mystats", "Check valid invites & Duck entries"),
        types.BotCommand("leaderboard", "View Top Inviter standings"),
        types.BotCommand("winners", "View winners by category & prizes"),
        types.BotCommand("winners_summary", "View summarized winner list"),
        types.BotCommand("payout", "Winners: Submit GCash/Maya name & number"),
        types.BotCommand("mechanics", "Event, Duck Race & prize rules"),
        types.BotCommand("help", "Show all commands & support contacts"),
    ]
    group_cmds = [
        types.BotCommand("invitelink", "Receive your personal invite link in DM"),
        types.BotCommand("mystats", "Check valid invites & Duck entries"),
        types.BotCommand("leaderboard", "View Top Inviter standings"),
        types.BotCommand("winners", "View winners by category & prizes"),
        types.BotCommand("winners_summary", "View summarized winner list"),
        types.BotCommand("mechanics", "Event, Duck Race & prize rules"),
        types.BotCommand("help", "Show all commands & support contacts"),
    ]
    bot.set_my_commands(private_cmds)
    bot.set_my_commands(group_cmds, scope=types.BotCommandScopeAllGroupChats())


if __name__ == "__main__":
    print(f"Starting @{BOT_USERNAME} for {GROUP_NAME} ({TARGET_CHAT_ID}) using {DB_PATH}...")
    init_db()
    bot.remove_webhook()
    time.sleep(1)
    register_commands()
    schedule_deadline_audit()
    print(f"@{BOT_USERNAME} is live and listening for updates!")
    bot.infinity_polling(
        allowed_updates=["message", "chat_member"],
        timeout=30,
        long_polling_timeout=30,
    )