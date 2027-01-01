import hmac
import os
import re
import time
import urllib.parse
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from telethon import TelegramClient
from telethon.tl.types import DocumentAttributeFilename
import uvicorn

API_ID = os.environ.get("TELEGRAM_API_ID")
API_HASH = os.environ.get("TELEGRAM_API_HASH")
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
STREAMER_SECRET = os.environ.get("STREAMER_SECRET", "").strip()

ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get(
        "ALLOWED_ORIGINS",
        "https://www.premiumtechs.linkpc.net,https://premiumtechs.linkpc.net",
    ).split(",")
    if origin.strip()
]

ALLOWED_CHAT_IDS = {
    int(cid.strip())
    for cid in os.environ.get("TELEGRAM_CHANNEL_ID", "-1001423595432").split(",")
    if cid.strip()
}

RATE_LIMIT_MAX_REQUESTS = int(os.environ.get("RATE_LIMIT_MAX_REQUESTS", "30"))
RATE_LIMIT_WINDOW_SECONDS = int(os.environ.get("RATE_LIMIT_WINDOW_SECONDS", "60"))
_rate_limit_buckets: dict[str, deque[float]] = defaultdict(deque)

client: Optional[TelegramClient] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global client
    if not API_ID or not API_HASH or not BOT_TOKEN:
        print("WARNING: TELEGRAM_API_ID, TELEGRAM_API_HASH, or TELEGRAM_BOT_TOKEN missing from environment variables!")
    else:
        try:
            print("Connecting to Telegram MTProto...")
            client = TelegramClient("appstore_bot_session", int(API_ID), API_HASH)
            await client.start(bot_token=BOT_TOKEN)
            me = await client.get_me()
            print(f"Telegram MTProto Connected (ID: {me.id})")
        except Exception as e:
            print(f"Error starting Telegram client: {e}")
    yield
    if client and client.is_connected():
        print("Disconnecting Telegram client...")
        await client.disconnect()


# Disable OpenAPI/Swagger endpoints in production (F-06)
app = FastAPI(
    title="Premium Techs AppStore - Telegram MTProto Streamer",
    version="2.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

# Explicit origin allowlist with allow_credentials=False (never '*' + credentials; F-06)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "HEAD"],
    allow_headers=["Range", "X-Streamer-Secret"],
    expose_headers=["Content-Range", "Content-Length", "Accept-Ranges", "Content-Disposition"],
)


def check_rate_limit(request: Request) -> None:
    forwarded = request.headers.get("X-Forwarded-For", "")
    client_ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "unknown")
    now = time.monotonic()
    bucket = _rate_limit_buckets[client_ip]
    cutoff = now - RATE_LIMIT_WINDOW_SECONDS
    while bucket and bucket[0] < cutoff:
        bucket.popleft()
    if len(bucket) >= RATE_LIMIT_MAX_REQUESTS:
        raise HTTPException(status_code=429, detail="Too many requests")
    bucket.append(now)


def verify_streamer_secret(request: Request) -> None:
    """Require shared X-Streamer-Secret header between Worker and Streamer (fail-closed)."""
    if not STREAMER_SECRET:
        raise HTTPException(status_code=503, detail="Streamer authentication is not configured.")
    provided = request.headers.get("X-Streamer-Secret", "")
    if not provided or not hmac.compare_digest(provided, STREAMER_SECRET):
        raise HTTPException(status_code=401, detail="Unauthorized")


def normalize_chat_id(chat_id: int | str) -> int:
    s = str(chat_id).strip()
    if not re.match(r"^-?\d{5,20}$", s):
        raise HTTPException(status_code=400, detail="Invalid chat_id format.")
    if s.startswith("-100"):
        return int(s)
    if s.startswith("-"):
        return int(s)
    if len(s) >= 9:
        return int(f"-100{s}")
    return int(s)


