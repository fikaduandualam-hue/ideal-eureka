#!/usr/bin/env python3
import os
import sys
import time
import json
import math
import random
import string
import asyncio
import glob
import shutil
import logging
import threading
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, HTTPServer

from dotenv import load_dotenv
load_dotenv()

from pymongo import MongoClient
from bson import ObjectId
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand, ChatMember
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    filters, ContextTypes,
)
from telegram.constants import ChatAction, ParseMode

import fud as _fud
from fud import bind_apk

logging.basicConfig(format="%(asctime)s · %(levelname)s · %(message)s", level=logging.INFO)
log = logging.getLogger("aradaspy")

# ---------------- env ----------------
BOT_TOKEN        = os.getenv("BOT_TOKEN", "")
MONGO_URI        = os.getenv("MONGO_URI", "")
ADMIN_IDS        = set()
for _x in os.getenv("ADMIN_IDS", "").split(","):
    _x = _x.strip()
    if _x.isdigit():
        ADMIN_IDS.add(int(_x))
CHANNEL_USERNAME = os.getenv("CHANNEL_USERNAME", "")
CHANNEL_URL      = os.getenv("CHANNEL_URL", "https://t.me/fuknet")
SUPPORT_URL      = os.getenv("SUPPORT_URL", "https://t.me/fuknet")
CREATOR          = os.getenv("CREATOR_HANDLE", "@fuknet")
BOT_BRAND_ASCII  = os.getenv("BOT_BRAND", "ARADA SPY |FUD APK Builder")

MAX_APK_MB          = 50
PROCESSING_COOLDOWN = 5
REFERRAL_CREDIT     = 1
BROADCAST_DELAY     = 0.05
PAGE_SIZE           = 8

FUD_DIR = os.path.dirname(os.path.abspath(_fud.__file__))
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# ---------------- fancy font ----------------
def fancy(text: str) -> str:
    out = []
    for ch in text:
        o = ord(ch)
        if 65 <= o <= 90:
            out.append(chr(0x1D670 + (o - 65)))
        elif 97 <= o <= 122:
            out.append(chr(0x1D68A + (o - 97)))
        elif 48 <= o <= 57:
            out.append(chr(0x1D7F6 + (o - 48)))
        else:
            out.append(ch)
    return "".join(out)

F = fancy
BRAND = F(BOT_BRAND_ASCII)
SEP   = "━━━━━━━━━━━━━━━━━━"
SEP2  = "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈"

def progress_bar(pct: int, width: int = 18) -> str:
    pct = max(0, min(100, int(pct)))
    filled = round(pct / 100 * width)
    return "█" * filled + "░" * (width - filled) + f"  {pct}%"

def proc_pct(elapsed: float) -> int:
    return int(15 + 80 * (1 - math.exp(-elapsed / 20)))

def render_status(ui, lang, pct, elapsed, phase):
    return (
        f"🛠  {BRAND}\n"
        f"{SEP}\n"
        f"{progress_bar(pct)}\n"
        f"⏱  {elapsed//60:02d}:{elapsed%60:02d}    🎨 {F(ui)}    🌐 {F(lang)}\n"
        f"{SEP2}\n"
        f"📡  {F(phase)}"
    )

# ---------------- health server (Render) ----------------
class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")
    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
    def log_message(self, *a):
        pass

def start_health_server():
    port = int(os.getenv("PORT", "10000"))
    srv = HTTPServer(("0.0.0.0", port), _HealthHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"health server on :{port}")

# ---------------- storage ----------------
BOT_DB_DIR = os.path.join(SCRIPT_DIR, "BOT_DB")
TEMP_DIR   = os.path.join(BOT_DB_DIR, "temp_processing")
os.makedirs(TEMP_DIR, exist_ok=True)

class _LocalColl:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("[]")
    def _load(self):
        try: return json.loads(self.path.read_text())
        except Exception: return []
    def _save(self, d): self.path.write_text(json.dumps(d, indent=2, default=str))
    def find_one(self, q):
        for d in self._load():
            if all(str(d.get(k)) == str(v) for k, v in q.items()): return d
        return None
    def insert_one(self, doc):
        d = self._load()
        doc.setdefault("_id", f"{int(time.time()*1000)}{len(d)}")
        d.append(doc); self._save(d)
        return type("R", (), {"inserted_id": doc["_id"]})()
    def update_one(self, q, u, upsert=False):
        d = self._load()
        for i, doc in enumerate(d):
            if all(str(doc.get(k)) == str(v) for k, v in q.items()):
                for k, v in u.get("$set", {}).items(): doc[k] = v
                for k, v in u.get("$inc", {}).items(): doc[k] = doc.get(k, 0) + v
                d[i] = doc; self._save(d); return
        if upsert:
            nd = dict(q)
            for k, v in u.get("$set", {}).items(): nd[k] = v
            for k, v in u.get("$inc", {}).items(): nd[k] = nd.get(k, 0) + v
            d.append(nd); self._save(d)
    def delete_one(self, q):
        d = [x for x in self._load() if not all(str(x.get(k)) == str(v) for k, v in q.items())]
        self._save(d)
    def delete_many(self, q):
        d = [x for x in self._load() if not all(str(x.get(k)) == str(v) for k, v in q.items())]
        self._save(d)
    def count_documents(self, q=None):
        d = self._load()
        if not q: return len(d)
        return sum(1 for x in d if all(str(x.get(k)) == str(v) for k, v in q.items()))
    def find(self, q=None):
        d = self._load()
        if not q: return d
        return [x for x in d if all(str(x.get(k)) == str(v) for k, v in q.items())]

if MONGO_URI:
    _db = MongoClient(MONGO_URI)["fuddi_v2"]
    users_collection    = _db["jwest0165_db_user"]
    queue_collection    = _db["ogUFu28cO79VOvGF"]
    settings_collection = _db["settings"]
    codes_collection    = _db["codes"]
    audit_collection    = _db["audit"]
else:
    users_collection    = _LocalColl(os.path.join(BOT_DB_DIR, "local_users.json"))
    queue_collection    = _LocalColl(os.path.join(BOT_DB_DIR, "local_queue.json"))
    settings_collection = _LocalColl(os.path.join(BOT_DB_DIR, "local_settings.json"))
    codes_collection    = _LocalColl(os.path.join(BOT_DB_DIR, "local_codes.json"))
    audit_collection    = _LocalColl(os.path.join(BOT_DB_DIR, "local_audit.json"))

processing_semaphore = asyncio.Semaphore(1)
_last_build = defaultdict(float)

# ---------------- queue helpers ----------------
def queue_get(qid):
    try:
        d = queue_collection.find_one({"_id": qid})
        if d: return d
    except Exception:
        pass
    try:
        return queue_collection.find_one({"_id": ObjectId(qid)})
    except Exception:
        return None

def queue_set(qid, **fields):
    upd = {"$set": fields}
    try: queue_collection.update_one({"_id": qid}, upd)
    except Exception: pass
    try: queue_collection.update_one({"_id": ObjectId(qid)}, upd)
    except Exception: pass

def queue_delete(qid):
    try: queue_collection.delete_one({"_id": qid})
    except Exception: pass
    try: queue_collection.delete_one({"_id": ObjectId(qid)})
    except Exception: pass

# ---------------- settings ----------------
DEFAULT_PLANS = {
    "weekly":  {"price": 20,  "days": 7,   "label": "Weekly"},
    "monthly": {"price": 50,  "days": 30,  "label": "Monthly"},
    "yearly":  {"price": 400, "days": 365, "label": "Yearly"},
}

def get_setting(key, default=None):
    doc = settings_collection.find_one({"_id": "config"}) or {}
    return doc.get(key, default)

def set_setting(key, value):
    settings_collection.update_one({"_id": "config"}, {"$set": {key: value}}, upsert=True)

def get_plans():
    p = get_setting("plans")
    if not p:
        p = json.loads(json.dumps(DEFAULT_PLANS))
        set_setting("plans", p)
    return p

def shop_enabled():       return bool(get_setting("shop_on", True))
def v2_enabled():         return bool(get_setting("v2_on", True))
def free_credit_on():     return bool(get_setting("free_credit_on", False))
def free_credit_amount(): return int(get_setting("free_credit_amount", 0))
def first_build_free():   return bool(get_setting("first_build_free", True))

def audit(action, actor, target="", detail=""):
    try:
        audit_collection.insert_one({
            "action": action, "actor": str(actor), "target": str(target),
            "detail": str(detail)[:300], "at": datetime.now().isoformat(),
        })
    except Exception:
        pass

# ---------------- tables ----------------
UI_OPTIONS = ["Playstore", "Simple", "Dark UI", "CyberEye", "Base", "Hybrid"]
LANG_OPTIONS = {
    "en": ("🇬🇧 English", "English"),
    "hi": ("🇮🇳 हिंदी", "Hindi"),
    "pt": ("🇧🇷 Português", "Portuguese"),
    "zh": ("🇨🇳 中文", "Chinese"),
    "es": ("🇪🇸 Español", "Spanish"),
    "ru": ("🇷🇺 Русский", "Russian"),
    "ar": ("🇸🇦 العربية", "Arabic"),
    "ja": ("🇯🇵 日本語", "Japanese"),
}

# ---------------- users ----------------
def get_user(chat_id):
    return users_collection.find_one({"chat_id": str(chat_id)})

