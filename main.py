import os
import re
import json
import wave
import time
import zipfile
import random
import shutil
import asyncio
import inspect
import subprocess
import traceback
from datetime import datetime
from typing import Any
from collections import defaultdict
from threading import RLock

from pyrogram import Client, filters, idle
from pyrogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    ChatPrivileges
)
from pyrogram.errors import (
    SessionPasswordNeeded, PhoneCodeInvalid, PhoneCodeExpired,
    PasswordHashInvalid, UserAlreadyParticipant, FloodWait,
    MessageNotModified
)
from pyrogram.raw.functions.phone import CreateGroupCall

from pytgcalls import PyTgCalls
from pytgcalls.exceptions import NoActiveGroupCall

# ==========================================
# 📞 DYNAMIC PYTGCALLS V1 / V2 COMPATIBILITY
# ==========================================
PYTGCALLS_V2 = False
MediaStream = None
AudioQuality = None
AudioPiped = None
HighQualityAudio = None
StreamEndEvent = None

try:
    from pytgcalls.types import MediaStream, AudioQuality
    PYTGCALLS_V2 = True
except ImportError:
    try:
        from pytgcalls.types.input_stream import AudioPiped
        from pytgcalls.types.input_stream.quality import HighQualityAudio
    except ImportError:
        pass

try:
    from pytgcalls.types import StreamAudioEnded as StreamEndEvent
except ImportError:
    try:
        from pytgcalls.types import StreamEnded as StreamEndEvent
    except ImportError:
        try:
            from pytgcalls.types.stream import StreamAudioEnded as StreamEndEvent
        except ImportError:
            StreamEndEvent = None

# ==========================================
# ⚙️ CONFIGURATION
# ==========================================
VERSION = "4.0"
API_ID = int(os.environ.get("API_ID", 35222361))
API_HASH = os.environ.get("API_HASH", "37e25f9cff15259a786c55da0b0af3f3")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "8570478868:AAGRM_w35z1kFdZbWLksjcPpB8M1l6TX41s")
OWNER_ID = int(os.environ.get("OWNER_ID", 7642402152))
PORT = int(os.environ.get("PORT", 8080))

os.makedirs("audios", exist_ok=True)
os.makedirs("audios/processed", exist_ok=True)
os.makedirs("sessions", exist_ok=True)
os.makedirs("database", exist_ok=True)

LEGACY_DB_FILE = "lexii_db.json"
SESSIONS_JSON = "database/sessions.json"
ADMINS_JSON = "database/admins.json"
PROCESSES_JSON = "database/processes.json"
MANAGEMENT_JSON = "database/management.json"

SILENT_WAV = os.path.abspath("audios/silent.wav")

if not os.path.exists(SILENT_WAV):
    with wave.open(SILENT_WAV, "w") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(48000)
        f.writeframes(b"\x00\x00\x00\x00" * 48000 * 10)

# ==========================================
# 🎚️ FFMPEG AUDIO FILTERS
# ==========================================
AUDIO_FILTERS = {
    "-xtrem": "bass=g=18:f=110:w=0.6,treble=g=8:f=3500,volume=7.0,aecho=0.8:0.9:100:0.5",
    "-flow": "bass=g=12:f=100:w=0.5,volume=4.0,aecho=0.8:0.88:60:0.4",
    "-adv": "bass=g=14:f=120:w=0.6,treble=g=10:f=3000,volume=5.5,aecho=0.8:0.9:120:0.6",
    "-dynamic": "acompressor=threshold=0.05:ratio=9:attack=5:release=50,bass=g=16:f=110:w=0.6,volume=6.0,aecho=0.8:0.88:40:0.4",
    "vl_max": "bass=g=22:f=110:w=0.7,treble=g=10:f=3500,volume=10.0,aecho=0.8:0.9:100:0.5"
}