async def stream_telegram_file(chat_id: int | str, message_id: int, filename: Optional[str], request: Request):
    verify_streamer_secret(request)
    check_rate_limit(request)

    if not client or not client.is_connected():
        raise HTTPException(status_code=503, detail="Streaming service unavailable.")

    norm_chat = normalize_chat_id(chat_id)
    if norm_chat not in ALLOWED_CHAT_IDS:
        raise HTTPException(status_code=403, detail="Forbidden chat_id.")

    if message_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid message_id.")

    try:
        try:
            entity = await client.get_entity(norm_chat)
        except Exception:
            entity = norm_chat
        message = await client.get_messages(entity, ids=int(message_id))
    except Exception:
        raise HTTPException(status_code=404, detail="Failed to find message.")

    if not message or not message.media:
        raise HTTPException(status_code=404, detail="Message or file attachment not found.")

    document = getattr(message.media, "document", None)
    if not document:
        raise HTTPException(status_code=400, detail="Target message does not contain a document.")

    total_size = document.size
    mime_type = document.mime_type or "application/vnd.android.package-archive"

    if not filename:
        for attr in document.attributes:
            if isinstance(attr, DocumentAttributeFilename):
                filename = attr.file_name
                break
    if not filename:
        filename = f"app_{message_id}.apk"

    filename = re.sub(r"[\r\n\x00/\\]", "_", filename).strip()[:180] or f"app_{message_id}.apk"
    safe_ascii_name = re.sub(r"[^a-zA-Z0-9_\-\.]", "_", filename)
    encoded_utf8_name = urllib.parse.quote(filename)
    content_disposition = f'attachment; filename="{safe_ascii_name}"; filename*=UTF-8\'\'{encoded_utf8_name}'

    range_header = request.headers.get("Range")
    status_code = 200
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Type": mime_type,
        "Content-Disposition": content_disposition,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "sandbox",
    }

    offset = 0
    length = total_size

    if range_header:
        range_match = re.match(r"bytes=(\d+)-(\d*)$", range_header.strip())
        if range_match:
            start = int(range_match.group(1))
            end_str = range_match.group(2)
            end = int(end_str) if end_str else total_size - 1

            if start >= total_size or end < start:
                raise HTTPException(
                    status_code=416,
                    detail="Requested Range Not Satisfiable",
                    headers={"Content-Range": f"bytes */{total_size}"},
                )

            end = min(end, total_size - 1)
            offset = start
            length = end - start + 1
            status_code = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{total_size}"

    headers["Content-Length"] = str(length)
    chunk_size = 1024 * 1024

    async def file_stream_generator():
        try:
            async for chunk in client.iter_download(
                document,
                offset=offset,
                limit=length,
                chunk_size=chunk_size,
            ):
                yield chunk
        except Exception as err:
            print(f"Streaming error for msg {message_id}: {err}")

    return StreamingResponse(
        file_stream_generator(),
        status_code=status_code,
        headers=headers,
    )


@app.get("/")
async def home():
    return JSONResponse(
        {"service": "appstore-streamer", "status": "ok"},
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )


@app.get("/health")
async def health():
    is_online = bool(client and client.is_connected())
    return JSONResponse(
        {"status": "ok" if is_online else "degraded"},
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )


@app.get("/download/{chat_id}/{message_id}")
async def download_by_path(chat_id: str, message_id: int, request: Request, filename: Optional[str] = None):
    return await stream_telegram_file(chat_id, message_id, filename, request)


@app.get("/download")
async def download_by_query(
    request: Request,
    chat_id: Optional[str] = None,
    msg_id: Optional[int] = None,
    id: Optional[int] = None,
    filename: Optional[str] = None,
):
    target_msg_id = msg_id or id
    if not chat_id or not target_msg_id:
        raise HTTPException(status_code=400, detail="Missing required parameters: 'chat_id' and 'id' (or 'msg_id').")
    return await stream_telegram_file(chat_id, target_msg_id, filename, request)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 3000))
    uvicorn.run(app, host="0.0.0.0", port=port)