def ensure_user(chat_id):
    u = get_user(chat_id)
    if not u:
        credits = free_credit_amount() if free_credit_on() else 0
        users_collection.insert_one({
            "chat_id": str(chat_id),
            "user_type": "free",
            "credits": credits,
            "stock": 0,
            "total_processed": 0,
            "total_sold": 0,
            "banned": False,
            "first_build_used": False,
            "created_at": datetime.now().isoformat(),
        })
        u = get_user(chat_id)
    return u

def is_reseller(chat_id):
    u = get_user(chat_id) or {}
    return u.get("user_type") == "reseller" or chat_id in ADMIN_IDS

def is_banned(chat_id):
    return bool((get_user(chat_id) or {}).get("banned"))

def has_free_first(u):
    return first_build_free() and not (u or {}).get("first_build_used", False)

def check_user_plan(chat_id):
    user = ensure_user(chat_id)
    if user.get("banned"):
        return "banned", False, "banned"
    ut = user.get("user_type", "free")

    if ut == "reseller":
        if user.get("credits", 0) > 0 or user.get("stock", 0) > 0:
            return "reseller", True, None
        return "reseller", False, "no_credit"

    if ut in ("premium", "specialpremium"):
        expiry = user.get("expiry", "")
        if expiry:
            try:
                if datetime.fromisoformat(expiry) < datetime.now():
                    users_collection.update_one(
                        {"chat_id": str(chat_id)},
                        {"$set": {"user_type": "free", "credits": 0}},
                    )
                    user = get_user(chat_id); ut = "free"
            except Exception:
                pass
        if ut == "specialpremium":
            today = datetime.now().strftime("%Y-%m-%d")
            if user.get("last_reset", "") != today:
                users_collection.update_one(
                    {"chat_id": str(chat_id)},
                    {"$set": {"daily_count": 0, "last_reset": today}},
                )
                user["daily_count"] = 0
            if user.get("daily_count", 0) >= 3:
                return "specialpremium", False, "daily_limit"
        return ut, True, None

    if has_free_first(user):
        return ut, True, None
    if user.get("credits", 0) > 0:
        return ut, True, None
    return ut, False, "no_credit"

def deduct_credit(chat_id):
    user = get_user(chat_id)
    if not user:
        return False, False
    ut = user.get("user_type", "free")
    today = datetime.now().strftime("%Y-%m-%d")
    cnt = 0 if user.get("last_processed_date", "") != today else user.get("today_processed", 0)

    if ut == "premium":
        users_collection.update_one(
            {"chat_id": str(chat_id)},
            {"$inc": {"total_processed": 1}, "$set": {"last_processed_date": today, "today_processed": cnt + 1}},
        )
        return True, False
    if ut == "specialpremium":
        users_collection.update_one(
            {"chat_id": str(chat_id)},
            {"$inc": {"daily_count": 1, "total_processed": 1},
             "$set": {"last_processed_date": today, "today_processed": cnt + 1}},
        )
        return True, False
    if ut == "reseller":
        if user.get("credits", 0) > 0:
            users_collection.update_one(
                {"chat_id": str(chat_id)},
                {"$inc": {"credits": -1, "total_processed": 1},
                 "$set": {"last_processed_date": today, "today_processed": cnt + 1}},
            )
        else:
            users_collection.update_one(
                {"chat_id": str(chat_id)},
                {"$inc": {"stock": -1, "total_processed": 1},
                 "$set": {"last_processed_date": today, "today_processed": cnt + 1}},
            )
        return True, False

    if has_free_first(user):
        users_collection.update_one(
            {"chat_id": str(chat_id)},
            {"$set": {"first_build_used": True, "last_processed_date": today, "today_processed": cnt + 1},
             "$inc": {"total_processed": 1}},
        )
        return True, True

    if user.get("credits", 0) > 0:
        users_collection.update_one(
            {"chat_id": str(chat_id)},
            {"$inc": {"credits": -1, "total_processed": 1},
             "$set": {"last_processed_date": today, "today_processed": cnt + 1}},
        )
        return True, False

    return False, False

def refund_credit(chat_id, was_first=False):
    user = get_user(chat_id) or {}
    ut = user.get("user_type", "free")
    if was_first:
        tp = max(0, int(user.get("total_processed", 0) or 0) - 1)
        users_collection.update_one(
            {"chat_id": str(chat_id)},
            {"$set": {"first_build_used": False, "total_processed": tp}},
        )
        return
    if ut == "premium":
        return
    if ut == "specialpremium":
        users_collection.update_one({"chat_id": str(chat_id)}, {"$inc": {"daily_count": -1, "total_processed": -1}})
        return
    if ut == "reseller":
        if user.get("credits", 0) > 0:
            users_collection.update_one({"chat_id": str(chat_id)}, {"$inc": {"credits": 1, "total_processed": -1}})
        else:
            users_collection.update_one({"chat_id": str(chat_id)}, {"$inc": {"stock": 1, "total_processed": -1}})
        return
    users_collection.update_one({"chat_id": str(chat_id)}, {"$inc": {"credits": 1, "total_processed": -1}})

def plan_label(chat_id):
    u = get_user(chat_id) or {}
    ut = u.get("user_type", "free")
    if ut == "premium":
        exp = u.get("expiry", "")
        return f"💎 {F('Premium')}" + (f" · {exp[:10]}" if exp else "")
    if ut == "specialpremium":
        return f"⭐ {F('Special')} · {max(0, 3 - u.get('daily_count', 0))}/3"
    if ut == "reseller":
        return f"🏪 {F('Reseller')} · stk {u.get('stock',0)} · cr {u.get('credits',0)}"
    if u.get("credits", 0) > 0:
        return f"💳 {F('Credit')} · {u.get('credits',0)}"
    if has_free_first(u):
        return f"🎁 {F('First build free')}"
    return f"🆓 {F('Free')} · 0"

# ---------------- keyboards ----------------
def kb_main(chat_id):
    rows = [
        [InlineKeyboardButton(F("🔧 Build APK"), callback_data="m:build"),
         InlineKeyboardButton(F("💎 Plans"), callback_data="m:plans")],
        [InlineKeyboardButton(F("👤 Profile"), callback_data="m:profile"),
         InlineKeyboardButton(F("❓ Help"), callback_data="m:help")],
        [InlineKeyboardButton(F("🎁 Redeem"), callback_data="m:redeem"),
         InlineKeyboardButton(F("💬 Creator"), url=SUPPORT_URL)],
    ]
    if is_reseller(chat_id):
        rows.append([InlineKeyboardButton(F("🏪 Reseller"), callback_data="m:reseller")])
    if chat_id in ADMIN_IDS:
        rows.append([InlineKeyboardButton(F("🛠 Admin"), callback_data="m:admin")])
    return InlineKeyboardMarkup(rows)

def kb_ui(chat_id):
    rows = []
    for i in range(0, len(UI_OPTIONS), 2):
        row = [InlineKeyboardButton("▶ " + F(UI_OPTIONS[i]), callback_data=f"ui:{UI_OPTIONS[i]}")]
        if i + 1 < len(UI_OPTIONS):
            row.append(InlineKeyboardButton("▶ " + F(UI_OPTIONS[i+1]), callback_data=f"ui:{UI_OPTIONS[i+1]}"))
        rows.append(row)
    rows.append([InlineKeyboardButton(F("✖ Cancel"), callback_data="flow:cancel")])
    return InlineKeyboardMarkup(rows)

def kb_lang():
    keys = list(LANG_OPTIONS.keys())
    rows = []
    for i in range(0, len(keys), 2):
        row = [InlineKeyboardButton(LANG_OPTIONS[keys[i]][0], callback_data=f"lang:{keys[i]}")]
        if i + 1 < len(keys):
            row.append(InlineKeyboardButton(LANG_OPTIONS[keys[i+1]][0], callback_data=f"lang:{keys[i+1]}"))
        rows.append(row)
    rows.append([InlineKeyboardButton(F("← Back"), callback_data="flow:ui"),
                 InlineKeyboardButton(F("✖ Cancel"), callback_data="flow:cancel")])
    return InlineKeyboardMarkup(rows)

def kb_plans():
    plans = get_plans()
    rows = []
    for k in ("weekly", "monthly", "yearly"):
        p = plans.get(k, DEFAULT_PLANS[k])
        rows.append([InlineKeyboardButton(
            f"{F(p['label'])} · ${p['price']} · {p['days']}d",
            callback_data=f"plan:{k}")])
    rows.append([InlineKeyboardButton(F("✖ Close"), callback_data="m:close")])
    return InlineKeyboardMarkup(rows)

def kb_reseller():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(F("📦 My Stock"), callback_data="r:stock"),
         InlineKeyboardButton(F("💸 Sell"), callback_data="r:sell")],
        [InlineKeyboardButton(F("📜 Sales"), callback_data="r:sales"),
         InlineKeyboardButton(F("🔗 My Link"), callback_data="r:link")],
        [InlineKeyboardButton(F("← Main Menu"), callback_data="m:home")],
    ])