def build_boosted_wav(input_path: str, mode_key: str) -> str:
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Audio file not found: {input_path}")
    safe_mode = mode_key.replace("-", "")
    out_wav = os.path.abspath(f"audios/processed/ready_{safe_mode}.wav")
    af_chain = AUDIO_FILTERS.get(mode_key, AUDIO_FILTERS["-xtrem"])
    if not shutil.which("ffmpeg"):
        print("⚠️ FFmpeg missing!")
        return os.path.abspath(input_path)
    cmd = [
        "ffmpeg", "-y", "-i", os.path.abspath(input_path), "-af", af_chain,
        "-ac", "2", "-ar", "48000", "-acodec", "pcm_s16le", out_wav
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode == 0 and os.path.exists(out_wav) and os.path.getsize(out_wav) > 1024:
        return out_wav
    fallback_cmd = [
        "ffmpeg", "-y", "-i", os.path.abspath(input_path),
        "-af", "volume=5.0", "-ac", "2", "-ar", "48000",
        "-acodec", "pcm_s16le", out_wav
    ]
    subprocess.run(fallback_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return out_wav if os.path.exists(out_wav) else os.path.abspath(input_path)

# ==========================================
# 🗄️ MULTI-JSON ATOMIC DATABASE MANAGER
# ==========================================
class MultiJSONDatabase:
    """
    Manages 4 dedicated JSON files with atomic writes:
1. sessions.json   -> All userbot sessions, session metadata, host history
2. admins.json     -> Owner, admins, sudousers, whitelist, bans, auth modes
3. processes.json  -> Active voice calls, active loops, rr tasks, bot processes
4. management.json -> Audios, rr_texts, settings, stats, notes, audit logs
    """
    KEY_ROUTING = {
        # sessions.json
        "sessions": "sessions",
        "session_meta": "sessions",
        "host_history": "sessions",
        "priority_bots": "sessions",
        # admins.json
        "admins": "admins",
        "sudousers": "admins",
        "public_admin_mode": "admins",
        "whitelist_only_mode": "admins",
        "whitelist": "admins",
        "banned_users": "admins",
        "banned_groups": "admins",
        # processes.json
        "active_calls": "processes",
        "active_loops_meta": "processes",
        "active_rr_meta": "processes",
        "bot_processes": "processes",
        # management.json
        "rr_texts": "management",
        "audios": "management",
        "user_stats": "management",
        "user_notes": "management",
        "group_stats": "management",
        "audit_log": "management",
        "command_usage": "management",
        "mode_usage": "management",
        "started_at": "management",
        "settings": "management",
    }

    FILE_MAP = {
        "sessions": SESSIONS_JSON,
        "admins": ADMINS_JSON,
        "processes": PROCESSES_JSON,
        "management": MANAGEMENT_JSON,
    }

    def __init__(self):
        self._lock = RLock()
        self.data = {}
        self._init_stores()

    def _default_schema(self) -> dict:
        return {
            # Admins Store
            "admins": [OWNER_ID],
            "sudousers": [],
            "public_admin_mode": False,
            "whitelist_only_mode": False,
            "whitelist": [],
            "banned_users": [],
            "banned_groups": [],
            # Sessions Store
            "sessions": [],
            "session_meta": {},
            "host_history": [],
            "priority_bots": [],
            # Processes Store
            "active_calls": {},
            "active_loops_meta": {},
            "active_rr_meta": {},
            "bot_processes": {},
            # Management Store
            "rr_texts": [
                "🔥 Lexii Swarm Target Locked!",
                "⚡ Keep running, you can't hide!",
                "💥 Destroyed by Lexii Multi-Userbot!"
            ],
            "audios": {
                "default": None, "-xtrem": None, "-flow": None,
                "-adv": None, "-dynamic": None
            },
            "user_stats": {},
            "user_notes": {},
            "group_stats": {},
            "audit_log": [],
            "command_usage": {},
            "mode_usage": {},
            "started_at": time.time(),
            "settings": {
                "maintenance": False,
                "maintenance_message": "🔧 Lexii is under scheduled maintenance. Please try again later.",
                "max_bots_per_user": 0,
                "max_sessions_total": 0,
                "auto_cleanup_days": 0,
                "force_sub_channel": None,
                "log_channel": None,
                "rr_delay": 0.6,
                "anti_flood_delay": 1.0,
            }
        }

    def _atomic_write(self, filepath: str, payload: dict):
        tmp_path = f"{filepath}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=4, ensure_ascii=False)
        os.replace(tmp_path, filepath)

    def _read_json(self, filepath: str) -> dict:
        if not os.path.exists(filepath):
            return {}
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"⚠️ Error reading {filepath}: {e}")
            return {}

    def _init_stores(self):
        with self._lock:
            defaults = self._default_schema()
            legacy_data = {}
            if os.path.exists(LEGACY_DB_FILE) and not os.path.exists(SESSIONS_JSON):
                try:
                    with open(LEGACY_DB_FILE, "r", encoding="utf-8") as f:
                        legacy_data = json.load(f)
                    print("🔄 Migrating legacy lexii_db.json into modular JSON stores...")
                except Exception as e:
                    print(f"⚠️ Legacy migration read warning: {e}")

            loaded = {}
            for store_name, path in self.FILE_MAP.items():
                loaded.update(self._read_json(path))

            for k, default_val in defaults.items():
                if k in loaded:
                    self.data[k] = loaded[k]
                elif k in legacy_data:
                    self.data[k] = legacy_data[k]
                else:
                    self.data[k] = default_val

            for sk, sv in defaults["settings"].items():
                if sk not in self.data["settings"]:
                    self.data["settings"][sk] = sv

            if OWNER_ID not in self.data["admins"]:
                self.data["admins"].append(OWNER_ID)

            self.save_all()

    def save_store(self, store_name: str):
        with self._lock:
            if store_name not in self.FILE_MAP:
                return
            subset = {
                k: v for k, v in self.data.items()
                if self.KEY_ROUTING.get(k, "management") == store_name
            }
            try:
                self._atomic_write(self.FILE_MAP[store_name], subset)
            except Exception as e:
                print(f"⚠️ Failed saving {store_name}.json: {e}")

    def save_all(self):
        with self._lock:
            for store_name in self.FILE_MAP:
                self.save_store(store_name)
            try:
                self._atomic_write(LEGACY_DB_FILE, self.data)
            except Exception:
                pass

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        with self._lock:
            self.data[key] = value
            store = self.KEY_ROUTING.get(key, "management")
            self.save_store(store)

    def __contains__(self, key):
        return key in self.data

    def get(self, key, default=None):
        return self.data.get(key, default)

    def setdefault(self, key, default=None):
        with self._lock:
            if key not in self.data:
                self.data[key] = default
                self.save_store(self.KEY_ROUTING.get(key, "management"))
            return self.data[key]

    def clear(self):
        with self._lock:
            self.data.clear()

    def update(self, other: dict):
        with self._lock:
            self.data.update(other)
            self.save_all()

    def keys(self):
        return self.data.keys()

    def values(self):
        return self.data.values()

    def items(self):
        return self.data.items()

def load_db() -> MultiJSONDatabase:
    return MultiJSONDatabase()

def save_db(database_obj: MultiJSONDatabase):
    database_obj.save_all()

db = load_db()

USER_STATES = {}
ACTIVE_USERBOTS = []
ACTIVE_LOOPS = {}
ACTIVE_RR_TASKS = {}
PROCESSED_MSGS = set()
USER_COOLDOWNS = defaultdict(dict)

# ==========================================
# ⚙️ PROCESS & STATE SYNC HELPERS
# ==========================================
def sync_processes_json():
    """Synchronizes live runtime states into database/processes.json."""
    try:
        db["bot_processes"] = {
            str(ub["id"]): {
                "name": ub["name"],
                "username": ub.get("username", ""),
                "connected": bool(ub["client"].is_connected),
                "started_at": ub.get("started_at", time.time()),
                "status": "online" if ub["client"].is_connected else "disconnected"
            }
            for ub in ACTIVE_USERBOTS
        }
        db["active_loops_meta"] = {
            str(cid): {
                "file": info.get("file"),
                "mode": info.get("mode"),
                "loop": info.get("loop", True),
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            for cid, info in ACTIVE_LOOPS.items()
        }
        db["active_rr_meta"] = {
            str(cid): {
                "active": bool(info.get("active")),
                "target_id": info.get("target_id", 0),
                "target_name": info.get("target_name", "Target"),
                "started_at": info.get("started_at", time.time())
            }
            for cid, info in ACTIVE_RR_TASKS.items()
            if info.get("active")
        }
        db.save_store("processes")
    except Exception as e:
        print(f"⚠️ Process sync warning: {e}")

# ==========================================
# 🔐 AUTH HELPERS (ADMINS.JSON HANDLER)
# ==========================================
def is_banned(uid: int) -> bool:
    return uid in db.get("banned_users", [])

def is_sudo(uid: int) -> bool:
    return uid == OWNER_ID or uid in db.get("sudousers", [])

def is_authorized(uid: int) -> bool:
    if is_banned(uid):
        return False
    if uid == OWNER_ID:
        return True
    if uid in db.get("sudousers", []):
        return True
    if db.get("whitelist_only_mode", False):
        return uid in db.get("whitelist", [])
    if db.get("public_admin_mode", False):
        return True
    return uid in db.get("admins", [])

def is_maintenance_blocked(uid: int) -> bool:
    if uid == OWNER_ID or uid in db.get("sudousers", []):
        return False
    return db.get("settings", {}).get("maintenance", False)

def check_cooldown(uid: int, cmd: str, cooldown: float = 2.0) -> bool:
    now = time.time()
    last = USER_COOLDOWNS[uid].get(cmd, 0)
    if now - last < cooldown:
        return False
    USER_COOLDOWNS[uid][cmd] = now
    return True

def audit(user_id: int, action: str, detail: str = ""):
    db.setdefault("audit_log", []).append({
        "user": user_id,
        "action": action,
        "detail": detail,
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    })
    if len(db["audit_log"]) > 500:
        db["audit_log"] = db["audit_log"][-500:]
    db.save_store("management")

async def log_event(text: str):
    ch = db.get("settings", {}).get("log_channel")
    if not ch:
        return
    try:
        await bot.send_message(ch, text)
    except Exception:
        pass

async def check_force_sub(user_id: int) -> bool:
    ch = db.get("settings", {}).get("force_sub_channel")
    if not ch:
        return True
    if is_sudo(user_id):
        return True
    try:
        m = await bot.get_chat_member(ch, user_id)
        return m.status not in ["left", "kicked"]
    except Exception:
        return True

# ==========================================
# 🔗 SWARM JOINER
# ==========================================
def normalize_chat_target(raw: str) -> str:
    target = raw.strip()
    if "joinchat/" in target or "t.me/+" in target:
        if not target.startswith("http"):
            target = "https://" + target.lstrip("/")
        return target
    m = re.match(r"^(?:https?://)?t\.me/([a-zA-Z0-9_]+)/?$", target)
    if m:
        return m.group(1)
    return target.lstrip("@")

async def _single_ub_join(ub_entry: dict, target: str) -> tuple[bool, str]:
    client: Client = ub_entry["client"]
    try:
        chat = await client.join_chat(target)
        return True, f"✅ `{ub_entry['name']}` joined (`{chat.title}`)"
    except UserAlreadyParticipant:
        return True, f"☑️ `{ub_entry['name']}` already in group"
    except FloodWait as fw:
        await asyncio.sleep(min(fw.value, 15))
        try:
            await client.join_chat(target)
            return True, f"✅ `{ub_entry['name']}` joined (after FloodWait)"
        except Exception as e:
            return False, f"❌ `{ub_entry['name']}`: `{type(e).__name__}`"
    except Exception as e:
        return False, f"❌ `{ub_entry['name']}`: `{type(e).__name__}`"

async def swarm_join_group(raw_link: str) -> tuple[int, list[str]]:
    if not ACTIVE_USERBOTS:
        return 0, ["⚠️ No hosted userbots active!"]
    target = normalize_chat_target(raw_link)
    results = await asyncio.gather(
        *[_single_ub_join(ub, target) for ub in ACTIVE_USERBOTS],
        return_exceptions=True
    )
    ok_count = 0
    details = []
    for r in results:
        if isinstance(r, tuple):
            ok, msg = r
            if ok:
                ok_count += 1
            details.append(msg)
        else:
            details.append(f"❌ Error: `{r}`")
    return ok_count, details

# ==========================================
# 🎯 RR ENGINE (PROCESS TRACKED)
# ==========================================
async def _rr_swipe_loop(chat_id: int, target_id: int, target_name: str, reply_msg_id: int | None):
    mention = f"[{target_name}](tg://user?id={target_id})" if target_id else target_name
    delay = float(db.get("settings", {}).get("rr_delay", 0.6))
    anti_flood = float(db.get("settings", {}).get("anti_flood_delay", 1.0))
    sync_processes_json()
    try:
        while ACTIVE_RR_TASKS.get(chat_id, {}).get("active", False):
            texts = db.get("rr_texts", []) or ["🔥 Target locked!"]
            for ub in list(ACTIVE_USERBOTS):
                if not ACTIVE_RR_TASKS.get(chat_id, {}).get("active", False):
                    break
                c: Client = ub["client"]
                chosen = random.choice(texts)
                try:
                    if reply_msg_id:
                        await c.send_message(chat_id, f"{mention} {chosen}", reply_to_message_id=reply_msg_id)
                    else:
                        await c.send_message(chat_id, f"{mention} {chosen}")
                except FloodWait as fw:
                    await asyncio.sleep(min(fw.value, 10))
                except Exception:
                    try:
                        await c.send_message(chat_id, f"{mention} {chosen}")
                    except Exception:
                        pass
                await asyncio.sleep(delay)
            await asyncio.sleep(anti_flood * 0.4)
    finally:
        sync_processes_json()

# ==========================================
# 🔊 UNIVERSAL CALL ENGINE (V1 & V2 READY)
# ==========================================
class CallEngine:
    """Unified wrapper supporting PyTgCalls v2.x and v1.x/v0.x methods seamlessly."""

    @staticmethod
    def build_stream(wav_path: str):
        if PYTGCALLS_V2 and MediaStream is not None:
            return MediaStream(
                wav_path,
                audio_parameters=AudioQuality.HIGH,
                ffmpeg_parameters="-stream_loop -1"
            )
        if AudioPiped is not None:
            if HighQualityAudio is not None:
                return AudioPiped(
                    wav_path,
                    HighQualityAudio(),
                    additional_ffmpeg_parameters="-stream_loop -1"
                )
            return AudioPiped(wav_path, additional_ffmpeg_parameters="-stream_loop -1")
        raise RuntimeError("No compatible PyTgCalls stream class found!")

    @staticmethod
    async def _invoke_maybe_coro(fn, *args, **kwargs):
        res = fn(*args, **kwargs)
        if inspect.isawaitable(res):
            return await res
        return res

    @classmethod
    async def play_stream(cls, call_py: PyTgCalls, chat_id: int, wav_path: str):
        stream = cls.build_stream(wav_path)
        if hasattr(call_py, "play"):
            await cls._invoke_maybe_coro(call_py.play, chat_id, stream)
        elif hasattr(call_py, "join_group_call"):
            try:
                await cls._invoke_maybe_coro(call_py.join_group_call, chat_id, stream)
            except Exception:
                if hasattr(call_py, "change_stream"):
                    await cls._invoke_maybe_coro(call_py.change_stream, chat_id, stream)
                else:
                    raise

    @classmethod
    async def unmute(cls, call_py: PyTgCalls, chat_id: int):
        for method_name in ("unmute_stream", "unmute"):
            if hasattr(call_py, method_name):
                try:
                    await cls._invoke_maybe_coro(getattr(call_py, method_name), chat_id)
                    return
                except Exception:
                    pass

    @classmethod
    async def set_volume(cls, call_py: PyTgCalls, chat_id: int, vol: int = 200):
        for method_name in ("change_volume_call", "change_volume"):
            if hasattr(call_py, method_name):
                try:
                    await cls._invoke_maybe_coro(getattr(call_py, method_name), chat_id, vol)
                    return
                except Exception:
                    pass

    @classmethod
    async def pause(cls, call_py: PyTgCalls, chat_id: int):
        for method_name in ("pause_stream", "pause"):
            if hasattr(call_py, method_name):
                try:
                    await cls._invoke_maybe_coro(getattr(call_py, method_name), chat_id)
                    return
                except Exception:
                    pass

    @classmethod
    async def resume(cls, call_py: PyTgCalls, chat_id: int):
        for method_name in ("resume_stream", "resume"):
            if hasattr(call_py, method_name):
                try:
                    await cls._invoke_maybe_coro(getattr(call_py, method_name), chat_id)
                    return
                except Exception:
                    pass

    @classmethod
    async def leave(cls, call_py: PyTgCalls, chat_id: int):
        for method_name in ("leave_call", "leave_group_call"):
            if hasattr(call_py, method_name):
                try:
                    await cls._invoke_maybe_coro(getattr(call_py, method_name), chat_id)
                    return
                except Exception:
                    pass

# ==========================================
# 🤖 MAIN CONTROLLER BOT
# ==========================================
bot = Client("lexii_controller_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)

async def safe_edit(message: Message, text: str, reply_markup=None):
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except MessageNotModified:
        pass

async def safe_edit_markup(message: Message, reply_markup=None):
    try:
        await message.edit_reply_markup(reply_markup=reply_markup)
    except MessageNotModified:
        pass

async def clear_user_state(uid: int):
    st = USER_STATES.pop(uid, None)
    if st and isinstance(st, dict) and st.get("client"):
        try:
            await st["client"].disconnect()
        except Exception:
            pass

def format_uptime(sec):
    d = int(sec // 86400)
    h = int((sec % 86400) // 3600)
    m = int((sec % 3600) // 60)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m"
    return f"{m}m"

def get_main_menu():
    pub = "🟢 ON" if db.get("public_admin_mode") else "🔴 OFF"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📤 Upload Audio / VN", callback_data="menu_upload"),
         InlineKeyboardButton("🚀 Host Userbot", callback_data="menu_host")],
        [InlineKeyboardButton("🔗 Swarm Join Group", callback_data="menu_join"),
         InlineKeyboardButton("👮 Admin Panel", callback_data="menu_admin")],
        [InlineKeyboardButton("👑 Owner Panel", callback_data="menu_owner"),
         InlineKeyboardButton(f"🌐 Everyone Admin: {pub}", callback_data="toggle_public_admin")],
        [InlineKeyboardButton("⚙️ Process Manager", callback_data="owner_processes"),
         InlineKeyboardButton("🗄 JSON Stores", callback_data="owner_json_stores")],
        [InlineKeyboardButton("📊 System Stats", callback_data="public_stats"),
         InlineKeyboardButton("ℹ️ My Profile", callback_data="public_profile")]
    ])

def build_owner_text():
    s = db.get("user_stats", {})
    return (
        f"👑 **Lexii Owner Control Panel v{VERSION}**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🐝 Active Userbots: `{len(ACTIVE_USERBOTS)}`\n"
        f"💾 Saved Sessions: `{len(db.get('sessions', []))}`\n"
        f"👥 Unique Hosts: `{len(s)}`\n"
        f"📈 Total Host Events: `{sum(v.get('hosted_count',0) for v in s.values())}`\n"
        f"🚫 Banned Users: `{len(db.get('banned_users', []))}`\n"
        f"🚫 Banned Groups: `{len(db.get('banned_groups', []))}`\n"
        f"📝 .rr Texts: `{len(db.get('rr_texts', []))}`\n"
        f"👮 Admins: `{len(db.get('admins', []))}` · 🌟 Sudo: `{len(db.get('sudousers', []))}`\n"
        f"📞 Active Calls: `{len(db.get('active_calls', {}))}`\n"
        f"🎯 Active .rr Loops: `{sum(1 for v in ACTIVE_RR_TASKS.values() if v.get('active'))}`\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Uptime: `{format_uptime(time.time() - db.get('started_at', time.time()))}`"
    )

def build_owner_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Statistics", callback_data="owner_stats"),
         InlineKeyboardButton("👥 Users", callback_data="owner_user_list")],
        [InlineKeyboardButton("🚫 Bans", callback_data="owner_bans"),
         InlineKeyboardButton("📜 Host History", callback_data="owner_host_history")],
        [InlineKeyboardButton("⚙️ Settings", callback_data="owner_settings"),
         InlineKeyboardButton("📢 Broadcast", callback_data="owner_broadcast")],
        [InlineKeyboardButton("⚙️ Process Manager", callback_data="owner_processes"),
         InlineKeyboardButton("🗄 JSON Stores", callback_data="owner_json_stores")],
        [InlineKeyboardButton("💾 Export All JSON", callback_data="owner_export_db"),
         InlineKeyboardButton("📥 Import JSON", callback_data="owner_import_db")],
        [InlineKeyboardButton("📞 Active Calls", callback_data="owner_active_calls"),
         InlineKeyboardButton("📋 Audit Log", callback_data="owner_audit_log")],
        [InlineKeyboardButton("🌟 Manage Sudo", callback_data="owner_sudo"),
         InlineKeyboardButton("👮 Manage Admins", callback_data="owner_admins")],
        [InlineKeyboardButton("🎵 Manage .rr Texts", callback_data="owner_rr_panel"),
         InlineKeyboardButton("🌐 Toggle Public Admin", callback_data="toggle_public_admin")],
        [InlineKeyboardButton("🔙 Back", callback_data="back_main")]
    ])

