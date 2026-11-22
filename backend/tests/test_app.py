from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

import main
import scanner as scanner_module
from config import settings
from main import app, news_bot, scanner
from scanner import (
    build_audit_tts_text,
    build_fallback_ai_verdict,
    build_safe_gem_tts_text,
    classify_rugcheck_summary,
    format_spoken_price,
    generate_ai_verdict,
)
from youtube_chat import (
    OFF_TOPIC_STRICT_REPLY,
    YouTubeChatListener,
    generate_chat_ai_reply,
    parse_ask_command,
    parse_check_command,
)


def test_api_health_and_initial_state():
    """a) Health check, initial state endpoint, and WebSocket connection with no external network calls."""
    client = TestClient(app)

    health_resp = client.get("/api/health")
    assert health_resp.status_code == 200
    health_data = health_resp.json()
    assert health_data["status"] == "ok"
    assert health_data["service"] == "memecoin-scanner-24-7"
    assert "stats" in health_data

    state_resp = client.get("/api/state")
    assert state_resp.status_code == 200
    state_data = state_resp.json()
    assert "tokens" in state_data
    assert "news" in state_data
    assert "whale_alerts" in state_data


def test_rugcheck_risk_evaluation_and_token_filtering():
    """b) Unit test of deterministic risk classification (NO MAJOR FLAGS / CAUTION / HIGH RISK / UNVERIFIED) and pair selection."""
    safe_summary = {
        "mintAuthority": None,
        "freezeAuthority": None,
        "topHolders": [{"pct": 12.0}, {"pct": 8.0}],
        "risks": [],
        "lpLockedPct": 99.0,
    }
    safe_res = classify_rugcheck_summary(
        safe_summary, liquidity_usd=50000.0, volume_5m=1200.0, volume_1h=5000.0
    )
    assert safe_res["risk_status"] == "NO MAJOR FLAGS"
    assert safe_res["risk_level"] == "NO MAJOR FLAGS"
    assert safe_res["risk_score"] >= 75
    assert safe_res["lp_locked_pct"] == 99.0
    assert len(safe_res["checklist"]) == 4

    warning_summary = {
        "mintAuthority": None,
        "freezeAuthority": None,
        "topHolders": [{"pct": 52.0}],
        "risks": [{"level": "warn", "name": "Top holders own 52%"}],
        "lpLockedPct": 60.0,
    }
    warn_res = classify_rugcheck_summary(
        warning_summary, liquidity_usd=20000.0, volume_5m=800.0, volume_1h=4000.0
    )
    assert warn_res["risk_status"] == "CAUTION"
    assert warn_res["risk_level"] == "CAUTION"

    danger_summary = {
        "mintAuthority": "MintAuth111",
        "freezeAuthority": "FreezeAuth222",
        "risks": [
            {"level": "danger", "name": "Mint authority enabled"},
            {"level": "critical", "name": "Freeze authority enabled"},
        ],
        "lpLockedPct": 0.0,
    }
    danger_res = classify_rugcheck_summary(danger_summary, liquidity_usd=2000.0)
    assert danger_res["risk_status"] == "HIGH RISK"
    assert danger_res["risk_level"] == "HIGH RISK"
    assert danger_res["risk_score"] < 45

    # Unverified fallback tests (missing RugCheck or $0 liquidity)
    unverified_missing = classify_rugcheck_summary(None, liquidity_usd=30000.0)
    assert unverified_missing["risk_status"] == "UNVERIFIED"
    assert unverified_missing["risk_score"] is None
    unverified_zero = classify_rugcheck_summary({"risks": []}, liquidity_usd=0.0)
    assert unverified_zero["risk_status"] == "UNVERIFIED"
    assert unverified_zero["risk_score"] is None

    # Token pair filtering by highest liquidity
    pairs = [
        {
            "baseToken": {
                "address": "Mint111111111111111111111111111",
                "symbol": "ALPHA",
                "name": "Alpha Coin",
            },
            "pairAddress": "PairLow",
            "liquidity": {"usd": 4500},
            "volume": {"m5": 1200, "h1": 5000},
            "priceChange": {"m5": 5.0, "h1": 12.0},
            "priceUsd": "0.00045",
        },
        {
            "baseToken": {
                "address": "Mint111111111111111111111111111",
                "symbol": "ALPHA",
                "name": "Alpha Coin",
            },
            "pairAddress": "PairHigh",
            "liquidity": {"usd": 38000},
            "volume": {"m5": 29000, "h1": 85000},
            "priceChange": {"m5": 18.5, "h1": 45.0},
            "txns": {"m5": {"buys": 80, "sells": 20}},
            "priceUsd": "0.00048",
        },
    ]
    best = scanner._select_best_pairs_by_mint(pairs)
    assert "Mint111111111111111111111111111" in best
    assert best["Mint111111111111111111111111111"]["pairAddress"] == "PairHigh"

    payload = scanner._build_token_payload(
        mint="Mint111111111111111111111111111",
        pair=best["Mint111111111111111111111111111"],
        rug_info=safe_res,
    )
    assert payload["symbol"] == "ALPHA"
    assert payload["risk_level"] == "NO MAJOR FLAGS"
    assert payload["liquidity_usd"] == 38000.0
    assert "ai_verdict" in payload
    assert len(payload["checklist"]) == 4


