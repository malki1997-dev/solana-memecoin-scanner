import httpx
import pytest

from youtube_chat import (
    CHAT_RESOLVE_RETRY_SEC,
    QUOTA_BACKOFF_SEC,
    YouTubeChatListener,
    _ApiPollState,
    parse_api_keys,
)

MINT = "So11111111111111111111111111111111111111112"


def _msg(text: str, author: str = "viewer") -> dict:
    return {"snippet": {"displayMessage": text}, "authorDetails": {"displayName": author}}


def _error(status: int, reason: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"errors": [{"reason": reason}]}})


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _listener(keys: list[str] | None = None, poll: float = 45.0) -> YouTubeChatListener:
    return YouTubeChatListener(api_keys=keys or ["k1"], poll_seconds=poll)


def test_parse_api_keys():
    assert parse_api_keys("") == []
    assert parse_api_keys(None) == []
    assert parse_api_keys("your_youtube_api_key_here") == []
    assert parse_api_keys(" a , b,,c ") == ["a", "b", "c"]


@pytest.mark.asyncio
async def test_resolve_live_chat_id_request_and_result():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = request.url
        return httpx.Response(
            200, json={"items": [{"liveStreamingDetails": {"activeLiveChatId": "CHAT1"}}]}
        )

    async with _client(handler) as client:
        chat_id = await _listener().resolve_live_chat_id(client, "VID")
    assert chat_id == "CHAT1"
    assert seen["url"].path == "/youtube/v3/videos"
    assert seen["url"].params["part"] == "liveStreamingDetails"
    assert seen["url"].params["id"] == "VID"
    assert seen["url"].params["key"] == "k1"

    async with _client(lambda r: httpx.Response(200, json={"items": []})) as client:
        assert await _listener().resolve_live_chat_id(client, "VID") is None


@pytest.mark.asyncio
async def test_first_poll_ignores_history_then_dispatches_new_messages():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        if "pageToken" not in request.url.params:
            return httpx.Response(
                200,
                json={
                    "items": [_msg(f"!check {MINT}", "old")],
                    "nextPageToken": "T1",
                    "pollingIntervalMillis": 5000,
                },
            )
        return httpx.Response(
            200,
            json={
                "items": [_msg(f"!check {MINT}", "new"), _msg("!ask is this token a rug?", "asker")],
                "nextPageToken": "T2",
                "pollingIntervalMillis": 90000,
            },
        )

    checks, asks = [], []

    async def on_check(mint, who):
        checks.append((mint, who))

    async def on_ask(question, who):
        asks.append((question, who))

    listener = _listener(poll=45.0)
    state = _ApiPollState(chat_id="CHAT1")
    async with _client(handler) as client:
        delay1 = await listener.api_poll_once(client, state, "VID", on_check, on_ask)
        assert checks == [] and asks == []  # history ignored
        assert state.page_token == "T1"
        assert delay1 == 45.0  # max(poll, 5s)

        delay2 = await listener.api_poll_once(client, state, "VID", on_check, on_ask)
    assert checks == [(MINT, "new")]
    assert asks == [("is this token a rug?", "asker")]
    assert state.page_token == "T2"
    assert delay2 == 90.0  # max(poll, 90s)
    assert calls[1].params["pageToken"] == "T1"
    assert calls[0].path == "/youtube/v3/liveChat/messages"
    assert calls[0].params["part"] == "snippet,authorDetails"


@pytest.mark.asyncio
async def test_poll_resolves_chat_id_when_missing():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/videos"):
            return httpx.Response(
                200, json={"items": [{"liveStreamingDetails": {"activeLiveChatId": "C9"}}]}
            )
        return httpx.Response(200, json={"items": [], "nextPageToken": "A"})

    state = _ApiPollState()
    async with _client(handler) as client:
        await _listener().api_poll_once(client, state, "VID", _noop, None)
    assert state.chat_id == "C9"
    assert state.page_token == "A"


@pytest.mark.asyncio
async def test_not_live_retries_later():
    state = _ApiPollState()
    async with _client(lambda r: httpx.Response(200, json={"items": [{}]})) as client:
        delay = await _listener().api_poll_once(client, state, "VID", _noop, None)
    assert state.chat_id is None
    assert delay == CHAT_RESOLVE_RETRY_SEC


@pytest.mark.asyncio
async def test_quota_error_rotates_key_when_multiple_keys():
    listener = _listener(keys=["k1", "k2"])
    state = _ApiPollState(chat_id="C", page_token="T")
    async with _client(lambda r: _error(403, "quotaExceeded")) as client:
        delay = await listener.api_poll_once(client, state, "VID", _noop, None)
    assert delay == 0.0
    assert listener.current_api_key == "k2"
    assert state.chat_id == "C"  # chat id preserved


@pytest.mark.asyncio
async def test_quota_error_backs_off_with_single_key_or_all_exhausted():
    listener = _listener(keys=["k1"])
    state = _ApiPollState(chat_id="C", page_token="T")
    async with _client(lambda r: _error(403, "quotaExceeded")) as client:
        assert await listener.api_poll_once(client, state, "VID", _noop, None) == QUOTA_BACKOFF_SEC

    multi = _listener(keys=["k1", "k2"])
    state = _ApiPollState(chat_id="C", page_token="T")
    async with _client(lambda r: _error(403, "quotaExceeded")) as client:
        assert await multi.api_poll_once(client, state, "VID", _noop, None) == 0.0
        assert await multi.api_poll_once(client, state, "VID", _noop, None) == QUOTA_BACKOFF_SEC


@pytest.mark.asyncio
@pytest.mark.parametrize("status,reason", [(403, "liveChatEnded"), (404, "liveChatNotFound")])
async def test_chat_dropped_triggers_re_resolve(status, reason):
    listener = _listener()
    state = _ApiPollState(chat_id="C", page_token="T")
    async with _client(lambda r: _error(status, reason)) as client:
        delay = await listener.api_poll_once(client, state, "VID", _noop, None)
    assert state.chat_id is None and state.page_token is None
    assert delay == CHAT_RESOLVE_RETRY_SEC
    assert listener.current_api_key == "k1"  # no key rotation


@pytest.mark.asyncio
async def test_network_error_sleeps_without_crashing():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    state = _ApiPollState(chat_id="C", page_token="T")
    async with _client(handler) as client:
        delay = await _listener(poll=45.0).api_poll_once(client, state, "VID", _noop, None)
    assert delay == 45.0


async def _noop(*_args):
    return None
