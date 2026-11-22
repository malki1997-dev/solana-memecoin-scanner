import asyncio
import logging
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Any

import httpx

from config import settings

logger = logging.getLogger("memecoin.news_bot")


class NewsBot:
    """
    Fetches urgent Crypto news via CryptoPanic API (or free Crypto RSS fallback)
    and generates 'WHALE BUY' alerts when sudden volume spikes are detected.
    """

    def __init__(self) -> None:
        self.recent_news: list[dict[str, Any]] = []
        self.whale_alerts: list[dict[str, Any]] = []
        self._seen_news_ids: set[str] = set()
        self._seen_whale_keys: dict[str, float] = {}
        self._running: bool = False

    async def fetch_latest_news(
        self, client: httpx.AsyncClient | None = None
    ) -> list[dict[str, Any]]:
        """
        Attempts CryptoPanic API first if API key is set, otherwise uses RSS fallback.
        """
        close_client = False
        if client is None:
            client = httpx.AsyncClient(timeout=10.0, follow_redirects=True)
            close_client = True

        new_items: list[dict[str, Any]] = []
        try:
            if settings.CRYPTOPANIC_API_KEY:
                new_items = await self._fetch_cryptopanic(client)
            if not new_items:
                new_items = await self._fetch_rss_fallback(client)
        except Exception as exc:  # noqa: BLE001
            logger.warning("News fetch error: %s", exc)

        if close_client:
            await client.aclose()

        # If first run and still empty (e.g., offline environment), seed initial broadcast banner
        if not self.recent_news and not new_items:
            seed_item = {
                "id": f"seed-{int(time.time())}",
                "type": "BREAKING_NEWS",
                "category": "NEWS",
                "title": "SOLANA DEX SCANNER 24/7 ACTIVE — LIVE LIQUIDITY & WHALE VOLUME MONITORING",
                "source": "Scanner System",
                "url": "",
                "timestamp": datetime.now(UTC).isoformat(),
            }
            self.recent_news.append(seed_item)
            new_items.append(seed_item)

        return new_items

    async def _fetch_cryptopanic(
        self, client: httpx.AsyncClient
    ) -> list[dict[str, Any]]:
        params = {
            "auth_token": settings.CRYPTOPANIC_API_KEY,
            "public": "true",
            "kind": "news",
            "filter": "hot",
        }
        resp = await client.get(settings.CRYPTOPANIC_BASE_URL, params=params)
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results", [])
        added: list[dict[str, Any]] = []

        for item in results[:10]:
            news_id = f"cp-{item.get('id', item.get('title', '')[:32])}"
            if news_id in self._seen_news_ids:
                continue
            self._seen_news_ids.add(news_id)
            news_obj = {
                "id": news_id,
                "type": "BREAKING_NEWS",
                "category": "NEWS",
                "title": item.get("title", "Breaking Crypto News"),
                "source": item.get("domain") or "CryptoPanic",
                "url": item.get("url") or "",
                "timestamp": item.get("published_at") or datetime.now(UTC).isoformat(),
            }
            self.recent_news.insert(0, news_obj)
            added.append(news_obj)

        self.recent_news = self.recent_news[:30]
        return added

    async def _fetch_rss_fallback(
        self, client: httpx.AsyncClient
    ) -> list[dict[str, Any]]:
        headers = {"User-Agent": "Mozilla/5.0 (compatible; MemecoinScanner/1.0)"}
        resp = await client.get(settings.RSS_FALLBACK_URL, headers=headers)
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        added: list[dict[str, Any]] = []

        channel = root.find("channel")
        items = (
            channel.findall("item") if channel is not None else root.findall(".//item")
        )

        for item in items[:8]:
            title_el = item.find("title")
            link_el = item.find("link")
            pub_el = item.find("pubDate")
            guid_el = item.find("guid")

            title = (title_el.text or "").strip() if title_el is not None else ""
            if not title:
                continue
            link = (link_el.text or "").strip() if link_el is not None else ""
            guid = (
                (guid_el.text or link or title[:40]).strip()
                if guid_el is not None
                else (link or title[:40])
            )
            news_id = f"rss-{abs(hash(guid))}"

            if news_id in self._seen_news_ids:
                continue
            self._seen_news_ids.add(news_id)

            news_obj = {
                "id": news_id,
                "type": "BREAKING_NEWS",
                "category": "NEWS",
                "title": title,
                "source": "Crypto RSS Live",
                "url": link,
                "timestamp": (
                    pub_el.text.strip()
                    if pub_el is not None and pub_el.text
                    else datetime.now(UTC).isoformat()
                ),
            }
            self.recent_news.insert(0, news_obj)
            added.append(news_obj)

        self.recent_news = self.recent_news[:30]
        return added

    def evaluate_whale_activity(self, token: dict[str, Any]) -> dict[str, Any] | None:
        """
        Detects sudden volume spikes and generates a 'WHALE BUY' alert.
        Triggers when:
          1) 5-minute volume >= WHALE_VOLUME_5M_THRESHOLD_USD, OR
          2) 5-minute volume >= 35% of total pool liquidity (minimum $5,000 volume)
             with non-negative 5m price action.
        """
        mint = token.get("mint", "")
        symbol = token.get("symbol", "UNKNOWN")
        volume_5m = float(token.get("volume_5m") or 0.0)
        liquidity = float(token.get("liquidity_usd") or 0.0)
        change_5m = float(token.get("change_5m") or 0.0)
        price_usd = float(token.get("price_usd") or 0.0)

        now = time.time()
        # Cooldown 120s per token mint for whale alert
        last_alert = self._seen_whale_keys.get(mint, 0.0)
        if mint and (now - last_alert) < 120:
            return None

        is_high_abs_vol = volume_5m >= settings.WHALE_VOLUME_5M_THRESHOLD_USD
        liq_ratio = (volume_5m / liquidity) if liquidity > 0 else 0.0
        is_sudden_spike = (
            volume_5m >= 5000.0
            and liq_ratio >= settings.WHALE_LIQUIDITY_RATIO_THRESHOLD
            and change_5m >= -2.0
        )

        if not (is_high_abs_vol or is_sudden_spike):
            return None

        if mint:
            self._seen_whale_keys[mint] = now

        amount_usd = round(volume_5m)
        spoken_symbol = "Token" if token.get("is_blocked") else symbol
        tts_text = (
            f"Whale alert on {spoken_symbol}! "
            f"A massive buy order of {amount_usd} dollars just hit the pool."
        )

        alert_obj = {
            "id": f"whale-{mint[:8]}-{int(now)}",
            "type": "WHALE_ALERT",
            "category": "WHALE BUY",
            "mint": mint,
            "symbol": symbol,
            "name": token.get("name", symbol),
            "volume_5m": round(volume_5m, 2),
            "liquidity_usd": round(liquidity, 2),
            "change_5m": round(change_5m, 2),
            "price_usd": price_usd,
            "risk_level": token.get("risk_level", "WARNING"),
            "title": (
                f"🐳 WHALE BUY DETECTED ON ${symbol}! "
                f"Vol 5m: ${volume_5m:,.0f} | Liq: ${liquidity:,.0f} | "
                f"5m: {'+' if change_5m >= 0 else ''}{change_5m:.1f}%"
            ),
            "tts_text": tts_text,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        self.whale_alerts.insert(0, alert_obj)
        self.whale_alerts = self.whale_alerts[:30]
        return alert_obj

    async def run_loop(
        self,
        broadcast_cb: Callable[[dict[str, Any]], Coroutine[Any, Any, None]],
    ) -> None:
        self._running = True
        logger.info("Starting NewsBot loop (interval=%ss)", settings.NEWS_INTERVAL_SEC)
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            while self._running:
                try:
                    new_items = await self.fetch_latest_news(client)
                    for item in new_items[:5]:
                        await broadcast_cb(item)
                except Exception as exc:  # noqa: BLE001
                    logger.error("Error in NewsBot loop: %s", exc)
                await asyncio.sleep(settings.NEWS_INTERVAL_SEC)

    def stop(self) -> None:
        self._running = False
