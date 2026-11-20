import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Any

import httpx

from config import settings
from news_bot import NewsBot

logger = logging.getLogger("memecoin.scanner")

_ai_verdict_cache: dict[str, str] = {}


def classify_rugcheck_summary(
    summary_data: dict[str, Any] | None,
    liquidity_usd: float = 0.0,
) -> dict[str, Any]:
    """
    Parses the response from RugCheck `/v1/tokens/{mint}/report/summary`
    and computes:
      - risk_level: "SAFE" | "WARNING" | "DANGER"
      - risk_score: int (0 = safest, 100 = highest risk)
      - risk_reasons: list[str]
      - lp_locked_pct: float
    """
    if not summary_data or not isinstance(summary_data, dict):
        # Fallback heuristic when a brand-new token is not yet indexed by RugCheck
        if liquidity_usd >= 25000:
            return {
                "risk_level": "WARNING",
                "risk_score": 45,
                "risk_reasons": ["RugCheck indexing in progress (Liquidity > $25k)"],
                "lp_locked_pct": 0.0,
            }
        return {
            "risk_level": "DANGER",
            "risk_score": 80,
            "risk_reasons": ["Not indexed on RugCheck & low liquidity"],
            "lp_locked_pct": 0.0,
        }

    raw_score = summary_data.get("score_normalised")
    if raw_score is None:
        raw_score = summary_data.get("score", 500)

    risks_list = summary_data.get("risks") or []
    danger_count = 0
    warn_count = 0
    reasons: list[str] = []

    for r in risks_list:
        if not isinstance(r, dict):
            continue
        lvl = str(r.get("level", "")).lower()
        name = str(r.get("name") or r.get("description") or "Risk detected")
        if lvl in ("danger", "critical", "high", "error"):
            danger_count += 1
            reasons.append(f"🚨 {name}")
        elif lvl in ("warn", "warning", "medium"):
            warn_count += 1
            reasons.append(f"⚠️ {name}")
        else:
            reasons.append(f"ℹ️ {name}")

    lp_locked = float(summary_data.get("lpLockedPct") or 0.0)

    # Normalize score to 0..100 risk scale
    try:
        numeric_score = float(raw_score)
    except (TypeError, ValueError):
        numeric_score = 500.0

    # RugCheck `score_normalised` is typically 0..100 or raw `score` can be 0..5000+
    if (
        "score_normalised" in summary_data
        and summary_data.get("score_normalised") is not None
    ):
        risk_score = max(0, min(100, int(numeric_score)))
    else:
        # Raw score: <= 500 is good, 500-2000 warning, >2000 danger
        risk_score = max(0, min(100, int(numeric_score / 30.0)))

    # Determine SAFE / WARNING / DANGER
    if (
        danger_count >= 2
        or risk_score >= 70
        or (liquidity_usd > 0 and liquidity_usd < 1500)
    ):
        risk_level = "DANGER"
    elif (
        danger_count == 1
        or warn_count >= 2
        or risk_score >= 35
        or (liquidity_usd > 0 and liquidity_usd < 8000)
    ):
        risk_level = "WARNING"
    else:
        risk_level = "SAFE"

    if not reasons:
        if risk_level == "SAFE":
            reasons = ["✅ No critical contract risk detected"]
        elif risk_level == "WARNING":
            reasons = ["⚠️ Caution advised on holder distribution"]
        else:
            reasons = ["🚨 High risk score detected by RugCheck"]

    return {
        "risk_level": risk_level,
        "risk_score": risk_score,
        "risk_reasons": reasons[:4],
        "lp_locked_pct": round(lp_locked, 2),
    }


def format_spoken_price(price: float) -> str:
    if price <= 0:
        return "0"
    if price < 0.0001:
        return f"{price:.8f}".rstrip("0").rstrip(".")
    if price < 0.01:
        return f"{price:.6f}".rstrip("0").rstrip(".")
    if price < 1:
        return f"{price:.4f}".rstrip("0").rstrip(".")
    return f"{price:.2f}"


