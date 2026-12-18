#!/usr/bin/env python3
"""
Hujjat / rasm tahlilchisi.

Foydalanuvchi fayl yuklaydi -> fayl Supabase Storage'ga saqlanadi ->
Gemini undagi asosiy ma'lumotlarni ajratib oladi -> natija Supabase
jadvaliga yoziladi. Faqat Python standart kutubxonasi ishlatiladi.

Ishga tushirish:  python3 server.py   (sozlamalar .env faylida)
Vercel'da:        api/index.py shu fayldagi Handler'ni ishlatadi (vercel.json ga qarang).
"""

import base64
import json
import mimetypes
import os
import re
import ssl
import sys
import threading
import time
from http.cookies import SimpleCookie
import uuid
import zipfile
import io
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "public"


# ----------------------------------------------------------------- config
def load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env(ROOT / ".env")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_TIMEOUT = int(os.environ.get("GEMINI_TIMEOUT", "120"))
# Barcha urinishlar uchun umumiy vaqt (Vercel funksiyasi limitidan kichik bo'lsin)
GEMINI_TOTAL_BUDGET = int(os.environ.get("GEMINI_TOTAL_BUDGET", "240"))
GEMINI_FALLBACK_MODELS = [
    m.strip() for m in os.environ.get("GEMINI_FALLBACK_MODELS", "gemini-3.1-flash-lite,gemini-flash-latest").split(",") if m.strip()
]
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
SUPABASE_BUCKET = os.environ.get("SUPABASE_BUCKET", "documents")
SUPABASE_TABLE = os.environ.get("SUPABASE_TABLE", "documents")
OUTPUT_LANGUAGE = os.environ.get("OUTPUT_LANGUAGE", "o'zbek")
PORT = int(os.environ.get("PORT", "8000"))
MAX_FILE_MB = int(os.environ.get("MAX_FILE_MB", "15"))

GEMINI_NATIVE_TYPES = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/heic",
    "image/heif",
    "text/plain",
    "text/csv",
    "text/html",
    "text/markdown",
}
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class AppError(Exception):
    def __init__(self, message: str, status: int = 400, upstream: int = 0):
        super().__init__(message)
        self.status = status
        self.upstream = upstream


# ------------------------------------------------------------ http helper
def make_ssl_context():
    """python.org o'rnatgan Python'da sertifikatlar bo'lmasligi mumkin -> tizimnikini ishlatamiz."""
    try:
        import certifi  # type: ignore
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs() and Path("/etc/ssl/cert.pem").exists():
        ctx = ssl.create_default_context(cafile="/etc/ssl/cert.pem")
    return ctx


SSL_CTX = make_ssl_context()


def http_json(method, url, headers=None, body=None, timeout=60, raw=False):
    data = None
    headers = dict(headers or {})
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        else:
            data = json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
            payload = resp.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:800]
        raise AppError(f"{urllib.parse.urlparse(url).netloc} xatosi ({e.code}): {detail}", 502, e.code)
    except urllib.error.URLError as e:
        raise AppError(f"Tarmoq xatosi: {e.reason}", 502)
    except (TimeoutError, OSError) as e:
        # javob kutish vaqti tugadi yoki ulanish uzildi -> 504 sifatida qaytaramiz (qayta urinish mumkin)
        raise AppError(f"{urllib.parse.urlparse(url).netloc} javob bermadi: {e}", 504, 504)
    if raw:
        return payload
    return json.loads(payload) if payload else None


# --------------------------------------------------------------- supabase
def sb_headers(extra=None):
    h = {"apikey": SUPABASE_KEY}
    # Eski JWT kalitlar (eyJ...) Authorization'da ham yuboriladi; yangi sb_secret_ kalitlar faqat apikey'da.
    if not SUPABASE_KEY.startswith("sb_"):
        h["Authorization"] = f"Bearer {SUPABASE_KEY}"
    h.update(extra or {})
    return h


def require_supabase():
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise AppError(
            "Supabase sozlanmagan: .env faylida SUPABASE_URL va SUPABASE_SERVICE_ROLE_KEY ni kiriting.",
            500,
        )