def kb_admin():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(F("📊 Stats"), callback_data="a:stats"),
         InlineKeyboardButton(F("📋 Resellers"), callback_data="a:resellers:0")],
        [InlineKeyboardButton(F("👥 Users"), callback_data="a:users:0"),
         InlineKeyboardButton(F("📜 Codes"), callback_data="a:codes:0")],
        [InlineKeyboardButton(F("➕ Add Reseller"), callback_data="a:modal:addreseller"),
         InlineKeyboardButton(F("❌ Remove Reseller"), callback_data="a:modal:removereseller")],
        [InlineKeyboardButton(F("💎 Give Premium"), callback_data="a:modal:premium"),
         InlineKeyboardButton(F("⭐ Give Special"), callback_data="a:modal:specialpremium")],
        [InlineKeyboardButton(F("💳 Give Credit"), callback_data="a:modal:credit"),
         InlineKeyboardButton(F("🚫 Ban"), callback_data="a:modal:ban")],
        [InlineKeyboardButton(F("🔓 Unban"), callback_data="a:modal:unban"),
         InlineKeyboardButton(F("💲 Set Price"), callback_data="a:modal:setprice")],
        [InlineKeyboardButton(F("🏷 Set Brand"), callback_data="a:modal:setbrand"),
         InlineKeyboardButton(F("💬 Set Support"), callback_data="a:modal:setsupport")],
        [InlineKeyboardButton(F("📢 Broadcast"), callback_data="a:modal:broadcast"),
         InlineKeyboardButton(F("🆕 New Codes"), callback_data="a:modal:newcodes")],
        [InlineKeyboardButton(F("✏ Custom Code"), callback_data="a:modal:customcode"),
         InlineKeyboardButton(F("💲 Set Amount"), callback_data="a:modal:setamount")],
        [InlineKeyboardButton(f"{F('🛒 Shop')}: {'ON' if shop_enabled() else 'OFF'}", callback_data="a:toggle:shop"),
         InlineKeyboardButton(f"{F('⚡ V2')}: {'ON' if v2_enabled() else 'OFF'}", callback_data="a:toggle:v2")],
        [InlineKeyboardButton(f"{F('🎁 Free Credit')}: {'ON' if free_credit_on() else 'OFF'}", callback_data="a:toggle:free"),
         InlineKeyboardButton(f"{F('🎁 First Build')}: {'ON' if first_build_free() else 'OFF'}", callback_data="a:toggle:first")],
        [InlineKeyboardButton(F("🎁 Give All Free"), callback_data="a:giveall"),
         InlineKeyboardButton(F("🧹 Clear Queue"), callback_data="a:clearqueue")],
        [InlineKeyboardButton(F("📜 Audit"), callback_data="a:audit:0"),
         InlineKeyboardButton(F("← Main Menu"), callback_data="m:home")],
    ])

def kb_cancel_build(qid):
    return InlineKeyboardMarkup([[InlineKeyboardButton(F("🛑 Cancel build"), callback_data=f"q:cancel:{qid}")]])

# ---------------- channel gate ----------------
async def is_member_of_channel(bot, uid):
    if not CHANNEL_USERNAME:
        return True
    try:
        m = await bot.get_chat_member(chat_id=CHANNEL_USERNAME, user_id=uid)
        return m.status in (ChatMember.MEMBER, ChatMember.ADMINISTRATOR, ChatMember.OWNER,
                            "member", "administrator", "creator")
    except Exception:
        return True

async def gate(update, context):
    uid = update.effective_user.id
    if uid in ADMIN_IDS:
        return True
    if await is_member_of_channel(context.bot, uid):
        return True
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(F("📢 Join channel"), url=CHANNEL_URL)],
        [InlineKeyboardButton(F("✅ I've joined"), callback_data="check_join")],
    ])
    if update.callback_query:
        await update.callback_query.answer(F("Join the channel first."), show_alert=True)
    elif update.effective_message:
        await update.effective_message.reply_text(
            f"🔒 {F('Join')} {CHANNEL_USERNAME or '@fuknet'} {F('to use this bot.')}",
            reply_markup=kb,
        )
    return False

# ---------------- edit-only helper ----------------
async def send_or_edit(update, text, kb=None, parse_mode=None):
    q = update.callback_query
    if q:
        try:
            await q.edit_message_text(text, reply_markup=kb, parse_mode=parse_mode)
            return
        except Exception:
            pass
    if update.effective_message:
        await update.effective_message.reply_text(text, reply_markup=kb, parse_mode=parse_mode)

async def edit_msg(context, chat_id, message_id, text, kb=None, parse_mode=None):
    try:
        await context.bot.edit_message_text(
            chat_id=chat_id, message_id=message_id, text=text,
            reply_markup=kb, parse_mode=parse_mode,
        )
        return True
    except Exception:
        return False

# ---------------- screens ----------------
async def screen_home(update, context):
    chat_id = update.effective_chat.id
    ensure_user(chat_id)
    u = get_user(chat_id)
    await send_or_edit(
        update,
        f"👋  {BRAND}\n"
        f"{SEP}\n"
        f"🎨 {F('Creator')} · {CREATOR}\n"
        f"{SEP2}\n"
        f"📋 {plan_label(chat_id)}\n"
        f"📦 {F('Processed')} · {u.get('total_processed', 0)}\n"
        f"{SEP2}\n"
        f"💬 {get_setting('support', SUPPORT_URL)}",
        kb_main(chat_id),
    )

async def screen_plans(update, context):
    if not shop_enabled():
        await send_or_edit(update, f"🛒 {F('Shop is OFF.')}", kb_main(update.effective_chat.id)); return
    plans = get_plans()
    lines = [f"💎  {F('Plans')}", SEP]
    for k in ("weekly", "monthly", "yearly"):
        p = plans.get(k, DEFAULT_PLANS[k])
        lines.append(f"◈ {F(p['label'])} — ${p['price']} · {p['days']}d · ∞ builds")
    lines.append(SEP2); lines.append(F("Select a plan:"))
    await send_or_edit(update, "\n".join(lines), kb_plans())

async def screen_profile(update, context):
    chat_id = update.effective_chat.id
    u = ensure_user(chat_id)
    lines = [
        f"👤  {F('Profile')}", SEP,
        f"🆔 `{chat_id}`",
        f"📋 {plan_label(chat_id)}",
        f"📦 {F('Processed')} · {u.get('total_processed', 0)}",
    ]
    if u.get("user_type") == "reseller":
        lines += [
            f"📦 {F('Stock')} · {u.get('stock', 0)}",
            f"💸 {F('Sold')} · {u.get('total_sold', 0)}",
            f"💳 {F('Credits')} · {u.get('credits', 0)}",
        ]
    if u.get("referred_by"):
        lines.append(f"🔗 {F('Referred by')} · `{u.get('referred_by')}`")
    if u.get("expiry"):
        lines.append(f"⏳ {F('Expiry')} · {u['expiry'][:16]}")
    if has_free_first(u) and u.get("user_type") in ("free", "credit"):
        lines.append(f"🎁 {F('First build is free!')}")
    await send_or_edit(update, "\n".join(lines), kb_main(chat_id), parse_mode=ParseMode.MARKDOWN)

async def screen_help(update, context):
    support = get_setting("support", SUPPORT_URL)
    await send_or_edit(
        update,
        f"❓  {F('Help')}\n"
        f"{SEP}\n"
        f"1 · {F('Join channel')}\n"
        f"2 · 🔧 {F('Build APK')}\n"
        f"3 · {F('Pick UI then language')}\n"
        f"4 · {F('Send APK (max 50 MB)')}\n"
        f"5 · {F('Receive protected APK')}\n"
        f"{SEP2}\n"
        f"🎨 {F('Creator')} · {CREATOR}\n"
        f"💬 {support}",
        kb_main(update.effective_chat.id),
    )

async def screen_reseller(update, context):
    chat_id = update.effective_chat.id
    if not is_reseller(chat_id):
        await send_or_edit(update, f"❌ {F('Reseller only.')}", kb_main(chat_id)); return
    u = ensure_user(chat_id)
    await send_or_edit(
        update,
        f"🏪  {F('Reseller Panel')}\n"
        f"{SEP}\n"
        f"📦 {F('Stock')} · {u.get('stock', 0)}\n"
        f"💸 {F('Sold')} · {u.get('total_sold', 0)}\n"
        f"💳 {F('Personal')} · {u.get('credits', 0)}",
        kb_reseller(),
    )

async def screen_admin(update, context):
    chat_id = update.effective_chat.id
    if chat_id not in ADMIN_IDS:
        await send_or_edit(update, f"❌ {F('Admin only.')}", kb_main(chat_id)); return
    await send_or_edit(update, f"🛠  {F('Admin Panel')}\n{SEP}", kb_admin())

# ---------------- build flow ----------------
async def start_build(update, context):
    chat_id = update.effective_chat.id
    if is_banned(chat_id):
        await send_or_edit(update, f"🚫 {F('Banned.')}", kb_main(chat_id)); return
    ut, ok, err = check_user_plan(chat_id)
    if not ok:
        msg = f"🚫 {F('You are banned.')}" if err == "banned" else \
              f"⏳ {F('Daily limit reached (3/3).')}" if err == "daily_limit" else \
              f"❌ {F('No credits. Open Plans.')}"
        await send_or_edit(update, msg, kb_main(chat_id)); return
    context.user_data["flow"] = "ui"
    context.user_data.pop("ui", None)
    context.user_data.pop("lang", None)
    context.user_data.pop("icon", None)
    await send_or_edit(
        update,
        f"🎨  {F('Choose a UI')}\n"
        f"{SEP}\n"
        f"📋 {plan_label(chat_id)}",
        kb_ui(chat_id),
    )