def build_settings_kb():
    s = db.get("settings", {})
    maint = s.get("maintenance", False)
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"🔧 Maintenance: {'🔴 ON' if maint else '🟢 OFF'}", callback_data="toggle_maintenance")],
        [InlineKeyboardButton(f"📊 Max Bots/User: {s.get('max_bots_per_user') or '∞'}", callback_data="owner_set_max_bots")],
        [InlineKeyboardButton(f"💾 Max Sessions: {s.get('max_sessions_total') or '∞'}", callback_data="owner_set_max_sessions")],
        [InlineKeyboardButton(f"🚪 Force-Sub: {s.get('force_sub_channel') or 'Off'}", callback_data="owner_set_force_sub")],
        [InlineKeyboardButton(f"📝 Log Channel: {s.get('log_channel') or 'Off'}", callback_data="owner_set_log_channel")],
        [InlineKeyboardButton(f"⏱ .rr Delay: {s.get('rr_delay', 0.6)}s", callback_data="owner_set_rr_delay")],
        [InlineKeyboardButton(f"🛡 Anti-Flood: {s.get('anti_flood_delay', 1.0)}s", callback_data="owner_set_anti_flood")],
        [InlineKeyboardButton(f"🌐 Whitelist Mode: {'🟢 ON' if db.get('whitelist_only_mode') else '🔴 OFF'}", callback_data="toggle_whitelist")],
        [InlineKeyboardButton("🔙 Back", callback_data="menu_owner")]
    ])

# ==========================================
# 🚀 START & GENERAL COMMANDS
# ==========================================
@bot.on_message(filters.command("start") & filters.private)
async def start_cmd(client: Client, message: Message):
    await clear_user_state(message.from_user.id)

    if is_banned(message.from_user.id):
        return await message.reply_text("🚫 You are banned from using Lexii Swarm.")
    if not await check_force_sub(message.from_user.id):
        ch = db["settings"]["force_sub_channel"]
        return await message.reply_text(
            f"⚠️ **Join our channel first:**\n👉 {ch}\n\nThen send /start again."
        )
    if is_maintenance_blocked(message.from_user.id):
        return await message.reply_text(db["settings"].get("maintenance_message"))

    ffmpeg = "🟢 Installed" if shutil.which("ffmpeg") else "🔴 MISSING"
    engine_ver = "PyTgCalls v2 (MediaStream)" if PYTGCALLS_V2 else "PyTgCalls v1 (AudioPiped)"
    await message.reply_text(
        f"🎙 **Welcome to Lexii Swarm v{VERSION}**\n\n"
        f"🤖 **Active Userbots:** `{len(ACTIVE_USERBOTS)}`\n"
        f"📞 **Call Engine:** `{engine_ver}`\n"
        f"🎚 **FFmpeg:** `{ffmpeg}`\n"
        f"🗄 **JSON Stores:** `4 Active (Sessions/Admins/Processes/Mgmt)`\n"
        f"⏱ **Uptime:** `{format_uptime(time.time() - db.get('started_at', time.time()))}`\n\n"
        f"Use the buttons below to control the swarm.",
        reply_markup=get_main_menu()
    )

@bot.on_message(filters.command("id") & filters.private)
async def id_cmd(client: Client, message: Message):
    text = f"👤 Your ID: `{message.from_user.id}`"
    if message.reply_to_message and message.reply_to_message.from_user:
        text += f"\n👥 Replied User ID: `{message.reply_to_message.from_user.id}`"
    await message.reply_text(text)

@bot.on_message(filters.command("stats") & filters.private)
async def stats_cmd(client: Client, message: Message):
    s = db.get("user_stats", {})
    sync_processes_json()
    await message.reply_text(
        f"📊 **System Statistics (v{VERSION})**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🐝 Active Userbots: `{len(ACTIVE_USERBOTS)}`\n"
        f"💾 Sessions (`sessions.json`): `{len(db.get('sessions', []))}`\n"
        f"👮 Admins (`admins.json`): `{len(db.get('admins', []))}`\n"
        f"👥 Unique Hosts: `{len(s)}`\n"
        f"📈 Total Hosts: `{sum(v.get('hosted_count',0) for v in s.values())}`\n"
        f"📞 Active Calls (`processes.json`): `{len(db.get('active_calls', {}))}`\n"
        f"⏱ Uptime: `{format_uptime(time.time() - db.get('started_at', time.time()))}`",
        reply_markup=get_main_menu()
    )

@bot.on_message(filters.private & filters.regex(r"(?i)^join\s+(.+)"))
async def bot_pm_join_cmd(client: Client, message: Message):
    if is_banned(message.from_user.id):
        return await message.reply_text("🚫 Banned.")
    if not is_authorized(message.from_user.id):
        return await message.reply_text("❌ Not authorized.")
    if is_maintenance_blocked(message.from_user.id):
        return await message.reply_text(db["settings"].get("maintenance_message"))
    if not check_cooldown(message.from_user.id, "join", 3.0):
        return await message.reply_text("⏳ Please wait before running `join` again.")

    raw = message.matches[0].group(1).strip()
    status = await message.reply_text(f"🐝 Joining `{len(ACTIVE_USERBOTS)}` bot(s)...")
    ok, details = await swarm_join_group(raw)
    await safe_edit(
        status,
        f"🔗 **Swarm Join Report ({ok}/{len(ACTIVE_USERBOTS)} Ready)**\n\n"
        + "\n".join(details) +
        f"\n\n💡 Type `cll` in the group to start the voice call.",
        reply_markup=get_main_menu()
    )

