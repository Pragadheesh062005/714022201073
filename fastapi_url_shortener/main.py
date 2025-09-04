from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from typing import Optional, List
import os
import re
import sqlite3
import secrets
import string

from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, AnyHttpUrl, validator
import logging

APP_HOST = os.getenv("APP_HOST", "127.0.0.1")
APP_PORT = int(os.getenv("APP_PORT", "8000"))
DB_PATH = os.getenv("DB_PATH", "./data.db")
LOG_DIR = os.getenv("LOG_DIR", "./logs")
SHORTCODE_LENGTH = int(os.getenv("SHORTCODE_LENGTH", "6"))
DEFAULT_VALIDITY_MIN = int(os.getenv("DEFAULT_VALIDITY_MIN", "30"))

os.makedirs(LOG_DIR, exist_ok=True)
parent = os.path.dirname(DB_PATH)
if parent:
    os.makedirs(parent, exist_ok=True)
logging.basicConfig(filename=os.path.join(LOG_DIR, "app.log"), level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger("urlshortener")

@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()

def init_db():
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS shorturls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shortcode TEXT UNIQUE NOT NULL,
                original_url TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expiry TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS clicks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shortcode TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                referrer TEXT,
                geo TEXT,
                FOREIGN KEY(shortcode) REFERENCES shorturls(shortcode)
            )
            """
        )

class CreateShortURLRequest(BaseModel):
    url: AnyHttpUrl
    validity: Optional[int] = None
    shortcode: Optional[str] = None

    @validator("shortcode")
    def validate_shortcode(cls, v):
        if v is None:
            return v
        if not re.fullmatch(r"[A-Za-z0-9]+", v):
            raise ValueError("shortcode must be alphanumeric")
        if not (3 <= len(v) <= 30):
            raise ValueError("shortcode length must be between 3 and 30")
        return v

class ClickEvent(BaseModel):
    timestamp: str
    referrer: Optional[str] = None
    geoLocation: Optional[str] = None

class ShortURLStats(BaseModel):
    originalUrl: str
    shortLink: str
    expiry: str
    createdAt: str
    clickCount: int
    clicks: List[ClickEvent]

ALPHANUM = string.ascii_lowercase + string.digits

def now_utc_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

def gen_shortcode() -> str:
    return "".join(secrets.choice(ALPHANUM) for _ in range(SHORTCODE_LENGTH))

def build_short_link(request: Request, shortcode: str) -> str:
    base = str(request.base_url).rstrip("/")
    return f"{base}/{shortcode}"

def ensure_unique_shortcode(s: Optional[str]) -> str:
    with get_conn() as conn:
        if s:
            cur = conn.execute("SELECT 1 FROM shorturls WHERE shortcode = ?", (s,))
            if cur.fetchone():
                raise HTTPException(status_code=409, detail="shortcode already exists")
            return s
        while True:
            candidate = gen_shortcode()
            cur = conn.execute("SELECT 1 FROM shorturls WHERE shortcode = ?", (candidate,))
            if not cur.fetchone():
                return candidate

app = FastAPI(title="URL Shortener Microservice", version="1.0.2")

@app.middleware("http")
async def logging_middleware(request: Request, call_next):
    start = datetime.now(timezone.utc)
    try:
        body = await request.body()
    except Exception:
        body = b""
    try:
        response: Response = await call_next(request)
        elapsed_ms = (datetime.now(timezone.utc) - start).total_seconds() * 1000
        logger.info("method=%s path=%s status=%s time=%.2fms size=%dB", request.method, request.url.path, getattr(response, "status_code", None), elapsed_ms, len(body) if body is not None else 0)
        return response
    except Exception as e:
        logger.exception("error: %s", str(e))
        return JSONResponse(status_code=500, content={"detail": "internal server error"})

@app.post("/shorturls", status_code=status.HTTP_201_CREATED)
async def create_short_url(payload: CreateShortURLRequest, request: Request):
    init_db()
    shortcode = ensure_unique_shortcode(payload.shortcode)
    validity_min = payload.validity if payload.validity is not None else DEFAULT_VALIDITY_MIN
    if not isinstance(validity_min, int) or validity_min <= 0:
        raise HTTPException(status_code=422, detail="validity must be a positive integer")
    created_at_dt = datetime.now(timezone.utc)
    expiry_dt = created_at_dt + timedelta(minutes=validity_min)
    created_at = created_at_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    expiry = expiry_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    with get_conn() as conn:
        conn.execute("INSERT INTO shorturls (shortcode, original_url, created_at, expiry) VALUES (?, ?, ?, ?)", (shortcode, str(payload.url), created_at, expiry))
    return {"shortLink": build_short_link(request, shortcode), "expiry": expiry}

@app.get("/shorturls/{shortcode}", response_model=ShortURLStats)
async def get_stats(shortcode: str, request: Request):
    init_db()
    with get_conn() as conn:
        cur = conn.execute("SELECT shortcode, original_url, created_at, expiry FROM shorturls WHERE shortcode = ?", (shortcode,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="shortcode not found")
        cur2 = conn.execute("SELECT timestamp, referrer, geo FROM clicks WHERE shortcode = ? ORDER BY id ASC", (shortcode,))
        clicks = [{"timestamp": r["timestamp"], "referrer": r["referrer"], "geoLocation": r["geo"]} for r in cur2.fetchall()]
    return ShortURLStats(originalUrl=row["original_url"], shortLink=build_short_link(request, shortcode), expiry=row["expiry"], createdAt=row["created_at"], clickCount=len(clicks), clicks=clicks)

@app.get("/{shortcode}")
async def redirect(shortcode: str, request: Request):
    init_db()
    with get_conn() as conn:
        cur = conn.execute("SELECT original_url, expiry FROM shorturls WHERE shortcode = ?", (shortcode,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="shortcode not found")
        try:
            expiry = datetime.fromisoformat(row["expiry"].replace("Z", "+00:00"))
        except Exception:
            raise HTTPException(status_code=500, detail="invalid expiry stored for shortcode")
        now = datetime.now(timezone.utc)
        if now >= expiry:
            raise HTTPException(status_code=410, detail="short link expired")
        referrer = request.headers.get("referer")
        geo = request.headers.get("CF-IPCountry") or request.headers.get("X-Country") or "Unknown"
        timestamp = now_utc_iso()
        conn.execute("INSERT INTO clicks (shortcode, timestamp, referrer, geo) VALUES (?, ?, ?, ?)", (shortcode, timestamp, referrer, geo))
        return RedirectResponse(url=row["original_url"], status_code=status.HTTP_307_TEMPORARY_REDIRECT)

if __name__ == "__main__":
    init_db()
    import uvicorn
    uvicorn.run(app, host=APP_HOST, port=APP_PORT, reload=True)
