import asyncio
import logging
import re
import time
from collections.abc import Callable, Coroutine
from typing import Any

import httpx

from config import settings

try:
    import pytchat
except ImportError:  # pragma: no cover
    pytchat = None  # type: ignore[assignment]

logger = logging.getLogger("memecoin.youtube_chat")

# Valid Solana Mint address: 32 to 44 Base58 characters (no 0, O, I, l)
SOLANA_CHECK_CMD_RE = re.compile(
    r"^!check\s+([1-9A-HJ-NP-Za-km-z]{32,44})(?:\s+.*)?$",
    re.IGNORECASE,
)

# Explicit !ask command
ASK_CMD_RE = re.compile(r"^!ask\s+(.+)$", re.IGNORECASE)

# Relevant Solana / Scanner / RugCheck / Liquidity / Trading Bot keywords
TOPIC_KEYWORDS_RE = re.compile(
    r"\b(solana|sol|memecoin|memecoins|scanner|rug|rugcheck|liquidity|lp|lock|locked|"
    r"honeypot|mint|freeze|whale|volume|dexscreener|photon|trojan|token|tokens|ca|"
    r"contract|audit|gem|gems|sniper|slippage|fdv|mcap|bot|bots|pool|burn|dev|holders)\b",
    re.IGNORECASE,
)

CHAT_ASSISTANT_SYSTEM_PROMPT = (
    "You are the Crypto Velocity Live Stream Assistant. Answer ONLY questions about "
    "the live Solana memecoin scanner, rug checks, liquidity, and the Photon/Trojan trading bots. "
    "Keep answers under 20 words in plain text. If asked anything off-topic, reply strictly: "
    "'Ask me about Solana tokens or type !check + CA.'"
)

OFF_TOPIC_STRICT_REPLY = "Ask me about Solana tokens or type !check + CA."


def parse_check_command(message: str) -> str | None:
    """
    Parses a YouTube Live Chat message for `!check <solana_mint_address>`.
    Returns the 32-44 character Base58 Solana token address if valid, else None.
    """
    if not message or not isinstance(message, str):
        return None
    match = SOLANA_CHECK_CMD_RE.match(message.strip())
    if not match:
        return None
    return match.group(1)


def is_on_topic_solana_question(question: str) -> bool:
    """
    Checks whether a question contains relevant Solana/scanner/rug/liquidity/bot keywords.
    Used to filter out unrelated chat noise BEFORE calling the Gemini API.
    """
    if not question or not isinstance(question, str):
        return False
    return bool(TOPIC_KEYWORDS_RE.search(question))


def parse_ask_command(message: str) -> str | None:
    """
    Parses a YouTube Live Chat message for `!ask <question>` or an on-topic Solana question.
    Ignores `!check` commands and ignores all off-topic messages BEFORE calling Gemini.
    """
    if not message or not isinstance(message, str):
        return None
    cleaned = message.strip()
    if not cleaned or SOLANA_CHECK_CMD_RE.match(cleaned):
        return None

    ask_match = ASK_CMD_RE.match(cleaned)
    if ask_match:
        question = ask_match.group(1).strip()
        if is_on_topic_solana_question(question):
            return question
        return None

    # Optional natural chat question containing Solana/scanner/rug/liquidity keywords
    if "?" in cleaned and is_on_topic_solana_question(cleaned):
        return cleaned

    return None


def _build_fallback_chat_answer(question: str) -> str:
    q_lower = question.lower()
    if not is_on_topic_solana_question(question):
        return OFF_TOPIC_STRICT_REPLY
    if "honeypot" in q_lower:
        return "A honeypot blocks token selling via malicious contract rules. RugCheck detects freeze authority and sell traps."
    if "lock" in q_lower or "liquidity" in q_lower or "lp" in q_lower:
        return "LP lock burns or locks pool tokens so developers cannot pull Solana liquidity and rug pull buyers."
    if "photon" in q_lower or "trojan" in q_lower or "bot" in q_lower:
        return "Scan the bottom-left QR code to snipe Solana launches with Photon on PC or Trojan on Telegram."
    if "rug" in q_lower or "safe" in q_lower or "audit" in q_lower:
        return "RugCheck audits mint authority, freeze risk, holder concentration, and LP lock percentage on every Solana token."
    return "Type !check followed by any Solana contract address for a live RugCheck audit and chart spotlight."