async def flow_ui(update, context, ui_name):
    if ui_name not in UI_OPTIONS:
        await update.callback_query.answer(F("Unknown UI.")); return
    context.user_data["ui"] = ui_name
    context.user_data["flow"] = "lang"
    await send_or_edit(
        update,
        f"🌐  {F('Dropper language')}\n"
        f"{SEP}\n"
        f"🎨 {F('UI')} · {F(ui_name)}\n"
        f"{SEP2}\n"
        f"{F('Select language shown on phone during install.')}",
        kb_lang(),
    )

async def flow_lang(update, context, code):
    if code not in LANG_OPTIONS:
        await update.callback_query.answer(F("Unknown language.")); return
    context.user_data["lang"] = LANG_OPTIONS[code][1]
    context.user_data["flow"] = "waiting_apk"
    await send_or_edit(
        update,
        f"✅  {F('Ready')}\n"
        f"{SEP}\n"
        f"🎨 {F('UI')} · {F(context.user_data['ui'])}\n"
        f"🌐 {F('Lang')} · {F(context.user_data['lang'])}\n"
        f"{SEP2}\n"
        f"📤 {F('Send APK as file (max')} {MAX_APK_MB} {F('MB)')}\n"
        f"🖼 {F('Optional: send a photo first for custom icon')}",
        InlineKeyboardMarkup([[InlineKeyboardButton(F("✖ Cancel"), callback_data="flow:cancel")]]),
    )

async def flow_cancel(update, context):
    context.user_data.clear()
    await update.callback_query.answer(F("Cancelled"))
    await send_or_edit(update, f"✖  {F('Cancelled.')}", kb_main(update.effective_chat.id))

# ---------------- admin modals ----------------
MODAL_PROMPTS = {
    "addreseller": "`/addreseller <chat_id> <stock>`",
    "removereseller": "`/removereseller <chat_id>`",
    "premium": "`/premium <chat_id> <days>`",
    "specialpremium": "`/specialpremium <chat_id> <days>`",
    "credit": "`/credit <chat_id> <amount>`",
    "ban": "`/ban <chat_id>`",
    "unban": "`/unban <chat_id>`",
    "setprice": "`/setprice <weekly|monthly|yearly> <price>`",
    "setbrand": "`/setbrand <name>`",
    "setsupport": "`/setsupport <url or @user>`",
    "broadcast": "`/broadcast <message>`",
    "newcodes": "`/newcodes <count> <credits_each>`",
    "customcode": "`/customcode <CODE> <credits>`",
    "setamount": "`/setamount <n>`",
}

async def admin_modal(update, context, name):
    if update.effective_chat.id not in ADMIN_IDS:
        return
    await update.callback_query.answer()
    prompt = MODAL_PROMPTS.get(name, "`?`")
    await send_or_edit(
        update,
        f"✏️  {F('Command')}\n{SEP}\n{prompt}",
        InlineKeyboardMarkup([[InlineKeyboardButton(F("← Admin"), callback_data="m:admin")]]),
        parse_mode=ParseMode.MARKDOWN,
    )

# ---------------- pagination ----------------
def paginate(items, page):
    start = page * PAGE_SIZE
    return items[start:start + PAGE_SIZE], start + PAGE_SIZE < len(items), page

async def screen_users(update, context, page):
    if update.effective_chat.id not in ADMIN_IDS: return
    users = list(users_collection.find({}))
    chunk, more, page = paginate(users, page)
    lines = [f"👥  {F('Users')} · {F('page')} {page+1} · {F('total')} {len(users)}", SEP]
    for u in chunk:
        lines.append(
            f"`{u.get('chat_id')}` · {F(u.get('user_type','?'))} · c={u.get('credits',0)}"
            f" · stk={u.get('stock',0)} · {'🚫' if u.get('banned') else '✅'}"
        )
    nav = []
    if page > 0: nav.append(InlineKeyboardButton(F("← Prev"), callback_data=f"a:users:{page-1}"))
    if more:     nav.append(InlineKeyboardButton(F("Next →"), callback_data=f"a:users:{page+1}"))
    rows = [nav] if nav else []
    rows.append([InlineKeyboardButton(F("← Admin"), callback_data="m:admin")])
    await send_or_edit(update, "\n".join(lines) or F("No users."),
                       InlineKeyboardMarkup(rows), parse_mode=ParseMode.MARKDOWN)

async def screen_resellers(update, context, page):
    if update.effective_chat.id not in ADMIN_IDS: return
    rs = [u for u in users_collection.find({}) if u.get("user_type") == "reseller"]
    chunk, more, page = paginate(rs, page)
    lines = [f"🏪  {F('Resellers')} · {F('page')} {page+1} · {F('total')} {len(rs)}", SEP]
    for u in chunk:
        lines.append(f"`{u.get('chat_id')}` · stk {u.get('stock',0)} · sold {u.get('total_sold',0)}")
    nav = []
    if page > 0: nav.append(InlineKeyboardButton(F("← Prev"), callback_data=f"a:resellers:{page-1}"))
    if more:     nav.append(InlineKeyboardButton(F("Next →"), callback_data=f"a:resellers:{page+1}"))
    rows = [nav] if nav else []
    rows.append([InlineKeyboardButton(F("← Admin"), callback_data="m:admin")])
    await send_or_edit(update, "\n".join(lines) or F("No resellers."),
                       InlineKeyboardMarkup(rows), parse_mode=ParseMode.MARKDOWN)

async def screen_codes(update, context, page):
    if update.effective_chat.id not in ADMIN_IDS: return
    codes = [c for c in codes_collection.find({}) if not c.get("used")]
    chunk, more, page = paginate(codes, page)
    lines = [f"📜  {F('Codes')} · {F('page')} {page+1} · {F('total')} {len(codes)}", SEP]
    for c in chunk:
        lines.append(f"`{c.get('code')}` · {c.get('credits',0)} cr")
    nav = []
    if page > 0: nav.append(InlineKeyboardButton(F("← Prev"), callback_data=f"a:codes:{page-1}"))
    if more:     nav.append(InlineKeyboardButton(F("Next →"), callback_data=f"a:codes:{page+1}"))
    rows = [nav] if nav else []
    rows.append([InlineKeyboardButton(F("← Admin"), callback_data="m:admin")])
    await send_or_edit(update, "\n".join(lines) or F("No codes."),
                       InlineKeyboardMarkup(rows), parse_mode=ParseMode.MARKDOWN)

async def screen_audit(update, context, page):
    if update.effective_chat.id not in ADMIN_IDS: return
    logs = list(audit_collection.find({}))
    logs = sorted(logs, key=lambda x: x.get("at", ""), reverse=True)
    chunk, more, page = paginate(logs, page)
    lines = [f"📜  {F('Audit')} · {F('page')} {page+1} · {F('total')} {len(logs)}", SEP]
    for a in chunk:
        lines.append(f"{a.get('at','')[:19]} · {a.get('action')} · {a.get('actor')} → {a.get('target')}")
    nav = []
    if page > 0: nav.append(InlineKeyboardButton(F("← Prev"), callback_data=f"a:audit:{page-1}"))
    if more:     nav.append(InlineKeyboardButton(F("Next →"), callback_data=f"a:audit:{page+1}"))
    rows = [nav] if nav else []
    rows.append([InlineKeyboardButton(F("← Admin"), callback_data="m:admin")])
    await send_or_edit(update, "\n".join(lines) or F("No audit entries."), InlineKeyboardMarkup(rows))