def build_fallback_ai_verdict(token_data: dict[str, Any]) -> str:
    symbol = str(token_data.get("symbol") or "TOKEN")
    liq = float(token_data.get("liquidity_usd") or 0.0)
    vol_5m = float(token_data.get("volume_5m") or 0.0)
    vol_1h = float(token_data.get("volume_1h") or 0.0)
    buys = int(token_data.get("buys_5m") or 0)
    sells = int(token_data.get("sells_5m") or 0)
    risk_level = str(token_data.get("risk_level") or "WARNING")
    lp_locked = float(token_data.get("lp_locked_pct") or 0.0)

    flow_desc = (
        f"strong buy-side pressure ({buys} buys vs {sells} sells)"
        if buys >= sells
        else f"elevated sell-side distribution ({sells} sells vs {buys} buys)"
    )
    if risk_level == "SAFE":
        sec_sentence = (
            f"RugCheck confirms a clean SAFE contract profile with {lp_locked:.0f}% LP locked, "
            f"supporting institutional-grade execution on Solana."
        )
    elif risk_level == "WARNING":
        sec_sentence = "RugCheck flags a WARNING status; monitor holder concentration and pool depth closely before sizing in."
    else:
        sec_sentence = "RugCheck triggers a high-risk DANGER alert; extreme caution is advised due to contract or liquidity vulnerabilities."

    return (
        f"${symbol} is showing ${vol_5m:,.0f} in 5-minute volume (${vol_1h:,.0f} 1h) against ${liq:,.0f} in liquidity with {flow_desc}. "
        f"{sec_sentence}"
    )


async def generate_ai_verdict(token_data: dict[str, Any]) -> str:
    """
    Calls Google Gemini 2.5 Flash REST API (timeout 4s) to generate a concise 2-sentence
    Bloomberg/Solana TV analyst verdict in English, cached in memory per mint address.
    Falls back to a metrics-based analyst verdict if GEMINI_API_KEY is empty or on error/timeout.
    """
    mint = str(token_data.get("mint") or "").strip()
    if mint and mint in _ai_verdict_cache:
        return _ai_verdict_cache[mint]

    fallback = build_fallback_ai_verdict(token_data)
    if not settings.GEMINI_API_KEY:
        if mint:
            _ai_verdict_cache[mint] = fallback
        return fallback

    name = str(token_data.get("name") or token_data.get("symbol") or "Solana Token")
    symbol = str(token_data.get("symbol") or "TOKEN")
    price_str = format_spoken_price(float(token_data.get("price_usd") or 0.0))
    liq = float(token_data.get("liquidity_usd") or 0.0)
    vol_5m = float(token_data.get("volume_5m") or 0.0)
    vol_1h = float(token_data.get("volume_1h") or 0.0)
    buys = int(token_data.get("buys_5m") or 0)
    sells = int(token_data.get("sells_5m") or 0)
    ratio = round(buys / max(sells, 1), 2)
    risk_level = str(token_data.get("risk_level") or "WARNING")
    risk_score = int(token_data.get("risk_score") or 50)
    lp_locked = float(token_data.get("lp_locked_pct") or 0.0)

    prompt = (
        "You are a senior Bloomberg & Solana DeFi crypto market analyst on a live 24/7 broadcast desk. "
        "Provide an ultra-concise crypto analyst verdict in English (maximum 2 sentences, plain text only, "
        "no markdown, no bullet points, no emojis) based on these live metrics:\n"
        f"- Token: {name} (${symbol})\n"
        f"- Price: ${price_str} USD\n"
        f"- Pool Liquidity: ${liq:,.0f} USD\n"
        f"- Volume: ${vol_5m:,.0f} (5m) / ${vol_1h:,.0f} (1h)\n"
        f"- 5m Order Flow: {buys} buys vs {sells} sells (Buy/Sell ratio: {ratio})\n"
        f"- RugCheck Security Status: {risk_level} (Risk Score: {risk_score}/100, LP Locked: {lp_locked}%)"
    )

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.5-flash:generateContent?key={settings.GEMINI_API_KEY}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.35,
            "maxOutputTokens": 120,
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
                cleaned = " ".join(raw_text.replace("*", "").replace("#", "").split())
                if cleaned:
                    if mint:
                        _ai_verdict_cache[mint] = cleaned
                    return cleaned
    except Exception as exc:  # noqa: BLE001
        logger.warning("Gemini AI verdict fallback triggered for %s: %s", symbol, exc)

    if mint:
        _ai_verdict_cache[mint] = fallback
    return fallback


