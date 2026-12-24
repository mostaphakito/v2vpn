import asyncio
import json
import logging
import os
import sqlite3
import subprocess
from datetime import datetime, timedelta

import aiohttp
from aiogram import Bot, Dispatcher, Router, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, BotCommand
)

logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "6425100163"))
CHANNEL_ID = os.getenv("CHANNEL_ID")
GROUP_ID = os.getenv("GROUP_ID")
CHANNEL_LINK = os.getenv("CHANNEL_LINK", "")
GROUP_LINK = os.getenv("GROUP_LINK", "")
GH_PAT = os.getenv("GH_PAT", "")
GH_REPO = os.getenv("GH_REPO", "")

BOT_USERNAME = None
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETTINGS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config_settings.json")

CAMPAIGN_TEXT_BASE = (
    "📣 تفاعل وروني تفاعلكم\n"
    "⚠️ الملف صالح لهذه الساعة فقط، وإذا شاركته مع آخر سيتوقف.\n"
)

SNI_PRESETS = [
    ("📸 سناب", "www.snapchat.com"),
    ("📺 يوتيوب", "www.youtube.com"),
    ("🔍 غوغل", "www.google.com"),
    ("📘 فيسبوك", "www.facebook.com"),
    ("📷 انستغرام", "www.instagram.com"),
    ("🎬 نتفليكس", "www.netflix.com"),
    ("🎵 تيك توك", "www.tiktok.com"),
    ("💬 واتساب", "web.whatsapp.com"),
    ("✈️ تيليجرام", "web.telegram.org"),
    ("🐦 تويتر", "twitter.com"),
    ("✏️ آخر", "custom"),
]

if not BOT_TOKEN:
    raise SystemExit("BOT_TOKEN غير موجود")


def parse_chat(v):
    if not v:
        return None
    v = v.strip()
    return int(v) if v.lstrip("-").isdigit() else v


CHANNEL_ID = parse_chat(CHANNEL_ID)
GROUP_ID = parse_chat(GROUP_ID)

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)

db = sqlite3.connect("bot.db", check_same_thread=False)
db.row_factory = sqlite3.Row


def now():
    return datetime.utcnow().isoformat()


def to_chat_id(s):
    s = str(s)
    return int(s) if s.lstrip("-").isdigit() else s


# ==================== Settings ====================

DEFAULT_SETTINGS = {
    "sni": "www.snapchat.com",
    "protocol": "vmess",
    "network": "ws",
    "quota": 15,
    "uuid": "5c040f1d-45db-43bd-8d46-e4950e433735",
    "path": "/ws",
    "enabled": True,
    "inject_enabled": False,
    "inject_host": "",
    "inject_port": "",
    "inject_payload": "",
    "updated_at": ""
}


def load_settings():
    if os.path.exists(SETTINGS_PATH):
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            for k, v in DEFAULT_SETTINGS.items():
                data.setdefault(k, v)
            return data
        except Exception:
            pass
    return dict(DEFAULT_SETTINGS)


def save_settings(data):
    data["updated_at"] = now()
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    if not GH_PAT or not GH_REPO:
        return
    try:
        if os.path.isdir(os.path.join(REPO_ROOT, ".git")):
            subprocess.run(["git", "add", "bot/config_settings.json"], cwd=REPO_ROOT, check=False, capture_output=True)
            subprocess.run(["git", "commit", "-m", f"settings {now()}"], cwd=REPO_ROOT, check=False, capture_output=True)
            subprocess.run(["git", "pull", "--rebase"], cwd=REPO_ROOT, check=False, capture_output=True)
            subprocess.run(["git", "push"], cwd=REPO_ROOT, check=False, capture_output=True)
    except Exception as e:
        logging.warning(f"git settings push failed: {e}")


# ==================== GitHub API ====================

def gh_headers():
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {GH_PAT}",
        "X-GitHub-Api-Version": "2022-11-28",
    }


async def github_trigger_hourly(override=False, sni=None, protocol=None, network=None, quota=None):
    if not GH_PAT or not GH_REPO:
        return False, "GH_PAT / GH_REPO غير مضبوطين"
    url = f"https://api.github.com/repos/{GH_REPO}/actions/workflows/hourly-config.yml/dispatches"
    inputs = {"override": "true" if override else "false"}
    if sni: inputs["sni"] = sni
    if protocol: inputs["protocol"] = protocol
    if network: inputs["network"] = network
    if quota is not None: inputs["quota"] = str(quota)
    data = {"ref": "main", "inputs": inputs}
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post(url, json=data, headers=gh_headers()) as r:
                if r.status == 204:
                    return True, "تم إطلاق التوليد"
                txt = await r.text()
                return False, f"HTTP {r.status}: {txt[:200]}"
    except Exception as e:
        return False, str(e)


