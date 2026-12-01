#!/usr/bin/env python3
"""ClipForge AI - original AI short-video SaaS implementation.

Core rendering is local-first: SQLite + Pillow + ffmpeg + optional edge-tts.
External AI/payment/social providers are adapters and are never required for
the local workflow to produce a downloadable MP4.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import io
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    import requests
except Exception:  # pragma: no cover - requests is in requirements, fallback keeps core alive
    requests = None

from PIL import Image, ImageDraw, ImageFont

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("CLIPFORGE_DATA_DIR", BASE_DIR / "data"))
MEDIA_DIR = Path(os.environ.get("CLIPFORGE_MEDIA_DIR", BASE_DIR / "media"))
STATIC_DIR = BASE_DIR / "static"
DB_PATH = Path(os.environ.get("CLIPFORGE_DB", DATA_DIR / "clipforge.sqlite3"))
PORT = int(os.environ.get("PORT", "4180"))
HOST = os.environ.get("HOST", "0.0.0.0")
APP_NAME = os.environ.get("APP_NAME", "ClipForge AI")
APP_NAME_AR = os.environ.get("APP_NAME_AR", "كليب فورج")
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@clipforge.local")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "ChangeMe123!")
SESSION_DAYS = int(os.environ.get("SESSION_DAYS", "14"))
FONT_AR_BOLD = os.environ.get("FONT_AR_BOLD", "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf")
FONT_AR = os.environ.get("FONT_AR", "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf")
FONT_EN_BOLD = os.environ.get("FONT_EN_BOLD", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
FONT_EN = os.environ.get("FONT_EN", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")

FORMATS = {
    "character_explainer": {"ar": "شرح بشخصية", "en": "Character Explainer", "base": 120, "desc": "شخصية مرسومة تشرح الفكرة بمشاهد واضحة"},
    "faceless_story": {"ar": "قصة سينمائية بدون وجه", "en": "Faceless Cinematic Story", "base": 100, "desc": "مشاهد بصرية وتعليق صوتي لقصص قصيرة"},
    "3d_animation": {"ar": "استوديو أنيميشن ثلاثي الأبعاد", "en": "3D Animation Studio", "base": 220, "desc": "مشاهد مجسمة بأسلوب ثلاثي الأبعاد مبسط"},
    "talking_objects": {"ar": "أشياء تتكلم", "en": "Talking Objects", "base": 140, "desc": "عناصر يومية تتكلم وتشرح أو تمثل مشهدًا"},
    "fruit_stories": {"ar": "قصص فواكه", "en": "Fruit AI Stories", "base": 140, "desc": "شخصيات فواكه لطيفة لقصص سريعة"},
}
CATEGORIES = {
    "viral": {"ar": "ترند / فيروسي", "en": "Viral"},
    "true_crime": {"ar": "جريمة حقيقية", "en": "True Crime"},
    "science": {"ar": "علوم", "en": "Science"},
    "history": {"ar": "تاريخ", "en": "History"},
    "mystery": {"ar": "غموض", "en": "Mystery"},
    "nature": {"ar": "طبيعة", "en": "Nature"},
    "business": {"ar": "بيزنس", "en": "Business"},
    "education": {"ar": "تعليم", "en": "Education"},
}
PLATFORMS = ["youtube", "tiktok", "instagram", "facebook", "x"]
PLATFORM_LABELS = {"youtube": "YouTube", "tiktok": "TikTok", "instagram": "Instagram", "facebook": "Facebook", "x": "X"}

PLANS = [
    # slug, name, price_cents, credits, max_duration, max_accounts, automation, studio3d, platforms, features
    ("free", "Free", 0, 500, 60, 1, 0, 0, "youtube,tiktok", "تجربة محلية، فيديوهات قصيرة، تصدير MP4"),
    ("essential", "Essential", 1900, 5000, 60, 2, 0, 0, "youtube,tiktok", "5,000 كريديت، فيديو حتى دقيقة، حسابان"),
    ("pro", "Pro", 3900, 12000, 180, 5, 1, 0, "youtube,tiktok,instagram,facebook", "12,000 كريديت، حتى 3 دقائق، أتمتة أساسية"),
    ("advanced", "Advanced", 7900, 30000, 300, 10, 1, 1, "youtube,tiktok,instagram,facebook,x", "30,000 كريديت، حتى 5 دقائق، 3D Studio"),
    ("enterprise", "Enterprise", 14900, 75000, 600, 25, 1, 1, "youtube,tiktok,instagram,facebook,x", "75,000 كريديت، حتى 10 دقائق، فرق وأتمتة"),
    ("ultra", "Ultra", 29900, 165000, 1200, 50, 1, 1, "youtube,tiktok,instagram,facebook,x", "165,000 كريديت، حتى 20 دقيقة، أعلى حدود"),
]

_worker_stop = threading.Event()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or utcnow()).replace(microsecond=0).isoformat()


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def db() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 240_000)
    return f"pbkdf2_sha256$240000${salt}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _algo, rounds, salt, digest = stored.split("$", 3)
        calc = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(base64.b64encode(calc).decode(), digest)
    except Exception:
        return False


def init_db() -> None:
    conn = db()
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS plans(
            slug TEXT PRIMARY KEY, name TEXT NOT NULL, price_cents INTEGER NOT NULL,
            credits INTEGER NOT NULL, max_duration_sec INTEGER NOT NULL, max_accounts INTEGER NOT NULL,
            automation INTEGER NOT NULL, studio_3d INTEGER NOT NULL, platforms TEXT NOT NULL, features TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
            password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user', plan_slug TEXT NOT NULL DEFAULT 'free',
            credits INTEGER NOT NULL DEFAULT 0, is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions(
            token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            csrf TEXT NOT NULL, expires_at TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS subscriptions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            plan_slug TEXT NOT NULL, status TEXT NOT NULL, provider TEXT NOT NULL,
            current_period_end TEXT, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS credit_ledger(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            amount INTEGER NOT NULL, balance_after INTEGER NOT NULL, reason TEXT NOT NULL, ref TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS payments(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            plan_slug TEXT NOT NULL, amount_cents INTEGER NOT NULL, provider TEXT NOT NULL,
            status TEXT NOT NULL, external_id TEXT, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS projects(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT NOT NULL, topic TEXT NOT NULL, script TEXT NOT NULL DEFAULT '', language TEXT NOT NULL DEFAULT 'ar',
            format TEXT NOT NULL, category TEXT NOT NULL, target_duration_sec INTEGER NOT NULL DEFAULT 30,
            include_music INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'queued', progress INTEGER NOT NULL DEFAULT 0,
            credits_cost INTEGER NOT NULL DEFAULT 0, video_path TEXT, srt_path TEXT, script_path TEXT, thumbnail_path TEXT,
            caption TEXT NOT NULL DEFAULT '', hashtags TEXT NOT NULL DEFAULT '', error TEXT, provider_used TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, completed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS social_accounts(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            platform TEXT NOT NULL, handle TEXT NOT NULL, display_name TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'needs_oauth', token_hint TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS schedules(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL, topic TEXT NOT NULL, language TEXT NOT NULL DEFAULT 'ar', format TEXT NOT NULL,
            category TEXT NOT NULL, target_duration_sec INTEGER NOT NULL DEFAULT 30, frequency TEXT NOT NULL DEFAULT 'daily',
            time_local TEXT NOT NULL DEFAULT '09:00', account_id INTEGER REFERENCES social_accounts(id) ON DELETE SET NULL,
            enabled INTEGER NOT NULL DEFAULT 1, next_run_at TEXT, last_run_at TEXT, last_error TEXT, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS post_queue(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            account_id INTEGER REFERENCES social_accounts(id) ON DELETE SET NULL, platform TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'export_ready', scheduled_for TEXT, note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """
    )
    for plan in PLANS:
        cur.execute(
            "INSERT INTO plans(slug,name,price_cents,credits,max_duration_sec,max_accounts,automation,studio_3d,platforms,features) VALUES(?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(slug) DO UPDATE SET name=excluded.name, price_cents=excluded.price_cents, credits=excluded.credits, max_duration_sec=excluded.max_duration_sec, max_accounts=excluded.max_accounts, automation=excluded.automation, studio_3d=excluded.studio_3d, platforms=excluded.platforms, features=excluded.features",
            plan,
        )
    admin = cur.execute("SELECT id FROM users WHERE email=?", (ADMIN_EMAIL.lower(),)).fetchone()
    if not admin:
        cur.execute(
            "INSERT INTO users(email,name,password_hash,role,plan_slug,credits,is_active,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (ADMIN_EMAIL.lower(), "Admin", hash_password(ADMIN_PASSWORD), "admin", "ultra", 165000, 1, iso()),
        )
        admin_id = cur.lastrowid
        cur.execute("INSERT INTO credit_ledger(user_id,amount,balance_after,reason,ref,created_at) VALUES(?,?,?,?,?,?)", (admin_id, 165000, 165000, "seed_admin", "ultra", iso()))
        cur.execute("INSERT INTO subscriptions(user_id,plan_slug,status,provider,current_period_end,created_at) VALUES(?,?,?,?,?,?)", (admin_id, "ultra", "active", "seed", iso(utcnow() + timedelta(days=365)), iso()))
    conn.commit()
    conn.close()


def get_plan(slug: str) -> sqlite3.Row:
    conn = db()
    row = conn.execute("SELECT * FROM plans WHERE slug=?", (slug,)).fetchone()
    conn.close()
    return row


def list_plans() -> list[sqlite3.Row]:
    conn = db()
    rows = conn.execute("SELECT * FROM plans ORDER BY price_cents ASC").fetchall()
    conn.close()
    return rows


def add_credits(conn: sqlite3.Connection, user_id: int, amount: int, reason: str, ref: str | None = None) -> int:
    row = conn.execute("SELECT credits FROM users WHERE id=?", (user_id,)).fetchone()
    if not row:
        raise ValueError("user not found")
    balance = int(row["credits"]) + int(amount)
    if balance < 0:
        raise ValueError("insufficient credits")
    conn.execute("UPDATE users SET credits=? WHERE id=?", (balance, user_id))
    conn.execute("INSERT INTO credit_ledger(user_id,amount,balance_after,reason,ref,created_at) VALUES(?,?,?,?,?,?)", (user_id, int(amount), balance, reason, ref, iso()))
    return balance


def activate_plan(user_id: int, plan_slug: str, provider: str = "mock", external_id: str | None = None, amount_cents: int | None = None) -> None:
    plan = get_plan(plan_slug)
    if not plan:
        raise ValueError("unknown plan")
    amount = int(plan["price_cents"] if amount_cents is None else amount_cents)
    conn = db()
    try:
        conn.execute("UPDATE users SET plan_slug=? WHERE id=?", (plan_slug, user_id))
        conn.execute("UPDATE subscriptions SET status='cancelled' WHERE user_id=? AND status='active'", (user_id,))
        conn.execute("INSERT INTO subscriptions(user_id,plan_slug,status,provider,current_period_end,created_at) VALUES(?,?,?,?,?,?)", (user_id, plan_slug, "active", provider, iso(utcnow() + timedelta(days=30)), iso()))
        conn.execute("INSERT INTO payments(user_id,plan_slug,amount_cents,provider,status,external_id,created_at) VALUES(?,?,?,?,?,?,?)", (user_id, plan_slug, amount, provider, "paid", external_id, iso()))
        add_credits(conn, user_id, int(plan["credits"]), "plan_grant", plan_slug)
        conn.commit()
    finally:
        conn.close()