def build_safe_gem_tts_text(token: dict[str, Any]) -> str:
    symbol = token.get("symbol", "Token")
    price_str = format_spoken_price(float(token.get("price_usd") or 0.0))
    liq = round(float(token.get("liquidity_usd") or 0.0))
    vol_1h = round(float(token.get("volume_1h") or 0.0))
    ai_verdict = str(token.get("ai_verdict") or "").strip()
    base_text = (
        f"New safe gem detected: {symbol}, trading at {price_str} dollars, "
        f"with {liq} dollars in liquidity and {vol_1h} dollars in one-hour volume. "
        f"Contract verified safe on RugCheck."
    )
    return f"{base_text} AI Analyst Verdict: {ai_verdict}" if ai_verdict else base_text


def build_audit_tts_text(token: dict[str, Any]) -> str:
    symbol = token.get("symbol", "TOKEN")
    status = token.get("risk_level", "WARNING")
    liq = round(float(token.get("liquidity_usd") or 0.0))
    ai_verdict = str(token.get("ai_verdict") or "").strip()
    requested_by = str(token.get("requested_by") or "").strip()
    requester_prefix = f"Requested by {requested_by}. " if requested_by else ""
    base_text = (
        f"{requester_prefix}Audit complete for {symbol}. "
        f"Security status is {status}, liquidity is {liq} dollars."
    )
    return f"{base_text} AI Analyst Verdict: {ai_verdict}" if ai_verdict else base_text