async def github_cancel_active():
    if not GH_PAT or not GH_REPO:
        return 0
    url = f"https://api.github.com/repos/{GH_REPO}/actions/workflows/hourly-config.yml/runs?status=in_progress"
    cancelled = 0
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(url, headers=gh_headers()) as r:
                data = await r.json()
            for run in data.get("workflow_runs", []):
                cid = run["id"]
                cu = f"https://api.github.com/repos/{GH_REPO}/actions/runs/{cid}/cancel"
                async with s.post(cu, headers=gh_headers()) as cr:
                    if cr.status in (202, 204):
                        cancelled += 1
    except Exception as e:
        logging.warning(f"cancel failed: {e}")
    return cancelled


async def github_active_runs():
    if not GH_PAT or not GH_REPO:
        return []
    url = f"https://api.github.com/repos/{GH_REPO}/actions/workflows/hourly-config.yml/runs?status=in_progress"
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(url, headers=gh_headers()) as r:
                data = await r.json()
            return data.get("workflow_runs", [])
    except Exception:
        return []


# ==================== DB ====================

def init_db():
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users(
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        first_name TEXT,
        allowed INTEGER DEFAULT 0,
        interacted INTEGER DEFAULT 0,
        joined_channel INTEGER DEFAULT 0,
        joined_group INTEGER DEFAULT 0,
        created_at TEXT
    );
    CREATE TABLE IF NOT EXISTS configs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT,
        file_id TEXT,
        caption TEXT,
        active INTEGER DEFAULT 1,
        created_at TEXT
    );
    CREATE TABLE IF NOT EXISTS campaigns(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        text TEXT,
        cfg_id INTEGER,
        quota INTEGER DEFAULT 15,
        is_current INTEGER DEFAULT 1,
        hour_key TEXT,
        sni TEXT,
        protocol TEXT,
        network TEXT,
        created_at TEXT
    );
    CREATE TABLE IF NOT EXISTS campaign_messages(
        campaign_id INTEGER,
        chat_id TEXT,
        message_id INTEGER,
        orig_text TEXT
    );
    CREATE TABLE IF NOT EXISTS participations(
        campaign_id INTEGER,
        user_id INTEGER,
        created_at TEXT,
        PRIMARY KEY(campaign_id, user_id)
    );
    """)
    db.commit()


init_db()


def upsert_user(user):
    db.execute(
        "INSERT OR IGNORE INTO users(user_id,username,first_name,created_at) VALUES(?,?,?,?)",
        (user.id, user.username, user.first_name, now())
    )
    db.execute(
        "UPDATE users SET username=?, first_name=? WHERE user_id=?",
        (user.username, user.first_name, user.id)
    )
    db.commit()


async def is_member(chat_id, user_id):
    if not chat_id:
        return True
    try:
        m = await bot.get_chat_member(chat_id, user_id)
        return m.status in ("member", "administrator", "creator")
    except Exception:
        return False


def get_current_campaign():
    return db.execute("SELECT * FROM campaigns WHERE is_current=1 ORDER BY id DESC LIMIT 1").fetchone()


# ==================== Keyboards ====================

def campaign_kb(cid):
    if not BOT_USERNAME:
        return None
    u = f"https://t.me/{BOT_USERNAME}?start=join_{cid}"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❤️ دعم", url=u), InlineKeyboardButton(text="👍 أعجبني", url=u)],
        [InlineKeyboardButton(text="🔥 حماس", url=u), InlineKeyboardButton(text="⭐️ ممتاز", url=u)],
    ])


def reminder_kb(cid):
    rows = []
    if CHANNEL_LINK:
        rows.append([InlineKeyboardButton(text="📢 اشترك في القناة", url=CHANNEL_LINK)])
    if GROUP_LINK:
        rows.append([InlineKeyboardButton(text="👥 اشترك في المجموعة", url=GROUP_LINK)])
    rows.append([InlineKeyboardButton(text="🔄 تحقق مرة أخرى", callback_data=f"recheck:{cid}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def go_group_kb():
    if GROUP_LINK:
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="👥 اذهب إلى المجموعة", url=GROUP_LINK)]])
    return None


def admin_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⚙️ لوحة التحكم بالإعدادات", callback_data="ctl_menu")],
        [InlineKeyboardButton(text="📊 حالة الحملة", callback_data="admin_status")],
        [InlineKeyboardButton(text="🚀 تشغيل الآن", callback_data="ctl_trigger_now")],
        [InlineKeyboardButton(text="🛑 إيقاف التشغيل الحالي", callback_data="ctl_stop")],
        [InlineKeyboardButton(text="📂 الملفات", callback_data="admin_files")],
        [InlineKeyboardButton(text="👥 المستخدمون", callback_data="admin_users")],
        [InlineKeyboardButton(text="📈 إحصائيات", callback_data="admin_stats")],
    ])


def ctl_menu_kb():
    s = load_settings()
    en = "✅ مفعل" if s["enabled"] else "❌ معطل"
    inj = "✅ مفعل" if s["inject_enabled"] else "❌ معطل"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🎯 SNI: {s['sni']}", callback_data="ctl_sni_menu")],
        [InlineKeyboardButton(text=f"🔧 البروتوكول: {s['protocol'].upper()}", callback_data="ctl_proto_menu")],
        [InlineKeyboardButton(text=f"🌐 النمط: {s['network'].upper()}", callback_data="ctl_net_menu")],
        [InlineKeyboardButton(text=f"👥 الحصة: {s['quota']}", callback_data="ctl_quota_menu")],
        [InlineKeyboardButton(text=f"⚡ الحقن: {inj}", callback_data="ctl_inj_menu")],
        [InlineKeyboardButton(text=f"🔄 التوليد التلقائي: {en}", callback_data="ctl_toggle_enabled")],
        [InlineKeyboardButton(text="✏️ تعديل UUID/Path", callback_data="ctl_uuid_path")],
        [InlineKeyboardButton(text="🔙 رجوع", callback_data="ctl_back")],
    ])


# ==================== FSM States ====================

class CtlStates(StatesGroup):
    custom_sni = State()
    custom_quota = State()
    inject_host = State()
    inject_port = State()
    inject_payload = State()
    uuid = State()
    path = State()


# ==================== Campaign ====================

async def create_campaign_and_post(cfg_id, hour_key_override=None, quota_override=None, sni="", proto="", net=""):
    cfg = db.execute("SELECT * FROM configs WHERE id=?", (cfg_id,)).fetchone()
    if not cfg:
        return None
    hour_key = hour_key_override or datetime.utcnow().strftime("%Y%m%d%H")
    if db.execute("SELECT id FROM campaigns WHERE hour_key=?", (hour_key,)).fetchone():
        return None
    quota = quota_override or load_settings()["quota"]
    db.execute("UPDATE campaigns SET is_current=0 WHERE is_current=1")
    cur = db.execute(
        "INSERT INTO campaigns(text,cfg_id,quota,is_current,hour_key,sni,protocol,network,created_at) VALUES(?,?,?,1,?,?,?,?,?)",
        (CAMPAIGN_TEXT_BASE + f"🎁 الحصة: {quota} مستخدم", cfg_id, quota, hour_key, sni, proto, net, now())
    )
    cid = cur.lastrowid
    db.commit()

    text = CAMPAIGN_TEXT_BASE + (
        f"🎁 الحصة: {quota} مستخدم فقط لهذه الساعة.\n"
        f"🎯 الهدف: {sni or 'default'}\n"
        "اضغط على أحد الأزرار للانتقال إلى البوت والتحقق والحصول على الملف."
    )
    db.execute("UPDATE campaigns SET text=? WHERE id=?", (text, cid))
    db.commit()

    kb = campaign_kb(cid)
    chats = []
    if GROUP_ID: chats.append(GROUP_ID)
    if CHANNEL_ID: chats.append(CHANNEL_ID)
    for chat in chats:
        try:
            msg = await bot.send_message(chat, text, reply_markup=kb)
            db.execute("INSERT INTO campaign_messages(campaign_id,chat_id,message_id,orig_text) VALUES(?,?,?,?)",
                       (cid, str(chat), msg.message_id, text))
        except Exception as e:
            logging.warning(f"post campaign to {chat} failed: {e}")
    db.commit()
    return cid


async def mark_quota_reached(cid):
    rows = db.execute("SELECT chat_id,message_id,orig_text FROM campaign_messages WHERE campaign_id=?", (cid,)).fetchall()
    new_text = None
    for r in rows:
        if new_text is None:
            new_text = r["orig_text"] + "\n\n✅ تم توزيع الحصة بالكامل — انتظر الساعة القادمة."
        try:
            await bot.edit_message_text(text=new_text, chat_id=to_chat_id(r["chat_id"]),
                                        message_id=r["message_id"], reply_markup=None)
        except Exception as e:
            logging.warning(f"edit quota msg failed: {e}")


async def send_file_to_user(uid, cfg_id):
    cfg = db.execute("SELECT * FROM configs WHERE id=?", (cfg_id,)).fetchone()
    if not cfg:
        await bot.send_message(uid, "الملف غير متوفر.")
        return
    camp = db.execute("SELECT hour_key, sni FROM campaigns WHERE cfg_id=? ORDER BY id DESC LIMIT 1", (cfg_id,)).fetchone()
    expiry = ""
    if camp and camp["hour_key"]:
        try:
            dt = datetime.strptime(camp["hour_key"], "%Y%m%d%H") + timedelta(hours=1)
            expiry = f"⏰ صالح حتى {dt.strftime('%H:%M')} UTC."
        except Exception:
            pass
    warning = (
        "⚠️ هذا الملف مخصص لك فقط. إذا شاركته مع آخر سيتوقف.\n"
        f"{expiry}"
    )
    caption = warning
    if cfg["caption"]:
        caption += "\n\n" + cfg["caption"]
    await bot.send_document(uid, cfg["file_id"], caption=caption)


async def process_join(uid, cid):
    camp = db.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
    if not camp:
        return ("expired", "الحملة غير موجودة.", None)
    if not camp["is_current"]:
        return ("expired", "انتهت صلاحية هذه الحملة. انتظر المنشور الجديد.", None)
    ch = await is_member(CHANNEL_ID, uid) if CHANNEL_ID else True
    gr = await is_member(GROUP_ID, uid) if GROUP_ID else True
    if not (ch and gr):
        return ("not_member", "اشترك في القناة والمجموعة ثم اضغط تحقق.", (ch, gr))
    if db.execute("SELECT 1 FROM participations WHERE campaign_id=? AND user_id=?", (cid, uid)).fetchone():
        return ("already", "لقد حصلت على الملف مسبقاً.", camp["cfg_id"])
    cnt = db.execute("SELECT COUNT(*) c FROM participations WHERE campaign_id=?", (cid,)).fetchone()["c"]
    if cnt >= camp["quota"]:
        return ("quota_full", "انتهت حصة هذه الساعة. انتظر الساعة القادمة.", None)
    db.execute("INSERT INTO participations(campaign_id,user_id,created_at) VALUES(?,?,?)", (cid, uid, now()))
    db.execute("UPDATE users SET allowed=1, interacted=1 WHERE user_id=?", (uid,))
    db.commit()
    if cnt + 1 >= camp["quota"]:
        await mark_quota_reached(cid)
    return ("ok", "تم التحقق ✅", camp["cfg_id"])


async def handle_join(m: Message, cid: int):
    status, text, extra = await process_join(m.from_user.id, cid)
    if status == "ok":
        await m.answer("✅ تم التحقق. جارٍ إرسال الملف...")
        await send_file_to_user(m.from_user.id, extra)
    elif status == "already":
        await m.answer("حصلت على الملف مسبقاً. جارٍ الإعادة...")
        await send_file_to_user(m.from_user.id, extra)
    elif status == "not_member":
        await m.answer(text, reply_markup=reminder_kb(cid))
    else:
        await m.answer(text, reply_markup=go_group_kb() if status == "expired" else None)


# ==================== Handlers ====================

@router.message(CommandStart())
async def cmd_start(m: Message):
    upsert_user(m.from_user)
    parts = (m.text or "").split(maxsplit=1)
    payload = parts[1] if len(parts) > 1 else ""
    if m.from_user.id == ADMIN_ID:
        await m.answer("لوحة التحكم:", reply_markup=admin_kb())
        return
    if payload.startswith("join_"):
        try: cid = int(payload.split("_", 1)[1])
        except Exception: cid = None
        if cid:
            await handle_join(m, cid)
            return
    await m.answer("أهلاً. للوصول إلى الملفات انتظر المنشور في المجموعة واضغط زر التفاعل.")


@router.callback_query(F.data.startswith("recheck:"))
async def on_recheck(cq: CallbackQuery):
    try: cid = int(cq.data.split(":", 1)[1])
    except Exception: cid = 0
    upsert_user(cq.from_user)
    status, text, extra = await process_join(cq.from_user.id, cid)
    await cq.answer()
    if status in ("ok", "already"):
        await cq.message.answer("جارٍ الإرسال...")
        await send_file_to_user(cq.from_user.id, extra)
    elif status == "not_member":
        await cq.message.answer(text, reply_markup=reminder_kb(cid))
    else:
        await cq.message.answer(text, reply_markup=go_group_kb() if status == "expired" else None)


# ==================== Admin: Campaign/Users/Stats ====================

@router.callback_query(F.data == "admin_status")
async def admin_status(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    camp = get_current_campaign()
    runs = await github_active_runs()
    txt = f"🔄 عمليات GitHub النشطة: {len(runs)}\n\n"
    if camp:
        cnt = db.execute("SELECT COUNT(*) c FROM participations WHERE campaign_id=?", (camp["id"],)).fetchone()["c"]
        txt += (f"📊 الحملة #{camp['id']}\nالساعة: {camp['hour_key']}\n"
                f"SNI: {camp['sni']}\nالبروتوكول: {camp['protocol']} / {camp['network']}\n"
                f"الحصة: {cnt}/{camp['quota']}\nالملف: #{camp['cfg_id']}")
    else:
        txt += "لا توجد حملة حالية."
    await cq.message.answer(txt)
    await cq.answer()


@router.callback_query(F.data == "admin_files")
async def admin_files(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    rows = db.execute("SELECT id,name,active FROM configs ORDER BY id DESC LIMIT 30").fetchall()
    if not rows:
        await cq.message.answer("لا توجد ملفات."); await cq.answer(); return
    kb = [[InlineKeyboardButton(text=f"{'✅' if r['active'] else '❌'} {r['name']} (#{r['id']})",
                                callback_data=f"delcfg:{r['id']}")] for r in rows]
    await cq.message.answer("اضغط لتعطيل/تفعيل:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await cq.answer()


@router.callback_query(F.data.startswith("delcfg:"))
async def toggle_cfg(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    cid = int(cq.data.split(":", 1)[1])
    db.execute("UPDATE configs SET active = 1 - active WHERE id=?", (cid,)); db.commit()
    await cq.answer("تم التبديل"); await admin_files(cq)


@router.callback_query(F.data == "admin_users")
async def admin_users(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    rows = db.execute("SELECT user_id,username,allowed,interacted,joined_channel,joined_group FROM users ORDER BY created_at DESC LIMIT 50").fetchall()
    lines = [f"👥 آخر {len(rows)} مستخدم:"]
    for r in rows:
        lines.append(f"<code>{r['user_id']}</code> @{r['username'] or '-'} a={r['allowed']} i={r['interacted']} ch={r['joined_channel']} gr={r['joined_group']}")
    await cq.message.answer("\n".join(lines)); await cq.answer()


@router.callback_query(F.data == "admin_stats")
async def admin_stats(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    total = db.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
    allowed = db.execute("SELECT COUNT(*) c FROM users WHERE allowed=1").fetchone()["c"]
    interacted = db.execute("SELECT COUNT(*) c FROM users WHERE interacted=1").fetchone()["c"]
    configs = db.execute("SELECT COUNT(*) c FROM configs WHERE active=1").fetchone()["c"]
    campaigns = db.execute("SELECT COUNT(*) c FROM campaigns").fetchone()["c"]
    await cq.message.answer(
        f"📊 المستخدمون: {total}\nالمسموح: {allowed}\nتفاعلوا: {interacted}\nالملفات النشطة: {configs}\nالحملات: {campaigns}"
    )
    await cq.answer()


# ==================== Config Control Panel ====================

@router.callback_query(F.data == "ctl_menu")
async def ctl_menu(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    s = load_settings()
    text = (f"⚙️ لوحة الإعدادات الحالية:\n\n"
            f"🎯 SNI: <code>{s['sni']}</code>\n"
            f"🔧 البروتوكول: <b>{s['protocol'].upper()}</b>\n"
            f"🌐 النمط: <b>{s['network'].upper()}</b>\n"
            f"👥 الحصة: <b>{s['quota']}</b>\n"
            f"🆔 UUID: <code>{s['uuid']}</code>\n"
            f"📁 Path: <code>{s['path']}</code>\n"
            f"🔄 التوليد التلقائي: {'✅' if s['enabled'] else '❌'}\n"
            f"⚡ الحقن: {'✅' if s['inject_enabled'] else '❌'}\n")
    await cq.message.edit_text(text, reply_markup=ctl_menu_kb())
    await cq.answer()


@router.callback_query(F.data == "ctl_back")
async def ctl_back(cq: CallbackQuery):
    await cq.message.edit_text("لوحة التحكم:", reply_markup=admin_kb())
    await cq.answer()


@router.callback_query(F.data == "ctl_sni_menu")
async def ctl_sni_menu(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    kb = [[InlineKeyboardButton(text=name, callback_data=f"ctl_sni_set:{val}")] for name, val in SNI_PRESETS]
    kb.append([InlineKeyboardButton(text="🔙 رجوع", callback_data="ctl_menu")])
    await cq.message.edit_text("اختر SNI (الهدف الذي سيظهر للمشغّل):", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await cq.answer()


@router.callback_query(F.data.startswith("ctl_sni_set:"))
async def ctl_sni_set(cq: CallbackQuery, state: FSMContext):
    val = cq.data.split(":", 1)[1]
    if val == "custom":
        await state.set_state(CtlStates.custom_sni)
        await cq.message.answer("أرسل SNI مخصصاً (مثل www.example.com):")
        await cq.answer()
        return
    s = load_settings(); s["sni"] = val; save_settings(s)
    await cq.answer(f"SNI = {val}")
    await ctl_menu(cq)


@router.message(CtlStates.custom_sni)
async def set_custom_sni(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID: return
    s = load_settings(); s["sni"] = (m.text or "").strip(); save_settings(s)
    await state.clear()
    await m.answer(f"✅ SNI = {s['sni']}", reply_markup=admin_kb())


@router.callback_query(F.data == "ctl_proto_menu")
async def ctl_proto_menu(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    kb = [
        [InlineKeyboardButton(text="VMess", callback_data="ctl_proto_set:vmess")],
        [InlineKeyboardButton(text="VLESS", callback_data="ctl_proto_set:vless")],
        [InlineKeyboardButton(text="🔙 رجوع", callback_data="ctl_menu")],
    ]
    await cq.message.edit_text("اختر البروتوكول:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await cq.answer()


@router.callback_query(F.data.startswith("ctl_proto_set:"))
async def ctl_proto_set(cq: CallbackQuery):
    val = cq.data.split(":", 1)[1]
    s = load_settings(); s["protocol"] = val; save_settings(s)
    await cq.answer(f"تم: {val.upper()}")
    await ctl_menu(cq)


@router.callback_query(F.data == "ctl_net_menu")
async def ctl_net_menu(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    kb = [
        [InlineKeyboardButton(text="WebSocket", callback_data="ctl_net_set:ws")],
        [InlineKeyboardButton(text="TCP + TLS", callback_data="ctl_net_set:tcp")],
        [InlineKeyboardButton(text="🔙 رجوع", callback_data="ctl_menu")],
    ]
    await cq.message.edit_text("اختر نمط النقل:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await cq.answer()


@router.callback_query(F.data.startswith("ctl_net_set:"))
async def ctl_net_set(cq: CallbackQuery):
    val = cq.data.split(":", 1)[1]
    s = load_settings(); s["network"] = val; save_settings(s)
    await cq.answer(f"تم: {val.upper()}")
    await ctl_menu(cq)


@router.callback_query(F.data == "ctl_quota_menu")
async def ctl_quota_menu(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    kb = [
        [InlineKeyboardButton(text="5", callback_data="ctl_quota_set:5"),
         InlineKeyboardButton(text="10", callback_data="ctl_quota_set:10"),
         InlineKeyboardButton(text="15", callback_data="ctl_quota_set:15")],
        [InlineKeyboardButton(text="20", callback_data="ctl_quota_set:20"),
         InlineKeyboardButton(text="30", callback_data="ctl_quota_set:30"),
         InlineKeyboardButton(text="✏️ آخر", callback_data="ctl_quota_set:custom")],
        [InlineKeyboardButton(text="🔙 رجوع", callback_data="ctl_menu")],
    ]
    await cq.message.edit_text("اختر الحصة لكل ساعة:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await cq.answer()


@router.callback_query(F.data.startswith("ctl_quota_set:"))
async def ctl_quota_set(cq: CallbackQuery, state: FSMContext):
    val = cq.data.split(":", 1)[1]
    if val == "custom":
        await state.set_state(CtlStates.custom_quota)
        await cq.message.answer("أرسل رقماً:")
        await cq.answer(); return
    s = load_settings(); s["quota"] = int(val); save_settings(s)
    await cq.answer(f"الحصة: {val}")
    await ctl_menu(cq)


@router.message(CtlStates.custom_quota)
async def set_custom_quota(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID: return
    try: q = int((m.text or "").strip())
    except: await m.answer("رقم غير صحيح"); return
    s = load_settings(); s["quota"] = q; save_settings(s)
    await state.clear(); await m.answer(f"✅ الحصة = {q}", reply_markup=admin_kb())


@router.callback_query(F.data == "ctl_toggle_enabled")
async def ctl_toggle_enabled(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    s = load_settings(); s["enabled"] = not s["enabled"]; save_settings(s)
    await cq.answer("مفعّل" if s["enabled"] else "معطّل")
    await ctl_menu(cq)


@router.callback_query(F.data == "ctl_inj_menu")
async def ctl_inj_menu(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    s = load_settings()
    kb = [
        [InlineKeyboardButton(text=f"⚡ الحالة: {'✅' if s['inject_enabled'] else '❌'}",
                              callback_data="ctl_inj_toggle")],
        [InlineKeyboardButton(text=f"Host: {s['inject_host'] or '-'}", callback_data="ctl_inj_host")],
        [InlineKeyboardButton(text=f"Port: {s['inject_port'] or '-'}", callback_data="ctl_inj_port")],
        [InlineKeyboardButton(text="📝 Payload", callback_data="ctl_inj_payload")],
        [InlineKeyboardButton(text="🔙 رجوع", callback_data="ctl_menu")],
    ]
    await cq.message.edit_text("إعدادات الحقن (اختياري):", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await cq.answer()


@router.callback_query(F.data == "ctl_inj_toggle")
async def ctl_inj_toggle(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID: await cq.answer("لا"); return
    s = load_settings(); s["inject_enabled"] = not s["inject_enabled"]; save_settings(s)
    await ctl_inj_menu(cq)


@router.callback_query(F.data == "ctl_inj_host")
async def ctl_inj_host(cq: CallbackQuery, state: FSMContext):
    await state.set_state(CtlStates.inject_host)
    await cq.message.answer("أرسل Host:");
    await cq.answer()


@router.message(CtlStates.inject_host)
async def set_inj_host(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID: return
    s = load_settings(); s["inject_host"] = (m.text or "").strip(); save_settings(s)
    await state.clear(); await m.answer("✅", reply_markup=admin_kb())


@router.callback_query(F.data == "ctl_inj_port")
async def ctl_inj_port(cq: CallbackQuery, state: FSMContext):
    await state.set_state(CtlStates.inject_port)
    await cq.message.answer("أرسل Port:")
    await cq.answer()


@router.message(CtlStates.inject_port)
async def set_inj_port(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID: return
    s = load_settings(); s["inject_port"] = (m.text or "").strip(); save_settings(s)
    await state.clear(); await m.answer("✅", reply_markup=admin_kb())


@router.callback_query(F.data == "ctl_inj_payload")
async def ctl_inj_payload(cq: CallbackQuery, state: FSMContext):
    await state.set_state(CtlStates.inject_payload)
    await cq.message.answer("أرسل Payload كاملاً:")
    await cq.answer()


@router.message(CtlStates.inject_payload)
async def set_inj_payload(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID: return
    s = load_settings(); s["inject_payload"] = m.text or ""; save_settings(s)
    await state.clear(); await m.answer("✅", reply_markup=admin_kb())


@router.callback_query(F.data == "ctl_uuid_path")
async def ctl_uuid_path(cq: CallbackQuery, state: FSMContext):
    await state.set_state(CtlStates.uuid)
    await cq.message.answer("أرسل UUID:")
    await cq.answer()


@router.message(CtlStates.uuid)
async def set_uuid(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID: return
    s = load_settings(); s["uuid"] = (m.text or "").strip(); save_settings(s)
    await state.set_state(CtlStates.path)
    await m.answer("الآن أرسل Path (مثل /ws):")


@router.message(CtlStates.path)
async def set_path(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID: return
    s = load_settings(); s["path"] = (m.text or "/ws").strip(); save_settings(s)
    await state.clear(); await m.answer("✅ تم.", reply_markup=admin_kb())


@router.callback_query(F.data == "ctl_trigger_now")
async def ctl_trigger_now(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    s = load_settings()
    # cancel old first
    cancelled = await github_cancel_active()
    ok, msg = await github_trigger_hourly(
        override=True, sni=s["sni"], protocol=s["protocol"],
        network=s["network"], quota=s["quota"]
    )
    await cq.answer()
    await cq.message.answer(
        f"{'✅' if ok else '❌'} {msg}\nعمليات قديمة أُلغيت: {cancelled}\n"
        f"SNI: {s['sni']}\nبروتوكول: {s['protocol']} / {s['network']}\nالحصة: {s['quota']}"
    )


@router.callback_query(F.data == "ctl_stop")
async def ctl_stop(cq: CallbackQuery):
    if cq.from_user.id != ADMIN_ID:
        await cq.answer("غير مسموح", show_alert=True); return
    cancelled = await github_cancel_active()
    await cq.answer()
    await cq.message.answer(f"🛑 أُلغي {cancelled} تشغيل نشط.")


# ==================== Document reception ====================

@router.message(F.document)
async def on_document(m: Message):
    if m.from_user.id != ADMIN_ID:
        await m.answer("غير مسموح."); return
    file_id = m.document.file_id
    if db.execute("SELECT id FROM configs WHERE file_id=?", (file_id,)).fetchone():
        await m.answer("الملف مستلم مسبقاً."); return
    name = m.document.file_name or f"cfg_{int(datetime.utcnow().timestamp())}"
    caption = m.caption or ""
    cur = db.execute("INSERT INTO configs(name,file_id,caption,active,created_at) VALUES(?,?,?,1,?)",
                     (name, file_id, caption, now()))
    cfg_id = cur.lastrowid; db.commit()

    # parse JSON caption from workflow
    meta = None
    try:
        meta = json.loads(caption)
        if not isinstance(meta, dict): meta = None
    except Exception:
        meta = None

    if meta and "hour" in meta:
        cid = await create_campaign_and_post(
            cfg_id,
            hour_key_override=str(meta.get("hour")),
            quota_override=int(meta.get("quota", load_settings()["quota"])),
            sni=meta.get("sni", ""), proto=meta.get("proto", ""), net=meta.get("net", "")
        )
        if cid:
            await m.answer(f"✅ ملف #{cfg_id} → حملة #{cid}")
        else:
            await m.answer(f"⚠️ ملف #{cfg_id} حُفظ، لكن حملة هذه الساعة موجودة.")
    else:
        await m.answer(f"✅ ملف #{cfg_id} محفوظ. للنشر استخدم /post")


@router.message(Command("status"))
async def cmd_status(m: Message):
    if m.from_user.id != ADMIN_ID: return
    camp = get_current_campaign()
    if not camp:
        await m.answer("لا توجد حملة."); return
    cnt = db.execute("SELECT COUNT(*) c FROM participations WHERE campaign_id=?", (camp["id"],)).fetchone()["c"]
    await m.answer(f"#{camp['id']} | {camp['hour_key']} | {cnt}/{camp['quota']} | {camp['sni']} | {camp['protocol']}/{camp['network']}")


@router.message(Command("post"))
async def cmd_post(m: Message):
    if m.from_user.id != ADMIN_ID: return
    cfg = db.execute("SELECT * FROM configs WHERE active=1 ORDER BY id DESC LIMIT 1").fetchone()
    if not cfg:
        await m.answer("لا يوجد ملف."); return
    s = load_settings()
    cid = await create_campaign_and_post(cfg["id"], sni=s["sni"], proto=s["protocol"], net=s["network"])
    await m.answer(f"✅ #{cid}" if cid else "فشل: حملة لهذه الساعة موجودة.")


# ==================== Hourly Watch ====================

warned_hours = set()


async def hourly_watch():
    while True:
        await asyncio.sleep(300)
        now_dt = datetime.utcnow()
        hour_key = now_dt.strftime("%Y%m%d%H")
        if hour_key in warned_hours: continue
        camp = db.execute("SELECT 1 FROM campaigns WHERE hour_key=?", (hour_key,)).fetchone()
        if not camp and now_dt.minute >= 10:
            warned_hours.add(hour_key)
            try:
                await bot.send_message(ADMIN_ID, f"⚠️ لم يصل ملف للساعة {hour_key}.")
            except Exception: pass


async def main():
    global BOT_USERNAME
    me = await bot.get_me(); BOT_USERNAME = me.username
    try: await bot.set_my_commands([BotCommand(command="start", description="بدء")])
    except Exception: pass
    asyncio.create_task(hourly_watch())
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