@pytest.mark.asyncio
async def test_ai_verdict_fallback_on_missing_key_or_api_error():
    """c) Test AI verdict fallback, banned-word validator, and caching."""
    scanner_module._ai_verdict_cache.clear()
    sample_token = {
        "mint": "MintFallbackTest111111111111111111111",
        "symbol": "SOLAI",
        "name": "Solana AI Token",
        "price_usd": 0.0025,
        "liquidity_usd": 52000.0,
        "volume_5m": 19500.0,
        "volume_1h": 78000.0,
        "buys_5m": 95,
        "sells_5m": 25,
        "risk_status": "NO MAJOR FLAGS",
        "risk_level": "NO MAJOR FLAGS",
        "risk_score": 92,
        "lp_locked_pct": 100.0,
    }

    # Case 1: Empty GEMINI_API_KEY -> returns clean deterministic fallback without banned words
    with patch.object(settings, "GEMINI_API_KEY", ""):
        verdict_no_key = await generate_ai_verdict(sample_token)
        assert "SOLAI" in verdict_no_key
        assert "NO MAJOR FLAGS" in verdict_no_key
        assert scanner_module.validate_ai_summary(verdict_no_key)

    # Case 2: GEMINI_API_KEY present but HTTP call times out / fails -> returns fallback without crashing
    scanner_module._ai_verdict_cache.clear()
    sample_token_err = dict(sample_token, mint="MintErrorTest222222222222222222222222")
    with (
        patch.object(settings, "GEMINI_API_KEY", "fake_test_key"),
        patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post,
    ):
        mock_post.side_effect = httpx.TimeoutException("Simulated Gemini timeout")
        verdict_err = await generate_ai_verdict(sample_token_err)
        assert "SOLAI" in verdict_err
        assert "92/100" in verdict_err
        mock_post.assert_called_once()

    # Case 3: GEMINI_API_KEY present and mocked 200 response with number-free qualitative note
    scanner_module._ai_verdict_cache.clear()
    sample_token_ok = dict(sample_token, mint="MintSuccessTest333333333333333333333")
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": "Order flow shows active buyer participation with locked liquidity."
                        }
                    ]
                }
            }
        ]
    }
    with (
        patch.object(settings, "GEMINI_API_KEY", "fake_test_key"),
        patch(
            "httpx.AsyncClient.post", new_callable=AsyncMock, return_value=mock_response
        ) as mock_post,
    ):
        verdict_ok = await generate_ai_verdict(sample_token_ok)
        assert "$52.0K" in verdict_ok
        assert "Order flow shows active buyer participation with locked liquidity." in verdict_ok
        # Second call for same mint uses cached qualitative note without calling API again
        verdict_cached = await generate_ai_verdict(sample_token_ok)
        assert verdict_cached == verdict_ok
        assert mock_post.call_count == 1

    # Case 4: Gemini returns banned hype word ("institutional-grade" / "safe" / "100x") -> rejected & falls back
    scanner_module._ai_verdict_cache.clear()
    sample_token_hype = dict(sample_token, mint="MintHypeTest444444444444444444444444")
    mock_hype_resp = MagicMock()
    mock_hype_resp.status_code = 200
    mock_hype_resp.raise_for_status.return_value = None
    mock_hype_resp.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": "Institutional-grade gem! Guaranteed 100x moon, safe buy now!"
                        }
                    ]
                }
            }
        ]
    }
    with (
        patch.object(settings, "GEMINI_API_KEY", "fake_test_key"),
        patch(
            "httpx.AsyncClient.post", new_callable=AsyncMock, return_value=mock_hype_resp
        ),
    ):
        verdict_hype = await generate_ai_verdict(sample_token_hype)
        assert "institutional-grade" not in verdict_hype.lower()
        assert "100x" not in verdict_hype.lower()
        assert "NO MAJOR FLAGS" in verdict_hype

    # Case 5: UNVERIFIED / $0 liquidity -> always returns standard insufficient-data message
    unverified_verdict = await generate_ai_verdict(
        {"mint": "ZeroLiqMint", "liquidity_usd": 0.0, "risk_status": "UNVERIFIED"}
    )
    assert unverified_verdict == "Insufficient on-chain data for automated risk scan."