# ==========================================
# 📞 CALLBACK HANDLER
# ==========================================
@bot.on_callback_query()
async def callback_handler(client: Client, cb: CallbackQuery):
    uid = cb.from_user.id
    data = cb.data

    try:
        if is_banned(uid):
            return await cb.answer("🚫 You are banned.", show_alert=True)

        # ─── MAIN MENU ───
        if data == "back_main":
            await clear_user_state(uid)
            await safe_edit(
                cb.message,
                f"🎙 **Lexii Swarm Controller v{VERSION}**\n"
                f"🤖 Active Bots: `{len(ACTIVE_USERBOTS)}`",
                reply_markup=get_main_menu()
            )

        elif data == "public_stats":
            s = db.get("user_stats", {})
            sync_processes_json()
            await safe_edit(
                cb.message,
                f"📊 **Public Stats**\n"
                f"🐝 Active Userbots: `{len(ACTIVE_USERBOTS)}`\n"
                f"👥 Total Hosts: `{len(s)}`\n"
                f"📞 Active Calls: `{len(db.get('active_calls', {}))}`\n"
                f"🎯 Active .rr Loops: `{sum(1 for v in ACTIVE_RR_TASKS.values() if v.get('active'))}`\n"
                f"⏱ Uptime: `{format_uptime(time.time() - db.get('started_at', time.time()))}`",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="back_main")]])
            )

        elif data == "public_profile":
            st = db.get("user_stats", {}).get(str(uid), {})
            await safe_edit(
                cb.message,
                f"ℹ️ **Your Profile**\n"
                f"🆔 ID: `{uid}`\n"
                f"📈 Hosted Bots: `{st.get('hosted_count', 0)}`\n"
                f"👑 Admin: `{'Yes' if uid in db.get('admins', []) else 'No'}`\n"
                f"🌟 Sudo: `{'Yes' if uid in db.get('sudousers', []) else 'No'}`\n"
                f"🚫 Banned: `{'Yes' if is_banned(uid) else 'No'}`",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="back_main")]])
            )

        # ─── PROCESS MANAGER (PROCESSES.JSON) ───
        elif data == "owner_processes":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            sync_processes_json()
            procs = db.get("bot_processes", {})
            loops = db.get("active_loops_meta", {})
            rrs = db.get("active_rr_meta", {})
            calls = db.get("active_calls", {})
            proc_lines = [
                f"• `{k}` **{v.get('name')}** — `{v.get('status')}`"
                for k, v in list(procs.items())[:10]
            ] or ["• No active userbot processes"]
            await safe_edit(
                cb.message,
                f"⚙️ **Live Process Manager (`processes.json`)**\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🤖 **Bot Processes:** `{len(procs)}`\n"
                f"📞 **Active Voice Calls:** `{len(calls)}`\n"
                f"🔁 **Audio Loops:** `{len(loops)}`\n"
                f"🎯 **Active .rr Tasks:** `{len(rrs)}`\n\n"
                f"**Running Userbot Processes:**\n" + "\n".join(proc_lines),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔄 Reconnect All Bots", callback_data="proc_reconnect_all"),
                     InlineKeyboardButton("🛑 Stop All .rr Tasks", callback_data="proc_kill_rr")],
                    [InlineKeyboardButton("🚪 Leave All Calls", callback_data="owner_force_leave_calls"),
                     InlineKeyboardButton("🧹 Flush Process Cache", callback_data="proc_flush")],
                    [InlineKeyboardButton("🔙 Back", callback_data="back_main")]
                ])
            )

        elif data == "proc_reconnect_all":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            await cb.answer("Reconnecting all userbots...", show_alert=True)
            reconnected = 0
            for ub in list(ACTIVE_USERBOTS):
                try:
                    if not ub["client"].is_connected:
                        await ub["client"].start()
                    reconnected += 1
                except Exception:
                    pass
            sync_processes_json()
            await safe_edit(
                cb.message,
                f"✅ Verified/reconnected `{reconnected}/{len(ACTIVE_USERBOTS)}` userbot processes.",
                reply_markup=build_owner_kb()
            )

        elif data == "proc_kill_rr":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            stopped = 0
            for cid, info in list(ACTIVE_RR_TASKS.items()):
                info["active"] = False
                t = info.get("task")
                if t and not t.done():
                    t.cancel()
                stopped += 1
            ACTIVE_RR_TASKS.clear()
            sync_processes_json()
            await cb.answer(f"🛑 Stopped {stopped} .rr raid process(es)!", show_alert=True)
            await safe_edit(cb.message, build_owner_text(), reply_markup=build_owner_kb())

        elif data == "proc_flush":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            PROCESSED_MSGS.clear()
            USER_COOLDOWNS.clear()
            sync_processes_json()
            await cb.answer("🧹 Process cache & cooldowns flushed!", show_alert=True)

        # ─── JSON STORES INSPECTOR ───
        elif data == "owner_json_stores":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            sync_processes_json()
            info_lines = []
            for name, path in db.FILE_MAP.items():
                sz = os.path.getsize(path) if os.path.exists(path) else 0
                info_lines.append(f"📄 `{path}` — `{sz} bytes`")
            await safe_edit(
                cb.message,
                "🗄 **Modular JSON Storage Engine**\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                + "\n".join(info_lines) +
                "\n\nSelect a specific JSON store to download or inspect:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("📥 sessions.json", callback_data="dl_json_sessions"),
                     InlineKeyboardButton("📥 admins.json", callback_data="dl_json_admins")],
                    [InlineKeyboardButton("📥 processes.json", callback_data="dl_json_processes"),
                     InlineKeyboardButton("📥 management.json", callback_data="dl_json_management")],
                    [InlineKeyboardButton("📦 Export Full ZIP Bundle", callback_data="owner_export_db")],
                    [InlineKeyboardButton("🔙 Back", callback_data="menu_owner")]
                ])
            )

        elif data.startswith("dl_json_"):
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            store_key = data.replace("dl_json_", "")
            sync_processes_json()
            db.save_store(store_key)
            fpath = db.FILE_MAP.get(store_key)
            if fpath and os.path.exists(fpath):
                await cb.message.reply_document(
                    fpath,
                    caption=f"🗄 **`{fpath}`**\nExported at `{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}`"
                )
                await cb.answer(f"✅ Sent {store_key}.json")
            else:
                await cb.answer("❌ File not found.", show_alert=True)

        # ─── JOIN MENU ───
        elif data == "menu_join":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            USER_STATES[uid] = {"action": "awaiting_join_link"}
            await safe_edit(
                cb.message,
                "🔗 **Swarm Auto-Join Group**\n\n"
                "Send the **Invite Link** (`https://t.me/+...`) or **Username** (`@groupname`).\n"
                "All active userbots will join together.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="back_main")]])
            )

        # ─── UPLOAD MENU ───
        elif data == "menu_upload":
            if uid != OWNER_ID:
                return await cb.answer("❌ Owner only!", show_alert=True)
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔥 -xtrem (Earrape+Bass)", callback_data="up_-xtrem"),
                 InlineKeyboardButton("🌊 -flow (Deep Bass)", callback_data="up_-flow")],
                [InlineKeyboardButton("⚡ -adv (High Reverb)", callback_data="up_-adv"),
                 InlineKeyboardButton("🌀 -dynamic (Compressor)", callback_data="up_-dynamic")],
                [InlineKeyboardButton("🎵 Set for ALL Modes (Master)", callback_data="up_default")],
                [InlineKeyboardButton("🔙 Back", callback_data="back_main")]
            ])
            await safe_edit(cb.message, "📤 **Upload Audio / VN**\n\nSelect a mode:", reply_markup=kb)

        elif data.startswith("up_"):
            if uid != OWNER_ID:
                return await cb.answer("❌ Owner only!", show_alert=True)
            mode = data.replace("up_", "")
            USER_STATES[uid] = {"action": "upload_audio", "mode": mode}
            await safe_edit(
                cb.message,
                f"🎙 **Send your Voice Note / Audio file** for `{mode}`.\n*(/start to cancel)*"
            )

        # ─── HOST MENU ───
        elif data == "menu_host":
            if not is_authorized(uid):
                return await cb.answer("❌ Not authorized.", show_alert=True)
            if is_maintenance_blocked(uid):
                return await cb.answer("🔧 Maintenance mode.", show_alert=True)
            max_bots = db.get("settings", {}).get("max_bots_per_user", 0)
            if max_bots > 0:
                cur = db.get("user_stats", {}).get(str(uid), {}).get("hosted_count", 0)
                if cur >= max_bots:
                    return await cb.answer(f"❌ Limit reached ({max_bots} bots max).", show_alert=True)
            await clear_user_state(uid)
            USER_STATES[uid] = {"action": "awaiting_phone"}
            await cb.answer()
            await safe_edit(
                cb.message,
                "📱 **Userbot Hoster**\n\nStep 1/3: Send phone number with country code.\nExample: `+919876543210`",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="back_main")]])
            )

        # ─── ADMIN PANEL ───
        elif data == "menu_admin":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            admins = "\n".join([f"• `{a}`" for a in db["admins"]]) or "None"
            ub_names = ", ".join([f"`{u['name']}`" for u in ACTIVE_USERBOTS]) or "None"
            await safe_edit(
                cb.message,
                f"👮 **Admin Panel (`admins.json`)**\n\n"
                f"🤖 **Active Bots ({len(ACTIVE_USERBOTS)}):** {ub_names}\n"
                f"👥 **Admins:**\n{admins}\n"
                f"📝 **.rr Texts:** `{len(db.get('rr_texts', []))}`\n\n"
                f"💡 **Commands:**\n"
                f"• `hey lexii` / `menu`\n"
                f"• `join <link>` · `cll`\n"
                f"• `-xtrem` `-flow` `-adv` `-dynamic`\n"
                f"• `pe` `rs` `st` `vl`\n"
                f"• `.rr` / `.srr`",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="back_main")]])
            )

        # ─── OWNER PANEL ───
        elif data == "menu_owner":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            await safe_edit(cb.message, build_owner_text(), reply_markup=build_owner_kb())

        elif data == "owner_stats":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            s = db.get("user_stats", {})
            total = sum(v.get("hosted_count", 0) for v in s.values())
            modes = db.get("mode_usage", {})
            mode_str = " · ".join(f"`{k}`:{v}" for k, v in modes.items()) or "No data"
            await safe_edit(
                cb.message,
                f"📊 **Detailed Statistics**\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🐝 Active Userbots: `{len(ACTIVE_USERBOTS)}`\n"
                f"💾 Sessions: `{len(db.get('sessions', []))}`\n"
                f"👥 Unique Hosts: `{len(s)}`\n"
                f"📈 Total Host Events: `{total}`\n"
                f"🚫 Banned Users: `{len(db.get('banned_users', []))}`\n"
                f"🚫 Banned Groups: `{len(db.get('banned_groups', []))}`\n"
                f"📞 Active Calls: `{len(db.get('active_calls', {}))}`\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🎚 **Mode Usage:** {mode_str}\n"
                f"⏱ **Uptime:** `{format_uptime(time.time() - db.get('started_at', time.time()))}`",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="menu_owner")]])
            )

        elif data == "owner_user_list":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            s = db.get("user_stats", {})
            if not s:
                return await cb.answer("No users yet.", show_alert=True)
            sorted_u = sorted(s.items(), key=lambda x: x[1].get("hosted_count", 0), reverse=True)
            lines = []
            for u, info in sorted_u[:15]:
                b = "🚫" if int(u) in db.get("banned_users", []) else "✅"
                un = f"@{info['username']}" if info.get("username") else ""
                lines.append(f"{b} `{u}` **{info.get('first_name','?')}** {un}\n   📈 `{info.get('hosted_count',0)}` host(s)")
            await safe_edit(
                cb.message,
                f"👥 **Users** (Top {min(15,len(sorted_u))}/{len(sorted_u)})\n\n" + "\n\n".join(lines),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔍 Search User", callback_data="owner_search_user")],
                    [InlineKeyboardButton("🔙 Back", callback_data="menu_owner")]
                ])
            )

        elif data == "owner_search_user":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            USER_STATES[uid] = {"action": "search_user"}
            await safe_edit(
                cb.message,
                "🔍 **Search User**\n\nSend the User ID or username (without @).",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="menu_owner")]])
            )

        elif data == "owner_bans":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            await safe_edit(
                cb.message,
                f"🚫 **Ban Management (`admins.json`)**\n"
                f"Users: `{len(db.get('banned_users', []))}` · Groups: `{len(db.get('banned_groups', []))}`",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🚫 Ban User", callback_data="owner_ban_user"),
                     InlineKeyboardButton("✅ Unban User", callback_data="owner_unban_user")],
                    [InlineKeyboardButton("🚫 Ban Group", callback_data="owner_ban_group"),
                     InlineKeyboardButton("✅ Unban Group", callback_data="owner_unban_group")],
                    [InlineKeyboardButton("📋 View Banned Users", callback_data="owner_banned_list"),
                     InlineKeyboardButton("📋 View Banned Groups", callback_data="owner_banned_groups")],
                    [InlineKeyboardButton("🔙 Back", callback_data="menu_owner")]
                ])
            )

        elif data == "owner_ban_user":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            USER_STATES[uid] = {"action": "ban_user"}
            await safe_edit(
                cb.message,
                "🚫 Send User ID to ban:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_bans")]])
            )

        elif data == "owner_unban_user":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            USER_STATES[uid] = {"action": "unban_user"}
            await safe_edit(
                cb.message,
                "✅ Send User ID to unban:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_bans")]])
            )

        elif data == "owner_ban_group":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            USER_STATES[uid] = {"action": "ban_group"}
            await safe_edit(
                cb.message,
                "🚫 Send Group ID to ban:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_bans")]])
            )

        elif data == "owner_unban_group":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            USER_STATES[uid] = {"action": "unban_group"}
            await safe_edit(
                cb.message,
                "✅ Send Group ID to unban:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_bans")]])
            )

        elif data == "owner_banned_list":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            banned = db.get("banned_users", [])
            if not banned:
                return await cb.answer("Banned list empty!", show_alert=True)
            stats = db.get("user_stats", {})
            lines = []
            for b in banned[:20]:
                info = stats.get(str(b), {})
                lines.append(f"🚫 `{b}` **{info.get('first_name','?')}**")
            await safe_edit(
                cb.message,
                f"📋 **Banned Users** ({len(banned)})\n\n" + "\n".join(lines),
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="owner_bans")]])
            )

        elif data == "owner_banned_groups":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            banned = db.get("banned_groups", [])
            if not banned:
                return await cb.answer("No banned groups!", show_alert=True)
            await safe_edit(
                cb.message,
                f"📋 **Banned Groups** ({len(banned)})\n\n" + "\n".join(f"• `{g}`" for g in banned[:30]),
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="owner_bans")]])
            )

        elif data == "owner_host_history":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            h = db.get("host_history", [])
            if not h:
                return await cb.answer("No history yet!", show_alert=True)
            lines = []
            for e in list(reversed(h))[:12]:
                lines.append(
                    f"📱 **{e.get('userbot_name','?')}** `{e.get('userbot_id','?')}`\n"
                    f"   👤 Host: `{e.get('user_id','?')}` · 📞 `{e.get('phone','N/A')}`\n"
                    f"   🕒 {e.get('datetime','—')}"
                )
            await safe_edit(
                cb.message,
                f"📜 **Host History (`sessions.json`)** (latest {min(12,len(h))}/{len(h)})\n\n" + "\n\n".join(lines),
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="menu_owner")]])
            )

        # ─── SETTINGS ───
        elif data == "owner_settings":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            await safe_edit(
                cb.message,
                "⚙️ **Settings & Management (`management.json`)**",
                reply_markup=build_settings_kb()
            )

        elif data == "toggle_maintenance":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            s = db.setdefault("settings", {})
            s["maintenance"] = not s.get("maintenance", False)
            save_db(db)
            await cb.answer(f"Maintenance: {'ON' if s['maintenance'] else 'OFF'}", show_alert=True)
            await safe_edit_markup(cb.message, reply_markup=build_settings_kb())

        elif data == "owner_set_max_bots":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            USER_STATES[uid] = {"action": "set_max_bots"}
            await safe_edit(
                cb.message,
                "📊 Send max bots per user (0 = unlimited):",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_settings")]])
            )

        elif data == "owner_set_max_sessions":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            USER_STATES[uid] = {"action": "set_max_sessions"}
            await safe_edit(
                cb.message,
                "💾 Send max total sessions (0 = unlimited):",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_settings")]])
            )

        elif data == "owner_set_force_sub":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            USER_STATES[uid] = {"action": "set_force_sub"}
            await safe_edit(
                cb.message,
                "🚪 Send channel username (e.g. `@mychannel`) or `off` to disable:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_settings")]])
            )

        elif data == "owner_set_log_channel":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            USER_STATES[uid] = {"action": "set_log_channel"}
            await safe_edit(
                cb.message,
                "📝 Send log channel ID or username, or `off`:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_settings")]])
            )

        elif data == "owner_set_rr_delay":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            USER_STATES[uid] = {"action": "set_rr_delay"}
            await safe_edit(
                cb.message,
                "⏱ Send .rr delay in seconds (e.g. `0.6`):",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_settings")]])
            )

        elif data == "owner_set_anti_flood":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            USER_STATES[uid] = {"action": "set_anti_flood"}
            await safe_edit(
                cb.message,
                "🛡 Send anti-flood delay in seconds (e.g. `1.0`):",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_settings")]])
            )

        elif data == "toggle_whitelist":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            db["whitelist_only_mode"] = not db.get("whitelist_only_mode", False)
            save_db(db)
            await cb.answer(f"Whitelist Mode: {'ON' if db['whitelist_only_mode'] else 'OFF'}", show_alert=True)
            await safe_edit_markup(cb.message, reply_markup=build_settings_kb())

        # ─── BROADCAST ───
        elif data == "owner_broadcast":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            USER_STATES[uid] = {"action": "broadcast"}
            await safe_edit(
                cb.message,
                "📢 **Broadcast**\n\nSend the message to broadcast to all hosts.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_settings")]])
            )

        # ─── EXPORT / IMPORT DB (MULTI-JSON + ZIP) ───
        elif data == "owner_export_db":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            try:
                sync_processes_json()
                save_db(db)
                ts = int(time.time())
                zip_path = f"sessions/lexii_json_bundle_{ts}.zip"
                with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                    for _, fpath in db.FILE_MAP.items():
                        if os.path.exists(fpath):
                            zf.write(fpath, arcname=os.path.basename(fpath))
                    if os.path.exists(LEGACY_DB_FILE):
                        zf.write(LEGACY_DB_FILE, arcname=LEGACY_DB_FILE)
                await cb.message.reply_document(
                    zip_path,
                    caption=(
                        f"💾 **Lexii v{VERSION} Multi-JSON Backup Bundle**\n"
                        f"Includes: `sessions.json`, `admins.json`, `processes.json`, `management.json` & `lexii_db.json`\n"
                        f"Uptime: `{format_uptime(time.time() - db.get('started_at', time.time()))}`"
                    )
                )
                os.remove(zip_path)
                await cb.answer("✅ Multi-JSON bundle exported!")
            except Exception as e:
                await cb.answer(f"❌ {e}", show_alert=True)

        elif data == "owner_import_db":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            USER_STATES[uid] = {"action": "import_db"}
            await safe_edit(
                cb.message,
                "📥 **Import DB**\n\nSend a `.json` backup file or a `.zip` bundle containing the JSON stores.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_settings")]])
            )

        # ─── ACTIVE CALLS ───
        elif data == "owner_active_calls":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            calls = db.get("active_calls", {})
            if not calls:
                return await cb.answer("No active calls.", show_alert=True)
            lines = []
            for cid, info in list(calls.items())[:15]:
                started = info.get("started", time.time())
                dur = format_uptime(time.time() - started)
                lines.append(
                    f"📞 `{cid}` — mode `{info.get('mode','?')}` · {info.get('bots',0)} bots · {dur}"
                )
            await safe_edit(
                cb.message,
                f"📞 **Active Calls (`processes.json`)** ({len(calls)})\n\n" + "\n".join(lines),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🚪 Force Leave All", callback_data="owner_force_leave_calls")],
                    [InlineKeyboardButton("🔙 Back", callback_data="menu_owner")]
                ])
            )

        elif data == "owner_force_leave_calls":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            await cb.answer("Force leaving all calls...", show_alert=True)
            for cid in list(db.get("active_calls", {}).keys()):
                try:
                    await swarm_control_action(int(cid), "st")
                except Exception:
                    pass
            ACTIVE_LOOPS.clear()
            db["active_calls"] = {}
            sync_processes_json()
            save_db(db)
            await safe_edit(
                cb.message,
                "✅ All userbots left all calls.",
                reply_markup=build_owner_kb()
            )

        # ─── AUDIT LOG ───
        elif data == "owner_audit_log":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            log = db.get("audit_log", [])
            if not log:
                return await cb.answer("No audit entries.", show_alert=True)
            lines = []
            for e in list(reversed(log))[:20]:
                lines.append(
                    f"`{e['time']}` **{e['action']}** — user `{e['user']}`"
                    + (f" · {e['detail']}" if e.get("detail") else "")
                )
            await safe_edit(
                cb.message,
                f"📋 **Audit Log** (latest 20)\n\n" + "\n".join(lines),
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="menu_owner")]])
            )

        # ─── SUDO MANAGEMENT ───
        elif data == "owner_sudo":
            if not is_sudo(uid):
                return await cb.answer("❌ Sudo only!", show_alert=True)
            sudos = "\n".join(f"• `{s}`" for s in db.get("sudousers", [])) or "None"
            await safe_edit(
                cb.message,
                f"🌟 **Sudo Users (`admins.json`)**\n\n{sudos}",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("➕ Add Sudo", callback_data="owner_add_sudo"),
                     InlineKeyboardButton("➖ Remove Sudo", callback_data="owner_rem_sudo")],
                    [InlineKeyboardButton("🔙 Back", callback_data="menu_owner")]
                ])
            )

        elif data == "owner_add_sudo":
            if uid != OWNER_ID:
                return await cb.answer("❌ Owner only!", show_alert=True)
            USER_STATES[uid] = {"action": "add_sudo"}
            await safe_edit(
                cb.message,
                "🌟 Send User ID to add as Sudo:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_sudo")]])
            )

        elif data == "owner_rem_sudo":
            if uid != OWNER_ID:
                return await cb.answer("❌ Owner only!", show_alert=True)
            USER_STATES[uid] = {"action": "rem_sudo"}
            await safe_edit(
                cb.message,
                "➖ Send User ID to remove from Sudo:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_sudo")]])
            )

        # ─── ADMIN MANAGEMENT ───
        elif data == "owner_admins":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            admins = "\n".join(f"• `{a}`" for a in db["admins"]) or "None"
            await safe_edit(
                cb.message,
                f"👮 **Admins (`admins.json`)**\n\n{admins}",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("➕ Add Admin", callback_data="owner_add_admin"),
                     InlineKeyboardButton("➖ Remove Admin", callback_data="owner_rem_admin")],
                    [InlineKeyboardButton("🔙 Back", callback_data="menu_owner")]
                ])
            )

        elif data == "owner_add_admin":
            if uid != OWNER_ID:
                return await cb.answer("❌ Owner only!", show_alert=True)
            USER_STATES[uid] = {"action": "add_admin"}
            await safe_edit(
                cb.message,
                "➕ Send User ID to add as Admin:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_admins")]])
            )

        elif data == "owner_rem_admin":
            if uid != OWNER_ID:
                return await cb.answer("❌ Owner only!", show_alert=True)
            USER_STATES[uid] = {"action": "rem_admin"}
            await safe_edit(
                cb.message,
                "➖ Send User ID to remove from Admins:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_admins")]])
            )

        # ─── RR TEXTS ───
        elif data == "owner_rr_panel":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            rr = db.get("rr_texts", [])
            preview = "\n".join(f"`{i+1}.` {t}" for i, t in enumerate(rr[-10:])) or "None"
            await safe_edit(
                cb.message,
                f"📝 **.rr Texts (`management.json`)** (`{len(rr)}` saved)\n\n{preview}",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("➕ Add Texts", callback_data="owner_add_rr_text"),
                     InlineKeyboardButton("🗑 Clear All", callback_data="owner_clear_rr_text")],
                    [InlineKeyboardButton("🔙 Back", callback_data="menu_owner")]
                ])
            )

        elif data == "owner_add_rr_text":
            if not is_authorized(uid):
                return await cb.answer("❌ Admins only!", show_alert=True)
            USER_STATES[uid] = {"action": "add_rr_text"}
            await safe_edit(
                cb.message,
                "📝 Send the `.rr` text (multiple lines = multiple texts).",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data="owner_rr_panel")]])
            )

        elif data == "owner_clear_rr_text":
            if uid != OWNER_ID:
                return await cb.answer("❌ Owner only!", show_alert=True)
            db["rr_texts"] = []
            save_db(db)
            await cb.answer("✅ .rr texts cleared!", show_alert=True)
            await safe_edit(cb.message, build_owner_text(), reply_markup=build_owner_kb())

        # ─── TOGGLE PUBLIC ADMIN ───
        elif data == "toggle_public_admin":
            if uid != OWNER_ID:
                return await cb.answer("❌ Owner only!", show_alert=True)
            db["public_admin_mode"] = not db.get("public_admin_mode", False)
            save_db(db)
            status = "ENABLED" if db["public_admin_mode"] else "DISABLED"
            await cb.answer(f"Public Admin Mode: {status}", show_alert=True)
            await safe_edit_markup(cb.message, reply_markup=get_main_menu())

        try:
            await cb.answer()
        except Exception:
            pass

    except MessageNotModified:
        try:
            await cb.answer()
        except Exception:
            pass
    except Exception as e:
        print(f"⚠️ Callback error: {e}")
        try:
            await cb.answer(f"❌ Error: {type(e).__name__}", show_alert=True)
        except Exception:
            pass