def job_cost(fmt: str, target_duration_sec: int, script: str = "") -> int:
    base = FORMATS.get(fmt, FORMATS["faceless_story"])["base"]
    return int(base + max(5, int(target_duration_sec)) * 2 + min(200, len(script) // 20))


def validate_job(user: sqlite3.Row, fmt: str, target_duration_sec: int) -> tuple[bool, str]:
    plan = get_plan(user["plan_slug"])
    if not plan:
        return False, "خطة غير معروفة"
    if fmt not in FORMATS:
        return False, "صيغة غير مدعومة"
    if int(target_duration_sec) > int(plan["max_duration_sec"]):
        return False, f"خطتك الحالية تسمح حتى {plan['max_duration_sec']} ثانية. رقّي الخطة لرفع الحد."
    if fmt == "3d_animation" and not int(plan["studio_3d"]):
        return False, "استوديو الأنيميشن ثلاثي الأبعاد متاح من خطة Advanced فأعلى."
    return True, ""


def create_project(user: sqlite3.Row, data: dict) -> int:
    title = (data.get("title") or data.get("topic") or "فيديو جديد").strip()[:160]
    topic = (data.get("topic") or title).strip()[:500]
    script_in = (data.get("script") or "").strip()
    language = data.get("language") if data.get("language") in ("ar", "en") else "ar"
    fmt = data.get("format") if data.get("format") in FORMATS else "faceless_story"
    category = data.get("category") if data.get("category") in CATEGORIES else "viral"
    target = int(data.get("target_duration_sec") or 30)
    include_music = 1 if str(data.get("include_music", "1")) in ("1", "on", "true") else 0
    ok, msg = validate_job(user, fmt, target)
    if not ok:
        raise ValueError(msg)
    script = script_in or generate_script(topic, language, fmt, category)
    cost = job_cost(fmt, target, script)
    conn = db()
    try:
        fresh = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        if int(fresh["credits"]) < cost:
            raise ValueError(f"الكريديت غير كافٍ. تحتاج {cost} ولديك {fresh['credits']}.")
        cur = conn.execute(
            "INSERT INTO projects(user_id,title,topic,script,language,format,category,target_duration_sec,include_music,status,progress,credits_cost,caption,hashtags,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (user["id"], title, topic, script, language, fmt, category, target, include_music, "queued", 0, cost, default_caption(title, language), default_hashtags(category, language), iso(), iso()),
        )
        project_id = int(cur.lastrowid)
        add_credits(conn, int(user["id"]), -cost, "video_job", str(project_id))
        conn.commit()
        return project_id
    finally:
        conn.close()


def default_caption(title: str, language: str) -> str:
    if language == "en":
        return f"{title}\nWatch till the end and tell me what surprised you most."
    return f"{title}\nشاهد للنهاية وقولّي أكثر جزء فاجأك."


def default_hashtags(category: str, language: str) -> str:
    base = ["#Shorts", "#AI", "#Video"]
    extra = {"true_crime": "#TrueCrime", "science": "#Science", "history": "#History", "mystery": "#Mystery", "nature": "#Nature"}.get(category, "#Viral")
    return " ".join(base + [extra])


def generate_script(topic: str, language: str = "ar", fmt: str = "faceless_story", category: str = "viral") -> str:
    gemini = gemini_script(topic, language, fmt, category)
    if gemini:
        return gemini
    topic = topic.strip() or ("حقيقة مدهشة" if language == "ar" else "a surprising fact")
    if language == "en":
        hooks = {
            "true_crime": f"One small detail changed everything in the case of {topic}.",
            "science": f"Here is the part most people miss about {topic}.",
            "history": f"History remembers {topic}, but not for the reason you think.",
            "mystery": f"Nobody could explain {topic} at first, and the clue was hiding in plain sight.",
            "nature": f"Nature has a strange trick behind {topic}.",
        }
        hook = hooks.get(category, f"Stop scrolling: {topic} is more interesting than it looks.")
        return " ".join([
            hook,
            f"At first, {topic} sounds simple, but the sequence matters: a trigger, a reaction, and a result people did not expect.",
            "The key point is not the loudest moment; it is the small decision or mechanism that changed the outcome.",
            "When you look at the evidence in order, the pattern becomes clear and the ending makes sense.",
            "Follow for the next story, and comment which part surprised you most.",
        ])
    hooks = {
        "true_crime": f"تفصيلة صغيرة غيّرت كل حاجة في قصة {topic}.",
        "science": f"دي الجزئية اللي ناس كتير بتفوتها عن {topic}.",
        "history": f"التاريخ فاكر {topic}، بس مش للسبب اللي تتوقعه.",
        "mystery": f"في الأول محدش عرف يفسر {topic}، والدليل كان قدام الكل.",
        "nature": f"الطبيعة عندها حيلة غريبة ورا {topic}.",
        "business": f"القرار الصغير ده ممكن يغيّر نتيجة {topic} بالكامل.",
        "education": f"لو فهمت {topic} بالطريقة دي، هتثبت في دماغك بسرعة.",
    }
    hook = hooks.get(category, f"استنى ثانية: {topic} أغرب مما يبان.")
    return " ".join([
        hook,
        f"في البداية الموضوع يبان بسيط، لكن التسلسل مهم: بداية، رد فعل، ونتيجة محدش توقعها.",
        "النقطة الأهم مش أعلى لحظة صوتًا، النقطة هي القرار أو السبب الصغير اللي غيّر النهاية.",
        "لما ترتب الأدلة أو الخطوات صح، الصورة توضح والنهاية تبقى منطقية.",
        "تابعني للقصة الجاية، واكتب في التعليقات أكثر جزء فاجأك.",
    ])


def gemini_script(topic: str, language: str, fmt: str, category: str) -> str | None:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key or requests is None:
        return None
    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
    lang_name = "Egyptian Arabic" if language == "ar" else "English"
    prompt = f"Write a concise vertical short-video script in {lang_name}. Topic: {topic}. Format: {fmt}. Category: {category}. 5 short spoken sentences, hook first, no markdown."
    try:
        resp = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=25,
        )
        resp.raise_for_status()
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
        return text[:5000] if text else None
    except Exception:
        return None


def split_scenes(script: str, max_scenes: int = 8) -> list[str]:
    text = re.sub(r"\s+", " ", script.strip())
    if not text:
        return ["ابدأ الآن"]
    parts = re.split(r"(?<=[.!؟?。])\s+", text)
    parts = [p.strip() for p in parts if p.strip()]
    if len(parts) <= max_scenes:
        return parts or [text]
    # Group extra sentences while preserving order.
    grouped: list[str] = []
    per = math.ceil(len(parts) / max_scenes)
    for i in range(0, len(parts), per):
        grouped.append(" ".join(parts[i:i + per]))
    return grouped[:max_scenes]


def font_for(language: str, size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    candidates = []
    if language == "ar":
        candidates = [FONT_AR_BOLD if bold else FONT_AR, FONT_AR, FONT_EN_BOLD, FONT_EN]
    else:
        candidates = [FONT_EN_BOLD if bold else FONT_EN, FONT_EN, FONT_AR_BOLD]
    for path in candidates:
        if path and Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int, language: str) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = ""
    kwargs = {"direction": "rtl", "language": "ar"} if language == "ar" else {}
    for word in words:
        trial = f"{current} {word}".strip()
        try:
            width = draw.textlength(trial, font=font, **kwargs)
        except TypeError:
            width = draw.textlength(trial, font=font)
        if width <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines[:6]


def draw_centered(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, y: int, max_width: int, language: str, fill=(255, 255, 255), line_gap: int = 12) -> int:
    lines = wrap_text(draw, text, font, max_width, language)
    kwargs = {"direction": "rtl", "language": "ar"} if language == "ar" else {}
    for line in lines:
        try:
            draw.text((540, y), line, font=font, fill=fill, anchor="ma", **kwargs)
        except TypeError:
            draw.text((540, y), line, font=font, fill=fill, anchor="ma")
        y += int(font.size * 1.25) + line_gap
    return y


def palette_for(category: str, fmt: str) -> tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]:
    palettes = {
        "true_crime": ((18, 20, 38), (94, 24, 46), (255, 190, 92)),
        "science": ((7, 31, 62), (0, 126, 167), (128, 255, 219)),
        "history": ((48, 32, 18), (139, 92, 42), (255, 214, 140)),
        "mystery": ((20, 12, 48), (91, 45, 145), (196, 181, 253)),
        "nature": ((8, 47, 35), (22, 132, 84), (190, 242, 100)),
        "business": ((15, 23, 42), (37, 99, 235), (125, 211, 252)),
        "education": ((31, 41, 55), (124, 58, 237), (253, 224, 71)),
        "viral": ((24, 24, 45), (219, 39, 119), (251, 191, 36)),
    }
    if fmt == "fruit_stories":
        return (255, 247, 237), (249, 115, 22), (22, 163, 74)
    return palettes.get(category, palettes["viral"])


def make_gradient(w: int, h: int, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    small = Image.new("RGB", (1, h))
    px = small.load()
    for y in range(h):
        t = y / max(1, h - 1)
        px[0, y] = tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3))
    return small.resize((w, h))