def sb_sign_upload(path: str) -> str:
    """Brauzer faylni to'g'ridan-to'g'ri Storage'ga yuklashi uchun bir martalik havola (2 soat)."""
    url = f"{SUPABASE_URL}/storage/v1/object/upload/sign/{SUPABASE_BUCKET}/{urllib.parse.quote(path)}"
    res = http_json("POST", url, sb_headers(), {})
    return f"{SUPABASE_URL}/storage/v1{res['url']}"


def sb_download(path: str) -> bytes:
    url = f"{SUPABASE_URL}/storage/v1/object/{SUPABASE_BUCKET}/{urllib.parse.quote(path)}"
    return http_json("GET", url, sb_headers(), timeout=120, raw=True)


def sb_signed_url(path: str, expires=3600) -> str:
    url = f"{SUPABASE_URL}/storage/v1/object/sign/{SUPABASE_BUCKET}/{urllib.parse.quote(path)}"
    res = http_json("POST", url, sb_headers(), {"expiresIn": expires})
    signed = res.get("signedURL") or res.get("signedUrl")
    return f"{SUPABASE_URL}/storage/v1{signed}"


def sb_remove(path: str) -> None:
    url = f"{SUPABASE_URL}/storage/v1/object/{SUPABASE_BUCKET}"
    http_json("DELETE", url, sb_headers(), {"prefixes": [path]})


def sb_rest(method, query="", body=None, prefer=None):
    url = f"{SUPABASE_URL}/rest/v1/{SUPABASE_TABLE}{query}"
    extra = {"Prefer": prefer} if prefer else {}
    return http_json(method, url, sb_headers(extra), body)


# ----------------------------------------------------------------- gemini
EXTRACTION_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "doc_type": {"type": "STRING", "description": "Hujjat turi: pasport, faktura, shartnoma, chek, ariza, ma'lumotnoma, rasm va h.k."},
        "title": {"type": "STRING", "description": "Qisqa sarlavha"},
        "language": {"type": "STRING", "description": "Hujjatning asl tili"},
        "summary": {"type": "STRING", "description": "3-6 gapli xulosa"},
        "key_fields": {
            "type": "ARRAY",
            "description": "Asosiy maydonlar (ism, sana, raqam, summa, manzil ...)",
            "items": {
                "type": "OBJECT",
                "properties": {"label": {"type": "STRING"}, "value": {"type": "STRING"}},
                "required": ["label", "value"],
            },
        },
        "entities": {
            "type": "OBJECT",
            "properties": {
                "people": {"type": "ARRAY", "items": {"type": "STRING"}},
                "organizations": {"type": "ARRAY", "items": {"type": "STRING"}},
                "dates": {"type": "ARRAY", "items": {"type": "STRING"}},
                "amounts": {"type": "ARRAY", "items": {"type": "STRING"}},
                "locations": {"type": "ARRAY", "items": {"type": "STRING"}},
                "ids": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Hujjat raqamlari, INN, telefon, email va h.k."},
            },
        },
        "tables": {
            "type": "ARRAY",
            "description": "Hujjatdagi jadvallar (agar bo'lsa)",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "name": {"type": "STRING"},
                    "headers": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "rows": {"type": "ARRAY", "items": {"type": "ARRAY", "items": {"type": "STRING"}}},
                },
            },
        },
        "extracted_text": {"type": "STRING", "description": "Hujjatdagi to'liq matn (OCR), asl tilida"},
    },
    "required": ["doc_type", "title", "summary", "key_fields", "extracted_text"],
}


def build_prompt() -> str:
    return (
        "Sen hujjatlardan ma'lumot ajratib oluvchi yordamchisan. Berilgan hujjat yoki rasmni diqqat bilan o'qi "
        "va undagi asosiy ma'lumotlarni tuzilgan JSON ko'rinishida qaytar.\n"
        f"- title, summary, doc_type va key_fields[].label maydonlarini {OUTPUT_LANGUAGE} tilida yoz.\n"
        "- key_fields[].value, entities va extracted_text esa hujjatdagi asl ko'rinishida qolsin (tarjima qilma).\n"
        "- Hech narsa o'ylab topma: hujjatda yo'q ma'lumotni qo'shma. O'qib bo'lmaydigan joyga [o'qilmadi] deb yoz.\n"
        "- Sanalarni hujjatdagidek yoz; summalarni valyutasi bilan yoz.\n"
        "- Agar rasm hujjat bo'lmasa (masalan, oddiy foto), unda nima tasvirlanganini summary'da tushuntir."
    )