async def screen_stats(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    users = list(users_collection.find({}))
    total = len(users)
    prem = sum(1 for u in users if u.get("user_type") == "premium")
    sp   = sum(1 for u in users if u.get("user_type") == "specialpremium")
    cred = sum(1 for u in users if u.get("user_type") == "credit")
    res  = sum(1 for u in users if u.get("user_type") == "reseller")
    ban  = sum(1 for u in users if u.get("banned"))
    free = total - prem - sp - cred - res
    q    = queue_collection.count_documents({"status": {"$in": ["pending", "processing"]}})
    await send_or_edit(
        update,
        f"📊  {F('Stats')}\n{SEP}\n"
        f"👥 {F('Users')} · {total}\n"
        f"💎 {F('Premium')} · {prem}    ⭐ {F('Special')} · {sp}\n"
        f"💳 {F('Credit')} · {cred}    🏪 {F('Reseller')} · {res}\n"
        f"🆓 {F('Free')} · {free}    🚫 {F('Banned')} · {ban}\n"
        f"{SEP2}\n"
        f"⏳ {F('Queue')} · {q}\n"
        f"🛒 {F('Shop')} · {'ON' if shop_enabled() else 'OFF'}    ⚡ {F('V2')} · {'ON' if v2_enabled() else 'OFF'}\n"
        f"🎁 {F('Free credit')} · {'ON' if free_credit_on() else 'OFF'} ({free_credit_amount()})\n"
        f"🎁 {F('First build free')} · {'ON' if first_build_free() else 'OFF'}",
        InlineKeyboardMarkup([[InlineKeyboardButton(F("← Admin"), callback_data="m:admin")]]),
    )

# ---------------- callback router ----------------
async def on_callback(update, context):
    q = update.callback_query
    data = q.data or ""
    chat_id = update.effective_chat.id

    if data == "check_join":
        await q.answer()
        if await is_member_of_channel(context.bot, q.from_user.id):
            await q.edit_message_text(f"✅ {F('Joined. Send /start.')}")
        else:
            await q.answer(F("Still not joined."), show_alert=True)
        return

    if not await gate(update, context):
        return
    await q.answer()

    if data == "m:home":     await screen_home(update, context); return
    if data == "m:build":    await start_build(update, context); return
    if data == "m:plans":    await screen_plans(update, context); return
    if data == "m:profile":  await screen_profile(update, context); return
    if data == "m:help":     await screen_help(update, context); return
    if data == "m:redeem":
        await send_or_edit(update, f"🎁 {F('Send')} `/redeem <CODE>`",
                           kb_main(chat_id), parse_mode=ParseMode.MARKDOWN); return
    if data == "m:reseller": await screen_reseller(update, context); return
    if data == "m:admin":    await screen_admin(update, context); return
    if data == "m:close":
        try: await q.message.delete()
        except Exception: pass
        return

    if data == "flow:cancel": await flow_cancel(update, context); return
    if data == "flow:ui":     await start_build(update, context); return
    if data.startswith("ui:"):   await flow_ui(update, context, data[3:]); return
    if data.startswith("lang:"): await flow_lang(update, context, data[5:]); return

    if data.startswith("q:cancel:"):
        qid = data.split(":", 2)[2]
        queue_set(qid, status="cancelled")
        await q.answer(F("Cancel requested."))
        return

    if data.startswith("plan:"):
        key = data[5:]
        p = get_plans().get(key, DEFAULT_PLANS.get(key))
        support = get_setting("support", SUPPORT_URL)
        await q.edit_message_text(
            f"💎  {F(p['label'])}\n{SEP}\n"
            f"💲 ${p['price']} · {p['days']}d · ∞ builds\n"
            f"{SEP2}\n"
            f"💬 {support}\n"
            f"🆔 `{chat_id}`",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(F("💬 Creator"), url=support)],
                [InlineKeyboardButton(F("← Plans"), callback_data="m:plans")],
            ]),
        )
        return

    if data == "r:stock":
        u = ensure_user(chat_id)
        await send_or_edit(update, f"📦 {F('Stock')} · {u.get('stock',0)}\n💳 {F('Credits')} · {u.get('credits',0)}", kb_reseller()); return
    if data == "r:sell":
        await send_or_edit(update, f"📤 {F('Send')} `/sell <user_chat_id> <credits>`", kb_reseller(), parse_mode=ParseMode.MARKDOWN); return
    if data == "r:sales":
        u = ensure_user(chat_id)
        await send_or_edit(update, f"📜 {F('Sold')} · {u.get('total_sold',0)}\n📦 {F('Stock')} · {u.get('stock',0)}", kb_reseller()); return
    if data == "r:link":
        me = await context.bot.get_me()
        await send_or_edit(update, f"🔗 `https://t.me/{me.username}?start=ref_{chat_id}`",
                           kb_reseller(), parse_mode=ParseMode.MARKDOWN); return

    if data.startswith("a:"):
        if chat_id not in ADMIN_IDS: return
        parts = data.split(":")
        sub = parts[1]
        if sub == "stats":     await screen_stats(update, context); return
        if sub == "users":     await screen_users(update, context, int(parts[2])); return
        if sub == "resellers": await screen_resellers(update, context, int(parts[2])); return
        if sub == "codes":     await screen_codes(update, context, int(parts[2])); return
        if sub == "audit":     await screen_audit(update, context, int(parts[2])); return
        if sub == "modal":     await admin_modal(update, context, parts[2]); return
        if sub == "toggle":
            k = parts[2]
            if k == "shop": set_setting("shop_on", not shop_enabled())
            elif k == "v2": set_setting("v2_on", not v2_enabled())
            elif k == "free": set_setting("free_credit_on", not free_credit_on())
            elif k == "first": set_setting("first_build_free", not first_build_free())
            await screen_admin(update, context); return
        if sub == "clearqueue":
            queue_collection.delete_many({}); audit("clearqueue", chat_id)
            await send_or_edit(update, f"✅ {F('Queue cleared.')}",
                               InlineKeyboardMarkup([[InlineKeyboardButton(F("← Admin"), callback_data="m:admin")]]))
            return
        if sub == "giveall":
            amount = free_credit_amount()
            users = list(users_collection.find({}))
            n = 0
            for u in users:
                if u.get("user_type") in ("free", "credit", None):
                    users_collection.update_one(
                        {"chat_id": u["chat_id"]},
                        {"$inc": {"credits": amount}, "$set": {"user_type": "credit"}})
                    n += 1
            audit("giveall", chat_id, detail=f"amount={amount} n={n}")
            await send_or_edit(update, f"✅ {F('Gave')} {amount} {F('credits to')} {n} {F('users.')}",
                               InlineKeyboardMarkup([[InlineKeyboardButton(F("← Admin"), callback_data="m:admin")]]))
            return

# ---------------- commands ----------------
async def cmd_start(update, context):
    chat_id = update.effective_chat.id
    if is_banned(chat_id):
        await update.message.reply_text(f"🚫 {F('Banned.')}"); return
    ensure_user(chat_id)
    if context.args and context.args[0].startswith("ref_"):
        ref = context.args[0][4:]
        u = get_user(chat_id)
        if u and not u.get("referred_by") and ref != str(chat_id):
            users_collection.update_one({"chat_id": str(chat_id)}, {"$set": {"referred_by": str(ref)}})
    if not await gate(update, context):
        return
    await screen_home(update, context)

async def cmd_build(update, context):
    if not await gate(update, context): return
    await start_build(update, context)

async def cmd_plans(update, context):
    if not await gate(update, context): return
    await screen_plans(update, context)

async def cmd_profile(update, context):
    if not await gate(update, context): return
    await screen_profile(update, context)

async def cmd_help(update, context):
    await screen_help(update, context)

async def cmd_cancel(update, context):
    context.user_data.clear()
    await update.message.reply_text(f"✅ {F('Session reset.')}", reply_markup=kb_main(update.effective_chat.id))

