import asyncio
import hashlib
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import edge_tts
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from config import settings
from news_bot import NewsBot
from scanner import (
    MemecoinScanner,
    build_audit_tts_text,
    build_safe_gem_tts_text,
    generate_ai_verdict,
)
from youtube_chat import YouTubeChatListener, generate_chat_ai_reply

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("memecoin.main")


class ConnectionManager:
    def __init__(self) -> None:
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active_connections.append(websocket)
        logger.info(
            "WebSocket client connected (%d active)", len(self.active_connections)
        )

    def disconnect(self, websocket: WebSocket) -> None:
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
            logger.info(
                "WebSocket client disconnected (%d active)",
                len(self.active_connections),
            )

    async def broadcast(self, message: dict[str, Any]) -> None:
        if not self.active_connections:
            return
        stale: list[WebSocket] = []
        for connection in list(self.active_connections):
            try:
                await connection.send_json(message)
            except Exception:  # noqa: BLE001
                stale.append(connection)
        for s in stale:
            self.disconnect(s)


ws_manager = ConnectionManager()
news_bot = NewsBot()
scanner = MemecoinScanner(news_bot=news_bot)
youtube_chat_listener = YouTubeChatListener()


async def generate_tts_audio(text: str, prefix: str = "gem") -> str | None:
    """
    Uses `edge-tts` to synthesize a short MP3 audio alert for new SAFE gems or !check results.
    Returns the relative audio endpoint path `/api/audio/{filename}` if successful.
    """
    if not settings.TTS_ENABLED or not text.strip():
        return None

    cache_key = f"{settings.TTS_VOICE}:{settings.TTS_RATE}:{settings.TTS_VOLUME}:{text}"
    digest = hashlib.sha1(cache_key.encode("utf-8")).hexdigest()[:10]
    filename = f"{prefix}_{digest}.mp3"
    filepath = settings.AUDIO_DIR / filename

    if filepath.exists() and filepath.stat().st_size > 0:
        return f"/api/audio/{filename}"

    try:
        communicate = edge_tts.Communicate(
            text=text,
            voice=settings.TTS_VOICE,
            rate=settings.TTS_RATE,
            volume=settings.TTS_VOLUME,
        )
        await asyncio.wait_for(communicate.save(str(filepath)), timeout=8.0)
        if filepath.exists() and filepath.stat().st_size > 0:
            return f"/api/audio/{filename}"
    except Exception as exc:  # noqa: BLE001
        logger.warning("edge-tts generation skipped/failed: %s", exc)
    return None


def build_whale_alert_tts_text(alert: dict[str, Any]) -> str:
    if alert.get("tts_text"):
        return str(alert["tts_text"])
    symbol = alert.get("symbol", "Token")
    amount = round(float(alert.get("volume_5m") or 0.0))
    return (
        f"Whale alert on {symbol}! "
        f"A massive buy order of {amount} dollars just hit the pool."
    )