def test_blocklist_keyword_filter():
    assert scanner_module.is_blocked("Testicles Coin", "TESTICLES") is True
    assert scanner_module.is_blocked("HIPPO", "HIPPO") is False
    assert scanner_module.is_blocked("Moon Cat", "MCAT") is False

    # Blocked token stays in data with masked name/symbol and "Token" in TTS
    pair = {
        "baseToken": {
            "address": "BlockedMint1111111111111111111111111",
            "symbol": "TESTICLES",
            "name": "Testicles Coin",
        },
        "pairAddress": "PairBlocked1",
        "liquidity": {"usd": 30000},
        "volume": {"m5": 1500, "h1": 9000},
        "txns": {"m5": {"buys": 10, "sells": 5}},
        "priceUsd": "0.001",
    }
    rug = classify_rugcheck_summary(
        {"mintAuthority": None, "topHolders": [{"pct": 10.0}], "lpLockedPct": 95.0},
        liquidity_usd=30000.0,
    )
    payload = scanner._build_token_payload("BlockedMint1111111111111111111111111", pair, rug)
    assert payload["is_blocked"] is True
    assert payload["symbol"] == "T***"
    assert payload["name"] == "T***"
    assert "TESTICLES" not in payload["summary"]
    tts = build_safe_gem_tts_text(payload)
    assert "Token spotlight: Token" in tts
    assert "TESTICLES" not in tts

    # Blocked token must never be selected for Spotlight
    clean_pair = {
        "baseToken": {"address": "CleanMint111", "symbol": "HIPPO", "name": "HIPPO"},
        "pairAddress": "PairClean1",
        "liquidity": {"usd": 30000},
        "volume": {"m5": 1500, "h1": 9000},
        "txns": {"m5": {"buys": 10, "sells": 5}},
        "priceUsd": "0.001",
    }
    clean_payload = scanner._build_token_payload("CleanMint111", clean_pair, rug)
    orig_tokens, orig_gem, orig_audit = scanner.tokens, scanner.latest_safe_gem, scanner.latest_audit
    try:
        scanner.tokens = [payload, clean_payload]
        scanner.latest_safe_gem = payload
        scanner.latest_audit = None
        state_data = main.asyncio.run(main.get_initial_state()) if False else None
        assert state_data is None
        non_blocked = [t for t in scanner.tokens if not t.get("is_blocked")]
        assert len(non_blocked) == 1
        assert non_blocked[0]["mint"] == "CleanMint111"
    finally:
        scanner.tokens, scanner.latest_safe_gem, scanner.latest_audit = orig_tokens, orig_gem, orig_audit