# ==========================================
# 📥 INPUT HANDLER
# ==========================================
@bot.on_message(
    filters.private
    & ~filters.command("start")
    & ~filters.command("id")
    & ~filters.command("stats")
    & ~filters.regex(r"(?i)^join\s+(.+)")
)
async def handle_private_inputs(client: Client, message: Message):
    uid = message.from_user.id
    if uid not in USER_STATES:
        return
    if is_banned(uid):
        await clear_user_state(uid)
        return await message.reply_text("🚫 Banned.")
    if is_maintenance_blocked(uid):
        await clear_user_state(uid)
        return await message.reply_text(db["settings"].get("maintenance_message"))

    state = USER_STATES[uid]
    action = state.get("action")

    # ─── JOIN LINK ───
    if action == "awaiting_join_link":
        if not message.text:
            return await message.reply_text("❌ Send a valid link.")
        raw = message.text.strip()
        USER_STATES.pop(uid, None)
        status = await message.reply_text(f"🐝 Joining `{len(ACTIVE_USERBOTS)}` bot(s)...")
        ok, details = await swarm_join_group(raw)
        await safe_edit(
            status,
            f"🔗 **Report ({ok}/{len(ACTIVE_USERBOTS)} ready)**\n\n" + "\n".join(details),
            reply_markup=get_main_menu()
        )

    # ─── ADD RR TEXT ───
    elif action == "add_rr_text":
        if not message.text:
            return await message.reply_text("❌ Invalid text.")
        lines = [l.strip() for l in message.text.splitlines() if l.strip()]
        if not lines:
            return await message.reply_text("❌ Empty.")
        db.setdefault("rr_texts", []).extend(lines)
        save_db(db)
        USER_STATES.pop(uid, None)
        audit(uid, "rr_add", f"{len(lines)} lines")
        await message.reply_text(
            f"✅ Added `{len(lines)}` text(s). Total: `{len(db['rr_texts'])}`",
            reply_markup=get_main_menu()
        )

    # ─── UPLOAD AUDIO ───
    elif action == "upload_audio":
        media = message.audio or message.voice or message.document
        if not media:
            return await message.reply_text("❌ Send a Voice Note or Audio file!")
        mode = state["mode"]
        status = await message.reply_text("⏳ Downloading & processing...")
        ext = ".ogg" if message.voice else ".mp3"
        raw = os.path.abspath(f"audios/raw_{mode}{ext}")
        await message.download(file_name=raw)
        loop = asyncio.get_running_loop()
        try:
            if mode == "default":
                for k in ["-xtrem", "-flow", "-adv", "-dynamic"]:
                    wav = await loop.run_in_executor(None, build_boosted_wav, raw, k)
                    db["audios"][k] = wav
                db["audios"]["default"] = db["audios"]["-xtrem"]
            else:
                wav = await loop.run_in_executor(None, build_boosted_wav, raw, mode)
                db["audios"][mode] = wav
                if not db["audios"]["default"]:
                    db["audios"]["default"] = wav
            save_db(db)
            USER_STATES.pop(uid, None)
            audit(uid, "audio_upload", mode)
            await safe_edit(
                status,
                f"✅ Audio uploaded for `{mode}`!",
                reply_markup=get_main_menu()
            )
        except Exception as e:
            await safe_edit(status, f"❌ Error: `{e}`", reply_markup=get_main_menu())

    # ─── ADD / REM ADMIN ───
    elif action == "add_admin":
        try:
            t = int(message.text.strip())
            if t not in db["admins"]:
                db["admins"].append(t)
                db.save_store("admins")
                audit(uid, "admin_add", str(t))
            USER_STATES.pop(uid, None)
            await message.reply_text(f"✅ `{t}` added as Admin!", reply_markup=get_main_menu())
        except ValueError:
            await message.reply_text("❌ Invalid ID.")

    elif action == "rem_admin":
        try:
            t = int(message.text.strip())
            if t in db["admins"] and t != OWNER_ID:
                db["admins"].remove(t)
                db.save_store("admins")
                audit(uid, "admin_rem", str(t))
            USER_STATES.pop(uid, None)
            await message.reply_text(f"✅ `{t}` removed.", reply_markup=get_main_menu())
        except ValueError:
            await message.reply_text("❌ Invalid ID.")

    # ─── SUDO ───
    elif action == "add_sudo":
        try:
            t = int(message.text.strip())
            if t not in db["sudousers"]:
                db["sudousers"].append(t)
                db.save_store("admins")
                audit(uid, "sudo_add", str(t))
            USER_STATES.pop(uid, None)
            await message.reply_text(f"✅ `{t}` added as Sudo!", reply_markup=get_main_menu())
        except ValueError:
            await message.reply_text("❌ Invalid ID.")

    elif action == "rem_sudo":
        try:
            t = int(message.text.strip())
            if t in db["sudousers"]:
                db["sudousers"].remove(t)
                db.save_store("admins")
                audit(uid, "sudo_rem", str(t))
            USER_STATES.pop(uid, None)
            await message.reply_text(f"✅ `{t}` removed from Sudo.", reply_markup=get_main_menu())
        except ValueError:
            await message.reply_text("❌ Invalid ID.")

    # ─── BAN / UNBAN USER ───
    elif action == "ban_user":
        try:
            t = int(message.text.strip())
            if t == OWNER_ID:
                return await message.reply_text("❌ Cannot ban the Owner.")
            if t not in db["banned_users"]:
                db["banned_users"].append(t)
                db.save_store("admins")
                audit(uid, "ban_user", str(t))
            info = db.get("user_stats", {}).get(str(t), {})
            bot_ids = set(info.get("userbot_ids", []))
            stopped = 0
            for ub in list(ACTIVE_USERBOTS):
                if ub["id"] in bot_ids:
                    try:
                        await ub["client"].stop()
                    except Exception:
                        pass
                    try:
                        await ub["call"].stop()
                    except Exception:
                        pass
                    try:
                        ACTIVE_USERBOTS.remove(ub)
                    except ValueError:
                        pass
                    stopped += 1
            sync_processes_json()
            USER_STATES.pop(uid, None)
            msg = f"✅ User `{t}` banned."
            if stopped:
                msg += f"\n🛑 Stopped `{stopped}` bot(s)."
            await message.reply_text(msg, reply_markup=get_main_menu())
        except ValueError:
            await message.reply_text("❌ Invalid ID.")

    elif action == "unban_user":
        try:
            t = int(message.text.strip())
            if t in db["banned_users"]:
                db["banned_users"].remove(t)
                db.save_store("admins")
                audit(uid, "unban_user", str(t))
            USER_STATES.pop(uid, None)
            await message.reply_text(f"✅ `{t}` unbanned.", reply_markup=get_main_menu())
        except ValueError:
            await message.reply_text("❌ Invalid ID.")

    # ─── BAN / UNBAN GROUP ───
    elif action == "ban_group":
        try:
            t = int(message.text.strip())
            if t not in db["banned_groups"]:
                db["banned_groups"].append(t)
                db.save_store("admins")
                audit(uid, "ban_group", str(t))
            USER_STATES.pop(uid, None)
            await message.reply_text(f"✅ Group `{t}` banned.", reply_markup=get_main_menu())
        except ValueError:
            await message.reply_text("❌ Invalid Group ID.")

    elif action == "unban_group":
        try:
            t = int(message.text.strip())
            if t in db["banned_groups"]:
                db["banned_groups"].remove(t)
                db.save_store("admins")
                audit(uid, "unban_group", str(t))
            USER_STATES.pop(uid, None)
            await message.reply_text(f"✅ Group `{t}` unbanned.", reply_markup=get_main_menu())
        except ValueError:
            await message.reply_text("❌ Invalid ID.")

    # ─── SETTINGS ───
    elif action == "set_max_bots":
        try:
            n = int(message.text.strip())
            db["settings"]["max_bots_per_user"] = max(0, n)
            save_db(db)
            USER_STATES.pop(uid, None)
            await message.reply_text(f"✅ Max bots/user: `{n or '∞'}`", reply_markup=get_main_menu())
        except ValueError:
            await message.reply_text("❌ Invalid number.")

    elif action == "set_max_sessions":
        try:
            n = int(message.text.strip())
            db["settings"]["max_sessions_total"] = max(0, n)
            save_db(db)
            USER_STATES.pop(uid, None)
            await message.reply_text(f"✅ Max sessions: `{n or '∞'}`", reply_markup=get_main_menu())
        except ValueError:
            await message.reply_text("❌ Invalid number.")

    elif action == "set_force_sub":
        try:
            v = message.text.strip()
            db["settings"]["force_sub_channel"] = None if v.lower() == "off" else v
            save_db(db)
            USER_STATES.pop(uid, None)
            await message.reply_text(f"✅ Force-sub: `{v}`", reply_markup=get_main_menu())
        except Exception as e:
            await message.reply_text(f"❌ {e}")

    elif action == "set_log_channel":
        try:
            v = message.text.strip()
            db["settings"]["log_channel"] = None if v.lower() == "off" else v
            save_db(db)
            USER_STATES.pop(uid, None)
            await message.reply_text(f"✅ Log channel: `{v}`", reply_markup=get_main_menu())
        except Exception as e:
            await message.reply_text(f"❌ {e}")

    elif action == "set_rr_delay":
        try:
            n = float(message.text.strip())
            db["settings"]["rr_delay"] = max(0.1, n)
            save_db(db)
            USER_STATES.pop(uid, None)
            await message.reply_text(f"✅ .rr delay: `{n}s`", reply_markup=get_main_menu())
        except ValueError:
            await message.reply_text("❌ Invalid number.")

    elif action == "set_anti_flood":
        try:
            n = float(message.text.strip())
            db["settings"]["anti_flood_delay"] = max(0.0, n)
            save_db(db)
            USER_STATES.pop(uid, None)
            await message.reply_text(f"✅ Anti-flood: `{n}s`", reply_markup=get_main_menu())
        except ValueError:
            await message.reply_text("❌ Invalid number.")

    # ─── SEARCH USER ───
    elif action == "search_user":
        q = message.text.strip().lstrip("@")
        stats = db.get("user_stats", {})
        found = None
        target = None
        try:
            tid = int(q)
            found = stats.get(str(tid))
            target = tid
        except ValueError:
            for k, v in stats.items():
                if (v.get("username") or "").lower() == q.lower():
                    found = v
                    target = int(k)
                    break
        USER_STATES.pop(uid, None)
        if not found:
            return await message.reply_text("❌ User not found.", reply_markup=get_main_menu())
        note = db.get("user_notes", {}).get(str(target), "None")
        await message.reply_text(
            f"👤 **User Profile**\n\n"
            f"ID: `{target}`\n"
            f"Name: **{found.get('first_name','?')}**\n"
            f"Username: `@{found.get('username','—')}`\n"
            f"Hosts: `{found.get('hosted_count', 0)}`\n"
            f"Bots: `{len(found.get('userbot_ids', []))}`\n"
            f"Banned: `{'Yes' if target in db['banned_users'] else 'No'}`\n"
            f"Admin: `{'Yes' if target in db['admins'] else 'No'}`\n"
            f"Sudo: `{'Yes' if target in db['sudousers'] else 'No'}`\n"
            f"📝 Note: {note}",
            reply_markup=get_main_menu()
        )

    # ─── BROADCAST ───
    elif action == "broadcast":
        if not message.text:
            return await message.reply_text("❌ Send valid text.")
        users = list(db.get("user_stats", {}).keys())
        if not users:
            USER_STATES.pop(uid, None)
            return await message.reply_text("❌ No users to broadcast to.")
        status = await message.reply_text(f"📢 Broadcasting to `{len(users)}` user(s)...")
        sent = 0
        failed = 0
        for u in users:
            try:
                await bot.send_message(int(u), f"📢 **Broadcast from Lexii Owner:**\n\n{message.text}")
                sent += 1
                await asyncio.sleep(0.15)
            except Exception:
                failed += 1
        USER_STATES.pop(uid, None)
        audit(uid, "broadcast", f"sent={sent} failed={failed}")
        await safe_edit(
            status,
            f"✅ Broadcast: `{sent}` sent · `{failed}` failed",
            reply_markup=get_main_menu()
        )

    # ─── IMPORT DB (JSON OR ZIP) ───
    elif action == "import_db":
        doc = message.document
        if not doc:
            return await message.reply_text("❌ Send a `.json` or `.zip` file.")
        try:
            ext = os.path.splitext(doc.file_name or "")[1].lower()
            path = await message.download(file_name=f"sessions/import_{int(time.time())}{ext}")
            if ext == ".zip":
                extract_dir = f"sessions/extracted_{int(time.time())}"
                os.makedirs(extract_dir, exist_ok=True)
                with zipfile.ZipFile(path, "r") as zf:
                    zf.extractall(extract_dir)
                merged = {}
                for fname in os.listdir(extract_dir):
                    if fname.endswith(".json"):
                        with open(os.path.join(extract_dir, fname), "r", encoding="utf-8") as f:
                            merged.update(json.load(f))
                shutil.rmtree(extract_dir, ignore_errors=True)
                db.update(merged)
            else:
                with open(path, "r", encoding="utf-8") as f:
                    new_db = json.load(f)
                if not isinstance(new_db, dict):
                    raise ValueError("Invalid JSON structure.")
                db.update(new_db)

            save_db(db)
            os.remove(path)
            USER_STATES.pop(uid, None)
            audit(uid, "db_import", ext)
            await message.reply_text("✅ JSON Database imported & synchronized!", reply_markup=get_main_menu())
        except Exception as e:
            await message.reply_text(f"❌ Import failed: `{e}`")

    # ─── USERBOT HOSTING ───
    elif action == "awaiting_phone":
        if not message.text:
            return await message.reply_text("❌ Send phone number.")
        phone = message.text.strip().replace(" ", "")
        status = await message.reply_text("🔄 Connecting & requesting OTP...")
        temp = Client(
            f"temp_{uid}_{random.randint(1000,9999)}",
            api_id=API_ID, api_hash=API_HASH, in_memory=True
        )
        try:
            await temp.connect()
            sent = await temp.send_code(phone)
            USER_STATES[uid] = {
                "action": "awaiting_otp",
                "phone": phone,
                "code_hash": sent.phone_code_hash,
                "client": temp
            }
            await safe_edit(
                status,
                "📩 **OTP Sent!**\n\nStep 2/3: Enter OTP **with spaces** (e.g. `1 2 3 4 5`):"
            )
        except Exception as e:
            try:
                await temp.disconnect()
            except Exception:
                pass
            USER_STATES.pop(uid, None)
            await safe_edit(status, f"❌ Error: `{e}`", reply_markup=get_main_menu())

    elif action == "awaiting_otp":
        if not message.text:
            return await message.reply_text("❌ Send OTP.")
        otp = re.sub(r"\D", "", message.text.strip())
        temp: Client = state["client"]
        try:
            await temp.sign_in(
                phone_number=state["phone"],
                phone_code_hash=state["code_hash"],
                phone_code=otp
            )
            await finalize_userbot(uid, temp, message, state.get("phone", ""))
        except SessionPasswordNeeded:
            USER_STATES[uid]["action"] = "awaiting_2fa"
            await message.reply_text("🔐 **2FA Detected!**\nStep 3/3: Send your cloud password:")
        except (PhoneCodeInvalid, PhoneCodeExpired) as e:
            await message.reply_text(f"❌ Invalid OTP: `{e}`\nTry again:")
        except Exception as e:
            try:
                await temp.disconnect()
            except Exception:
                pass
            USER_STATES.pop(uid, None)
            await message.reply_text(f"❌ Login failed: `{e}`", reply_markup=get_main_menu())

    elif action == "awaiting_2fa":
        if not message.text:
            return await message.reply_text("❌ Send password.")
        temp: Client = state["client"]
        try:
            await temp.check_password(password=message.text.strip())
            await finalize_userbot(uid, temp, message, state.get("phone", ""))
        except PasswordHashInvalid:
            await message.reply_text("❌ Wrong password. Try again:")
        except Exception as e:
            try:
                await temp.disconnect()
            except Exception:
                pass
            USER_STATES.pop(uid, None)
            await message.reply_text(f"❌ Login failed: `{e}`", reply_markup=get_main_menu())


