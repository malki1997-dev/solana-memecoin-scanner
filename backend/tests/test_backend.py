from fastapi.testclient import TestClient

import main as main_module
from main import app, news_bot, scanner
from scanner import classify_rugcheck_summary


def test_classify_rugcheck_safe():
    summary = {
        "mintAuthority": None,
        "freezeAuthority": None,
        "topHolders": [{"pct": 8.0}, {"pct": 5.0}],
        "risks": [],
        "lpLockedPct": 98.5,
    }
    res = classify_rugcheck_summary(
        summary, liquidity_usd=45000.0, volume_5m=1200.0, volume_1h=5000.0
    )
    assert res["risk_status"] == "NO MAJOR FLAGS"
    assert res["risk_level"] == "NO MAJOR FLAGS"
    assert res["risk_score"] >= 75
    assert res["lp_locked_pct"] == 98.5
    assert len(res["checklist"]) == 4


def test_classify_rugcheck_warning():
    summary = {
        "mintAuthority": None,
        "freezeAuthority": None,
        "topHolders": [{"pct": 52.0}],
        "risks": [
            {"level": "warn", "name": "Top 10 holders own 52%"},
            {"level": "warn", "name": "Low LP lock duration"},
        ],
        "lpLockedPct": 50.0,
    }
    res = classify_rugcheck_summary(
        summary, liquidity_usd=18000.0, volume_5m=800.0, volume_1h=3000.0
    )
    assert res["risk_status"] == "CAUTION"
    assert res["risk_level"] == "CAUTION"
    assert 45 <= res["risk_score"] < 75


def test_classify_rugcheck_danger():
    summary = {
        "mintAuthority": "MintAuth1111",
        "freezeAuthority": "FreezeAuth1111",
        "risks": [
            {"level": "danger", "name": "Mint authority still enabled"},
            {"level": "danger", "name": "Freeze authority enabled"},
        ],
    }
    res = classify_rugcheck_summary(summary, liquidity_usd=5000.0)
    assert res["risk_status"] == "HIGH RISK"
    assert res["risk_level"] == "HIGH RISK"
    assert res["risk_score"] < 45


def test_classify_rugcheck_unverified():
    res_zero_liq = classify_rugcheck_summary({"risks": []}, liquidity_usd=0.0)
    assert res_zero_liq["risk_status"] == "UNVERIFIED"
    assert res_zero_liq["risk_score"] is None

    res_missing = classify_rugcheck_summary(None, liquidity_usd=25000.0)
    assert res_missing["risk_status"] == "UNVERIFIED"
    assert res_missing["risk_score"] is None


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
            "risk_status": "NO MAJOR FLAGS",
            "risk_level": "NO MAJOR FLAGS",
            "risk_score": 92,
            "risk_reasons": ["✅ No major contract or liquidity flags detected"],
            "lp_locked_pct": 100.0,
            "checklist": [
                {"label": "Mint Authority", "value": "Disabled", "status": "ok"},
                {"label": "Top 10 Holders", "value": "18%", "status": "ok"},
                {"label": "Liquidity", "value": "$85.0K", "status": "ok"},
                {"label": "Token Age", "value": "2h", "status": "ok"},
            ],
            "scanned_at": "2026-11-17T11:20:00Z",
            "is_manual_check": True,
        }

    async def fake_tts(text: str, prefix: str = "gem"):
        return f"/api/audio/{prefix}_mock.mp3"

    async def fake_verdict(token_data: dict):
        return "$TESTGEM has $85,000 in liquidity with 120 buys vs 35 sells."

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
        assert body["token"]["risk_level"] == "NO MAJOR FLAGS"

        ws_event = ws.receive_json()
        assert ws_event["type"] == "TOKEN_AUDIT"
        assert ws_event["token"]["mint"] == mint_addr