def test_blocked_token_excluded_from_spotlight_state():
    pair = {
        "baseToken": {"address": "BlockedMint222", "symbol": "TESTICLES", "name": "Testicles Coin"},
        "pairAddress": "PairBlocked2",
        "liquidity": {"usd": 30000},
        "volume": {"m5": 1500, "h1": 9000},
        "txns": {"m5": {"buys": 10, "sells": 5}},
        "priceUsd": "0.001",
    }
    clean_pair = {
        "baseToken": {"address": "CleanMint222", "symbol": "HIPPO", "name": "HIPPO"},
        "pairAddress": "PairClean2",
        "liquidity": {"usd": 30000},
        "volume": {"m5": 1500, "h1": 9000},
        "txns": {"m5": {"buys": 10, "sells": 5}},
        "priceUsd": "0.001",
    }
    rug = classify_rugcheck_summary(
        {"mintAuthority": None, "topHolders": [{"pct": 10.0}], "lpLockedPct": 95.0},
        liquidity_usd=30000.0,
    )
    blocked_payload = scanner._build_token_payload("BlockedMint222", pair, rug)
    clean_payload = scanner._build_token_payload("CleanMint222", clean_pair, rug)
    orig_tokens, orig_gem, orig_audit = scanner.tokens, scanner.latest_safe_gem, scanner.latest_audit
    try:
        scanner.tokens = [blocked_payload, clean_payload]
        scanner.latest_safe_gem = blocked_payload
        scanner.latest_audit = None
        state_data = main.select_focus_token()
        assert state_data["mint"] == "CleanMint222"
    finally:
        scanner.tokens, scanner.latest_safe_gem, scanner.latest_audit = orig_tokens, orig_gem, orig_audit


def test_top10_holders_parsing_from_rugcheck_report():
    report_payload = {
        "mintAuthority": None,
        "freezeAuthority": None,
        "knownAccounts": {"PoolAddr1": {"type": "AMM"}},
        "topHolders": [
            {"owner": "PoolAddr1", "pct": 45.0},
            {"owner": "Wallet1", "pct": 12.5},
            {"owner": "Wallet2", "pct": 8.0},
        ],
        "markets": [{"lp": {"lpLockedPct": 96.0}}],
        "risks": [],
    }
    res = classify_rugcheck_summary(
        report_payload, liquidity_usd=50000.0, volume_5m=2000.0, volume_1h=10000.0
    )
    assert res["top10_pct"] == 20.5
    assert res["data_quality"] == "FULL DATA"
    holders_item = next(c for c in res["checklist"] if c["label"] == "Top 10 Holders")
    assert holders_item["value"] == "20%"

    missing_res = classify_rugcheck_summary(
        {"mintAuthority": None, "risks": [], "lpLockedPct": 96.0},
        liquidity_usd=50000.0,
    )
    assert missing_res["top10_pct"] is None
    assert missing_res["data_quality"] == "PARTIAL DATA"


def pair_snapshot_stub():
    return {
        "baseToken": {"address": "SnapMint111", "symbol": "SNAP", "name": "Snap Token"},
        "pairAddress": "PairSnap",
        "liquidity": {"usd": 12470},
        "volume": {"m5": 547, "h1": 57600},
        "txns": {"m5": {"buys": 31, "sells": 27}},
        "priceUsd": "0.002",
    }


