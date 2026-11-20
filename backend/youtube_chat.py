import asyncio
import logging
import re
import time
from collections.abc import Callable, Coroutine
from typing import Any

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


class YouTubeChatListener:
    """
    Background YouTube Live Chat listener powered by `pytchat`.
    Listens for `!check <token_address>` commands with an anti-spam cooldown,
    automatically reconnects if the chat stream drops, and triggers the
    on-demand token analysis + WebSocket broadcast pipeline.
    """

    def __init__(self, cooldown_sec: float | None = None) -> None:
        self.cooldown_sec: float = float(
            cooldown_sec
            if cooldown_sec is not None
            else settings.YOUTUBE_CHECK_COOLDOWN_SEC
        )
        self._last_accepted_ts: float = 0.0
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
            "Starting YouTube Live Chat listener for video_id=%s (cooldown=%ss)",
            video_id,
            int(self.cooldown_sec),
        )

        while self._running:
            chat: Any = None
            try:
                chat = await asyncio.to_thread(self._create_chat_session, video_id)
                logger.info("Connected to YouTube Live Chat (video_id=%s)", video_id)

                while self._running and await asyncio.to_thread(chat.is_alive):
                    messages = await asyncio.to_thread(self._poll_chat_items, chat)
                    for msg_text, author_name in messages:
                        accepted = self.process_chat_message(msg_text, author_name)
                        if accepted is not None:
                            mint_addr, requester = accepted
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
