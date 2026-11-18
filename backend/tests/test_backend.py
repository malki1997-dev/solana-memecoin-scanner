from fastapi.testclient import TestClient

import main as main_module
from main import app, news_bot, scanner
from scanner import classify_rugcheck_summary


def test_classify_rugcheck_safe():
    summary = {
        "score_normalised": 12,
        "risks": [],
        "lpLockedPct": 98.5,
    }
    res = classify_rugcheck_summary(summary, liquidity_usd=45000.0)
    assert res["risk_level"] == "SAFE"
    assert res["risk_score"] == 12
    assert res["lp_locked_pct"] == 98.5


def test_classify_rugcheck_warning():
    summary = {
        "score_normalised": 48,
        "risks": [
            {"level": "warn", "name": "Top 10 holders own 35%"},
            {"level": "warn", "name": "Low LP lock duration"},
        ],
        "lpLockedPct": 50.0,
    }
    res = classify_rugcheck_summary(summary, liquidity_usd=18000.0)
    assert res["risk_level"] == "WARNING"


def test_classify_rugcheck_danger():
    summary = {
        "score_normalised": 85,
        "risks": [
            {"level": "danger", "name": "Mint authority still enabled"},
            {"level": "danger", "name": "Freeze authority enabled"},
        ],
    }
    res = classify_rugcheck_summary(summary, liquidity_usd=5000.0)
    assert res["risk_level"] == "DANGER"


def test_whale_alert_detection():
    news_bot._seen_whale_keys.clear()
    token = {
        "mint": "So11111111111111111111111111111111111111112",
        "symbol": "BONK2",
        "name": "Bonk 2.0",
        "volume_5m": 42000.0,
        "liquidity_usd": 65000.0,
        "change_5m": 18.4,
        "price_usd": 0.00042,
        "risk_level": "SAFE",
    }
    alert = news_bot.evaluate_whale_activity(token)
    assert alert is not None
    assert alert["type"] == "WHALE_ALERT"
    assert alert["category"] == "WHALE BUY"
    assert "BONK2" in alert["title"]
    assert "Whale alert on BONK2!" in alert["tts_text"]


def test_api_health_and_state():
    client = TestClient(app)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"

    state_resp = client.get("/api/state")
    assert state_resp.status_code == 200
    state_data = state_resp.json()
    assert "tokens" in state_data
    assert "news" in state_data
    assert "whale_alerts" in state_data


def test_websocket_live_and_check_endpoint(monkeypatch):
    async def fake_audit(token_address: str, client=None):
        return {
            "mint": token_address,
            "symbol": "TESTGEM",
            "name": "Test Gem Solana",
            "pair_address": "Pair111111111111111111111111",
            "dex_id": "raydium",
            "price_usd": 0.00125,
            "liquidity_usd": 85000.0,
            "volume_5m": 31000.0,
            "volume_1h": 140000.0,
            "change_5m": 24.5,
            "change_1h": 92.0,
            "fdv_usd": 1250000.0,
            "buys_5m": 120,
            "sells_5m": 35,
            "icon": "",
            "dex_url": f"https://dexscreener.com/solana/{token_address}",
            "risk_level": "SAFE",
            "risk_score": 10,
            "risk_reasons": ["✅ No critical contract risk detected"],
            "lp_locked_pct": 100.0,
            "scanned_at": "2026-11-17T11:20:00Z",
            "is_manual_check": True,
        }

    async def fake_tts(text: str, prefix: str = "gem"):
        return f"/api/audio/{prefix}_mock.mp3"

    async def fake_verdict(token_data: dict):
        return "Clean SAFE contract with strong liquidity depth on Solana."

    monkeypatch.setattr(scanner, "audit_token_on_demand", fake_audit)
    monkeypatch.setattr(main_module, "generate_tts_audio", fake_tts)
    monkeypatch.setattr(main_module, "generate_ai_verdict", fake_verdict)

    client = TestClient(app)
    with client.websocket_connect("/ws/live") as ws:
        initial = ws.receive_json()
        assert initial["type"] == "INITIAL_STATE"

        mint_addr = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
        post_resp = client.post(f"/api/check/{mint_addr}")
        assert post_resp.status_code == 200
        body = post_resp.json()
        assert body["type"] == "TOKEN_AUDIT"
        assert body["token"]["symbol"] == "TESTGEM"
        assert body["token"]["risk_level"] == "SAFE"

        ws_event = ws.receive_json()
        assert ws_event["type"] == "TOKEN_AUDIT"
        assert ws_event["token"]["mint"] == mint_addr