class MemecoinScanner:
    """
    Polls DexScreener every 10s for the latest Solana memecoins:
      1) GET {DEXSCREENER_BASE_URL}/token-profiles/latest/v1
      2) GET {DEXSCREENER_BASE_URL}/tokens/v1/solana/{addresses}
    And enriches each token with RugCheck risk summary:
      3) GET {RUGCHECK_BASE_URL}/v1/tokens/{mint}/report/summary
    """

    def __init__(self, news_bot: NewsBot) -> None:
        self.news_bot = news_bot
        self.tokens: list[dict[str, Any]] = []
        self.latest_safe_gem: dict[str, Any] | None = None
        self.latest_audit: dict[str, Any] | None = None
        self.stats = {
            "total_scanned": 0,
            "safe_count": 0,
            "warning_count": 0,
            "danger_count": 0,
            "whale_alerts_count": 0,
        }
        self._rugcheck_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._seen_mints: dict[str, float] = {}
        self._running = False

    async def fetch_solana_latest_addresses(
        self, client: httpx.AsyncClient
    ) -> tuple[list[str], dict[str, dict[str, Any]]]:
        """
        Calls `https://api.dexscreener.com/token-profiles/latest/v1`
        and extracts Solana token addresses + profile metadata (icon, description, links).
        """
        url = f"{settings.DEXSCREENER_BASE_URL}/token-profiles/latest/v1"
        resp = await client.get(url)
        resp.raise_for_status()
        profiles = resp.json()

        addresses: list[str] = []
        profile_map: dict[str, dict[str, Any]] = {}

        if isinstance(profiles, list):
            for p in profiles:
                if not isinstance(p, dict):
                    continue
                if str(p.get("chainId", "")).lower() != "solana":
                    continue
                addr = str(p.get("tokenAddress") or "").strip()
                if addr and addr not in profile_map:
                    addresses.append(addr)
                    profile_map[addr] = p
                if len(addresses) >= 30:
                    break

        return addresses, profile_map

    async def fetch_tokens_market_data(
        self,
        client: httpx.AsyncClient,
        addresses: list[str],
    ) -> list[dict[str, Any]]:
        """
        Calls `https://api.dexscreener.com/tokens/v1/solana/{addresses}`
        for up to 30 comma-separated Solana token addresses.
        """
        if not addresses:
            return []
        joined = ",".join(addresses[:30])
        url = f"{settings.DEXSCREENER_BASE_URL}/tokens/v1/solana/{joined}"
        resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("pairs"), list):
            return data["pairs"]
        return []

    async def fetch_rugcheck_summary(
        self,
        client: httpx.AsyncClient,
        mint: str,
        liquidity_usd: float = 0.0,
    ) -> dict[str, Any]:
        """
        Calls `https://api.rugcheck.xyz/v1/tokens/{mint}/report/summary`
        with a 5-minute in-memory cache per mint to avoid rate limits.
        """
        now = time.time()
        cached = self._rugcheck_cache.get(mint)
        if cached and (now - cached[0]) < 300:
            return cached[1]

        url = f"{settings.RUGCHECK_BASE_URL}/v1/tokens/{mint}/report/summary"
        summary_data: dict[str, Any] | None = None
        try:
            resp = await client.get(url, timeout=6.0)
            if resp.status_code == 200:
                summary_data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.debug("RugCheck fetch failed for %s: %s", mint, exc)

        result = classify_rugcheck_summary(summary_data, liquidity_usd=liquidity_usd)
        self._rugcheck_cache[mint] = (now, result)
        return result

    def _select_best_pairs_by_mint(
        self, pairs: list[dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        """
        Groups returned pairs by baseToken.address and picks the pair with highest USD liquidity.
        """
        best: dict[str, dict[str, Any]] = {}
        for pair in pairs:
            if not isinstance(pair, dict):
                continue
            base = pair.get("baseToken") or {}
            mint = str(base.get("address") or "").strip()
            if not mint:
                continue
            liq = float((pair.get("liquidity") or {}).get("usd") or 0.0)
            existing = best.get(mint)
            if existing is None:
                best[mint] = pair
            else:
                existing_liq = float(
                    (existing.get("liquidity") or {}).get("usd") or 0.0
                )
                if liq > existing_liq:
                    best[mint] = pair
        return best

    def _build_token_payload(
        self,
        mint: str,
        pair: dict[str, Any],
        rug_info: dict[str, Any],
        profile: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        base = pair.get("baseToken") or {}
        liq_obj = pair.get("liquidity") or {}
        vol_obj = pair.get("volume") or {}
        chg_obj = pair.get("priceChange") or {}
        txns_m5 = (pair.get("txns") or {}).get("m5") or {}
        info_obj = pair.get("info") or {}

        price_usd = float(pair.get("priceUsd") or 0.0)
        liquidity_usd = float(liq_obj.get("usd") or 0.0)
        volume_5m = float(vol_obj.get("m5") or 0.0)
        volume_1h = float(vol_obj.get("h1") or 0.0)
        change_5m = float(chg_obj.get("m5") or 0.0)
        change_1h = float(chg_obj.get("h1") or 0.0)
        fdv = float(pair.get("fdv") or pair.get("marketCap") or 0.0)

        icon_url = (
            info_obj.get("imageUrl") or (profile.get("icon") if profile else None) or ""
        )

        token_dict = {
            "mint": mint,
            "symbol": str(base.get("symbol") or "SOLMEME").upper()[:14],
            "name": str(base.get("name") or base.get("symbol") or "Solana Memecoin")[
                :36
            ],
            "pair_address": str(pair.get("pairAddress") or ""),
            "dex_id": str(pair.get("dexId") or "raydium"),
            "price_usd": price_usd,
            "liquidity_usd": round(liquidity_usd, 2),
            "volume_5m": round(volume_5m, 2),
            "volume_1h": round(volume_1h, 2),
            "change_5m": round(change_5m, 2),
            "change_1h": round(change_1h, 2),
            "fdv_usd": round(fdv, 2),
            "buys_5m": int(txns_m5.get("buys") or 0),
            "sells_5m": int(txns_m5.get("sells") or 0),
            "icon": icon_url,
            "dex_url": str(pair.get("url") or f"https://dexscreener.com/solana/{mint}"),
            "risk_level": rug_info["risk_level"],
            "risk_score": rug_info["risk_score"],
            "risk_reasons": rug_info["risk_reasons"],
            "lp_locked_pct": rug_info["lp_locked_pct"],
            "scanned_at": datetime.now(UTC).isoformat(),
        }
        token_dict["ai_verdict"] = _ai_verdict_cache.get(
            mint
        ) or build_fallback_ai_verdict(token_dict)
        return token_dict

    async def scan_once(
        self,
        client: httpx.AsyncClient | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """
        Executes a single scan cycle:
          - Fetches latest Solana token profiles from DexScreener
          - Fetches market metrics for those addresses
          - Audits each token with RugCheck summary
          - Evaluates Whale Buy alerts
        Returns dict with keys: `tokens`, `new_safe_gems`, `whale_alerts`.
        """
        close_client = False
        if client is None:
            client = httpx.AsyncClient(timeout=10.0, follow_redirects=True)
            close_client = True

        updated_tokens: list[dict[str, Any]] = []
        new_safe_gems: list[dict[str, Any]] = []
        whale_alerts: list[dict[str, Any]] = []

        try:
            addresses, profile_map = await self.fetch_solana_latest_addresses(client)
            pairs = await self.fetch_tokens_market_data(client, addresses)
            best_pairs = self._select_best_pairs_by_mint(pairs)

            # Audit up to 12 tokens per 10s cycle concurrently so scan stays fast
            selected_mints = list(best_pairs.keys())[:12]
            rug_tasks = [
                self.fetch_rugcheck_summary(
                    client,
                    mint,
                    liquidity_usd=float(
                        (best_pairs[mint].get("liquidity") or {}).get("usd") or 0.0
                    ),
                )
                for mint in selected_mints
            ]
            rug_results = await asyncio.gather(*rug_tasks, return_exceptions=True)

            now = time.time()
            for mint, rug_res in zip(selected_mints, rug_results):
                if isinstance(rug_res, Exception):
                    rug_info = classify_rugcheck_summary(None, 0.0)
                else:
                    rug_info = rug_res

                pair = best_pairs[mint]
                token_payload = self._build_token_payload(
                    mint=mint,
                    pair=pair,
                    rug_info=rug_info,
                    profile=profile_map.get(mint),
                )

                is_first_seen = mint not in self._seen_mints
                self._seen_mints[mint] = now

                if is_first_seen:
                    self.stats["total_scanned"] += 1
                    lvl = token_payload["risk_level"]
                    if lvl == "SAFE":
                        self.stats["safe_count"] += 1
                    elif lvl == "WARNING":
                        self.stats["warning_count"] += 1
                    else:
                        self.stats["danger_count"] += 1

                # Check if this is a newly discovered SAFE gem
                if token_payload["risk_level"] == "SAFE" and (
                    is_first_seen or self.latest_safe_gem is None
                ):
                    if (
                        is_first_seen
                        and float(token_payload.get("liquidity_usd") or 0.0) >= 5000.0
                    ):
                        token_payload["ai_verdict"] = await generate_ai_verdict(
                            token_payload
                        )
                    token_payload["tts_text"] = build_safe_gem_tts_text(token_payload)
                    self.latest_safe_gem = token_payload
                    if is_first_seen:
                        new_safe_gems.append(token_payload)

                # Evaluate sudden volume for WHALE BUY alert
                whale_alert = self.news_bot.evaluate_whale_activity(token_payload)
                if whale_alert:
                    self.stats["whale_alerts_count"] += 1
                    whale_alerts.append(whale_alert)

                updated_tokens.append(token_payload)

            # Merge into self.tokens (keep latest 40, sorted with newest/active first)
            existing_by_mint = {t["mint"]: t for t in self.tokens}
            for t in updated_tokens:
                existing_by_mint[t["mint"]] = t

            merged = list(existing_by_mint.values())
            merged.sort(key=lambda x: x.get("scanned_at", ""), reverse=True)
            self.tokens = merged[:40]

            # If we don't have a focus gem yet, pick the safest/highest liquidity token
            if self.latest_safe_gem is None and self.tokens:
                safe_candidates = [t for t in self.tokens if t["risk_level"] == "SAFE"]
                if safe_candidates:
                    self.latest_safe_gem = safe_candidates[0]
                else:
                    self.latest_safe_gem = self.tokens[0]

        except Exception as exc:  # noqa: BLE001
            logger.warning("Scan cycle error: %s", exc)
        finally:
            if close_client:
                await client.aclose()

        return {
            "tokens": updated_tokens,
            "new_safe_gems": new_safe_gems,
            "whale_alerts": whale_alerts,
        }

    async def audit_token_on_demand(
        self,
        token_address: str,
        client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        """
        On-demand audit for `POST /api/check/{token_address}` (`!check` command).
        Queries DexScreener `/tokens/v1/solana/{token_address}` and RugCheck `/v1/tokens/{mint}/report/summary`.
        """
        mint = token_address.strip()
        close_client = False
        if client is None:
            client = httpx.AsyncClient(timeout=10.0, follow_redirects=True)
            close_client = True

        try:
            pairs = await self.fetch_tokens_market_data(client, [mint])
            best_pairs = self._select_best_pairs_by_mint(pairs)
            pair = best_pairs.get(mint) or (pairs[0] if pairs else {})

            liq_usd = (
                float(((pair.get("liquidity") or {}).get("usd")) or 0.0)
                if pair
                else 0.0
            )
            # Force fresh RugCheck check on manual !check
            self._rugcheck_cache.pop(mint, None)
            rug_info = await self.fetch_rugcheck_summary(
                client, mint, liquidity_usd=liq_usd
            )

            if pair:
                payload = self._build_token_payload(
                    mint=mint, pair=pair, rug_info=rug_info
                )
            else:
                payload = {
                    "mint": mint,
                    "symbol": mint[:6].upper(),
                    "name": f"Token {mint[:8]}",
                    "pair_address": "",
                    "dex_id": "solana",
                    "price_usd": 0.0,
                    "liquidity_usd": 0.0,
                    "volume_5m": 0.0,
                    "volume_1h": 0.0,
                    "change_5m": 0.0,
                    "change_1h": 0.0,
                    "fdv_usd": 0.0,
                    "buys_5m": 0,
                    "sells_5m": 0,
                    "icon": "",
                    "dex_url": f"https://dexscreener.com/solana/{mint}",
                    "risk_level": rug_info["risk_level"],
                    "risk_score": rug_info["risk_score"],
                    "risk_reasons": rug_info["risk_reasons"],
                    "lp_locked_pct": rug_info["lp_locked_pct"],
                    "scanned_at": datetime.now(UTC).isoformat(),
                }

            payload["is_manual_check"] = True
            payload["ai_verdict"] = await generate_ai_verdict(payload)
            payload["tts_text"] = build_audit_tts_text(payload)
            self.latest_audit = payload
            return payload
        finally:
            if close_client:
                await client.aclose()

    async def run_loop(
        self,
        on_scan_result: Callable[[dict[str, Any]], Coroutine[Any, Any, None]],
    ) -> None:
        self._running = True
        logger.info(
            "Starting MemecoinScanner loop (interval=%ss)", settings.SCAN_INTERVAL_SEC
        )
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            while self._running:
                result = await self.scan_once(client)
                try:
                    await on_scan_result(result)
                except Exception as exc:  # noqa: BLE001
                    logger.error("Error in on_scan_result callback: %s", exc)
                await asyncio.sleep(settings.SCAN_INTERVAL_SEC)

    def stop(self) -> None:
        self._running = False