def draw_motif(draw: ImageDraw.ImageDraw, fmt: str, accent: tuple[int, int, int], scene_idx: int) -> None:
    cx, cy = 540, 760
    if fmt == "character_explainer":
        draw.ellipse([cx - 150, cy - 250, cx + 150, cy + 50], fill=(255, 224, 178), outline=(255, 255, 255), width=8)
        draw.ellipse([cx - 70, cy - 150, cx - 25, cy - 105], fill=(30, 30, 40))
        draw.ellipse([cx + 25, cy - 150, cx + 70, cy - 105], fill=(30, 30, 40))
        draw.arc([cx - 70, cy - 90, cx + 70, cy + 5], start=15, end=165, fill=(30, 30, 40), width=8)
        draw.rounded_rectangle([cx - 190, cy + 70, cx + 190, cy + 330], radius=55, fill=accent)
        draw.rounded_rectangle([cx + 170, cy - 230, cx + 430, cy - 90], radius=35, fill=(255, 255, 255))
        for i in range(3):
            draw.line([cx + 205, cy - 185 + i * 38, cx + 390, cy - 185 + i * 38], fill=(70, 70, 90), width=10)
    elif fmt == "3d_animation":
        for i, off in enumerate([-170, 0, 170]):
            x, y = cx + off, cy - (i % 2) * 70
            draw.polygon([(x, y - 150), (x + 150, y - 70), (x, y + 10), (x - 150, y - 70)], fill=tuple(min(255, c + 35) for c in accent))
            draw.polygon([(x - 150, y - 70), (x, y + 10), (x, y + 190), (x - 150, y + 110)], fill=tuple(max(0, c - 35) for c in accent))
            draw.polygon([(x + 150, y - 70), (x, y + 10), (x, y + 190), (x + 150, y + 110)], fill=accent)
    elif fmt == "talking_objects":
        draw.rounded_rectangle([cx - 210, cy - 210, cx + 210, cy + 210], radius=70, fill=(255, 255, 255), outline=accent, width=14)
        draw.ellipse([cx - 100, cy - 80, cx - 45, cy - 25], fill=(25, 25, 35))
        draw.ellipse([cx + 45, cy - 80, cx + 100, cy - 25], fill=(25, 25, 35))
        draw.arc([cx - 90, cy + 10, cx + 90, cy + 130], start=10, end=170, fill=(25, 25, 35), width=10)
        draw.line([cx, cy - 210, cx, cy - 300], fill=accent, width=14)
        draw.ellipse([cx - 28, cy - 340, cx + 28, cy - 284], fill=accent)
    elif fmt == "fruit_stories":
        draw.ellipse([cx - 210, cy - 160, cx + 210, cy + 260], fill=(249, 115, 22), outline=(255, 255, 255), width=10)
        draw.ellipse([cx - 130, cy - 40, cx - 70, cy + 20], fill=(30, 30, 30))
        draw.ellipse([cx + 70, cy - 40, cx + 130, cy + 20], fill=(30, 30, 30))
        draw.arc([cx - 95, cy + 45, cx + 95, cy + 165], start=10, end=170, fill=(30, 30, 30), width=10)
        draw.polygon([(cx, cy - 160), (cx + 120, cy - 270), (cx + 30, cy - 120)], fill=(22, 163, 74))
    else:
        draw.ellipse([cx + 190, cy - 330, cx + 330, cy - 190], fill=(255, 244, 190))
        draw.polygon([(0, cy + 260), (260, cy - 40), (520, cy + 260)], fill=(10, 15, 30))
        draw.polygon([(360, cy + 260), (660, cy - 120), (1080, cy + 260)], fill=(18, 24, 44))
        for i in range(18):
            x = (i * 137 + scene_idx * 53) % 1080
            y = 360 + ((i * 89) % 360)
            draw.ellipse([x, y, x + 8, y + 8], fill=(255, 255, 255))


def fetch_optional_stock_image(query: str, out_path: Path) -> bool:
    provider = os.environ.get("IMAGE_PROVIDER", "local").lower()
    if requests is None or provider == "local":
        return False
    try:
        if provider == "pexels" and os.environ.get("PEXELS_API_KEY"):
            resp = requests.get("https://api.pexels.com/v1/search", headers={"Authorization": os.environ["PEXELS_API_KEY"]}, params={"query": query, "orientation": "portrait", "per_page": 1}, timeout=20)
            resp.raise_for_status()
            photos = resp.json().get("photos") or []
            if not photos:
                return False
            img = requests.get(photos[0]["src"]["large2x"], timeout=25)
            img.raise_for_status()
            out_path.write_bytes(img.content)
            return True
        if provider == "pixabay" and os.environ.get("PIXABAY_API_KEY"):
            resp = requests.get("https://pixabay.com/api/", params={"key": os.environ["PIXABAY_API_KEY"], "q": query, "orientation": "vertical", "per_page": 3, "safesearch": "true"}, timeout=20)
            resp.raise_for_status()
            hits = resp.json().get("hits") or []
            if not hits:
                return False
            img = requests.get(hits[0].get("largeImageURL") or hits[0]["webformatURL"], timeout=25)
            img.raise_for_status()
            out_path.write_bytes(img.content)
            return True
        if provider == "pollinations" and os.environ.get("POLLINATIONS_API_KEY"):
            prompt = urllib.parse.quote(f"vertical cinematic illustration, no text, {query}")
            resp = requests.get(f"https://gen.pollinations.ai/image/{prompt}", headers={"Authorization": f"Bearer {os.environ['POLLINATIONS_API_KEY']}"}, params={"model": os.environ.get("POLLINATIONS_IMAGE_MODEL", "flux"), "width": 1080, "height": 1920}, timeout=60)
            resp.raise_for_status()
            if resp.headers.get("content-type", "").startswith("image"):
                out_path.write_bytes(resp.content)
                return True
    except Exception:
        return False
    return False


def make_scene_image(project: sqlite3.Row, scene_text: str, idx: int, total: int, out_path: Path) -> None:
    language = project["language"]
    fmt = project["format"]
    category = project["category"]
    top, bottom, accent = palette_for(category, fmt)
    stock_path = out_path.with_suffix(".stock.jpg")
    img = None
    if fetch_optional_stock_image(f"{project['topic']} {CATEGORIES[category]['en']}", stock_path):
        try:
            img = Image.open(stock_path).convert("RGB")
            img = img.resize((1080, int(img.height * 1080 / img.width)))
            if img.height < 1920:
                img = img.resize((int(img.width * 1920 / img.height), 1920))
            left = max(0, (img.width - 1080) // 2)
            top_crop = max(0, (img.height - 1920) // 2)
            img = img.crop((left, top_crop, left + 1080, top_crop + 1920))
            overlay = Image.new("RGBA", (1080, 1920), (0, 0, 0, 85))
            img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
        except Exception:
            img = None
    if img is None:
        img = make_gradient(1080, 1920, top, bottom)
    draw = ImageDraw.Draw(img, "RGBA")
    for i in range(10):
        x = (i * 173 + idx * 61) % 1080
        y = (i * 211 + idx * 97) % 1920
        r = 45 + (i % 4) * 28
        draw.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, 18))
    draw_motif(draw, fmt, accent, idx)
    badge_font = font_for(language, 42, True)
    title_font = font_for(language, 66, True)
    cap_font = font_for(language, 58, True)
    badge = FORMATS[fmt]['ar' if language=='ar' else 'en']
    draw.rounded_rectangle([70, 70, 1010, 165], radius=45, fill=(0, 0, 0, 120))
    draw_centered(draw, badge, badge_font, 92, 880, language, fill=(255, 255, 255), line_gap=4)
    draw.text((105, 92), f"{idx+1}/{total}", font=font_for("en", 42, True), fill=(255, 255, 255))
    draw_centered(draw, project["title"], title_font, 210, 900, language, fill=(255, 255, 255), line_gap=8)
    draw.rounded_rectangle([55, 1390, 1025, 1785], radius=42, fill=(0, 0, 0, 205), outline=accent + (255,), width=5)
    draw_centered(draw, scene_text, cap_font, 1435, 880, language, fill=(255, 255, 255), line_gap=10)
    draw_centered(draw, APP_NAME, font_for("en", 34, True), 1815, 800, "en", fill=(255, 255, 255), line_gap=2)
    img.save(out_path, quality=92)


def run_cmd(args: list[str], timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout, check=True)


def probe_duration(path: Path) -> float:
    out = run_cmd(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)], timeout=30)
    return float(out.stdout.strip())