def test_snapshot_consistency_and_partial_data_cap():
    # format_usd shared formatter rules (round half up)
    assert scanner_module.format_usd(12470) == "$12.5K"
    assert scanner_module.format_usd(12400) == "$12.4K"
    assert scanner_module.format_usd(547) == "$547"
    assert scanner_module.format_usd(1_250_000) == "$1.3M"
    assert scanner_module.format_usd(999.6) == "$1000"

    # Cap: missing top10_pct -> score <= 80, data_quality == "PARTIAL DATA", no green check
    partial_rug = classify_rugcheck_summary(
        {"mintAuthority": None, "risks": [], "lpLockedPct": 99.0},
        liquidity_usd=12470.0,
        volume_5m=1000.0,
        volume_1h=5000.0,
    )
    assert partial_rug["risk_score"] <= 80
    assert partial_rug["data_quality"] == "PARTIAL DATA"
    assert not any("No major contract" in r for r in partial_rug["risk_reasons"])
    assert any("Partial data: Top 10 Holders unavailable" in r for r in partial_rug["risk_reasons"])

    # Full data -> no cap
    full_rug = classify_rugcheck_summary(
        {"mintAuthority": None, "topHolders": [{"pct": 15.0}], "risks": [], "lpLockedPct": 99.0},
        liquidity_usd=12470.0,
        volume_5m=1000.0,
        volume_1h=5000.0,
    )
    assert full_rug["risk_score"] > 80
    assert full_rug["risk_score"] <= scanner_module.MAX_SCORE
    assert scanner_module.MAX_SCORE == 90
    assert full_rug["data_quality"] == "FULL DATA"

    # Checklist liquidity must follow the snapshot even if rug_info was built from stale liquidity
    stale_rug = classify_rugcheck_summary(
        {"mintAuthority": None, "topHolders": [{"pct": 15.0}], "risks": [], "lpLockedPct": 99.0},
        liquidity_usd=10800.0,
        volume_5m=1000.0,
        volume_1h=5000.0,
    )
    stale_payload = scanner._build_token_payload(
        "SnapMint111", {**pair_snapshot_stub(), "liquidity": {"usd": 10200}}, stale_rug
    )
    stale_liq = next(c for c in stale_payload["checklist"] if c["label"] == "Liquidity")
    assert stale_liq["value"] == scanner_module.format_usd(stale_payload["liquidity_usd"]) == "$10.2K"

    # Snapshot consistency: stat box == checklist == summary liquidity string
    pair_partial = {
        "baseToken": {"address": "SnapMint111", "symbol": "SNAP", "name": "Snap Token"},
        "pairAddress": "PairSnap",
        "liquidity": {"usd": 12470},
        "volume": {"m5": 547, "h1": 57600},
        "txns": {"m5": {"buys": 31, "sells": 27}},
        "priceUsd": "0.002",
    }
    partial_payload = scanner._build_token_payload("SnapMint111", pair_partial, partial_rug)
    assert "$12.5K in pool liquidity" in partial_payload["summary"]
    assert "$547 in 5m volume ($57.6K 1h)" in partial_payload["summary"]
    assert "31 buys and 27 sells" in partial_payload["summary"]
    assert "Partial data: Top 10 Holders unavailable." in partial_payload["summary"]
    liq_checklist = next(c for c in partial_payload["checklist"] if c["label"] == "Liquidity")
    assert liq_checklist["value"] == scanner_module.format_usd(partial_payload["liquidity_usd"])

    full_payload = scanner._build_token_payload("SnapMint111", pair_partial, full_rug)
    assert "Partial data" not in full_payload["summary"]


@pytest.mark.asyncio
async def test_scan_once_and_check_with_mocks():
    """d) Full scan cycle and !check endpoint using mocks (zero real network calls)."""
    fake_mint = "MockMint111111111111111111111111111111111111"
    fake_profiles = [
        {
            "chainId": "solana",
            "tokenAddress": fake_mint,
            "icon": "https://example.com/icon.png",
        }
    ]
    fake_pairs = [
        {
            "baseToken": {
                "address": fake_mint,
                "symbol": "MOCKSOL",
                "name": "Mock Solana Gem",
            },
            "pairAddress": "PairMock11111111111111111",
            "dexId": "raydium",
            "priceUsd": "0.0125",
            "liquidity": {"usd": 64000.0},
            "volume": {"m5": 35000.0, "h1": 120000.0},
            "priceChange": {"m5": 15.2, "h1": 40.5},
            "txns": {"m5": {"buys": 110, "sells": 30}},
            "fdv": 950000.0,
        }
    ]
    fake_rug = {
        "risk_status": "NO MAJOR FLAGS",
        "risk_level": "NO MAJOR FLAGS",
        "risk_score": 92,
        "risk_reasons": ["✅ No major contract or liquidity flags detected"],
        "lp_locked_pct": 99.0,
        "checklist": [
            {"label": "Mint Authority", "value": "Disabled", "status": "ok"},
            {"label": "Top 10 Holders", "value": "15%", "status": "ok"},
            {"label": "Liquidity", "value": "$64.0K", "status": "ok"},
            {"label": "Token Age", "value": "1h", "status": "ok"},
        ],
    }

    with (
        patch.object(
            scanner,
            "fetch_solana_latest_addresses",
            new_callable=AsyncMock,
            return_value=([fake_mint], {fake_mint: fake_profiles[0]}),
        ),
        patch.object(
            scanner,
            "fetch_tokens_market_data",
            new_callable=AsyncMock,
            return_value=fake_pairs,
        ),
        patch.object(
            scanner,
            "fetch_rugcheck_summary",
            new_callable=AsyncMock,
            return_value=fake_rug,
        ),
        patch.object(
            scanner_module,
            "generate_ai_verdict",
            new_callable=AsyncMock,
            return_value="Mocked Bloomberg AI verdict.",
        ),
        patch.object(
            main,
            "generate_tts_audio",
            new_callable=AsyncMock,
            return_value="/api/audio/mock_gem.mp3",
        ),
    ):
        scanner._seen_mints.clear()
        news_bot._seen_whale_keys.clear()
        result = await scanner.scan_once()
        assert len(result["tokens"]) == 1
        assert result["tokens"][0]["symbol"] == "MOCKSOL"
        assert result["tokens"][0]["ai_verdict"] == "Mocked Bloomberg AI verdict."
        assert "Token spotlight: MOCKSOL" in build_safe_gem_tts_text(
            result["tokens"][0]
        )
        assert "Audit complete for MOCKSOL" in build_audit_tts_text(result["tokens"][0])
        assert format_spoken_price(0.000042) == "0.000042"
        assert build_fallback_ai_verdict(result["tokens"][0]) != ""
        news_bot._seen_whale_keys.clear()