def docx_to_text(content: bytes) -> str:
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        xml = z.read("word/document.xml")
    root = ElementTree.fromstring(xml)
    paragraphs = []
    for p in root.iter(f"{ns}p"):
        text = "".join(t.text or "" for t in p.iter(f"{ns}t"))
        if text.strip():
            paragraphs.append(text)
    return "\n".join(paragraphs)


def xlsx_to_text(content: bytes) -> str:
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    out = []
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ElementTree.fromstring(z.read("xl/sharedStrings.xml")).iter(f"{ns}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{ns}t")))
        sheets = sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
        for name in sheets:
            out.append(f"## {name.rsplit('/', 1)[-1]}")
            for row in ElementTree.fromstring(z.read(name)).iter(f"{ns}row"):
                cells = []
                for c in row.iter(f"{ns}c"):
                    v = c.find(f"{ns}v")
                    val = v.text if v is not None else ""
                    if c.get("t") == "s" and val:
                        val = shared[int(val)]
                    elif c.get("t") == "inlineStr":
                        val = "".join(t.text or "" for t in c.iter(f"{ns}t"))
                    cells.append(val or "")
                if any(cells):
                    out.append(" | ".join(cells))
    return "\n".join(out)


def gemini_extract(content: bytes, mime: str, file_name: str):
    """Natija va aslida ishlatilgan model nomini qaytaradi."""
    if not GEMINI_API_KEY:
        raise AppError("GEMINI_API_KEY .env faylida ko'rsatilmagan.", 500)

    if mime == DOCX_TYPE:
        part = {"text": f"Hujjat matni ({file_name}):\n\n" + docx_to_text(content)}
    elif mime == XLSX_TYPE:
        part = {"text": f"Jadval matni ({file_name}):\n\n" + xlsx_to_text(content)}
    elif mime in GEMINI_NATIVE_TYPES:
        part = {"inline_data": {"mime_type": mime, "data": base64.b64encode(content).decode()}}
    else:
        raise AppError(f"Bu fayl turi qo'llab-quvvatlanmaydi: {mime}")

    body = {
        "contents": [{"role": "user", "parts": [part, {"text": build_prompt()}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "responseSchema": EXTRACTION_SCHEMA,
        },
    }
    # Model band bo'lsa (429/503) qayta urinamiz, keyin zaxira modellarga o'tamiz.
    models = [GEMINI_MODEL] + [m for m in GEMINI_FALLBACK_MODELS if m != GEMINI_MODEL]
    last_err = None
    deadline = time.time() + GEMINI_TOTAL_BUDGET
    for model in models:
        for attempt in range(2):
            remaining = deadline - time.time()
            if remaining < 5:
                raise AppError("Sun'iy intellekt hozir juda band. Birozdan keyin qayta urinib ko'ring.", 503)
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            try:
                res = http_json("POST", url, {"x-goog-api-key": GEMINI_API_KEY}, body, timeout=min(GEMINI_TIMEOUT, remaining))
                return parse_gemini(res), model
            except AppError as e:
                last_err = e
                if e.upstream not in (429, 500, 503, 504):
                    raise
                if e.upstream == 504:
                    break  # vaqt tugadi: shu modelni qayta kutmasdan keyingisiga o'tamiz
                time.sleep(2 * (attempt + 1))
    raise last_err


def parse_gemini(res: dict) -> dict:
    try:
        parts = res["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        return json.loads(text)
    except (KeyError, IndexError, json.JSONDecodeError):
        reason = (res.get("promptFeedback") or {}).get("blockReason") or json.dumps(res)[:400]
        raise AppError(f"Gemini javobini o'qib bo'lmadi: {reason}", 502)


# ------------------------------------------------------------------- auth
# Foydalanuvchilar Supabase Auth'da saqlanadi. Brauzerga faqat HttpOnly cookie
# (access + refresh token) beriladi; JavaScript ularni o'qiy olmaydi.
COOKIE_AT = "ht_at"
COOKIE_RT = "ht_rt"
COOKIE_MAX_AGE = 30 * 24 * 3600
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_user_cache = {}
_user_cache_lock = threading.Lock()
USER_CACHE_SECONDS = 60


def auth_url(path):
    return f"{SUPABASE_URL}/auth/v1{path}"


def public_user(u: dict) -> dict:
    meta = u.get("user_metadata") or {}
    return {
        "id": u.get("id"),
        "email": u.get("email"),
        "name": meta.get("full_name") or (u.get("email") or "").split("@")[0],
        "created_at": u.get("created_at"),
    }


def auth_signup(name: str, email: str, password: str) -> dict:
    require_supabase()
    name, email = (name or "").strip()[:80], (email or "").strip().lower()
    if len(name) < 2:
        raise AppError("Ismingizni kiriting (kamida 2 harf).")
    if not EMAIL_RE.match(email):
        raise AppError("Email manzil noto'g'ri.")
    if len(password or "") < 8:
        raise AppError("Parol kamida 8 belgidan iborat bo'lsin.")
    if not (re.search(r"[A-Za-z]", password) and re.search(r"\d", password)):
        raise AppError("Parolda kamida bitta harf va bitta raqam bo'lsin.")
    try:
        # Admin API: email tasdiqlash xati kerak bo'lmasligi uchun foydalanuvchi darhol tasdiqlangan holda yaratiladi.
        http_json("POST", auth_url("/admin/users"), sb_headers(), {
            "email": email,
            "password": password,
            "email_confirm": True,
            "user_metadata": {"full_name": name},
        })
    except AppError as e:
        if e.upstream == 422 or "already" in str(e):
            raise AppError("Bu email bilan allaqachon ro'yxatdan o'tilgan. Kirish bo'limidan foydalaning.", 409)
        raise
    return auth_login(email, password)


def auth_login(email: str, password: str) -> dict:
    require_supabase()
    email = (email or "").strip().lower()
    if not email or not password:
        raise AppError("Email va parolni kiriting.")
    try:
        return http_json("POST", auth_url("/token?grant_type=password"), sb_headers(), {"email": email, "password": password})
    except AppError as e:
        if e.upstream in (400, 401):
            raise AppError("Email yoki parol noto'g'ri.", 401)
        if e.upstream == 429:
            raise AppError("Juda ko'p urinish. Birozdan keyin qayta urinib ko'ring.", 429)
        raise


def auth_refresh(refresh_token: str):
    try:
        return http_json("POST", auth_url("/token?grant_type=refresh_token"), sb_headers(), {"refresh_token": refresh_token})
    except AppError:
        return None


def auth_user(access_token: str):
    now = time.time()
    with _user_cache_lock:
        hit = _user_cache.get(access_token)
        if hit and hit[1] > now:
            return hit[0]
    try:
        headers = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {access_token}"}
        user = http_json("GET", auth_url("/user"), headers)
    except AppError:
        return None
    if not user or not user.get("id"):
        return None
    with _user_cache_lock:
        if len(_user_cache) > 5000:
            _user_cache.clear()
        _user_cache[access_token] = (user, now + USER_CACHE_SECONDS)
    return user


def auth_logout(access_token: str) -> None:
    with _user_cache_lock:
        _user_cache.pop(access_token, None)
    try:
        headers = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {access_token}"}
        http_json("POST", auth_url("/logout"), headers)
    except AppError:
        pass


# ----------------------------------------------------------- core actions
SUPPORTED_TYPES = GEMINI_NATIVE_TYPES | {DOCX_TYPE, XLSX_TYPE}


def normalize_mime(mime: str, file_name: str) -> str:
    mime = (mime or "").lower().strip()
    if mime == "image/jpg":
        mime = "image/jpeg"
    if mime in ("", "application/octet-stream"):
        mime = mimetypes.guess_type(file_name)[0] or "application/octet-stream"
    return mime


def clean_name(payload: dict) -> str:
    return (payload.get("fileName") or "fayl").strip()[:200] or "fayl"


def create_upload(uid: str, payload: dict) -> dict:
    """1-qadam: fayl uchun joy ajratib, brauzerga yuklash havolasini beradi.
    (Fayl serverdan o'tmaydi — Vercel'ning 4.5 MB so'rov chegarasi muammo bo'lmaydi.)"""
    require_supabase()
    file_name = clean_name(payload)
    mime = normalize_mime(payload.get("mimeType"), file_name)
    size = int(payload.get("size") or 0)
    if mime not in SUPPORTED_TYPES:
        raise AppError(f"Bu fayl turi qo'llab-quvvatlanmaydi: {mime}")
    if size <= 0:
        raise AppError("Fayl bo'sh.")
    if size > MAX_FILE_MB * 1024 * 1024:
        raise AppError(f"Fayl hajmi {MAX_FILE_MB} MB dan oshmasligi kerak.")
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", file_name) or "fayl"
    path = f"{uid}/{datetime.now(timezone.utc):%Y/%m/%d}/{uuid.uuid4().hex}_{safe_name}"
    return {"path": path, "uploadUrl": sb_sign_upload(path), "mimeType": mime}


STORAGE_PATH_RE = re.compile(r"^[0-9a-f-]{36}/\d{4}/\d{2}/\d{2}/[0-9a-f]{32}_[A-Za-z0-9._-]+$")


def process_upload(uid: str, payload: dict) -> dict:
    """2-qadam: Storage'ga yuklangan faylni o'qib, tahlil qiladi va bazaga yozadi."""
    require_supabase()
    file_name = clean_name(payload)
    storage_path = payload.get("path") or ""
    if not STORAGE_PATH_RE.match(storage_path) or not storage_path.startswith(uid + "/"):
        raise AppError("Fayl yo'li noto'g'ri.", 403)
    try:
        content = sb_download(storage_path)
    except AppError:
        raise AppError("Yuklangan fayl topilmadi. Qayta yuklab ko'ring.", 404)
    if not content:
        raise AppError("Fayl bo'sh.")
    if len(content) > MAX_FILE_MB * 1024 * 1024:
        sb_remove(storage_path)
        raise AppError(f"Fayl hajmi {MAX_FILE_MB} MB dan oshmasligi kerak.")
    mime = normalize_mime(payload.get("mimeType"), file_name)

    row = {
        "user_id": uid,
        "file_name": file_name,
        "mime_type": mime,
        "file_size": len(content),
        "storage_path": storage_path,
        "model": GEMINI_MODEL,
    }
    try:
        result, used_model = gemini_extract(content, mime, file_name)
        row["model"] = used_model
        entities = result.get("entities") or {}
        row.update(
            status="done",
            doc_type=result.get("doc_type"),
            title=result.get("title"),
            language=result.get("language"),
            summary=result.get("summary"),
            key_fields=result.get("key_fields") or [],
            entities=entities,
            tables=result.get("tables") or [],
            extracted_text=result.get("extracted_text"),
            raw_result=result,
        )
    except AppError as e:
        row.update(status="error", error=str(e))

    saved = sb_rest("POST", "", row, prefer="return=representation")
    saved = saved[0] if isinstance(saved, list) and saved else row
    if saved.get("status") == "error":
        raise AppError(saved.get("error") or "Tahlil muvaffaqiyatsiz", 502)
    return saved


LIST_COLUMNS = "id,created_at,file_name,mime_type,file_size,doc_type,title,summary,status"


def list_documents(uid: str, q: str) -> list:
    require_supabase()
    params = [("user_id", f"eq.{uid}"), ("select", LIST_COLUMNS), ("order", "created_at.desc"), ("limit", "200")]
    q = re.sub(r"[,()*%]", " ", q or "").strip()
    if q:
        pat = f"*{q}*"
        params.append(
            ("or", f"(title.ilike.{pat},summary.ilike.{pat},file_name.ilike.{pat},doc_type.ilike.{pat},extracted_text.ilike.{pat})")
        )
    return sb_rest("GET", "?" + urllib.parse.urlencode(params)) or []


def get_document(uid: str, doc_id: str) -> dict:
    require_supabase()
    rows = sb_rest("GET", "?" + urllib.parse.urlencode([("id", f"eq.{doc_id}"), ("user_id", f"eq.{uid}"), ("select", "*")]))
    if not rows:
        raise AppError("Hujjat topilmadi.", 404)
    return rows[0]


def delete_document(uid: str, doc_id: str) -> None:
    doc = get_document(uid, doc_id)
    if doc.get("storage_path"):
        try:
            sb_remove(doc["storage_path"])
        except AppError:
            pass
    sb_rest("DELETE", "?" + urllib.parse.urlencode([("id", f"eq.{doc_id}"), ("user_id", f"eq.{uid}")]))


def stats(uid: str) -> dict:
    require_supabase()
    rows = sb_rest("GET", "?" + urllib.parse.urlencode([("user_id", f"eq.{uid}"), ("select", "doc_type,file_size,status")])) or []
    by_type = {}
    for r in rows:
        k = r.get("doc_type") or "Noma'lum"
        by_type[k] = by_type.get(k, 0) + 1
    return {
        "total": len(rows),
        "total_bytes": sum(r.get("file_size") or 0 for r in rows),
        "by_type": sorted(by_type.items(), key=lambda kv: -kv[1]),
    }


# ----------------------------------------------------------------- server
UUID_RE = re.compile(r"^[0-9a-f-]{36}$")


class Handler(BaseHTTPRequestHandler):
    server_version = "HujjatTahlil/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    # --- cookies / session
    def cookies(self):
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie") or "")
        except Exception:  # noqa: BLE001
            pass
        return {k: v.value for k, v in c.items()}

    def is_https(self):
        return (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip() == "https"

    def queue_cookie(self, name, value, max_age):
        secure = "; Secure" if self.is_https() else ""
        self._out_cookies.append(
            f"{name}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax{secure}"
        )

    def set_session(self, session):
        self.queue_cookie(COOKIE_AT, session["access_token"], COOKIE_MAX_AGE)
        self.queue_cookie(COOKIE_RT, session["refresh_token"], COOKIE_MAX_AGE)

    def clear_session(self):
        self.queue_cookie(COOKIE_AT, "", 0)
        self.queue_cookie(COOKIE_RT, "", 0)

    def current_user(self):
        """Cookie'dagi tokenni tekshiradi, muddati o'tgan bo'lsa yangilaydi."""
        if self._user is not None:
            return self._user or None
        c = self.cookies()
        at, rt = c.get(COOKIE_AT), c.get(COOKIE_RT)
        user = auth_user(at) if at else None
        if not user and rt:
            session = auth_refresh(rt)
            if session and session.get("access_token"):
                self.set_session(session)
                user = session.get("user") or auth_user(session["access_token"])
        if not user and (at or rt):
            self.clear_session()
        self._user = user or False
        return user

    def require_user(self):
        user = self.current_user()
        if not user:
            raise AppError("Avval tizimga kiring.", 401)
        return user["id"]

    def end_with_cookies(self):
        for ck in self._out_cookies:
            self.send_header("Set-Cookie", ck)

    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_with_cookies()
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_with_cookies()
        self.end_headers()

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 256 * 1024:
            raise AppError("So'rov juda katta.", 413)
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            raise AppError("JSON noto'g'ri.")

    def route(self, method):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        # Vercel funksiyaga /api/index manzilini beradi; asl yo'l vercel.json'da __route sifatida keladi
        if "__route" in query:
            route = query.pop("__route")[0] or "/"
            if route == "/" or route.startswith("/api/"):
                path = route.rstrip("/") if route != "/" else "/"
        self._out_cookies, self._user = [], None
        try:
            # cookie bilan kelgan POST/DELETE boshqa saytdan bo'lmasin (CSRF)
            if method != "GET" and not self.same_origin():
                raise AppError("Ruxsat etilmagan so'rov manbasi.", 403)

            # ---- sahifalar (Vercel'da /app va /login CDN'dan beriladi, "/" esa shu yerga keladi)
            if method == "GET" and path == "/":
                return self.redirect("/app" if self.current_user() else "/login")
            if method == "GET" and path in ("/app", "/login"):
                return self.serve_static(path + ".html")

            # ---- auth
            if path.startswith("/api/auth/"):
                action = path.rsplit("/", 1)[-1]
                if method == "POST" and action in ("signup", "login"):
                    data = self.read_json()
                    if action == "signup":
                        session = auth_signup(data.get("name"), data.get("email"), data.get("password") or "")
                    else:
                        session = auth_login(data.get("email"), data.get("password") or "")
                    self.set_session(session)
                    return self.send_json({"user": public_user(session.get("user") or {})})
                if method == "POST" and action == "logout":
                    at = self.cookies().get(COOKIE_AT)
                    if at:
                        auth_logout(at)
                    self.clear_session()
                    return self.send_json({"ok": True})
                if method == "GET" and action == "me":
                    user = self.current_user()
                    if not user:
                        raise AppError("Tizimga kirilmagan.", 401)
                    return self.send_json({"user": public_user(user)})
                raise AppError("Topilmadi.", 404)

            if method == "GET" and path == "/api/health":
                return self.send_json({
                    "gemini": bool(GEMINI_API_KEY),
                    "supabase": bool(SUPABASE_URL and SUPABASE_KEY),
                    "model": GEMINI_MODEL,
                    "max_mb": MAX_FILE_MB,
                })
            if path.startswith("/api/"):
                uid = self.require_user()
            if method == "GET" and path == "/api/stats":
                return self.send_json(stats(uid))
            if method == "GET" and path == "/api/documents":
                return self.send_json(list_documents(uid, query.get("q", [""])[0]))
            if method == "POST" and path == "/api/uploads":
                return self.send_json(create_upload(uid, self.read_json()), 201)
            if method == "POST" and path == "/api/documents":
                return self.send_json(process_upload(uid, self.read_json()), 201)

            m = re.match(r"^/api/documents/([^/]+)(/file)?$", path)
            if m:
                doc_id, is_file = m.group(1), bool(m.group(2))
                if not UUID_RE.match(doc_id):
                    raise AppError("Noto'g'ri ID.", 400)
                if method == "GET" and is_file:
                    doc = get_document(uid, doc_id)
                    return self.send_json({"url": sb_signed_url(doc["storage_path"])})
                if method == "GET":
                    return self.send_json(get_document(uid, doc_id))
                if method == "DELETE":
                    delete_document(uid, doc_id)
                    return self.send_json({"ok": True})

            if method == "GET":
                return self.serve_static(path)
            raise AppError("Topilmadi.", 404)
        except AppError as e:
            msg = str(e)
            if "user_id does not exist" in msg:
                msg = "Bazani yangilash kerak: Supabase SQL Editor'da supabase/002_users.sql ni ishga tushiring."
            self.send_json({"error": msg}, e.status)
        except Exception as e:  # noqa: BLE001
            self.log_message("Kutilmagan xato: %r", e)
            self.send_json({"error": f"Server xatosi: {e}"}, 500)

    def same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True  # brauzer bo'lmagan mijoz (curl) yoki eski brauzer
        return urllib.parse.urlparse(origin).netloc == self.headers.get("Host")

    def serve_static(self, path):
        rel = path.lstrip("/")
        target = (STATIC_DIR / rel).resolve()
        if STATIC_DIR not in target.parents or not target.is_file():
            raise AppError("Topilmadi.", 404)
        body = target.read_bytes()
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_with_cookies()
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_DELETE(self):
        self.route("DELETE")


def main():
    print(f"Gemini model: {GEMINI_MODEL}  | kalit: {'bor' if GEMINI_API_KEY else 'YO‘Q'}")
    print(f"Supabase: {SUPABASE_URL or 'SOZLANMAGAN'}")
    print(f"Ochish: http://localhost:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