def tts_to_file(text: str, language: str, out_path: Path) -> str:
    voice = "ar-EG-SalmaNeural" if language == "ar" else "en-US-AriaNeural"
    if os.environ.get("TTS_VOICE_AR") and language == "ar":
        voice = os.environ["TTS_VOICE_AR"]
    if os.environ.get("TTS_VOICE_EN") and language == "en":
        voice = os.environ["TTS_VOICE_EN"]
    # Preferred: edge-tts Python module / CLI (free network TTS; no paid key).
    try:
        import edge_tts  # type: ignore

        async def _save() -> None:
            communicate = edge_tts.Communicate(text, voice)
            await communicate.save(str(out_path))

        asyncio.run(_save())
        if out_path.exists() and out_path.stat().st_size > 1000:
            return "edge-tts"
    except Exception:
        pass
    edge_cli = shutil.which("edge-tts")
    if edge_cli:
        try:
            run_cmd([edge_cli, "--voice", voice, "--text", text, "--write-media", str(out_path)], timeout=90)
            if out_path.exists() and out_path.stat().st_size > 1000:
                return "edge-tts-cli"
        except Exception:
            pass
    # Free network fallback that works in restricted/proxied environments.
    try:
        from gtts import gTTS  # type: ignore

        gTTS(text, lang="ar" if language == "ar" else "en").save(str(out_path))
        if out_path.exists() and out_path.stat().st_size > 1000:
            return "gtts"
    except Exception:
        pass
    # Local fallback: espeak/espeak-ng if present.
    for exe in ("espeak-ng", "espeak"):
        path = shutil.which(exe)
        if path:
            try:
                wav = out_path.with_suffix(".wav")
                run_cmd([path, "-v", "ar" if language == "ar" else "en", "-w", str(wav), text], timeout=60)
                run_cmd(["ffmpeg", "-y", "-v", "error", "-i", str(wav), "-codec:a", "libmp3lame", str(out_path)], timeout=60)
                return exe
            except Exception:
                pass
    # Last-resort silent narration track so rendering still completes; captions carry the script.
    words = max(4, len(text.split()))
    duration = max(2.5, min(18.0, words / 2.1))
    run_cmd(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000", "-t", f"{duration:.2f}", "-codec:a", "libmp3lame", str(out_path)], timeout=60)
    return "silent-fallback"


def srt_time(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def render_project(project_id: int) -> None:
    conn = db()
    project = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    if not project:
        conn.close()
        return
    conn.execute("UPDATE projects SET status='rendering', progress=5, updated_at=? WHERE id=?", (iso(), project_id))
    conn.commit()
    conn.close()
    pdir = MEDIA_DIR / f"project_{project_id}"
    pdir.mkdir(parents=True, exist_ok=True)
    try:
        script = project["script"].strip() or generate_script(project["topic"], project["language"], project["format"], project["category"])
        scenes = split_scenes(script)
        script_path = pdir / "script.txt"
        script_path.write_text(script, encoding="utf-8")
        video_segments: list[Path] = []
        audio_segments: list[Path] = []
        timings: list[tuple[float, float, str]] = []
        cursor = 0.0
        providers: list[str] = []
        for idx, scene in enumerate(scenes):
            img_path = pdir / f"scene_{idx:02d}.jpg"
            make_scene_image(project, scene, idx, len(scenes), img_path)
            audio_path = pdir / f"scene_{idx:02d}.mp3"
            provider = tts_to_file(scene, project["language"], audio_path)
            providers.append(provider)
            audio_dur = probe_duration(audio_path)
            scene_dur = max(2.6, audio_dur + 0.35)
            vseg = pdir / f"segment_{idx:02d}.mp4"
            run_cmd(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(img_path), "-t", f"{scene_dur:.3f}", "-vf", "scale=1080:1920,fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", str(vseg)], timeout=180)
            aseg = pdir / f"audio_{idx:02d}.wav"
            run_cmd(["ffmpeg", "-y", "-v", "error", "-i", str(audio_path), "-af", f"apad=whole_dur={scene_dur:.3f},atrim=0:{scene_dur:.3f}", "-ar", "48000", "-ac", "2", str(aseg)], timeout=120)
            video_segments.append(vseg)
            audio_segments.append(aseg)
            timings.append((cursor, cursor + scene_dur, scene))
            cursor += scene_dur
            conn = db()
            conn.execute("UPDATE projects SET progress=?, updated_at=? WHERE id=?", (10 + int(70 * (idx + 1) / len(scenes)), iso(), project_id))
            conn.commit(); conn.close()
        vlist = pdir / "video_concat.txt"
        alist = pdir / "audio_concat.txt"
        vlist.write_text("".join(f"file '{p.as_posix()}'\n" for p in video_segments), encoding="utf-8")
        alist.write_text("".join(f"file '{p.as_posix()}'\n" for p in audio_segments), encoding="utf-8")
        silent_video = pdir / "video_only.mp4"
        narration = pdir / "narration.wav"
        run_cmd(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vlist), "-c", "copy", str(silent_video)], timeout=180)
        run_cmd(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(alist), "-c:a", "pcm_s16le", str(narration)], timeout=180)
        final = pdir / "final.mp4"
        total = probe_duration(narration)
        if int(project["include_music"]):
            run_cmd([
                "ffmpeg", "-y", "-v", "error", "-i", str(silent_video), "-i", str(narration),
                "-f", "lavfi", "-i", f"sine=frequency=196:duration={total:.3f}:sample_rate=48000",
                "-filter_complex", "[1:a]volume=1.0[voice];[2:a]volume=0.025[music];[voice][music]amix=inputs=2:duration=first:dropout_transition=0[aout]",
                "-map", "0:v", "-map", "[aout]", "-c:v", "copy", "-c:a", "aac", "-shortest", str(final)
            ], timeout=240)
        else:
            run_cmd(["ffmpeg", "-y", "-v", "error", "-i", str(silent_video), "-i", str(narration), "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-shortest", str(final)], timeout=240)
        srt_path = pdir / "captions.srt"
        with srt_path.open("w", encoding="utf-8") as fh:
            for i, (start, end, text) in enumerate(timings, 1):
                fh.write(f"{i}\n{srt_time(start)} --> {srt_time(end)}\n{text}\n\n")
        # Verify with ffprobe before marking complete.
        probe = run_cmd(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height", "-show_entries", "format=duration", "-of", "json", str(final)], timeout=30)
        info = json.loads(probe.stdout)
        streams = info.get("streams", [])
        if not any(s.get("codec_type") == "video" and int(s.get("width", 0)) == 1080 and int(s.get("height", 0)) == 1920 for s in streams):
            raise RuntimeError("final MP4 is not 1080x1920")
        if not any(s.get("codec_type") == "audio" for s in streams):
            raise RuntimeError("final MP4 has no audio stream")
        thumb = pdir / "thumbnail.jpg"
        shutil.copyfile(pdir / "scene_00.jpg", thumb)
        conn = db()
        conn.execute(
            "UPDATE projects SET status='completed', progress=100, video_path=?, srt_path=?, script_path=?, thumbnail_path=?, provider_used=?, error=NULL, completed_at=?, updated_at=? WHERE id=?",
            (str(final), str(srt_path), str(script_path), str(thumb), ",".join(sorted(set(providers))), iso(), iso(), project_id),
        )
        conn.commit(); conn.close()
    except Exception as exc:
        conn = db()
        project = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if project and project["status"] != "completed":
            # Refund once on render failure.
            already = conn.execute("SELECT id FROM credit_ledger WHERE user_id=? AND reason='render_refund' AND ref=?", (project["user_id"], str(project_id))).fetchone()
            if not already:
                try:
                    add_credits(conn, int(project["user_id"]), int(project["credits_cost"]), "render_refund", str(project_id))
                except Exception:
                    pass
        conn.execute("UPDATE projects SET status='failed', progress=100, error=?, updated_at=? WHERE id=?", (str(exc)[:1000], iso(), project_id))
        conn.commit(); conn.close()


def process_due_schedules() -> None:
    conn = db()
    rows = conn.execute("SELECT * FROM schedules WHERE enabled=1 AND next_run_at IS NOT NULL AND next_run_at<=?", (iso(),)).fetchall()
    conn.close()
    for row in rows:
        conn = db()
        user = conn.execute("SELECT * FROM users WHERE id=?", (row["user_id"],)).fetchone()
        conn.close()
        if not user:
            continue
        try:
            project_id = create_project(user, {
                "title": row["name"], "topic": row["topic"], "language": row["language"], "format": row["format"],
                "category": row["category"], "target_duration_sec": row["target_duration_sec"], "include_music": "1",
            })
            if row["account_id"]:
                enqueue_post(int(user["id"]), project_id, int(row["account_id"]))
            delta = timedelta(days=7 if row["frequency"] == "weekly" else 1)
            conn = db(); conn.execute("UPDATE schedules SET last_run_at=?, next_run_at=?, last_error=NULL WHERE id=?", (iso(), iso(utcnow() + delta), row["id"])); conn.commit(); conn.close()
        except Exception as exc:
            conn = db(); conn.execute("UPDATE schedules SET last_error=?, next_run_at=? WHERE id=?", (str(exc)[:500], iso(utcnow() + timedelta(hours=6)), row["id"])); conn.commit(); conn.close()


def worker_loop() -> None:
    last_schedule_check = 0.0
    while not _worker_stop.is_set():
        try:
            conn = db()
            row = conn.execute("SELECT id FROM projects WHERE status='queued' ORDER BY created_at ASC LIMIT 1").fetchone()
            conn.close()
            if row:
                render_project(int(row["id"]))
            if time.time() - last_schedule_check > 30:
                process_due_schedules()
                last_schedule_check = time.time()
        except Exception:
            pass
        time.sleep(2)


def enqueue_post(user_id: int, project_id: int, account_id: int) -> int:
    conn = db()
    account = conn.execute("SELECT * FROM social_accounts WHERE id=? AND user_id=?", (account_id, user_id)).fetchone()
    project = conn.execute("SELECT * FROM projects WHERE id=? AND user_id=?", (project_id, user_id)).fetchone()
    if not account or not project:
        conn.close(); raise ValueError("الحساب أو المشروع غير موجود")
    if project["status"] != "completed":
        conn.close(); raise ValueError("المشروع لم يكتمل بعد")
    plan = get_plan(conn.execute("SELECT plan_slug FROM users WHERE id=?", (user_id,)).fetchone()["plan_slug"])
    allowed = (plan["platforms"] or "").split(",") if plan else []
    if account["platform"] not in allowed:
        conn.close(); raise ValueError("هذه المنصة غير متاحة في خطتك الحالية")
    missing = social_missing_requirements(account["platform"], account)
    status = "export_ready" if missing else "queued_for_adapter"
    note = missing or "OAuth token present; adapter will be enabled only with platform app credentials and approvals."
    cur = conn.execute("INSERT INTO post_queue(user_id,project_id,account_id,platform,status,note,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)", (user_id, project_id, account_id, account["platform"], status, note, iso(), iso()))
    qid = int(cur.lastrowid)
    conn.commit(); conn.close()
    return qid


def social_missing_requirements(platform: str, account: sqlite3.Row | None = None) -> str:
    env_map = {
        "youtube": ["GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"],
        "tiktok": ["TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET"],
        "instagram": ["META_APP_ID", "META_APP_SECRET"],
        "facebook": ["META_APP_ID", "META_APP_SECRET"],
        "x": ["X_CLIENT_ID", "X_CLIENT_SECRET"],
    }
    missing_env = [name for name in env_map.get(platform, []) if not os.environ.get(name)]
    token_missing = not account or not (account["token_hint"] or "").strip()
    needs = []
    if missing_env:
        needs.append("app credentials: " + ", ".join(missing_env))
    if token_missing:
        needs.append("user OAuth token")
    if platform == "tiktok":
        needs.append("TikTok Content Posting API scope approval + audit for public posts")
    if platform == "youtube":
        needs.append("YouTube Data API enabled + OAuth upload scope + quota/audit if needed")
    if platform in ("instagram", "facebook"):
        needs.append("Meta app review + Page/IG professional account permissions")
    if platform == "x":
        needs.append("X developer app + media upload permissions")
    return "Export-ready only. Needed for real posting: " + "; ".join(needs) if needs else ""


def provider_health() -> list[dict]:
    def env_ok(*names: str) -> bool:
        return all(os.environ.get(n) for n in names)
    try:
        import edge_tts  # noqa
        edge_ok = True
    except Exception:
        edge_ok = bool(shutil.which("edge-tts"))
    return [
        {"name": "Local renderer", "status": "ready" if shutil.which("ffmpeg") and shutil.which("ffprobe") else "missing", "detail": "ffmpeg + ffprobe + Pillow"},
        {"name": "edge-tts / gTTS", "status": "ready" if edge_ok else "fallback", "detail": "edge-tts preferred; gTTS free fallback; silent/espeak last resort"},
        {"name": "Gemini script adapter", "status": "configured" if env_ok("GEMINI_API_KEY") else "optional missing", "detail": "GEMINI_API_KEY"},
        {"name": "Pexels stock", "status": "configured" if env_ok("PEXELS_API_KEY") else "optional missing", "detail": "PEXELS_API_KEY"},
        {"name": "Pixabay stock", "status": "configured" if env_ok("PIXABAY_API_KEY") else "optional missing", "detail": "PIXABAY_API_KEY"},
        {"name": "Pollinations image", "status": "configured" if env_ok("POLLINATIONS_API_KEY") else "optional missing", "detail": "POLLINATIONS_API_KEY; verify current terms before production"},
        {"name": "Stripe", "status": "configured" if env_ok("STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET") else "mock/local", "detail": "STRIPE_SECRET_KEY + price IDs + webhook secret"},
        {"name": "Social posting", "status": "export-ready", "detail": "OAuth apps/tokens/approvals required per platform"},
    ]


def stripe_checkout_url(user: sqlite3.Row, plan: sqlite3.Row) -> str | None:
    secret = os.environ.get("STRIPE_SECRET_KEY", "")
    price_id = os.environ.get(f"STRIPE_PRICE_{plan['slug'].upper()}", "")
    if not secret or not price_id or requests is None:
        return None
    base = os.environ.get("APP_BASE_URL", f"http://localhost:{PORT}").rstrip("/")
    resp = requests.post(
        "https://api.stripe.com/v1/checkout/sessions",
        auth=(secret, ""),
        data={
            "mode": "subscription",
            "line_items[0][price]": price_id,
            "line_items[0][quantity]": "1",
            "success_url": f"{base}/billing?msg=stripe_success",
            "cancel_url": f"{base}/billing?msg=stripe_cancelled",
            "client_reference_id": str(user["id"]),
            "metadata[user_id]": str(user["id"]),
            "metadata[plan_slug]": plan["slug"],
            "subscription_data[metadata][user_id]": str(user["id"]),
            "subscription_data[metadata][plan_slug]": plan["slug"],
        },
        timeout=25,
    )
    resp.raise_for_status()
    return resp.json().get("url")


def verify_stripe_signature(payload: bytes, signature_header: str) -> bool:
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
    if not secret or not signature_header:
        return False
    parts = dict(p.split("=", 1) for p in signature_header.split(",") if "=" in p)
    timestamp = parts.get("t", "")
    signature = parts.get("v1", "")
    signed = f"{timestamp}.".encode() + payload
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def money(cents: int) -> str:
    return f"${cents/100:,.2f}"


def layout(title: str, body: str, user: sqlite3.Row | None = None, csrf: str = "") -> str:
    nav_user = ""
    if user:
        admin_link = '<a href="/admin">الأدمن</a>' if user["role"] == "admin" else ""
        nav_user = f"""
        <nav class="nav">
          <a href="/dashboard">لوحة التحكم</a><a href="/studio">الاستوديو</a><a href="/library">المكتبة</a>
          <a href="/automation">الأتمتة</a><a href="/billing">الاشتراك</a><a href="/providers">المزودون</a>{admin_link}
          <span class="credits">{esc(user['credits'])} كريديت</span>
          <form method="post" action="/logout" class="inline"><input type="hidden" name="csrf" value="{esc(csrf)}"><button class="ghost">خروج</button></form>
        </nav>"""
    else:
        nav_user = '<nav class="nav"><a href="/pricing">الأسعار</a><a href="/login">دخول</a><a class="btn small" href="/register">ابدأ مجانًا</a></nav>'
    return f"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)} | {esc(APP_NAME_AR)}</title><link rel="stylesheet" href="/static/styles.css"></head>
<body><header class="topbar"><a class="brand" href="/"><span class="logo">▶</span><span>{esc(APP_NAME_AR)} <small>{esc(APP_NAME)}</small></span></a>{nav_user}</header>
<main class="wrap">{body}</main><footer class="footer">تنفيذ أصلي محلي أولًا: فيديو MP4 حقيقي، ودفع/نشر خارجي فقط بعد ربط حساباتك واعتمادات المنصات.</footer>
<script src="/static/app.js"></script></body></html>"""


def flash(query: dict) -> str:
    msg = (query.get("msg") or [""])[0]
    err = (query.get("err") or [""])[0]
    out = ""
    if msg:
        out += f'<div class="alert success">{esc(msg)}</div>'
    if err:
        out += f'<div class="alert error">{esc(err)}</div>'
    return out


def plan_cards(user: sqlite3.Row | None, csrf: str = "") -> str:
    cards = []
    for plan in list_plans():
        current = user and user["plan_slug"] == plan["slug"]
        action = ""
        if user:
            action = f'''<form method="post" action="/billing/checkout"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="plan" value="{esc(plan['slug'])}"><button class="btn" {'disabled' if current else ''}>{'الخطة الحالية' if current else 'تفعيل / شراء'}</button></form>
            <form method="post" action="/billing/stripe"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="plan" value="{esc(plan['slug'])}"><button class="ghost">Stripe Checkout</button></form>'''
        else:
            action = '<a class="btn" href="/register">ابدأ</a>'
        cards.append(f"""
        <article class="card plan {'current' if current else ''}">
          <h3>{esc(plan['name'])}</h3><div class="price">{money(int(plan['price_cents']))}<small>/شهر</small></div>
          <p>{esc(plan['features'])}</p>
          <ul><li>{int(plan['credits']):,} كريديت شهريًا</li><li>حتى {int(plan['max_duration_sec'])//60 if int(plan['max_duration_sec'])>=60 else int(plan['max_duration_sec'])} {'دقيقة' if int(plan['max_duration_sec'])>=60 else 'ثانية'}</li>
          <li>{int(plan['max_accounts'])} حسابات اجتماعية</li><li>أتمتة: {'نعم' if plan['automation'] else 'لا'} • 3D: {'نعم' if plan['studio_3d'] else 'لا'}</li>
          <li>{esc(plan['platforms'])}</li></ul>{action}</article>""")
    return '<section class="grid plans">' + "".join(cards) + "</section>"


class Handler(BaseHTTPRequestHandler):
    server_version = "ClipForge/1.0"

    def log_message(self, fmt, *args):
        if os.environ.get("CLIPFORGE_DEBUG"):
            super().log_message(fmt, *args)

    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def form(self) -> dict:
        raw = self.read_body().decode("utf-8", "ignore")
        parsed = urllib.parse.parse_qs(raw, keep_blank_values=True)
        return {k: v[0] if v else "" for k, v in parsed.items()}

    def session_user(self) -> tuple[sqlite3.Row | None, sqlite3.Row | None]:
        cookie = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        token = cookie.get("clipforge_session")
        if not token:
            return None, None
        conn = db()
        sess = conn.execute("SELECT * FROM sessions WHERE token=? AND expires_at>?", (token.value, iso())).fetchone()
        if not sess:
            conn.close(); return None, None
        user = conn.execute("SELECT * FROM users WHERE id=? AND is_active=1", (sess["user_id"],)).fetchone()
        conn.close()
        return user, sess

    def require_user(self):
        user, sess = self.session_user()
        if not user:
            self.redirect("/login?err=" + urllib.parse.quote("سجل الدخول أولًا"))
            return None, None
        return user, sess

    def check_csrf(self, sess, form: dict) -> bool:
        return bool(sess and hmac.compare_digest(str(form.get("csrf", "")), str(sess["csrf"])))

    def send_bytes(self, data: bytes, content_type: str = "text/html; charset=utf-8", status: int = 200, headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_html(self, body: str, status: int = 200):
        self.send_bytes(body.encode("utf-8"), status=status)

    def send_json(self, obj, status: int = 200):
        self.send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status=status)

    def redirect(self, location: str, headers: dict | None = None):
        self.send_response(303)
        self.send_header("Location", location)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def set_session_cookie(self, token: str) -> str:
        secure = "; Secure" if os.environ.get("COOKIE_SECURE") == "1" else ""
        return f"clipforge_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_DAYS*86400}{secure}"

    def create_session(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        conn = db()
        conn.execute("INSERT INTO sessions(token,user_id,csrf,expires_at,created_at) VALUES(?,?,?,?,?)", (token, user_id, csrf, iso(utcnow() + timedelta(days=SESSION_DAYS)), iso()))
        conn.commit(); conn.close()
        return token

    def handle_request(self, method: str):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if path == "/health":
                return self.send_json({"ok": True, "app": APP_NAME, "time": iso(), "ffmpeg": bool(shutil.which("ffmpeg")), "ffprobe": bool(shutil.which("ffprobe"))})
            if path.startswith("/static/"):
                return self.serve_static(path)
            if path == "/webhooks/stripe" and method == "POST":
                return self.stripe_webhook()
            if path == "/" and method == "GET":
                user, sess = self.session_user()
                body = f"""
                <section class="hero"><div><span class="eyebrow">AI Shorts Studio</span><h1>اصنع فيديوهات قصيرة جاهزة للنشر من فكرة واحدة</h1>
                <p>سكريبت، مشاهد، تعليق صوتي، كابشن محروق، موسيقى خفيفة، وتصدير MP4 عمودي 1080×1920. يعمل محليًا بدون مفاتيح مدفوعة، مع مزودين اختياريين عند الحاجة.</p>
                <div class="actions"><a class="btn" href="/register">ابدأ مجانًا</a><a class="btn secondary" href="/pricing">شاهد الخطط</a></div>
                <div class="stats"><span>5 صيغ فيديو</span><span>عربي / English</span><span>Credits + Automation</span></div></div>
                <div class="phone"><div class="phone-screen"><b>HOOK</b><h2>تفصيلة صغيرة غيّرت كل حاجة</h2><p>مشهد • صوت • كابشن</p><div class="caption">شاهد للنهاية وقولّي أكثر جزء فاجأك</div></div></div></section>
                <section class="grid features">
                  <article class="card"><h3>استوديو إنشاء</h3><p>Character Explainer، قصص سينمائية، 3D، أشياء تتكلم، وقصص فواكه.</p></article>
                  <article class="card"><h3>مكتبة وتصدير</h3><p>حالة rendering، تحميل MP4 وSRT وسكريبت، تعديل وصف وإعادة توليد.</p></article>
                  <article class="card"><h3>أتمتة صادقة</h3><p>جدولة وحسابات وقائمة نشر؛ لا ندّعي نشرًا خارجيًا قبل OAuth واعتمادات المنصات.</p></article>
                </section><h2 class="section-title">الخطط</h2>{plan_cards(user, sess['csrf'] if sess else '')}"""
                return self.send_html(layout("الرئيسية", flash(query) + body, user, sess["csrf"] if sess else ""))
            if path == "/pricing" and method == "GET":
                user, sess = self.session_user()
                return self.send_html(layout("الأسعار", flash(query) + "<h1>خطط الاشتراك والكريديت</h1><p>الدفع المحلي التجريبي يفعّل الخطة فورًا للاختبار. Stripe يعمل عند إضافة المفاتيح وPrice IDs.</p>" + plan_cards(user, sess["csrf"] if sess else ""), user, sess["csrf"] if sess else ""))
            if path == "/register":
                if method == "GET":
                    body = f"""<section class="auth card"><h1>إنشاء حساب</h1>{flash(query)}<form method="post" action="/register">
                    <label>الاسم<input name="name" required></label><label>البريد الإلكتروني<input name="email" type="email" required></label>
                    <label>كلمة المرور<input name="password" type="password" minlength="8" required></label><button class="btn">إنشاء الحساب</button></form>
                    <p>لديك حساب؟ <a href="/login">سجل الدخول</a></p></section>"""
                    return self.send_html(layout("إنشاء حساب", body))
                form = self.form(); email = form.get("email", "").strip().lower(); name = form.get("name", "").strip(); password = form.get("password", "")
                if not email or "@" not in email or len(password) < 8 or not name:
                    return self.redirect("/register?err=" + urllib.parse.quote("أدخل اسمًا وبريدًا صحيحًا وكلمة مرور 8 أحرف على الأقل"))
                conn = db()
                try:
                    cur = conn.execute("INSERT INTO users(email,name,password_hash,role,plan_slug,credits,is_active,created_at) VALUES(?,?,?,?,?,?,?,?)", (email, name, hash_password(password), "user", "free", 500, 1, iso()))
                    uid = int(cur.lastrowid)
                    conn.execute("INSERT INTO credit_ledger(user_id,amount,balance_after,reason,ref,created_at) VALUES(?,?,?,?,?,?)", (uid, 500, 500, "signup_bonus", "free", iso()))
                    conn.execute("INSERT INTO subscriptions(user_id,plan_slug,status,provider,current_period_end,created_at) VALUES(?,?,?,?,?,?)", (uid, "free", "active", "local", iso(utcnow() + timedelta(days=30)), iso()))
                    conn.commit()
                except sqlite3.IntegrityError:
                    conn.close(); return self.redirect("/register?err=" + urllib.parse.quote("هذا البريد مسجل بالفعل"))
                conn.close(); token = self.create_session(uid)
                return self.redirect("/dashboard?msg=" + urllib.parse.quote("تم إنشاء الحساب وحصلت على 500 كريديت"), {"Set-Cookie": self.set_session_cookie(token)})
            if path == "/login":
                if method == "GET":
                    body = f"""<section class="auth card"><h1>تسجيل الدخول</h1>{flash(query)}<form method="post" action="/login">
                    <label>البريد الإلكتروني<input name="email" type="email" required></label><label>كلمة المرور<input name="password" type="password" required></label>
                    <button class="btn">دخول</button></form><p>حساب جديد؟ <a href="/register">أنشئ حسابًا</a></p></section>"""
                    return self.send_html(layout("تسجيل الدخول", body))
                form = self.form(); email = form.get("email", "").strip().lower(); password = form.get("password", "")
                conn = db(); user = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone(); conn.close()
                if not user or not int(user["is_active"]) or not verify_password(password, user["password_hash"]):
                    return self.redirect("/login?err=" + urllib.parse.quote("بيانات الدخول غير صحيحة"))
                token = self.create_session(int(user["id"]))
                return self.redirect("/dashboard", {"Set-Cookie": self.set_session_cookie(token)})
            if path == "/logout" and method == "POST":
                user, sess = self.session_user(); form = self.form()
                if sess and self.check_csrf(sess, form):
                    conn = db(); conn.execute("DELETE FROM sessions WHERE token=?", (sess["token"],)); conn.commit(); conn.close()
                return self.redirect("/", {"Set-Cookie": "clipforge_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"})

            # Authenticated area
            user, sess = self.require_user()
            if not user:
                return
            csrf = sess["csrf"]
            if method == "POST" and path not in ("/logout",):
                form = self.form()
                if not self.check_csrf(sess, form):
                    return self.send_html(layout("خطأ", '<div class="alert error">CSRF token غير صالح. حدّث الصفحة وحاول مجددًا.</div>', user, csrf), 400)
            else:
                form = {}

            if path == "/dashboard" and method == "GET":
                conn = db()
                counts = {
                    "projects": conn.execute("SELECT COUNT(*) c FROM projects WHERE user_id=?", (user["id"],)).fetchone()["c"],
                    "completed": conn.execute("SELECT COUNT(*) c FROM projects WHERE user_id=? AND status='completed'", (user["id"],)).fetchone()["c"],
                    "queued": conn.execute("SELECT COUNT(*) c FROM projects WHERE user_id=? AND status IN ('queued','rendering')", (user["id"],)).fetchone()["c"],
                    "posts": conn.execute("SELECT COUNT(*) c FROM post_queue WHERE user_id=?", (user["id"],)).fetchone()["c"],
                }
                recent = conn.execute("SELECT * FROM projects WHERE user_id=? ORDER BY created_at DESC LIMIT 6", (user["id"],)).fetchall(); conn.close()
                rows = "".join(f'<tr><td><a href="/project/{r["id"]}">{esc(r["title"])}</a></td><td>{esc(FORMATS[r["format"]]["ar"])}</td><td><span class="badge">{esc(r["status"])}</span></td><td>{esc(r["progress"])}%</td></tr>' for r in recent) or '<tr><td colspan="4">لا توجد مشاريع بعد</td></tr>'
                body = f"""{flash(query)}<h1>مرحبًا {esc(user['name'])}</h1><section class="grid stats-grid">
                <article class="card stat"><span>الكريديت</span><b>{int(user['credits']):,}</b><small>خطة {esc(user['plan_slug'])}</small></article>
                <article class="card stat"><span>مشاريع</span><b>{counts['projects']}</b><small>{counts['completed']} مكتمل</small></article>
                <article class="card stat"><span>قيد المعالجة</span><b>{counts['queued']}</b><small>قائمة rendering</small></article>
                <article class="card stat"><span>قائمة النشر</span><b>{counts['posts']}</b><small>export/post queue</small></article></section>
                <div class="actions"><a class="btn" href="/studio">إنشاء فيديو</a><a class="btn secondary" href="/billing">ترقية الخطة</a></div>
                <section class="card"><h2>أحدث المشاريع</h2><table><thead><tr><th>العنوان</th><th>الصيغة</th><th>الحالة</th><th>التقدم</th></tr></thead><tbody>{rows}</tbody></table></section>"""
                return self.send_html(layout("لوحة التحكم", body, user, csrf))

            if path == "/studio":
                if method == "GET":
                    plan = get_plan(user["plan_slug"])
                    fmt_opts = "".join(f'<option value="{k}">{esc(v["ar"])} — {esc(v["en"])}</option>' for k, v in FORMATS.items())
                    cat_opts = "".join(f'<option value="{k}">{esc(v["ar"])} — {esc(v["en"])}</option>' for k, v in CATEGORIES.items())
                    durations = [15, 30, 60, 180, 300, 600, 1200]
                    dur_opts = "".join(f'<option value="{d}" {"disabled" if d>int(plan["max_duration_sec"]) else ""}>{d} ثانية{" (يتطلب ترقية)" if d>int(plan["max_duration_sec"]) else ""}</option>' for d in durations)
                    body = f"""{flash(query)}<h1>استوديو الإنشاء</h1><p>خطتك: <b>{esc(plan['name'])}</b> • كريديت: <b>{int(user['credits']):,}</b> • أقصى مدة: {int(plan['max_duration_sec'])} ثانية</p>
                    <form class="card form-grid" method="post" action="/studio"><input type="hidden" name="csrf" value="{esc(csrf)}">
                    <label>عنوان الفيديو<input name="title" required placeholder="مثال: سر غريب في أعماق المحيط"></label>
                    <label>الفكرة / الموضوع<textarea name="topic" required rows="3" placeholder="اكتب الفكرة باختصار"></textarea></label>
                    <label>سكريبت جاهز (اختياري)<textarea name="script" rows="5" placeholder="اتركه فارغًا لتوليد سكريبت محلي أو عبر Gemini عند توفر مفتاح"></textarea></label>
                    <div class="two"><label>اللغة<select name="language"><option value="ar">العربية</option><option value="en">English</option></select></label>
                    <label>الصيغة<select name="format">{fmt_opts}</select></label></div>
                    <div class="two"><label>التصنيف<select name="category">{cat_opts}</select></label><label>المدة المستهدفة<select name="target_duration_sec">{dur_opts}</select></label></div>
                    <label class="check"><input type="checkbox" name="include_music" value="1" checked> موسيقى خلفية خفيفة مولدة محليًا</label>
                    <button class="btn">إنشاء الفيديو وخصم الكريديت</button></form>"""
                    return self.send_html(layout("الاستوديو", body, user, csrf))
                try:
                    pid = create_project(user, form)
                    return self.redirect(f"/project/{pid}?msg=" + urllib.parse.quote("بدأ إنشاء الفيديو"))
                except Exception as exc:
                    return self.redirect("/studio?err=" + urllib.parse.quote(str(exc)))

            if path == "/library" and method == "GET":
                conn = db(); rows_db = conn.execute("SELECT * FROM projects WHERE user_id=? ORDER BY created_at DESC", (user["id"],)).fetchall(); conn.close()
                cards = []
                for r in rows_db:
                    dl = f'<a class="btn small" href="/download/{r["id"]}/video">تحميل MP4</a>' if r["status"] == "completed" else ""
                    cards.append(f'<article class="card project"><span class="badge">{esc(r["status"])} {esc(r["progress"])}%</span><h3><a href="/project/{r["id"]}">{esc(r["title"])}</a></h3><p>{esc(FORMATS[r["format"]]["ar"])} • {esc(CATEGORIES[r["category"]]["ar"])} • {esc(r["target_duration_sec"])}s</p><p class="muted">{esc(r["created_at"])}</p>{dl}</article>')
                body = flash(query) + "<h1>مكتبة المشاريع</h1>" + ('<section class="grid">' + "".join(cards) + "</section>" if cards else '<section class="card">لا توجد مشاريع بعد. <a href="/studio">أنشئ أول فيديو</a></section>')
                return self.send_html(layout("المكتبة", body, user, csrf))

            m = re.match(r"^/project/(\d+)$", path)
            if m:
                pid = int(m.group(1)); conn = db(); project = conn.execute("SELECT * FROM projects WHERE id=? AND (user_id=? OR ?='admin')", (pid, user["id"], user["role"])).fetchone(); accounts = conn.execute("SELECT * FROM social_accounts WHERE user_id=? ORDER BY platform", (user["id"],)).fetchall(); conn.close()
                if not project:
                    return self.send_html(layout("غير موجود", '<div class="alert error">المشروع غير موجود</div>', user, csrf), 404)
                if method == "POST":
                    action = form.get("action", "")
                    if action == "metadata":
                        conn = db(); conn.execute("UPDATE projects SET title=?, caption=?, hashtags=?, updated_at=? WHERE id=? AND user_id=?", (form.get("title", project["title"])[:160], form.get("caption", "")[:2000], form.get("hashtags", "")[:500], iso(), pid, user["id"])); conn.commit(); conn.close()
                        return self.redirect(f"/project/{pid}?msg=" + urllib.parse.quote("تم حفظ البيانات"))
                    if action == "regenerate":
                        try:
                            new_id = create_project(user, {"title": project["title"], "topic": project["topic"], "script": project["script"], "language": project["language"], "format": project["format"], "category": project["category"], "target_duration_sec": project["target_duration_sec"], "include_music": str(project["include_music"])})
                            return self.redirect(f"/project/{new_id}?msg=" + urllib.parse.quote("بدأت إعادة التوليد"))
                        except Exception as exc:
                            return self.redirect(f"/project/{pid}?err=" + urllib.parse.quote(str(exc)))
                    if action == "enqueue":
                        try:
                            enqueue_post(int(user["id"]), pid, int(form.get("account_id") or 0))
                            return self.redirect("/automation?msg=" + urllib.parse.quote("أضيف إلى قائمة التصدير/النشر"))
                        except Exception as exc:
                            return self.redirect(f"/project/{pid}?err=" + urllib.parse.quote(str(exc)))
                    if action == "delete":
                        conn = db(); conn.execute("DELETE FROM projects WHERE id=? AND user_id=?", (pid, user["id"])); conn.commit(); conn.close()
                        return self.redirect("/library?msg=" + urllib.parse.quote("حذف المشروع من المكتبة"))
                acct_opts = "".join(f'<option value="{a["id"]}">{esc(PLATFORM_LABELS[a["platform"]])} — {esc(a["handle"])}</option>' for a in accounts)
                downloads = ""
                if project["status"] == "completed":
                    downloads = f'<div class="actions"><a class="btn" href="/download/{pid}/video">MP4</a><a class="btn secondary" href="/download/{pid}/srt">SRT</a><a class="btn secondary" href="/download/{pid}/script">Script</a></div><video class="preview" controls src="/download/{pid}/video"></video>'
                body = f"""{flash(query)}<h1>{esc(project['title'])}</h1><p><span class="badge">{esc(project['status'])}</span> تقدم {esc(project['progress'])}% • كلفة {esc(project['credits_cost'])} كريديت • مزود: {esc(project['provider_used'] or 'pending')}</p>
                {f'<div class="alert error">{esc(project["error"])}</div>' if project['error'] else ''}{downloads}
                <section class="card"><h2>السكريبت</h2><pre>{esc(project['script'])}</pre></section>
                <form class="card" method="post" action="/project/{pid}"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="action" value="metadata">
                <label>العنوان<input name="title" value="{esc(project['title'])}"></label><label>الوصف / Caption<textarea name="caption" rows="4">{esc(project['caption'])}</textarea></label>
                <label>Hashtags<input name="hashtags" value="{esc(project['hashtags'])}"></label><button class="btn">حفظ</button></form>
                <section class="card"><h2>إجراءات</h2><div class="actions">
                <form method="post" action="/project/{pid}"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="action" value="regenerate"><button class="btn secondary">إعادة توليد</button></form>
                <form method="post" action="/project/{pid}" onsubmit="return confirm('حذف المشروع؟')"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="action" value="delete"><button class="ghost danger">حذف</button></form></div>
                <form method="post" action="/project/{pid}"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="action" value="enqueue">
                <label>إضافة لقائمة التصدير/النشر<select name="account_id">{acct_opts or '<option value="">أضف حسابًا اجتماعيًا أولًا</option>'}</select></label><button class="btn">إضافة للقائمة</button></form></section>"""
                return self.send_html(layout("المشروع", body, user, csrf))

            m = re.match(r"^/api/projects/(\d+)$", path)
            if m and method == "GET":
                pid = int(m.group(1)); conn = db(); project = conn.execute("SELECT id,status,progress,error,provider_used FROM projects WHERE id=? AND user_id=?", (pid, user["id"])).fetchone(); conn.close()
                return self.send_json(dict(project) if project else {"error": "not found"}, 200 if project else 404)

            m = re.match(r"^/download/(\d+)/(video|srt|script)$", path)
            if m and method == "GET":
                pid = int(m.group(1)); kind = m.group(2); conn = db(); project = conn.execute("SELECT * FROM projects WHERE id=? AND (user_id=? OR ?='admin')", (pid, user["id"], user["role"])).fetchone(); conn.close()
                if not project:
                    return self.send_html("Not found", 404)
                col = {"video": "video_path", "srt": "srt_path", "script": "script_path"}[kind]
                fpath = Path(project[col] or "")
                if not fpath.exists():
                    return self.send_html("File not ready", 404)
                ctype = "video/mp4" if kind == "video" else "text/plain; charset=utf-8"
                return self.send_bytes(fpath.read_bytes(), ctype, headers={"Content-Disposition": f'attachment; filename="{fpath.name}"'})

            if path == "/automation":
                conn = db(); accounts = conn.execute("SELECT * FROM social_accounts WHERE user_id=? ORDER BY created_at DESC", (user["id"],)).fetchall(); schedules = conn.execute("SELECT * FROM schedules WHERE user_id=? ORDER BY created_at DESC", (user["id"],)).fetchall(); queue = conn.execute("SELECT q.*, p.title, a.handle FROM post_queue q JOIN projects p ON p.id=q.project_id LEFT JOIN social_accounts a ON a.id=q.account_id WHERE q.user_id=? ORDER BY q.created_at DESC LIMIT 30", (user["id"],)).fetchall(); conn.close()
                if method == "POST":
                    action = form.get("action", "")
                    try:
                        if action == "account":
                            plan = get_plan(user["plan_slug"]); platform = form.get("platform", "")
                            if platform not in PLATFORMS: raise ValueError("منصة غير مدعومة")
                            if platform not in (plan["platforms"] or "").split(","): raise ValueError("هذه المنصة غير متاحة في خطتك")
                            conn = db(); count = conn.execute("SELECT COUNT(*) c FROM social_accounts WHERE user_id=?", (user["id"],)).fetchone()["c"]
                            if int(count) >= int(plan["max_accounts"]): conn.close(); raise ValueError("وصلت لحد الحسابات في خطتك")
                            token_hint = form.get("token_hint", "").strip()
                            status = "token_recorded" if token_hint else "needs_oauth"
                            conn.execute("INSERT INTO social_accounts(user_id,platform,handle,display_name,status,token_hint,created_at) VALUES(?,?,?,?,?,?,?)", (user["id"], platform, form.get("handle", "")[:120], form.get("display_name", "")[:120], status, token_hint[:80], iso())); conn.commit(); conn.close()
                            return self.redirect("/automation?msg=" + urllib.parse.quote("تمت إضافة الحساب. النشر الحقيقي يحتاج OAuth واعتمادات المنصة."))
                        if action == "schedule":
                            plan = get_plan(user["plan_slug"])
                            if not int(plan["automation"]): raise ValueError("الأتمتة متاحة من Pro فأعلى")
                            ok, msg = validate_job(user, form.get("format", "faceless_story"), int(form.get("target_duration_sec") or 30))
                            if not ok: raise ValueError(msg)
                            next_run = iso(utcnow() + timedelta(days=1))
                            conn = db(); conn.execute("INSERT INTO schedules(user_id,name,topic,language,format,category,target_duration_sec,frequency,time_local,account_id,enabled,next_run_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (user["id"], form.get("name", "جدولة")[:120], form.get("topic", "")[:500], form.get("language", "ar"), form.get("format", "faceless_story"), form.get("category", "viral"), int(form.get("target_duration_sec") or 30), form.get("frequency", "daily"), form.get("time_local", "09:00"), int(form["account_id"]) if form.get("account_id") else None, 1, next_run, iso())); conn.commit(); conn.close()
                            return self.redirect("/automation?msg=" + urllib.parse.quote("تم إنشاء الجدولة"))
                        if action == "run_schedule":
                            conn = db(); conn.execute("UPDATE schedules SET next_run_at=? WHERE id=? AND user_id=?", (iso(), int(form.get("schedule_id") or 0), user["id"])); conn.commit(); conn.close(); process_due_schedules()
                            return self.redirect("/automation?msg=" + urllib.parse.quote("تم تشغيل الجدولة الآن إن توفرت الكريديت"))
                        if action == "toggle_schedule":
                            conn = db(); conn.execute("UPDATE schedules SET enabled=CASE enabled WHEN 1 THEN 0 ELSE 1 END WHERE id=? AND user_id=?", (int(form.get("schedule_id") or 0), user["id"])); conn.commit(); conn.close()
                            return self.redirect("/automation?msg=" + urllib.parse.quote("تم تحديث الجدولة"))
                    except Exception as exc:
                        return self.redirect("/automation?err=" + urllib.parse.quote(str(exc)))
                plat_opts = "".join(f'<option value="{p}">{PLATFORM_LABELS[p]}</option>' for p in PLATFORMS)
                fmt_opts = "".join(f'<option value="{k}">{esc(v["ar"])}</option>' for k, v in FORMATS.items())
                cat_opts = "".join(f'<option value="{k}">{esc(v["ar"])}</option>' for k, v in CATEGORIES.items())
                acct_opts = '<option value="">بدون حساب نشر</option>' + "".join(f'<option value="{a["id"]}">{esc(PLATFORM_LABELS[a["platform"]])} — {esc(a["handle"])}</option>' for a in accounts)
                acct_rows = "".join(f'<tr><td>{esc(PLATFORM_LABELS[a["platform"]])}</td><td>{esc(a["handle"])}</td><td>{esc(a["status"])}</td><td class="muted">{esc(social_missing_requirements(a["platform"], a))}</td></tr>' for a in accounts) or '<tr><td colspan="4">لا توجد حسابات</td></tr>'
                sched_rows = "".join(f'<tr><td>{esc(s["name"])}</td><td>{esc(s["frequency"])} {esc(s["time_local"])}</td><td>{esc(s["next_run_at"] or "")}</td><td>{esc(s["last_error"] or "")}</td><td><form method="post" action="/automation"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="action" value="run_schedule"><input type="hidden" name="schedule_id" value="{s["id"]}"><button class="ghost">تشغيل الآن</button></form><form method="post" action="/automation"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="action" value="toggle_schedule"><input type="hidden" name="schedule_id" value="{s["id"]}"><button class="ghost">{"إيقاف" if s["enabled"] else "تفعيل"}</button></form></td></tr>' for s in schedules) or '<tr><td colspan="5">لا توجد جداول</td></tr>'
                queue_rows = "".join(f'<tr><td>{esc(q["title"])}</td><td>{esc(PLATFORM_LABELS[q["platform"]])}</td><td>{esc(q["handle"] or "")}</td><td><span class="badge">{esc(q["status"])}</span></td><td class="muted">{esc(q["note"])}</td></tr>' for q in queue) or '<tr><td colspan="5">القائمة فارغة</td></tr>'
                body = f"""{flash(query)}<h1>الأتمتة والحسابات الاجتماعية</h1><p class="muted">النشر الخارجي لا يُعتبر ناجحًا إلا بعد OAuth واعتمادات كل منصة. قبل ذلك تظهر العناصر كـ export-ready مع المتطلبات.</p>
                <section class="grid two-col"><form class="card" method="post" action="/automation"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="action" value="account"><h2>إضافة حساب</h2>
                <label>المنصة<select name="platform">{plat_opts}</select></label><label>المعرف / Handle<input name="handle" required placeholder="@channel"></label><label>اسم العرض<input name="display_name"></label><label>تلميح توكن OAuth (اختياري، لا تضع سرًا كاملًا هنا)<input name="token_hint" placeholder="token recorded / last4"></label><button class="btn">حفظ الحساب</button></form>
                <form class="card" method="post" action="/automation"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="action" value="schedule"><h2>جدولة توليد</h2>
                <label>اسم الجدولة<input name="name" required></label><label>قالب الموضوع<textarea name="topic" required rows="3"></textarea></label>
                <div class="two"><label>اللغة<select name="language"><option value="ar">العربية</option><option value="en">English</option></select></label><label>الصيغة<select name="format">{fmt_opts}</select></label></div>
                <div class="two"><label>التصنيف<select name="category">{cat_opts}</select></label><label>المدة<select name="target_duration_sec"><option>15</option><option selected>30</option><option>60</option><option>180</option><option>300</option></select></label></div>
                <div class="two"><label>التكرار<select name="frequency"><option value="daily">يومي</option><option value="weekly">أسبوعي</option></select></label><label>الوقت<input name="time_local" type="time" value="09:00"></label></div>
                <label>حساب النشر<select name="account_id">{acct_opts}</select></label><button class="btn">إنشاء الجدولة</button></form></section>
                <section class="card"><h2>الحسابات</h2><table><thead><tr><th>منصة</th><th>Handle</th><th>حالة</th><th>متطلبات النشر الحقيقي</th></tr></thead><tbody>{acct_rows}</tbody></table></section>
                <section class="card"><h2>الجداول</h2><table><thead><tr><th>اسم</th><th>تكرار</th><th>التالي</th><th>خطأ</th><th>إجراء</th></tr></thead><tbody>{sched_rows}</tbody></table></section>
                <section class="card"><h2>قائمة التصدير/النشر</h2><table><thead><tr><th>مشروع</th><th>منصة</th><th>حساب</th><th>حالة</th><th>ملاحظة</th></tr></thead><tbody>{queue_rows}</tbody></table></section>"""
                return self.send_html(layout("الأتمتة", body, user, csrf))

            if path == "/billing":
                if method == "POST":
                    return self.send_html(layout("خطأ", "استخدم أزرار الخطة", user, csrf), 400)
                conn = db(); ledger = conn.execute("SELECT * FROM credit_ledger WHERE user_id=? ORDER BY created_at DESC LIMIT 20", (user["id"],)).fetchall(); payments = conn.execute("SELECT * FROM payments WHERE user_id=? ORDER BY created_at DESC LIMIT 20", (user["id"],)).fetchall(); conn.close()
                ledger_rows = "".join(f'<tr><td>{esc(x["created_at"])}</td><td>{esc(x["amount"])}</td><td>{esc(x["balance_after"])}</td><td>{esc(x["reason"])}</td></tr>' for x in ledger)
                pay_rows = "".join(f'<tr><td>{esc(x["created_at"])}</td><td>{esc(x["plan_slug"])}</td><td>{money(int(x["amount_cents"]))}</td><td>{esc(x["provider"])}</td><td>{esc(x["status"])}</td></tr>' for x in payments) or '<tr><td colspan="5">لا توجد مدفوعات</td></tr>'
                body = f"""{flash(query)}<h1>الاشتراك والكريديت</h1><p>خطتك الحالية: <b>{esc(user['plan_slug'])}</b> • رصيدك: <b>{int(user['credits']):,}</b></p>{plan_cards(user, csrf)}
                <section class="card"><h2>سجل الكريديت</h2><table><thead><tr><th>وقت</th><th>تغيير</th><th>رصيد</th><th>سبب</th></tr></thead><tbody>{ledger_rows}</tbody></table></section>
                <section class="card"><h2>المدفوعات</h2><table><thead><tr><th>وقت</th><th>خطة</th><th>مبلغ</th><th>مزود</th><th>حالة</th></tr></thead><tbody>{pay_rows}</tbody></table></section>"""
                return self.send_html(layout("الاشتراك", body, user, csrf))

            if path == "/billing/checkout" and method == "POST":
                plan_slug = form.get("plan", "")
                try:
                    activate_plan(int(user["id"]), plan_slug, provider="mock_local", external_id=f"mock_{secrets.token_hex(6)}")
                    return self.redirect("/billing?msg=" + urllib.parse.quote("تم تفعيل الخطة محليًا وإضافة الكريديت"))
                except Exception as exc:
                    return self.redirect("/billing?err=" + urllib.parse.quote(str(exc)))

            if path == "/billing/stripe" and method == "POST":
                plan = get_plan(form.get("plan", ""))
                if not plan:
                    return self.redirect("/billing?err=" + urllib.parse.quote("خطة غير معروفة"))
                try:
                    url = stripe_checkout_url(user, plan)
                    if not url:
                        return self.redirect("/billing?err=" + urllib.parse.quote("Stripe غير مهيأ: أضف STRIPE_SECRET_KEY وSTRIPE_PRICE_* وSTRIPE_WEBHOOK_SECRET"))
                    return self.redirect(url)
                except Exception as exc:
                    return self.redirect("/billing?err=" + urllib.parse.quote(f"Stripe error: {exc}"))

            if path == "/providers" and method == "GET":
                rows = "".join(f'<tr><td>{esc(x["name"])}</td><td><span class="badge">{esc(x["status"])}</span></td><td>{esc(x["detail"])}</td></tr>' for x in provider_health())
                body = f"""{flash(query)}<h1>المزودون والإعدادات</h1><p>الأساس يعمل محليًا. المفاتيح توضع في متغيرات البيئة فقط ولا تظهر هنا.</p>
                <section class="card"><table><thead><tr><th>المزود</th><th>الحالة</th><th>التفاصيل</th></tr></thead><tbody>{rows}</tbody></table></section>
                <section class="card"><h2>متغيرات اختيارية</h2><pre>GEMINI_API_KEY=
IMAGE_PROVIDER=local|pexels|pixabay|pollinations
PEXELS_API_KEY=
PIXABAY_API_KEY=
POLLINATIONS_API_KEY=
STRIPE_SECRET_KEY=
STRIPE_WEBHOOK_SECRET=
STRIPE_PRICE_ESSENTIAL=</pre></section>"""
                return self.send_html(layout("المزودون", body, user, csrf))

            if path == "/admin":
                if user["role"] != "admin":
                    return self.send_html(layout("ممنوع", '<div class="alert error">هذه الصفحة للأدمن فقط</div>', user, csrf), 403)
                if method == "POST":
                    action = form.get("action", ""); target_id = int(form.get("user_id") or 0)
                    try:
                        if action == "plan":
                            activate_plan(target_id, form.get("plan", "free"), provider="admin", amount_cents=0)
                        elif action == "credits":
                            conn = db(); add_credits(conn, target_id, int(form.get("amount") or 0), "admin_adjust", "admin"); conn.commit(); conn.close()
                        elif action == "toggle":
                            conn = db(); conn.execute("UPDATE users SET is_active=CASE is_active WHEN 1 THEN 0 ELSE 1 END WHERE id=?", (target_id,)); conn.commit(); conn.close()
                        return self.redirect("/admin?msg=" + urllib.parse.quote("تم التحديث"))
                    except Exception as exc:
                        return self.redirect("/admin?err=" + urllib.parse.quote(str(exc)))
                conn = db()
                stats = {
                    "users": conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"],
                    "jobs": conn.execute("SELECT COUNT(*) c FROM projects").fetchone()["c"],
                    "completed": conn.execute("SELECT COUNT(*) c FROM projects WHERE status='completed'").fetchone()["c"],
                    "revenue": conn.execute("SELECT COALESCE(SUM(amount_cents),0) s FROM payments WHERE status='paid' AND provider!='admin'").fetchone()["s"],
                }
                users = conn.execute("SELECT * FROM users ORDER BY created_at DESC").fetchall(); jobs = conn.execute("SELECT p.*, u.email FROM projects p JOIN users u ON u.id=p.user_id ORDER BY p.created_at DESC LIMIT 30").fetchall(); conn.close()
                plan_opts = "".join(f'<option value="{p["slug"]}">{esc(p["name"])}</option>' for p in list_plans())
                user_rows = "".join(f'''<tr><td>{esc(u['email'])}<br><small>{esc(u['role'])} • {'active' if u['is_active'] else 'disabled'}</small></td><td>{esc(u['plan_slug'])}</td><td>{int(u['credits']):,}</td><td>
                <form method="post" action="/admin"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="action" value="plan"><input type="hidden" name="user_id" value="{u['id']}"><select name="plan">{plan_opts}</select><button class="ghost">خطة</button></form>
                <form method="post" action="/admin"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="action" value="credits"><input type="hidden" name="user_id" value="{u['id']}"><input name="amount" type="number" value="1000" style="width:90px"><button class="ghost">كريديت</button></form>
                <form method="post" action="/admin"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="action" value="toggle"><input type="hidden" name="user_id" value="{u['id']}"><button class="ghost">تفعيل/تعطيل</button></form></td></tr>''' for u in users)
                job_rows = "".join(f'<tr><td>{esc(j["title"])}</td><td>{esc(j["email"])}</td><td>{esc(j["status"])}</td><td>{esc(j["credits_cost"])}</td><td>{esc(j["provider_used"] or "")}</td></tr>' for j in jobs) or '<tr><td colspan="5">لا توجد وظائف</td></tr>'
                health_rows = "".join(f'<tr><td>{esc(x["name"])}</td><td>{esc(x["status"])}</td><td>{esc(x["detail"])}</td></tr>' for x in provider_health())
                body = f"""{flash(query)}<h1>لوحة الأدمن</h1><section class="grid stats-grid">
                <article class="card stat"><span>المستخدمون</span><b>{stats['users']}</b></article><article class="card stat"><span>الوظائف</span><b>{stats['jobs']}</b><small>{stats['completed']} مكتمل</small></article>
                <article class="card stat"><span>الإيراد المسجل</span><b>{money(int(stats['revenue']))}</b><small>mock + Stripe عند الربط</small></article></section>
                <section class="card"><h2>المستخدمون</h2><table><thead><tr><th>مستخدم</th><th>خطة</th><th>كريديت</th><th>إجراءات</th></tr></thead><tbody>{user_rows}</tbody></table></section>
                <section class="card"><h2>أحدث الوظائف</h2><table><thead><tr><th>عنوان</th><th>مستخدم</th><th>حالة</th><th>كلفة</th><th>مزود</th></tr></thead><tbody>{job_rows}</tbody></table></section>
                <section class="card"><h2>صحة المزودين</h2><table><tbody>{health_rows}</tbody></table></section>"""
                return self.send_html(layout("الأدمن", body, user, csrf))

            return self.send_html(layout("404", '<div class="alert error">الصفحة غير موجودة</div>', user, csrf), 404)
        except BrokenPipeError:
            return
        except Exception as exc:
            try:
                self.send_html(layout("خطأ", f'<div class="alert error">{esc(exc)}</div>'), 500)
            except Exception:
                pass

    def serve_static(self, path: str):
        rel = path.removeprefix("/static/")
        fpath = (STATIC_DIR / rel).resolve()
        if STATIC_DIR.resolve() not in fpath.parents and fpath != STATIC_DIR.resolve():
            return self.send_html("Forbidden", 403)
        if not fpath.exists() or not fpath.is_file():
            return self.send_html("Not found", 404)
        ctype = "text/css; charset=utf-8" if fpath.suffix == ".css" else "application/javascript; charset=utf-8" if fpath.suffix == ".js" else "application/octet-stream"
        return self.send_bytes(fpath.read_bytes(), ctype)

    def stripe_webhook(self):
        payload = self.read_body()
        sig = self.headers.get("Stripe-Signature", "")
        if not verify_stripe_signature(payload, sig):
            return self.send_json({"error": "invalid signature"}, 400)
        try:
            event = json.loads(payload.decode("utf-8"))
            if event.get("type") == "checkout.session.completed":
                obj = event.get("data", {}).get("object", {})
                meta = obj.get("metadata") or {}
                user_id = int(meta.get("user_id") or obj.get("client_reference_id") or 0)
                plan_slug = meta.get("plan_slug") or ""
                if user_id and plan_slug:
                    activate_plan(user_id, plan_slug, provider="stripe", external_id=obj.get("id"), amount_cents=int(obj.get("amount_total") or 0))
            return self.send_json({"received": True})
        except Exception as exc:
            return self.send_json({"error": str(exc)}, 400)


def main() -> None:
    init_db()
    worker = threading.Thread(target=worker_loop, daemon=True)
    worker.start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"{APP_NAME} running at http://{HOST}:{PORT} (admin: {ADMIN_EMAIL})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _worker_stop.set()
        server.shutdown()


if __name__ == "__main__":
    main()