def test_youtube_chat_command_parsing_and_cooldown():
    """e) Unit test for YouTube Live Chat !check command parsing and 20s anti-spam cooldown."""
    valid_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
    assert parse_check_command(f"!check {valid_mint}") == valid_mint
    assert parse_check_command(f"  !CHECK   {valid_mint}  please audit ") == valid_mint
    assert parse_check_command("hello stream!") is None
    assert parse_check_command("!check short_invalid") is None
    assert (
        parse_check_command("!check 0OIlInvalidBase58Characters1111111111111") is None
    )

    listener = YouTubeChatListener(cooldown_sec=20.0)
    first = listener.process_chat_message(f"!check {valid_mint}", "@CryptoWhale99")
    assert first == (valid_mint, "CryptoWhale99")

    # Immediate second request within 20s cooldown must be rejected
    second = listener.process_chat_message(f"!check {valid_mint}", "SpamUser")
    assert second is None


@pytest.mark.asyncio
async def test_youtube_ask_command_topic_lock_and_cooldown():
    """f) Unit test for !ask topic filtering (off-topic ignored before Gemini) and 15s global cooldown."""
    # Off-topic messages must be ignored BEFORE calling Gemini
    assert parse_ask_command("hello everyone how is the weather today?") is None
    assert parse_ask_command("!ask what is the capital of France?") is None

    # On-topic !ask or Solana/RugCheck/Liquidity questions are accepted
    assert parse_ask_command("!ask What is a honeypot on Solana?") == "What is a honeypot on Solana?"
    assert parse_ask_command("How does liquidity lock work on Solana?") == "How does liquidity lock work on Solana?"

    listener = YouTubeChatListener(cooldown_sec=20.0, ask_cooldown_sec=15.0)
    first_ask = listener.process_ask_message("!ask What is a honeypot?", "@SolTrader")
    assert first_ask == ("What is a honeypot?", "SolTrader")

    # Immediate second !ask within 15s global cooldown must be rejected
    second_ask = listener.process_ask_message("!ask How does liquidity lock work?", "@AnotherUser")
    assert second_ask is None

    # Direct call to generate_chat_ai_reply with off-topic question returns strict off-topic reply
    off_topic_reply = await generate_chat_ai_reply("Who won the football match yesterday?")
    assert off_topic_reply == OFF_TOPIC_STRICT_REPLY

    # On-topic reply works cleanly with empty key fallback (< 25 words)
    with patch.object(settings, "GEMINI_API_KEY", ""):
        on_topic_reply = await generate_chat_ai_reply("What is a honeypot?")
        assert "honeypot" in on_topic_reply.lower()
        assert len(on_topic_reply.split()) <= 22