async def cmd_fuknet(update, context):
    support = get_setting("support", SUPPORT_URL)
    await update.message.reply_text(
        f"🎨 {F('Creator')} · {CREATOR}\n💬 {support}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(F("Open Creator"), url=support)]]))

async def cmd_about(update, context):
    await update.message.reply_text(
        f"🛠  {BRAND}\n{SEP}\n"
        f"🎨 {F('Creator')} · {CREATOR}\n"
        f"💬 {get_setting('support', SUPPORT_URL)}\n"
        f"{SEP2}\n"
        f"⚡ {F('FUD APK Builder')}")

async def cmd_admin(update, context): await screen_admin(update, context)
async def cmd_stats(update, context): await screen_stats(update, context)

async def cmd_clearqueue(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    queue_collection.delete_many({}); await update.message.reply_text(f"✅ {F('Queue cleared.')}")

async def cmd_queue(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    items = [q for q in queue_collection.find({}) if q.get("status") in ("pending", "processing")]
    if not items:
        await update.message.reply_text(f"⏳ {F('Queue empty.')}"); return
    lines = [f"`{q.get('_id')}` · {q.get('chat_id')} · {q.get('status')} · {q.get('ui')}" for q in items[:30]]
    await update.message.reply_text(f"⏳ {F('Queue')}\n" + "\n".join(lines), parse_mode=ParseMode.MARKDOWN)

async def cmd_premium(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /premium <chat_id> <days>"); return
    try:
        target = str(context.args[0]); days = int(context.args[1])
        expiry = (datetime.now() + timedelta(days=days)).isoformat()
        ensure_user(target)
        users_collection.update_one({"chat_id": target},
            {"$set": {"user_type": "premium", "expiry": expiry, "credits": 0}}, upsert=True)
        audit("premium", update.effective_chat.id, target, f"{days}d")
        await update.message.reply_text(f"✅ {F('Premium')} → {target} · {days}d")
        try: await context.bot.send_message(int(target), f"💎 {F('Premium activated for')} {days} {F('days')}")
        except Exception: pass
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")

async def cmd_removepremium(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if not context.args:
        await update.message.reply_text("Usage: /removepremium <chat_id>"); return
    target = str(context.args[0])
    users_collection.update_one({"chat_id": target}, {"$set": {"user_type": "free", "credits": 0}})
    audit("removepremium", update.effective_chat.id, target)
    await update.message.reply_text(f"✅ {F('Premium removed')} · {target}")

async def cmd_specialpremium(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /specialpremium <chat_id> <days>"); return
    try:
        target = str(context.args[0]); days = int(context.args[1])
        expiry = (datetime.now() + timedelta(days=days)).isoformat()
        ensure_user(target)
        users_collection.update_one({"chat_id": target},
            {"$set": {"user_type": "specialpremium", "expiry": expiry,
                      "daily_count": 0, "last_reset": datetime.now().strftime("%Y-%m-%d")}}, upsert=True)
        audit("specialpremium", update.effective_chat.id, target, f"{days}d")
        await update.message.reply_text(f"✅ {F('Special')} → {target} · {days}d")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")

async def cmd_removespecialpremium(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if not context.args:
        await update.message.reply_text("Usage: /removespecialpremium <chat_id>"); return
    target = str(context.args[0])
    users_collection.update_one({"chat_id": target}, {"$set": {"user_type": "free", "credits": 0}})
    audit("removespecialpremium", update.effective_chat.id, target)
    await update.message.reply_text(f"✅ {F('Special removed')} · {target}")

async def cmd_credit(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /credit <chat_id> <amount>"); return
    try:
        target = str(context.args[0]); amount = int(context.args[1])
        ensure_user(target)
        users_collection.update_one({"chat_id": target},
            {"$set": {"user_type": "credit"}, "$inc": {"credits": amount}}, upsert=True)
        audit("credit", update.effective_chat.id, target, f"+{amount}")
        await update.message.reply_text(f"✅ +{amount} → {target}")
        try: await context.bot.send_message(int(target), f"💳 {F('You received')} {amount} {F('credits')}")
        except Exception: pass
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")

async def cmd_removecredit(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if not context.args:
        await update.message.reply_text("Usage: /removecredit <chat_id>"); return
    target = str(context.args[0])
    users_collection.update_one({"chat_id": target}, {"$set": {"credits": 0}})
    audit("removecredit", update.effective_chat.id, target)
    await update.message.reply_text(f"✅ {F('Credits zeroed')} · {target}")

async def cmd_addreseller(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /addreseller <chat_id> <stock>"); return
    try:
        target = str(context.args[0]); stock = int(context.args[1])
        ensure_user(target)
        users_collection.update_one({"chat_id": target},
            {"$set": {"user_type": "reseller", "stock": stock, "total_sold": 0}}, upsert=True)
        audit("addreseller", update.effective_chat.id, target, f"stock={stock}")
        await update.message.reply_text(f"✅ {F('Reseller')} {target} · {F('stock')} {stock}")
        try: await context.bot.send_message(int(target), f"🏪 {F('You are a Reseller!')}\n📦 {F('Stock')} · {stock}")
        except Exception: pass
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")

async def cmd_removereseller(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if not context.args:
        await update.message.reply_text("Usage: /removereseller <chat_id>"); return
    target = str(context.args[0])
    users_collection.update_one({"chat_id": target}, {"$set": {"user_type": "free", "stock": 0}})
    audit("removereseller", update.effective_chat.id, target)
    await update.message.reply_text(f"✅ {F('Reseller removed')} · {target}")

async def cmd_giveresellerstock(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /giveresellerstock <chat_id> <amount>"); return
    try:
        target = str(context.args[0]); amount = int(context.args[1])
        u = get_user(target)
        if not u or u.get("user_type") != "reseller":
            await update.message.reply_text(f"❌ {F('Not a reseller.')}"); return
        users_collection.update_one({"chat_id": target}, {"$inc": {"stock": amount}})
        audit("giveresellerstock", update.effective_chat.id, target, f"+{amount}")
        await update.message.reply_text(f"✅ +{amount} {F('stock')} → {target}")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")

async def cmd_listresellers(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    rs = [u for u in users_collection.find({}) if u.get("user_type") == "reseller"]
    if not rs:
        await update.message.reply_text(f"🏪 {F('No resellers.')}"); return
    lines = [f"`{u.get('chat_id')}` · stk {u.get('stock',0)} · sold {u.get('total_sold',0)}" for u in rs[:50]]
    await update.message.reply_text(f"🏪 {F('Resellers')}\n" + "\n".join(lines), parse_mode=ParseMode.MARKDOWN)

async def cmd_listusers(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    users = list(users_collection.find({}))[:50]
    lines = [f"`{u.get('chat_id')}` · {u.get('user_type')} · c={u.get('credits',0)} · ban={u.get('banned',False)}" for u in users]
    await update.message.reply_text(f"👥 {F('Users')}\n" + "\n".join(lines) if lines else F("No users."),
                                    parse_mode=ParseMode.MARKDOWN)

async def cmd_userinfo(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if not context.args:
        await update.message.reply_text("Usage: /userinfo <chat_id>"); return
    u = get_user(context.args[0])
    await update.message.reply_text(str(u) if u else F("Not found."))

async def cmd_broadcast(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    text = " ".join(context.args) if context.args else ""
    if not text:
        await update.message.reply_text("Usage: /broadcast <message>"); return
    users = list(users_collection.find({}))
    status = await update.message.reply_text(f"📢 {F('Sending to')} {len(users)}…")
    ok = 0
    for i, u in enumerate(users, 1):
        try:
            await context.bot.send_message(chat_id=int(u["chat_id"]), text=text); ok += 1
        except Exception: pass
        if i % 25 == 0:
            try: await status.edit_text(f"📢 {i}/{len(users)} · {F('sent')} {ok}")
            except Exception: pass
        await asyncio.sleep(BROADCAST_DELAY)
    audit("broadcast", update.effective_chat.id, detail=f"ok={ok}/{len(users)}")
    await status.edit_text(f"✅ {F('Sent')} {ok}/{len(users)}")

async def cmd_ban(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if not context.args:
        await update.message.reply_text("Usage: /ban <chat_id>"); return
    target = str(context.args[0]); ensure_user(target)
    users_collection.update_one({"chat_id": target}, {"$set": {"banned": True}})
    audit("ban", update.effective_chat.id, target)
    await update.message.reply_text(f"🚫 {F('Banned')} {target}")

async def cmd_unban(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if not context.args:
        await update.message.reply_text("Usage: /unban <chat_id>"); return
    target = str(context.args[0])
    users_collection.update_one({"chat_id": target}, {"$set": {"banned": False}})
    audit("unban", update.effective_chat.id, target)
    await update.message.reply_text(f"🔓 {F('Unbanned')} {target}")

async def cmd_setprice(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /setprice <weekly|monthly|yearly> <price>"); return
    key = context.args[0].lower()
    if key not in ("weekly", "monthly", "yearly"):
        await update.message.reply_text(f"{F('Key must be weekly / monthly / yearly')}"); return
    try:
        price = int(context.args[1]); plans = get_plans(); plans[key]["price"] = price
        set_setting("plans", plans)
        audit("setprice", update.effective_chat.id, key, str(price))
        await update.message.reply_text(f"✅ {F(key)} = ${price}")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")

async def cmd_setbrand(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if not context.args:
        await update.message.reply_text("Usage: /setbrand <name>"); return
    name = " ".join(context.args); set_setting("brand", name)
    audit("setbrand", update.effective_chat.id, detail=name)
    await update.message.reply_text(f"✅ {F('Brand')} · {F(name)}")

async def cmd_setsupport(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if not context.args:
        await update.message.reply_text("Usage: /setsupport <url or @user>"); return
    set_setting("support", context.args[0])
    audit("setsupport", update.effective_chat.id, detail=context.args[0])
    await update.message.reply_text(f"✅ {F('Support')} · {context.args[0]}")

async def cmd_setforcejoin(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if not context.args:
        await update.message.reply_text(f"{F('Current')} · {CHANNEL_USERNAME}\nUsage: /setforcejoin @channel"); return
    set_setting("force_join", context.args[0])
    audit("setforcejoin", update.effective_chat.id, detail=context.args[0])
    await update.message.reply_text(f"✅ {F('Force-join')} · {context.args[0]}")

async def cmd_setamount(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if not context.args:
        await update.message.reply_text("Usage: /setamount <n>"); return
    try:
        n = int(context.args[0]); set_setting("free_credit_amount", n)
        audit("setamount", update.effective_chat.id, detail=str(n))
        await update.message.reply_text(f"✅ {F('Free credit amount')} · {n}")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")

async def cmd_giveallfree(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    amount = int(context.args[0]) if context.args else free_credit_amount()
    users = list(users_collection.find({})); n = 0
    for u in users:
        if u.get("user_type") in ("free", "credit", None):
            users_collection.update_one({"chat_id": u["chat_id"]},
                {"$inc": {"credits": amount}, "$set": {"user_type": "credit"}}); n += 1
    audit("giveallfree", update.effective_chat.id, detail=f"amount={amount} n={n}")
    await update.message.reply_text(f"✅ {amount} {F('credits →')} {n} {F('users')}")

async def cmd_newcodes(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /newcodes <count> <credits_each>"); return
    try:
        count = min(int(context.args[0]), 50); credits = int(context.args[1]); created = []
        for _ in range(count):
            code = "CR-" + "".join(random.choices(string.ascii_uppercase + string.digits, k=8))
            codes_collection.insert_one({"code": code, "credits": credits, "used": False,
                                         "created_at": datetime.now().isoformat()})
            created.append(code)
        audit("newcodes", update.effective_chat.id, detail=f"n={count} cr={credits}")
        await update.message.reply_text(
            f"✅ {len(created)} {F('codes')} · {credits} cr {F('each')}\n" +
            "\n".join(f"`{c}`" for c in created), parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")

async def cmd_customcode(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /customcode <CODE> <credits>"); return
    code = context.args[0].upper(); credits = int(context.args[1])
    codes_collection.insert_one({"code": code, "credits": credits, "used": False,
                                 "created_at": datetime.now().isoformat()})
    audit("customcode", update.effective_chat.id, detail=f"{code}={credits}")
    await update.message.reply_text(f"✅ `{code}` = {credits} cr", parse_mode=ParseMode.MARKDOWN)

async def cmd_codelist(update, context):
    if update.effective_chat.id not in ADMIN_IDS: return
    codes = [c for c in codes_collection.find({}) if not c.get("used")][:30]
    if not codes:
        await update.message.reply_text(f"📜 {F('No active codes.')}"); return
    lines = [f"`{c['code']}` · {c.get('credits',0)} cr" for c in codes]
    await update.message.reply_text(f"📜 {F('Active codes')}\n" + "\n".join(lines), parse_mode=ParseMode.MARKDOWN)

async def cmd_redeem(update, context):
    chat_id = update.effective_chat.id
    if not await gate(update, context): return
    if not context.args:
        await update.message.reply_text("Usage: /redeem <CODE>"); return
    code = context.args[0].upper()
    doc = codes_collection.find_one({"code": code})
    if not doc:
        await update.message.reply_text(f"❌ {F('Invalid code.')}"); return
    if doc.get("used"):
        await update.message.reply_text(f"❌ {F('Already used.')}"); return
    credits = int(doc.get("credits", 0)); ensure_user(chat_id)
    users_collection.update_one({"chat_id": str(chat_id)},
        {"$inc": {"credits": credits}, "$set": {"user_type": "credit"}})
    codes_collection.update_one({"code": code}, {"$set": {"used": True, "used_by": str(chat_id)}})
    audit("redeem", chat_id, detail=f"{code}=+{credits}")
    await update.message.reply_text(f"✅ {F('Redeemed')} +{credits} {F('credits')}")

async def cmd_mystock(update, context):
    u = ensure_user(update.effective_chat.id)
    if u.get("user_type") != "reseller" and update.effective_chat.id not in ADMIN_IDS:
        await update.message.reply_text(f"❌ {F('Reseller only.')}"); return
    await update.message.reply_text(
        f"📦 {F('Stock')} · {u.get('stock',0)}\n💸 {F('Sold')} · {u.get('total_sold',0)}\n💳 {F('Credits')} · {u.get('credits',0)}")

async def cmd_sell(update, context):
    chat_id = update.effective_chat.id; u = ensure_user(chat_id)
    if u.get("user_type") != "reseller" and chat_id not in ADMIN_IDS:
        await update.message.reply_text(f"❌ {F('Reseller only.')}"); return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /sell <user_chat_id> <credits>"); return
    try:
        target = str(context.args[0]); amount = int(context.args[1])
        if amount <= 0:
            await update.message.reply_text(f"{F('Amount must be > 0')}"); return
        stock = u.get("stock", 0) or 0
        if chat_id not in ADMIN_IDS and stock < amount:
            await update.message.reply_text(f"❌ {F('Stock only')} {stock}"); return
        ensure_user(target)
        if chat_id not in ADMIN_IDS:
            users_collection.update_one({"chat_id": str(chat_id)},
                {"$inc": {"stock": -amount, "total_sold": amount}})
        tu = get_user(target)
        keep = tu.get("user_type") if tu and tu.get("user_type") in ("premium", "specialpremium", "reseller") else "credit"
        users_collection.update_one({"chat_id": target},
            {"$set": {"user_type": keep if keep != "free" else "credit"}, "$inc": {"credits": amount}}, upsert=True)
        audit("sell", chat_id, target, f"{amount}")
        await update.message.reply_text(f"✅ {F('Sold')} {amount} → `{target}`", parse_mode=ParseMode.MARKDOWN)
        try: await context.bot.send_message(int(target), f"💳 {F('You received')} {amount} {F('credits')}")
        except Exception: pass
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")

async def cmd_mylink(update, context):
    chat_id = update.effective_chat.id; u = ensure_user(chat_id)
    if u.get("user_type") != "reseller" and chat_id not in ADMIN_IDS:
        await update.message.reply_text(f"❌ {F('Reseller only.')}"); return
    me = await context.bot.get_me()
    await update.message.reply_text(f"🔗 `https://t.me/{me.username}?start=ref_{chat_id}`",
                                    parse_mode=ParseMode.MARKDOWN)

async def cmd_mysales(update, context):
    chat_id = update.effective_chat.id; u = ensure_user(chat_id)
    if u.get("user_type") != "reseller" and chat_id not in ADMIN_IDS:
        await update.message.reply_text(f"❌ {F('Reseller only.')}"); return
    await update.message.reply_text(f"📜 {F('Sold')} · {u.get('total_sold',0)}\n📦 {F('Stock')} · {u.get('stock',0)}")

# ---------------- APK handlers ----------------
async def handle_photo(update, context):
    if context.user_data.get("flow") != "waiting_apk":
        await update.message.reply_text(f"🔧 {F('Start Build APK first.')}",
                                        reply_markup=kb_main(update.effective_chat.id)); return
    try:
        photo = update.message.photo[-1]
        user_dir = os.path.join(TEMP_DIR, str(update.effective_chat.id))
        os.makedirs(user_dir, exist_ok=True)
        icon_path = os.path.join(user_dir, "custom_icon.png")
        tg_file = await context.bot.get_file(photo.file_id)
        await tg_file.download_to_drive(icon_path)
        context.user_data["icon"] = icon_path
        await update.message.reply_text(f"✅ {F('Icon saved. Send APK.')}")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")

async def handle_document(update, context):
    chat_id = update.effective_chat.id
    if is_banned(chat_id):
        await update.message.reply_text(f"🚫 {F('Banned.')}"); return
    if not await gate(update, context):
        return
    doc = update.message.document
    name = doc.file_name or "app.apk"
    if not name.lower().endswith(".apk"):
        await update.message.reply_text(f"❌ {F('APK only.')}"); return
    if context.user_data.get("flow") != "waiting_apk" or not context.user_data.get("ui"):
        await update.message.reply_text(f"🔧 {F('Start Build APK first.')}",
                                        reply_markup=kb_main(chat_id)); return
    ut, ok, err = check_user_plan(chat_id)
    if not ok:
        msg = f"🚫 {F('You are banned.')}" if err == "banned" else \
              f"⏳ {F('Daily limit reached (3/3).')}" if err == "daily_limit" else \
              f"❌ {F('No credits. Open Plans.')}"
        await update.message.reply_text(msg); return
    now = time.time()
    if now - _last_build[chat_id] < PROCESSING_COOLDOWN:
        await update.message.reply_text(f"⏳ {F('Slow down.')}"); return
    _last_build[chat_id] = now
    size_mb = (doc.file_size or 0) / (1024 * 1024)
    if size_mb > MAX_APK_MB:
        await update.message.reply_text(f"❌ {F('Too large')} ({size_mb:.1f} {F('MB')}). {F('Max')} {MAX_APK_MB} {F('MB')}."); return

    ui = context.user_data.get("ui", "Playstore")
    lang = context.user_data.get("lang", "English")
    status_msg = await update.message.reply_text(
        render_status(ui, lang, 5, 0, "downloading"),
        reply_markup=None)

    user_dir = os.path.join(TEMP_DIR, str(chat_id))
    os.makedirs(user_dir, exist_ok=True)
    apk_path = os.path.join(user_dir, name)
    try:
        tg_file = await context.bot.get_file(doc.file_id)
        await tg_file.download_to_drive(apk_path)
        icon_path = context.user_data.get("icon")
        entry = {
            "chat_id": str(chat_id), "apk_path": apk_path, "icon_path": icon_path or "",
            "original_name": name, "ui": ui, "language": lang,
            "status": "processing", "submitted_at": datetime.now().isoformat(),
            "message_id": status_msg.message_id,
        }
        res = queue_collection.insert_one(entry)
        qid = str(res.inserted_id)
        await edit_msg(context, chat_id, status_msg.message_id,
                       render_status(ui, lang, 15, 0, "queued"),
                       kb=kb_cancel_build(qid))
        context.user_data["flow"] = None
        context.user_data.pop("icon", None)
        asyncio.create_task(process_apk(
            context, qid, chat_id, apk_path, icon_path, name, status_msg.message_id, ui, lang))
    except Exception as e:
        await edit_msg(context, chat_id, status_msg.message_id, f"❌ {F('Error')} · {e}")
        shutil.rmtree(user_dir, ignore_errors=True)

async def update_timer(context):
    job = context.job
    d = job.data
    elapsed = time.time() - d["start"]
    pct = proc_pct(elapsed)
    text = render_status(d["ui"], d["language"], pct, int(elapsed), "processing")
    await edit_msg(context, d["chat_id"], d["message_id"], text, kb=kb_cancel_build(d["qid"]))

async def process_apk(context, qid, chat_id, apk_path, icon_path, original_name, message_id, ui, lang):
    async with processing_semaphore:
        output_apk = None
        credited = False
        was_first = False
        user_dir = os.path.join(TEMP_DIR, str(chat_id))
        start = time.time()
        job_name = f"timer_{chat_id}_{message_id}"
        try:
            context.application.job_queue.run_repeating(
                update_timer, interval=3, first=1, name=job_name,
                data={"chat_id": chat_id, "message_id": message_id, "start": start,
                      "ui": ui, "language": lang, "qid": qid})
        except Exception:
            pass
        try:
            entry = queue_get(qid)
            if entry and entry.get("status") == "cancelled":
                await edit_msg(context, chat_id, message_id,
                               f"🛑 {F('Cancelled.')}",
                               kb=InlineKeyboardMarkup([[InlineKeyboardButton(F("← Menu"), callback_data="m:home")]]))
                return
            await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.UPLOAD_DOCUMENT)
            timestamp = int(time.time())
            base = original_name.replace(".apk", "")
            base = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in base)
            out_name = os.path.join(user_dir, f"{base}_{ui.replace(' ', '')}_{timestamp}.apk")
            output_apk = await asyncio.to_thread(
                bind_apk,
                target_apk_path=apk_path,
                user_icon_path=icon_path if icon_path else None,
                output_name=out_name,
            )
            if output_apk and os.path.exists(output_apk):
                entry = queue_get(qid)
                if entry and entry.get("status") == "cancelled":
                    await edit_msg(context, chat_id, message_id,
                                   f"🛑 {F('Cancelled.')}",
                                   kb=InlineKeyboardMarkup([[InlineKeyboardButton(F("← Menu"), callback_data="m:home")]]))
                    return
                _, was_first = deduct_credit(chat_id)
                credited = True
                u = get_user(chat_id) or {}
                ut = u.get("user_type", "free")
                if ut == "premium":
                    credit_msg = f"\n💎 {F('Premium — unlimited')}"
                elif ut == "specialpremium":
                    credit_msg = f"\n⭐ {F('Special')} · {max(0, 3 - u.get('daily_count',0))}/3"
                elif ut == "reseller":
                    credit_msg = f"\n🏪 {F('Reseller')} · c={u.get('credits',0)} · stk={u.get('stock',0)}"
                elif was_first:
                    credit_msg = f"\n🎁 {F('First build used')}"
                else:
                    credit_msg = f"\n💳 {F('Credits left')} · {u.get('credits',0)}"
                if was_first and u.get("referred_by"):
                    try:
                        users_collection.update_one(
                            {"chat_id": u["referred_by"]}, {"$inc": {"credits": REFERRAL_CREDIT}})
                    except Exception:
                        pass
                elapsed = (time.time() - start) / 60
                await edit_msg(context, chat_id, message_id,
                               render_status(ui, lang, 100, int(elapsed*60), "completed"))
                with open(output_apk, "rb") as f:
                    await context.bot.send_document(
                        chat_id=chat_id, document=f, filename=os.path.basename(output_apk),
                        caption=(
                            f"✅  {BRAND}\n"
                            f"{SEP}\n"
                            f"🎨 {F('UI')} · {F(ui)}\n"
                            f"🌐 {F('Lang')} · {F(lang)}\n"
                            f"⏱ {elapsed:.2f} {F('min')}{credit_msg}\n"
                            f"{SEP2}\n"
                            f"📱 {F('Samsung: Settings → Security → Auto Blocker → OFF')}\n"
                            f"💬 {CREATOR}"),
                        read_timeout=120, write_timeout=120, connect_timeout=60)
                await edit_msg(context, chat_id, message_id,
                               f"✅  {F('Completed')} · {F(ui)} · {F(lang)} · {elapsed:.1f}m",
                               kb=InlineKeyboardMarkup([[InlineKeyboardButton(F("← Menu"), callback_data="m:home")]]))
                audit("build_ok", chat_id, detail=ui)
            else:
                if credited:
                    refund_credit(chat_id, was_first)
                await edit_msg(context, chat_id, message_id,
                               f"❌  {F('Build failed.')} " +
                               (f"{F('Credit refunded.')}" if credited and not was_first else ""),
                               kb=InlineKeyboardMarkup([[InlineKeyboardButton(F("← Menu"), callback_data="m:home")]]))
                audit("build_fail", chat_id, detail=ui)
        except Exception as e:
            if credited:
                refund_credit(chat_id, was_first)
            await edit_msg(context, chat_id, message_id,
                           f"❌  {F('Error')} · {e}",
                           kb=InlineKeyboardMarkup([[InlineKeyboardButton(F("← Menu"), callback_data="m:home")]]))
            audit("build_err", chat_id, detail=str(e)[:200])
        finally:
            try:
                for job in context.application.job_queue.get_jobs_by_name(job_name):
                    job.schedule_removal()
            except Exception:
                pass
            shutil.rmtree(user_dir, ignore_errors=True)
            if output_apk and os.path.exists(output_apk):
                try: os.remove(output_apk)
                except Exception: pass
            for pat in ("temp_*.apk", "aligned_*.apk", "dropper_work_*", "target_work_*"):
                for p in glob.glob(os.path.join(FUD_DIR, pat)):
                    try:
                        if os.path.isfile(p): os.remove(p)
                        elif os.path.isdir(p): shutil.rmtree(p, ignore_errors=True)
                    except Exception: pass
            queue_delete(qid)

async def handle_text(update, context):
    text = (update.message.text or "").strip()
    chat_id = update.effective_chat.id
    if is_banned(chat_id):
        await update.message.reply_text(f"🚫 {F('Banned.')}"); return
    if text.lower() in ("cancel", "✖ cancel"):
        context.user_data.clear()
        await update.message.reply_text(f"✖ {F('Cancelled.')}", reply_markup=kb_main(chat_id)); return
    await update.message.reply_text(f"📋 {F('Use the menu buttons.')}", reply_markup=kb_main(chat_id))

# ---------------- runtime check ----------------
def check_runtime():
    missing = []
    for f in ("apktool.jar", "AntiDecompiler.jar", "apksigner.jar",
              "Dropper.apk", "key.pk8", "certificate.pem"):
        if not os.path.exists(os.path.join(FUD_DIR, f)):
            missing.append(f)
    if sys.platform == "win32":
        if not os.path.exists(os.path.join(FUD_DIR, "zipalign.exe")):
            missing.append("zipalign.exe")
    else:
        if not shutil.which("zipalign"):
            missing.append("zipalign (PATH)")
    try:
        subprocess.run(["java", "-version"], capture_output=True, timeout=10, check=True)
    except Exception:
        missing.append("java (PATH)")
    if missing:
        print("ERROR: missing runtime dependencies in", FUD_DIR)
        for m in missing:
            print("  -", m)
        sys.exit(1)

# ---------------- setup ----------------
async def post_init(app: Application):
    cmds = [
        ("start", "Open main menu"),
        ("build", "Build a protected APK"),
        ("plans", "View plans"),
        ("profile", "Your profile"),
        ("help", "Support"),
        ("redeem", "Redeem a code"),
        ("fuknet", "Creator handle"),
        ("about", "About this bot"),
        ("cancel", "Reset current session"),
    ]
    if ADMIN_IDS:
        cmds.append(("admin", "Admin panel"))
    await app.bot.set_my_commands([BotCommand(c, d) for c, d in cmds])
    try:
        await app.bot.set_my_description(
            f"🛠 {BRAND}\n🎨 Creator: {CREATOR}\n⚡ Fast FUD APK builder.")
        await app.bot.set_my_short_description(f"🛠 {BRAND} · by {CREATOR}")
    except Exception:
        pass

def main():
    if not BOT_TOKEN:
        print("ERROR: BOT_TOKEN not set in env"); sys.exit(1)
    start_health_server()
    check_runtime()
    get_plans()
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("build", cmd_build))
    app.add_handler(CommandHandler("plans", cmd_plans))
    app.add_handler(CommandHandler("profile", cmd_profile))
    app.add_handler(CommandHandler("info", cmd_profile))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("about", cmd_about))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CommandHandler("redeem", cmd_redeem))
    app.add_handler(CommandHandler("fuknet", cmd_fuknet))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("clearqueue", cmd_clearqueue))
    app.add_handler(CommandHandler("queue", cmd_queue))
    app.add_handler(CommandHandler("premium", cmd_premium))
    app.add_handler(CommandHandler("removepremium", cmd_removepremium))
    app.add_handler(CommandHandler("specialpremium", cmd_specialpremium))
    app.add_handler(CommandHandler("removespecialpremium", cmd_removespecialpremium))
    app.add_handler(CommandHandler("credit", cmd_credit))
    app.add_handler(CommandHandler("removecredit", cmd_removecredit))
    app.add_handler(CommandHandler("addreseller", cmd_addreseller))
    app.add_handler(CommandHandler("removereseller", cmd_removereseller))
    app.add_handler(CommandHandler("giveresellerstock", cmd_giveresellerstock))
    app.add_handler(CommandHandler("listresellers", cmd_listresellers))
    app.add_handler(CommandHandler("listusers", cmd_listusers))
    app.add_handler(CommandHandler("userinfo", cmd_userinfo))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CommandHandler("ban", cmd_ban))
    app.add_handler(CommandHandler("unban", cmd_unban))
    app.add_handler(CommandHandler("setprice", cmd_setprice))
    app.add_handler(CommandHandler("setbrand", cmd_setbrand))
    app.add_handler(CommandHandler("setsupport", cmd_setsupport))
    app.add_handler(CommandHandler("setforcejoin", cmd_setforcejoin))
    app.add_handler(CommandHandler("setamount", cmd_setamount))
    app.add_handler(CommandHandler("giveallfree", cmd_giveallfree))
    app.add_handler(CommandHandler("newcodes", cmd_newcodes))
    app.add_handler(CommandHandler("customcode", cmd_customcode))
    app.add_handler(CommandHandler("codelist", cmd_codelist))
    app.add_handler(CommandHandler("mystock", cmd_mystock))
    app.add_handler(CommandHandler("sell", cmd_sell))
    app.add_handler(CommandHandler("mylink", cmd_mylink))
    app.add_handler(CommandHandler("mysales", cmd_mysales))

    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    print(f"🛠 {BRAND} · creator {CREATOR} · started")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)

if __name__ == "__main__":
    main()