async def generate_chat_ai_reply(question: str) -> str:
    """
    Calls Google Gemini 2.5 Flash with the strict Crypto Velocity Live Stream Assistant
    system prompt (< 20 words, plain text). Filters off-topic prompts before calling the API.
    """
    if not is_on_topic_solana_question(question):
        return OFF_TOPIC_STRICT_REPLY

    fallback = _build_fallback_chat_answer(question)
    if not settings.GEMINI_API_KEY:
        return fallback

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.5-flash:generateContent?key={settings.GEMINI_API_KEY}"
    )
    payload = {
        "systemInstruction": {
            "parts": [{"text": CHAT_ASSISTANT_SYSTEM_PROMPT}],
        },
        "contents": [
            {
                "parts": [
                    {
                        "text": f"{CHAT_ASSISTANT_SYSTEM_PROMPT}\n\nViewer question: {question}"
                    }
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.25,
            "maxOutputTokens": 60,
        },
    }

    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
            candidates = data.get("candidates") or []
            if candidates:
                parts = ((candidates[0].get("content") or {}).get("parts")) or []
                raw_text = " ".join(
                    str(p.get("text") or "") for p in parts if isinstance(p, dict)
                ).strip()
                cleaned = " ".join(
                    raw_text.replace("*", "").replace("#", "").split()
                )
                if cleaned:
                    words = cleaned.split()
                    if len(words) > 22:
                        cleaned = " ".join(words[:20]).rstrip(".,;:") + "."
                    return cleaned
    except Exception as exc:  # noqa: BLE001
        logger.warning("Gemini chat reply fallback triggered: %s", exc)

    return fallback


class YouTubeChatListener:
    """
    Background YouTube Live Chat listener powered by `pytchat`.
    Listens for:
      1) `!check <token_address>` commands (20s cooldown)
      2) `!ask <question>` / on-topic Solana questions (15s global Gemini cooldown)
    """

    def __init__(
        self,
        cooldown_sec: float | None = None,
        ask_cooldown_sec: float = 15.0,
    ) -> None:
        self.cooldown_sec: float = float(
            cooldown_sec
            if cooldown_sec is not None
            else settings.YOUTUBE_CHECK_COOLDOWN_SEC
        )
        self.ask_cooldown_sec: float = float(ask_cooldown_sec)
        self._last_accepted_ts: float = 0.0
        self._last_ask_ts: float = 0.0
        self._running: bool = False

    def process_chat_message(
        self, message: str, author_name: str
    ) -> tuple[str, str] | None:
        """
        Validates a chat message against the `!check <mint>` pattern and enforces
        the anti-spam cooldown. Returns `(mint_address, clean_author)` when accepted.
        """
        mint = parse_check_command(message)
        if not mint:
            return None

        clean_author = (author_name or "YouTubeViewer").strip().lstrip(
            "@"
        ) or "YouTubeViewer"
        now = time.time()
        if (
            self._last_accepted_ts > 0.0
            and (now - self._last_accepted_ts) < self.cooldown_sec
        ):
            remaining = round(self.cooldown_sec - (now - self._last_accepted_ts), 1)
            logger.info(
                "Cooldown active (%ss left): ignoring !check %s from @%s",
                remaining,
                mint,
                clean_author,
            )
            return None

        self._last_accepted_ts = now
        return mint, clean_author

    def process_ask_message(
        self, message: str, author_name: str
    ) -> tuple[str, str] | None:
        """
        Validates a chat message for `!ask <question>` or on-topic Solana question,
        filtering out all unrelated/off-topic messages BEFORE calling Gemini and
        enforcing a 15-second global cooldown on Gemini calls.
        Returns `(question, clean_author)` when accepted.
        """
        question = parse_ask_command(message)
        if not question:
            return None

        clean_author = (author_name or "YouTubeViewer").strip().lstrip(
            "@"
        ) or "YouTubeViewer"
        now = time.time()
        if (
            self._last_ask_ts > 0.0
            and (now - self._last_ask_ts) < self.ask_cooldown_sec
        ):
            remaining = round(self.ask_cooldown_sec - (now - self._last_ask_ts), 1)
            logger.info(
                "Gemini 15s cooldown active (%ss left): ignoring !ask from @%s",
                remaining,
                clean_author,
            )
            return None

        self._last_ask_ts = now
        return question, clean_author

    @staticmethod
    def _create_chat_session(video_id: str) -> Any:
        try:
            return pytchat.create(video_id=video_id, interruptable=False)
        except TypeError:
            return pytchat.create(video_id=video_id)

    @staticmethod
    def _poll_chat_items(chat_obj: Any) -> list[tuple[str, str]]:
        data = chat_obj.get()
        items = getattr(data, "items", None)
        if items is None and hasattr(data, "sync_items"):
            items = data.sync_items()
        results: list[tuple[str, str]] = []
        for item in items or []:
            msg = str(getattr(item, "message", "") or "")
            author_obj = getattr(item, "author", None)
            author_name = str(getattr(author_obj, "name", "") or "YouTubeViewer")
            results.append((msg, author_name))
        return results

    async def run_loop(
        self,
        on_check_command: Callable[[str, str], Coroutine[Any, Any, Any]],
        on_ask_command: Callable[[str, str], Coroutine[Any, Any, Any]] | None = None,
    ) -> None:
        video_id = settings.YOUTUBE_VIDEO_ID.strip()
        if not video_id:
            logger.warning(
                "YOUTUBE_VIDEO_ID is not set; skipping YouTube Live Chat listener."
            )
            return

        if pytchat is None:
            logger.warning(
                "pytchat is not installed; skipping YouTube Live Chat listener."
            )
            return

        self._running = True
        logger.info(
            "Starting YouTube Live Chat listener for video_id=%s (check_cooldown=%ss, ask_cooldown=%ss)",
            video_id,
            int(self.cooldown_sec),
            int(self.ask_cooldown_sec),
        )

        while self._running:
            chat: Any = None
            try:
                chat = await asyncio.to_thread(self._create_chat_session, video_id)
                logger.info("Connected to YouTube Live Chat (video_id=%s)", video_id)

                while self._running and await asyncio.to_thread(chat.is_alive):
                    messages = await asyncio.to_thread(self._poll_chat_items, chat)
                    for msg_text, author_name in messages:
                        accepted_check = self.process_chat_message(
                            msg_text, author_name
                        )
                        if accepted_check is not None:
                            mint_addr, requester = accepted_check
                            logger.info(
                                "YouTube Live Chat !check triggered for %s by @%s",
                                mint_addr,
                                requester,
                            )
                            try:
                                await on_check_command(mint_addr, requester)
                            except Exception as exc:  # noqa: BLE001
                                logger.error(
                                    "Error executing YouTube !check for %s: %s",
                                    mint_addr,
                                    exc,
                                )
                            continue

                        if on_ask_command is not None:
                            accepted_ask = self.process_ask_message(
                                msg_text, author_name
                            )
                            if accepted_ask is not None:
                                question_text, requester = accepted_ask
                                logger.info(
                                    "YouTube Live Chat !ask triggered by @%s: %s",
                                    requester,
                                    question_text,
                                )
                                try:
                                    await on_ask_command(question_text, requester)
                                except Exception as exc:  # noqa: BLE001
                                    logger.error(
                                        "Error executing YouTube !ask for @%s: %s",
                                        requester,
                                        exc,
                                    )
                    await asyncio.sleep(1.5)

                if self._running:
                    logger.warning(
                        "YouTube Live Chat stream ended/dropped for video_id=%s; reconnecting in 5s...",
                        video_id,
                    )
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "YouTube Live Chat error for video_id=%s: %s. Reconnecting in 5s...",
                    video_id,
                    exc,
                )
            finally:
                if chat is not None and hasattr(chat, "terminate"):
                    try:
                        await asyncio.to_thread(chat.terminate)
                    except Exception as term_exc:  # noqa: BLE001
                        logger.debug("Chat terminate error: %s", term_exc)

            if self._running:
                await asyncio.sleep(5.0)

    def stop(self) -> None:
        self._running = False