async def handle_scan_cycle_result(result: dict[str, list[dict[str, Any]]]) -> None:
    tokens = result.get("tokens", [])
    new_safe_gems = result.get("new_safe_gems", [])
    whale_alerts = result.get("whale_alerts", [])

    # 1. Broadcast general scan update
    if tokens:
        await ws_manager.broadcast(
            {
                "type": "SCAN_UPDATE",
                "tokens": scanner.tokens,
                "stats": scanner.stats,
                "timestamp": datetime.now(UTC).isoformat(),
            }
        )

    # 2. For each new NO MAJOR FLAGS token, generate TTS and broadcast SAFE_GEM focus update
    for gem in new_safe_gems[:2]:
        gem_payload = dict(gem)
        if float(
            gem_payload.get("liquidity_usd") or 0.0
        ) >= 5000.0 and not gem_payload.get("ai_verdict"):
            verdict = await generate_ai_verdict(gem_payload)
            gem_payload["ai_verdict"] = verdict
            gem_payload["summary"] = verdict
        tts_text = build_safe_gem_tts_text(gem_payload)
        audio_path = await generate_tts_audio(
            tts_text, prefix=f"scan_{gem.get('symbol', 'tok').lower()}"
        )
        gem_payload["tts_text"] = tts_text
        gem_payload["audio_url"] = audio_path
        await ws_manager.broadcast(
            {
                "type": "SAFE_GEM",
                "token": gem_payload,
                "ai_verdict": gem_payload.get("ai_verdict"),
                "tts_text": tts_text,
                "audio_url": audio_path,
                "timestamp": datetime.now(UTC).isoformat(),
            }
        )

    # 3. Broadcast any WHALE BUY alerts with TTS audio commentary
    for alert in whale_alerts:
        tts_text = build_whale_alert_tts_text(alert)
        audio_path = await generate_tts_audio(
            tts_text, prefix=f"whale_{alert.get('symbol', 'sol').lower()}"
        )
        alert_payload = dict(alert)
        alert_payload["tts_text"] = tts_text
        alert_payload["audio_url"] = audio_path
        await ws_manager.broadcast(
            {
                "type": "WHALE_ALERT",
                "alert": alert_payload,
                "tts_text": tts_text,
                "audio_url": audio_path,
                "timestamp": datetime.now(UTC).isoformat(),
            }
        )


async def handle_news_broadcast(news_item: dict[str, Any]) -> None:
    await ws_manager.broadcast(
        {
            "type": "BREAKING_NEWS",
            "news": news_item,
            "timestamp": datetime.now(UTC).isoformat(),
        }
    )


async def handle_youtube_check_command(mint_address: str, author_name: str) -> None:
    await check_token_endpoint(mint_address, requested_by=author_name)