async def finalize_userbot(uid: int, temp: Client, message: Message, phone: str = ""):
    max_s = db.get("settings", {}).get("max_sessions_total", 0)
    if max_s > 0 and len(db.get("sessions", [])) >= max_s:
        try:
            await temp.disconnect()
        except Exception:
            pass
        USER_STATES.pop(uid, None)
        return await message.reply_text(f"❌ Max sessions reached ({max_s}).", reply_markup=get_main_menu())

    try:
        session_str = await temp.export_session_string()
        me = await temp.get_me()
    finally:
        try:
            await temp.disconnect()
        except Exception:
            pass

    USER_STATES.pop(uid, None)
    await asyncio.sleep(1.0)
    status = await message.reply_text(f"🚀 Booting on `{me.first_name}` (`{me.id}`)...")

    try:
        await start_single_userbot(session_str)
        if session_str not in db["sessions"]:
            db["sessions"].append(session_str)

        now = time.time()
        s_meta = db.setdefault("session_meta", {})
        s_meta[str(me.id)] = {
            "userbot_id": me.id,
            "name": me.first_name,
            "username": me.username or "",
            "host_uid": uid,
            "phone": phone or "N/A",
            "added_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }
        db["session_meta"] = s_meta

        stats = db.setdefault("user_stats", {})
        entry = stats.get(str(uid), {
            "first_name": me.first_name,
            "username": me.username or "",
            "hosted_count": 0,
            "first_host": now,
            "last_host": 0,
            "userbot_ids": []
        })
        entry["hosted_count"] = entry.get("hosted_count", 0) + 1
        entry["last_host"] = now
        entry["first_name"] = me.first_name
        entry["username"] = me.username or ""
        if me.id not in entry.get("userbot_ids", []):
            entry.setdefault("userbot_ids", []).append(me.id)
        stats[str(uid)] = entry
        db["user_stats"] = stats

        db.setdefault("host_history", []).append({
            "user_id": uid, "userbot_id": me.id,
            "userbot_name": me.first_name, "phone": phone or "N/A",
            "timestamp": now,
            "datetime": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        })
        if len(db["host_history"]) > 500:
            db["host_history"] = db["host_history"][-500:]

        sync_processes_json()
        save_db(db)
        audit(uid, "userbot_host", f"{me.id}")
        await log_event(f"🚀 Userbot hosted: **{me.first_name}** (`{me.id}`) by `{uid}`")

        await safe_edit(
            status,
            f"✅ **Lexii Userbot LIVE on `{me.first_name}` (`{me.id}`)!**\n"
            f"🤖 Swarm: `{len(ACTIVE_USERBOTS)}` bot(s)",
            reply_markup=get_main_menu()
        )
    except Exception as e:
        await safe_edit(
            status,
            f"❌ Boot failed: `{type(e).__name__}: {e}`",
            reply_markup=get_main_menu()
        )

# ==========================================
# 🐝 SWARM CALL HELPERS (V1 & V2 READY)
# ==========================================
async def _ensure_group_call_active(chat_id: int) -> bool:
    """Creates a group voice chat using raw MTProto if none is currently active."""
    for ub in ACTIVE_USERBOTS:
        try:
            peer = await ub["client"].resolve_peer(chat_id)
            await ub["client"].invoke(
                CreateGroupCall(peer=peer, random_id=random.randint(10000, 999999999))
            )
            await asyncio.sleep(1.5)
            return True
        except Exception:
            continue
    return False

async def _single_standby(ub: dict, chat_id: int) -> bool:
    try:
        await CallEngine.play_stream(ub["call"], chat_id, SILENT_WAV)
        return True
    except NoActiveGroupCall:
        if await _ensure_group_call_active(chat_id):
            try:
                await CallEngine.play_stream(ub["call"], chat_id, SILENT_WAV)
                return True
            except Exception:
                return False
        return False
    except Exception:
        return False

async def swarm_join_or_create_call(chat_id: int) -> int:
    if not ACTIVE_USERBOTS:
        return 0
    first = ACTIVE_USERBOTS[0]
    active = True
    try:
        await CallEngine.play_stream(first["call"], chat_id, SILENT_WAV)
    except NoActiveGroupCall:
        active = False
    except Exception:
        pass

    if not active:
        await _ensure_group_call_active(chat_id)

    results = await asyncio.gather(
        *[_single_standby(u, chat_id) for u in ACTIVE_USERBOTS],
        return_exceptions=True
    )
    joined = sum(1 for r in results if r is True)
    if joined > 0:
        db.setdefault("active_calls", {})[str(chat_id)] = {
            "started": time.time(), "mode": "standby", "bots": joined
        }
        sync_processes_json()
        save_db(db)
    return joined

async def _single_blast(ub: dict, chat_id: int, wav: str) -> tuple[bool, str]:
    try:
        await CallEngine.play_stream(ub["call"], chat_id, wav)
        await CallEngine.unmute(ub["call"], chat_id)
        await CallEngine.set_volume(ub["call"], chat_id, 200)
        return True, "OK"
    except NoActiveGroupCall:
        try:
            await _ensure_group_call_active(chat_id)
            await CallEngine.play_stream(ub["call"], chat_id, wav)
            await CallEngine.unmute(ub["call"], chat_id)
            await CallEngine.set_volume(ub["call"], chat_id, 200)
            return True, "Created & Playing"
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"

async def swarm_blast_audio(chat_id: int, wav: str) -> tuple[int, list[str]]:
    results = await asyncio.gather(
        *[_single_blast(u, chat_id, wav) for u in ACTIVE_USERBOTS],
        return_exceptions=True
    )
    ok = 0
    errors = []
    for r in results:
        if isinstance(r, tuple):
            o, msg = r
            if o:
                ok += 1
            else:
                errors.append(msg)
        else:
            errors.append(str(r))
    sync_processes_json()
    return ok, errors

async def swarm_control_action(chat_id: int, action: str):
    async def _run(ub: dict):
        cp: PyTgCalls = ub["call"]
        try:
            if action == "pe":
                await CallEngine.pause(cp, chat_id)
            elif action == "rs":
                await CallEngine.resume(cp, chat_id)
            elif action == "st":
                await CallEngine.leave(cp, chat_id)
            elif action == "vl":
                await CallEngine.set_volume(cp, chat_id, 200)
                if chat_id in ACTIVE_LOOPS:
                    await CallEngine.play_stream(cp, chat_id, ACTIVE_LOOPS[chat_id]["file"])
                    await CallEngine.set_volume(cp, chat_id, 200)
        except Exception:
            pass

    await asyncio.gather(*[_run(u) for u in ACTIVE_USERBOTS], return_exceptions=True)
    sync_processes_json()

# ==========================================
# 🎧 USERBOT REGISTRATION
# ==========================================
async def start_single_userbot(session_str: str):
    ub = Client(
        f"lexii_ub_{random.randint(10000, 99999)}",
        api_id=API_ID, api_hash=API_HASH,
        session_string=session_str, in_memory=True
    )
    call_py = PyTgCalls(ub)

    async def _handle_stream_end(client: PyTgCalls, update: Any):
        is_end = (StreamEndEvent and isinstance(update, StreamEndEvent)) or \
                 type(update).__name__ in ("StreamAudioEnded", "StreamEnded")
        if is_end:
            cid = getattr(update, "chat_id", None)
            if not cid:
                return
            loop = ACTIVE_LOOPS.get(cid)
            if loop and loop.get("loop"):
                try:
                    await CallEngine.play_stream(client, cid, loop["file"])
                    await CallEngine.set_volume(client, cid, 200)
                except Exception:
                    pass

    if hasattr(call_py, "on_update"):
        @call_py.on_update()
        async def on_stream_end_v2(client: PyTgCalls, update: Any):
            await _handle_stream_end(client, update)
    elif hasattr(call_py, "on_stream_end"):
        @call_py.on_stream_end()
        async def on_stream_end_v1(client: PyTgCalls, update: Any):
            await _handle_stream_end(client, update)

    @ub.on_message(filters.text & ~filters.private)
    async def group_cmd(client: Client, message: Message):
        sender = message.from_user.id if message.from_user else 0
        if not (message.outgoing or is_authorized(sender)):
            return
        if sender in db.get("banned_users", []) or message.chat.id in db.get("banned_groups", []):
            return

        key = (message.chat.id, message.id)
        if key in PROCESSED_MSGS:
            return
        PROCESSED_MSGS.add(key)
        if len(PROCESSED_MSGS) > 2000:
            PROCESSED_MSGS.clear()

        raw = message.text.strip()
        txt = raw.lower()
        cid = message.chat.id

        gstats = db.setdefault("group_stats", {}).setdefault(str(cid), {"commands": 0})
        gstats["commands"] = gstats.get("commands", 0) + 1

        if txt == "hey lexii":
            await message.reply_text("yess dear how can i help you??")

        elif txt == "menu":
            await message.reply_text(
                f"🎛 **LEXII SWARM MENU v{VERSION}**\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"🔥 `-xtrem` · 🌊 `-flow` · ⚡ `-adv` · 🌀 `-dynamic`\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"🔗 `join <link>` · 🐝 `cll` ({len(ACTIVE_USERBOTS)} bots)\n"
                f"🎛 `pe` `rs` `st` `vl`\n"
                f"🎯 `.rr` / `.srr`\n"
                f"👑 `admin all`"
            )

        elif txt == ".rr" or txt.startswith(".rr "):
            if not db.get("rr_texts"):
                return await message.reply_text("⚠️ No `.rr` texts. Add in Owner Panel.")
            tgt_id = 0
            tgt_name = "Target"
            reply_id = None
            if message.reply_to_message:
                reply_id = message.reply_to_message.id
                if message.reply_to_message.from_user:
                    tgt_id = message.reply_to_message.from_user.id
                    tgt_name = message.reply_to_message.from_user.first_name or "Target"
                elif message.reply_to_message.sender_chat:
                    tgt_name = message.reply_to_message.sender_chat.title or "Channel"
            elif len(raw.split(maxsplit=1)) > 1:
                arg = raw.split(maxsplit=1)[1].strip()
                try:
                    u = await client.get_users(arg)
                    tgt_id = u.id
                    tgt_name = u.first_name or arg
                except Exception:
                    tgt_name = arg
            else:
                return await message.reply_text(
                    "⚠️ Reply to a user with `.rr` or type `.rr @username`"
                )

            if cid in ACTIVE_RR_TASKS:
                ACTIVE_RR_TASKS[cid]["active"] = False
                old = ACTIVE_RR_TASKS[cid].get("task")
                if old and not old.done():
                    old.cancel()

            ACTIVE_RR_TASKS[cid] = {
                "active": True,
                "task": None,
                "target_id": tgt_id,
                "target_name": tgt_name,
                "started_at": time.time()
            }
            t = asyncio.create_task(_rr_swipe_loop(cid, tgt_id, tgt_name, reply_id))
            ACTIVE_RR_TASKS[cid]["task"] = t
            sync_processes_json()

        elif txt == ".srr":
            if cid in ACTIVE_RR_TASKS and ACTIVE_RR_TASKS[cid].get("active"):
                ACTIVE_RR_TASKS[cid]["active"] = False
                t = ACTIVE_RR_TASKS[cid].get("task")
                if t and not t.done():
                    t.cancel()
                ACTIVE_RR_TASKS.pop(cid, None)
                sync_processes_json()
                await message.reply_text("🛑 `.rr` raid stopped.")
            else:
                await message.reply_text("ℹ️ No active raid.")

        elif txt.startswith("join "):
            link = raw.split(maxsplit=1)[1].strip()
            st = await message.reply_text(f"🐝 Joining `{len(ACTIVE_USERBOTS)}` bot(s)...")
            ok, det = await swarm_join_group(link)
            await safe_edit(
                st,
                f"🔗 **Report ({ok}/{len(ACTIVE_USERBOTS)})**\n\n" + "\n".join(det)
            )

        elif txt == "cll":
            ok = await swarm_join_or_create_call(cid)
            if ok > 0:
                await message.reply_text(f"next what can i do\n*(🐝 `{ok}` bot(s) joined the call)*")
            else:
                await message.reply_text("❌ Cannot join call. Check admin permissions.")

        elif txt in ["-xtrem", "-xtream", "-flow", "-adv", "-dynamic"]:
            mode = "-xtrem" if txt == "-xtream" else txt
            audio = db["audios"].get(mode) or db["audios"].get("default")
            if not audio or not os.path.exists(audio):
                return await message.reply_text("⚠️ No audio uploaded yet.")
            if not audio.endswith(".wav") or "processed" not in audio:
                loop = asyncio.get_running_loop()
                audio = await loop.run_in_executor(None, build_boosted_wav, audio, mode)
                db["audios"][mode] = audio
                save_db(db)

            ACTIVE_LOOPS[cid] = {"file": audio, "mode": mode, "loop": True}
            db.setdefault("mode_usage", {})[mode] = db["mode_usage"].get(mode, 0) + 1
            db.setdefault("active_calls", {})[str(cid)] = {
                "started": db.get("active_calls", {}).get(str(cid), {}).get("started", time.time()),
                "mode": mode, "bots": len(ACTIVE_USERBOTS)
            }
            sync_processes_json()
            save_db(db)
            count, errs = await swarm_blast_audio(cid, audio)
            if count > 0:
                await message.reply_text(
                    f"🔊 **Blasting `{mode}`**\n🐝 `{count}` bot(s) · ♾ Loop · 🎚 200% volume"
                )
            else:
                await message.reply_text(f"❌ Playback failed: `{errs[0] if errs else 'Unknown'}`")

        elif txt == "pe":
            await swarm_control_action(cid, "pe")
            await message.reply_text("⏸ Paused. Say `rs` to resume.")

        elif txt == "rs":
            await swarm_control_action(cid, "rs")
            await message.reply_text("▶️ Resumed!")

        elif txt == "st":
            if cid in ACTIVE_LOOPS:
                ACTIVE_LOOPS[cid]["loop"] = False
                ACTIVE_LOOPS.pop(cid, None)
            db.get("active_calls", {}).pop(str(cid), None)
            sync_processes_json()
            save_db(db)
            await swarm_control_action(cid, "st")
            await message.reply_text("⏹ Stopped. All bots left the call.")

        elif txt == "vl":
            base = ACTIVE_LOOPS.get(cid, {}).get("file") or db["audios"].get("default") or db["audios"].get("-xtrem")
            if base and os.path.exists(base):
                loop = asyncio.get_running_loop()
                vlw = await loop.run_in_executor(None, build_boosted_wav, base, "vl_max")
                ACTIVE_LOOPS[cid] = {"file": vlw, "mode": "vl_max", "loop": True}
            await swarm_control_action(cid, "vl")
            await message.reply_text("🔊 MAX OVERDRIVE!")

        elif txt == "admin all" and (sender == OWNER_ID or message.outgoing):
            db["public_admin_mode"] = True
            save_db(db)
            await message.reply_text("👑 Granted Lexii Admin to EVERYONE!")
            promoted = 0
            try:
                async for m in client.get_chat_members(cid):
                    if not m.user.is_bot and m.status.name == "MEMBER":
                        try:
                            await client.promote_chat_member(
                                cid, m.user.id,
                                privileges=ChatPrivileges(
                                    can_manage_chat=True,
                                    can_manage_video_chats=True,
                                    can_invite_users=True
                                )
                            )
                            promoted += 1
                            await asyncio.sleep(0.5)
                        except Exception:
                            pass
            except Exception:
                pass
            if promoted:
                await message.reply_text(f"✅ Promoted `{promoted}` members.")

    if not ub.is_connected:
        await ub.start()
    await call_py.start()
    me = await ub.get_me()

    if me.id not in db["admins"]:
        db["admins"].append(me.id)
        db.save_store("admins")

    async def _warm():
        try:
            async for _ in ub.get_dialogs(limit=50):
                pass
        except Exception:
            pass
    asyncio.create_task(_warm())

    ACTIVE_USERBOTS[:] = [u for u in ACTIVE_USERBOTS if u["id"] != me.id]
    ACTIVE_USERBOTS.append({
        "client": ub,
        "call": call_py,
        "id": me.id,
        "name": me.first_name,
        "username": me.username or "",
        "started_at": time.time()
    })
    sync_processes_json()
    print(f"✅ Userbot `{me.first_name}` ({me.id}) online.")

# ==========================================
# 🔄 SESSION & PROCESS MONITOR
# ==========================================
async def session_monitor():
    while True:
        try:
            await asyncio.sleep(180)
            for ub in list(ACTIVE_USERBOTS):
                try:
                    if not ub["client"].is_connected:
                        print(f"🔄 Reconnecting {ub['name']}...")
                        await ub["client"].start()
                except Exception as e:
                    print(f"⚠️ Reconnect failed {ub['name']}: {e}")
            sync_processes_json()
        except asyncio.CancelledError:
            break
        except Exception:
            pass

# ==========================================
# 🌐 HEALTH SERVER
# ==========================================
async def handle_health(reader, writer):
    await reader.read(1024)
    body = json.dumps({
        "status": "alive",
        "version": VERSION,
        "active_bots": len(ACTIVE_USERBOTS),
        "active_calls": len(db.get("active_calls", {})),
        "active_rr_loops": sum(1 for v in ACTIVE_RR_TASKS.values() if v.get("active")),
        "uptime": int(time.time() - db.get("started_at", time.time()))
    })
    resp = (
        f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n{body}"
    )
    writer.write(resp.encode())
    await writer.drain()
    writer.close()

async def start_health():
    srv = await asyncio.start_server(handle_health, "0.0.0.0", PORT)
    print(f"🌐 Health on port {PORT}")
    async with srv:
        await srv.serve_forever()

# ==========================================
# 🚀 MAIN
# ==========================================
async def main():
    asyncio.create_task(start_health())
    asyncio.create_task(session_monitor())

    print(f"🔄 Starting Lexii Controller Bot v{VERSION}...")
    await bot.start()
    print(f"🔄 Loading {len(db['sessions'])} session(s) from sessions.json...")

    valid = []
    for s in db["sessions"]:
        try:
            await start_single_userbot(s)
            valid.append(s)
        except Exception as e:
            print(f"⚠️ Dropped dead session: {e}")

    if len(valid) != len(db["sessions"]):
        db["sessions"] = valid
        db.save_store("sessions")

    sync_processes_json()
    await log_event(f"✅ Lexii v{VERSION} Online · {len(ACTIVE_USERBOTS)} bot(s)")
    print(f"✅ Lexii v{VERSION} online with {len(ACTIVE_USERBOTS)} bot(s)!")
    await idle()
    await bot.stop()

if __name__ == "__main__":
    loop = asyncio.get_event_loop()
    loop.run_until_complete(main())
