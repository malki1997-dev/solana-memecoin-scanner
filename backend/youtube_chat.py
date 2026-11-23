import asyncio
import logging
import re
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

import httpx

from config import settings

try:
    import pytchat
except ImportError:  # pragma: no cover
    pytchat = None  # type: ignore[assignment]

logger = logging.getLogger("memecoin.youtube_chat")
# httpx logs full request URLs at INFO, which would leak the API key into logs.
logging.getLogger("httpx").setLevel(logging.WARNING)

YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"
QUOTA_BACKOFF_SEC = 900.0
CHAT_RESOLVE_RETRY_SEC = 30.0
_CHAT_GONE_REASONS = frozenset(
    {"liveChatEnded", "liveChatNotFound", "liveChatDisabled", "forbidden_chat"}
)


class YouTubeQuotaError(Exception):
    """403 caused by quota / rate limiting / key problems."""


class YouTubeChatGoneError(Exception):
    """The live chat ended, was disabled, or no longer exists."""


@dataclass
class _ApiPollState:
    chat_id: str | None = None
    page_token: str | None = None
    quota_failures: int = 0


def parse_api_keys(raw: str | None) -> list[str]:
    """Splits a comma-separated YOUTUBE_API_KEY value; ignores blanks and placeholders."""
    keys = [k.strip() for k in (raw or "").split(",")]
    return [k for k in keys if k and k != "your_youtube_api_key_here"]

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
        f"gemini-flash-lite-latest:generateContent?key={settings.GEMINI_API_KEY}"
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
    Background YouTube Live Chat listener. Uses the official YouTube Data API v3 when
    YOUTUBE_API_KEY is set, otherwise falls back to `pytchat`.
    Listens for:
      1) `!check <token_address>` commands (20s cooldown)
      2) `!ask <question>` / on-topic Solana questions (15s global Gemini cooldown)
    """

    def __init__(
        self,
        cooldown_sec: float | None = None,
        ask_cooldown_sec: float = 15.0,
        api_keys: list[str] | None = None,
        poll_seconds: float | None = None,
    ) -> None:
        self.cooldown_sec: float = float(
            cooldown_sec
            if cooldown_sec is not None
            else settings.YOUTUBE_CHECK_COOLDOWN_SEC
        )
        self.ask_cooldown_sec: float = float(ask_cooldown_sec)
        self.api_keys: list[str] = (
            parse_api_keys(settings.YOUTUBE_API_KEY) if api_keys is None else list(api_keys)
        )
        self.poll_seconds: float = float(
            poll_seconds if poll_seconds is not None else settings.YOUTUBE_CHAT_POLL_SECONDS
        )
        self._key_index: int = 0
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


    async def _dispatch_message(
        self,
        msg_text: str,
        author_name: str,
        on_check_command: Callable[[str, str], Coroutine[Any, Any, Any]],
        on_ask_command: Callable[[str, str], Coroutine[Any, Any, Any]] | None,
    ) -> None:
        """Routes one chat message to the shared !check / !ask handlers."""
        accepted_check = self.process_chat_message(msg_text, author_name)
        if accepted_check is not None:
            mint_addr, requester = accepted_check
            logger.info(
                "YouTube Live Chat !check triggered for %s by @%s", mint_addr, requester
            )
            try:
                await on_check_command(mint_addr, requester)
            except Exception as exc:  # noqa: BLE001
                logger.error("Error executing YouTube !check for %s: %s", mint_addr, exc)
            return

        if on_ask_command is not None:
            accepted_ask = self.process_ask_message(msg_text, author_name)
            if accepted_ask is not None:
                question_text, requester = accepted_ask
                logger.info(
                    "YouTube Live Chat !ask triggered by @%s: %s", requester, question_text
                )
                try:
                    await on_ask_command(question_text, requester)
                except Exception as exc:  # noqa: BLE001
                    logger.error(
                        "Error executing YouTube !ask for @%s: %s", requester, exc
                    )

    # ------------------------------------------------------------------
    # Official YouTube Data API v3 mode
    # ------------------------------------------------------------------
    @property
    def current_api_key(self) -> str:
        return self.api_keys[self._key_index % len(self.api_keys)]

    def _rotate_key(self) -> None:
        self._key_index = (self._key_index + 1) % len(self.api_keys)

    @staticmethod
    def _error_reason(resp: httpx.Response) -> str:
        try:
            errors = (resp.json().get("error") or {}).get("errors") or []
            return str((errors[0] or {}).get("reason") or "") if errors else ""
        except Exception:  # noqa: BLE001
            return ""

    def _raise_for_api_error(self, resp: httpx.Response) -> None:
        if resp.status_code < 400:
            return
        reason = self._error_reason(resp)
        if resp.status_code == 403 and reason not in _CHAT_GONE_REASONS:
            raise YouTubeQuotaError(reason or "forbidden")
        if resp.status_code in (403, 404) or reason in _CHAT_GONE_REASONS:
            raise YouTubeChatGoneError(reason or str(resp.status_code))
        resp.raise_for_status()

    async def resolve_live_chat_id(
        self, client: httpx.AsyncClient, video_id: str
    ) -> str | None:
        """GET videos?part=liveStreamingDetails -> activeLiveChatId (None if not live)."""
        resp = await client.get(
            f"{YOUTUBE_API_BASE}/videos",
            params={
                "part": "liveStreamingDetails",
                "id": video_id,
                "key": self.current_api_key,
            },
        )
        if resp.status_code == 403 and self._error_reason(resp) not in _CHAT_GONE_REASONS:
            raise YouTubeQuotaError(self._error_reason(resp) or "forbidden")
        resp.raise_for_status()
        items = resp.json().get("items") or []
        if not items:
            return None
        details = items[0].get("liveStreamingDetails") or {}
        chat_id = details.get("activeLiveChatId")
        return str(chat_id) if chat_id else None

    async def fetch_chat_messages(
        self,
        client: httpx.AsyncClient,
        chat_id: str,
        page_token: str | None,
    ) -> tuple[list[tuple[str, str]], str | None, float]:
        """Returns (messages[(text, author)], nextPageToken, pollingIntervalSeconds)."""
        params: dict[str, str] = {
            "liveChatId": chat_id,
            "part": "snippet,authorDetails",
            "key": self.current_api_key,
        }
        if page_token:
            params["pageToken"] = page_token
        resp = await client.get(f"{YOUTUBE_API_BASE}/liveChat/messages", params=params)
        self._raise_for_api_error(resp)
        data = resp.json()
        messages: list[tuple[str, str]] = []
        for item in data.get("items") or []:
            snippet = item.get("snippet") or {}
            text = snippet.get("displayMessage") or (
                (snippet.get("textMessageDetails") or {}).get("messageText")
            )
            if not text:
                continue
            author = (item.get("authorDetails") or {}).get("displayName") or "YouTubeViewer"
            messages.append((str(text), str(author)))
        interval = float(data.get("pollingIntervalMillis") or 0) / 1000.0
        return messages, data.get("nextPageToken"), interval

    async def api_poll_once(
        self,
        client: httpx.AsyncClient,
        state: "_ApiPollState",
        video_id: str,
        on_check_command: Callable[[str, str], Coroutine[Any, Any, Any]],
        on_ask_command: Callable[[str, str], Coroutine[Any, Any, Any]] | None = None,
    ) -> float:
        """Performs one API step and returns the number of seconds to sleep afterwards."""
        try:
            if not state.chat_id:
                state.chat_id = await self.resolve_live_chat_id(client, video_id)
                state.page_token = None
                if not state.chat_id:
                    logger.warning(
                        "No activeLiveChatId for video_id=%s (not live?); retrying in %ss",
                        video_id,
                        int(CHAT_RESOLVE_RETRY_SEC),
                    )
                    return CHAT_RESOLVE_RETRY_SEC
                logger.info("Resolved activeLiveChatId for video_id=%s", video_id)

            first_poll = state.page_token is None
            messages, next_token, interval = await self.fetch_chat_messages(
                client, state.chat_id, state.page_token
            )
            state.quota_failures = 0
            state.page_token = next_token or state.page_token or ""
            if first_poll:
                # Ignore historical messages so old commands are not replayed after restart.
                logger.info("Skipped %d historical chat messages", len(messages))
            else:
                for msg_text, author_name in messages:
                    await self._dispatch_message(
                        msg_text, author_name, on_check_command, on_ask_command
                    )
            return max(self.poll_seconds, interval)
        except YouTubeQuotaError as exc:
            state.quota_failures += 1
            if len(self.api_keys) > 1 and state.quota_failures < len(self.api_keys):
                self._rotate_key()
                logger.warning(
                    "YouTube API quota/403 (%s); rotated to key #%d", exc, self._key_index + 1
                )
                return 0.0
            state.quota_failures = 0
            logger.warning(
                "YouTube API quota/403 (%s); backing off %ss", exc, int(QUOTA_BACKOFF_SEC)
            )
            return QUOTA_BACKOFF_SEC
        except YouTubeChatGoneError as exc:
            logger.warning("YouTube live chat dropped (%s); re-resolving chat id", exc)
            state.chat_id = None
            state.page_token = None
            return CHAT_RESOLVE_RETRY_SEC
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("YouTube API poll error: %s", type(exc).__name__)
            return max(self.poll_seconds, 5.0)

    async def _run_api_loop(
        self,
        video_id: str,
        on_check_command: Callable[[str, str], Coroutine[Any, Any, Any]],
        on_ask_command: Callable[[str, str], Coroutine[Any, Any, Any]] | None,
    ) -> None:
        state = _ApiPollState()
        async with httpx.AsyncClient(timeout=10.0) as client:
            while self._running:
                delay = await self.api_poll_once(
                    client, state, video_id, on_check_command, on_ask_command
                )
                if delay > 0:
                    await asyncio.sleep(delay)

    # ------------------------------------------------------------------
    # pytchat fallback mode (only when YOUTUBE_API_KEY is empty)
    # ------------------------------------------------------------------
    async def _run_pytchat_loop(
        self,
        video_id: str,
        on_check_command: Callable[[str, str], Coroutine[Any, Any, Any]],
        on_ask_command: Callable[[str, str], Coroutine[Any, Any, Any]] | None,
    ) -> None:
        while self._running:
            chat: Any = None
            try:
                chat = await asyncio.to_thread(self._create_chat_session, video_id)
                logger.info("Connected to YouTube Live Chat (video_id=%s)", video_id)

                while self._running and await asyncio.to_thread(chat.is_alive):
                    messages = await asyncio.to_thread(self._poll_chat_items, chat)
                    for msg_text, author_name in messages:
                        await self._dispatch_message(
                            msg_text, author_name, on_check_command, on_ask_command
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

        use_api = bool(self.api_keys)
        if not use_api and pytchat is None:
            logger.warning(
                "No YOUTUBE_API_KEY and pytchat is not installed; skipping YouTube Live Chat listener."
            )
            return

        self._running = True
        logger.info(
            "Starting YouTube Live Chat listener for video_id=%s via %s "
            "(check_cooldown=%ss, ask_cooldown=%ss, poll=%ss)",
            video_id,
            f"YouTube Data API v3 ({len(self.api_keys)} key(s))" if use_api else "pytchat",
            int(self.cooldown_sec),
            int(self.ask_cooldown_sec),
            int(self.poll_seconds),
        )
        if use_api:
            await self._run_api_loop(video_id, on_check_command, on_ask_command)
        else:
            await self._run_pytchat_loop(video_id, on_check_command, on_ask_command)

    def stop(self) -> None:
        self._running = False