async def handle_youtube_ask_command(question: str, author_name: str) -> dict[str, Any]:
    answer = await generate_chat_ai_reply(question)
    tts_text = f"Question from {author_name}. {answer}"
    audio_url = await generate_tts_audio(tts_text, prefix="ask_reply")
    payload: dict[str, Any] = {
        "type": "AI_CHAT_REPLY",
        "author": author_name,
        "question": question,
        "answer": answer,
        "tts_text": tts_text,
        "audio_url": audio_url,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    await ws_manager.broadcast(payload)
    return payload


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Initial fetch before starting background loops
    scanner_task = asyncio.create_task(scanner.run_loop(handle_scan_cycle_result))
    news_task = asyncio.create_task(news_bot.run_loop(handle_news_broadcast))
    youtube_task = asyncio.create_task(
        youtube_chat_listener.run_loop(
            handle_youtube_check_command,
            handle_youtube_ask_command,
        )
    )
    yield
    scanner.stop()
    news_bot.stop()
    youtube_chat_listener.stop()
    scanner_task.cancel()
    news_task.cancel()
    youtube_task.cancel()


app = FastAPI(
    title="Crypto Memecoin Scanner 24/7 API",
    version="1.0.0",
    description="Real-time Solana Memecoin Scanner with DexScreener, RugCheck, Whale Alerts, Breaking News & Edge-TTS",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS if settings.CORS_ORIGINS != ["*"] else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
async def health_check() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "memecoin-scanner-24-7",
        "active_ws_clients": len(ws_manager.active_connections),
        "tokens_cached": len(scanner.tokens),
        "stats": scanner.stats,
        "timestamp": datetime.now(UTC).isoformat(),
    }


def select_focus_token() -> dict[str, Any] | None:
    """Spotlight focus: never a blocked (NSFW) token."""
    for candidate in (scanner.latest_audit, scanner.latest_safe_gem):
        if candidate and not candidate.get("is_blocked"):
            return candidate
    return next((t for t in scanner.tokens if not t.get("is_blocked")), None)


@app.get("/api/state")
async def get_initial_state() -> dict[str, Any]:
    focus = select_focus_token()
    return {
        "tokens": scanner.tokens,
        "focus_token": focus,
        "latest_safe_gem": scanner.latest_safe_gem,
        "latest_audit": scanner.latest_audit,
        "news": news_bot.recent_news[:15],
        "whale_alerts": news_bot.whale_alerts[:15],
        "stats": scanner.stats,
        "timestamp": datetime.now(UTC).isoformat(),
    }


@app.post("/api/check/{token_address}")
async def check_token_endpoint(
    token_address: str,
    requested_by: str | None = None,
) -> dict[str, Any]:
    """
    On-demand audit endpoint triggered by `!check <token_address>` from YouTube Live Chat or UI.
    Queries DexScreener + RugCheck, synthesizes TTS audio, and broadcasts `TOKEN_AUDIT`
    (including optional `requested_by`) to all connected WebSocket clients.
    """
    cleaned = token_address.strip()
    if len(cleaned) < 20 or len(cleaned) > 64:
        raise HTTPException(status_code=400, detail="Invalid Solana token address.")

    audit_result = await scanner.audit_token_on_demand(cleaned)
    if requested_by:
        audit_result["requested_by"] = requested_by
    if not audit_result.get("ai_verdict"):
        audit_result["ai_verdict"] = await generate_ai_verdict(audit_result)
    symbol = audit_result.get("symbol", "TOKEN")
    tts_text = build_audit_tts_text(audit_result)
    audio_url = await generate_tts_audio(tts_text, prefix=f"check_{symbol.lower()}")
    audit_result["tts_text"] = tts_text
    audit_result["audio_url"] = audio_url

    event_payload: dict[str, Any] = {
        "type": "TOKEN_AUDIT",
        "token": audit_result,
        "ai_verdict": audit_result.get("ai_verdict"),
        "tts_text": tts_text,
        "audio_url": audio_url,
        "requested_by": requested_by,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    await ws_manager.broadcast(event_payload)
    return event_payload


@app.get("/api/audio/{filename}")
async def get_audio_file(filename: str) -> FileResponse:
    safe_name = Path(filename).name
    filepath = settings.AUDIO_DIR / safe_name
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Audio file not found")
    return FileResponse(path=str(filepath), media_type="audio/mpeg")


@app.websocket("/ws/live")
async def websocket_live(websocket: WebSocket) -> None:
    await ws_manager.connect(websocket)
    try:
        # Immediately push current state upon connection
        await websocket.send_json(
            {
                "type": "INITIAL_STATE",
                "tokens": scanner.tokens,
                "focus_token": scanner.latest_audit
                or scanner.latest_safe_gem
                or (scanner.tokens[0] if scanner.tokens else None),
                "news": news_bot.recent_news[:15],
                "whale_alerts": news_bot.whale_alerts[:15],
                "stats": scanner.stats,
                "timestamp": datetime.now(UTC).isoformat(),
            }
        )
        while True:
            data = await websocket.receive_json()
            # Support interactive commands over WebSocket too (e.g. {"action": "check", "mint": "..."})
            if isinstance(data, dict) and data.get("action") == "check":
                mint = str(data.get("mint") or "").strip()
                if len(mint) >= 20:
                    await check_token_endpoint(mint)
            elif isinstance(data, dict) and data.get("action") == "ask":
                question = str(data.get("question") or "").strip()
                author = str(data.get("author") or "LiveViewer").strip()
                if question:
                    accepted = youtube_chat_listener.process_ask_message(
                        f"!ask {question}" if not question.lower().startswith("!ask") else question,
                        author,
                    )
                    if accepted is not None:
                        await handle_youtube_ask_command(accepted[0], accepted[1])
            elif isinstance(data, dict) and data.get("action") == "ping":
                await websocket.send_json(
                    {"type": "PONG", "timestamp": datetime.now(UTC).isoformat()}
                )
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception:  # noqa: BLE001
        ws_manager.disconnect(websocket)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=settings.BACKEND_HOST,
        port=settings.BACKEND_PORT,
        reload=False,
    )
