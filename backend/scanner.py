import asyncio
import json
import logging
import re
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import httpx

from config import settings
from news_bot import NewsBot

logger = logging.getLogger("memecoin.scanner")

_ai_verdict_cache: dict[str, str] = {}
_BLOCKLIST_PATH = Path(__file__).resolve().parent / "blocklist.json"


def _load_blocked_terms() -> tuple[str, ...]:
    try:
        data = json.loads(_BLOCKLIST_PATH.read_text(encoding="utf-8"))
        terms = data.get("blocked_terms") or []
        return tuple(str(t).strip().lower() for t in terms if str(t).strip())
    except Exception:  # noqa: BLE001
        return tuple(settings.BLOCKED_KEYWORDS)


BLOCKED_TERMS: tuple[str, ...] = _load_blocked_terms()


@dataclass(frozen=True)
class TokenSnapshot:
    mint: str
    symbol: str
    name: str
    price_usd: float
    liquidity_usd: float
    vol5m: float
    vol1h: float
    buys5m: int
    sells5m: int
    top10_pct: float | None
    mint_authority: bool | None
    lp_locked_pct: float | None
    age_minutes: float | None
    risk_status: str
    risk_score: int | None
    data_quality: str
    fetched_at: str
    missing_fields: tuple[str, ...] = field(default_factory=tuple)
    is_blocked: bool = False

BANNED_AI_WORDS: tuple[str, ...] = (
    "institutional-grade",
    "guaranteed",
    "gem",
    "moon",
    "100x",
    "safe",
    "buy now",
    "financial advice",
)

_BANNED_WORD_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(rf"\b{re.escape(w)}\b", re.IGNORECASE)
    if " " not in w and "-" not in w
    else re.compile(re.escape(w), re.IGNORECASE)
    for w in BANNED_AI_WORDS
)


def is_blocked(name: str, symbol: str) -> bool:
    """Returns True if token name or symbol matches any term in blocklist.json."""
    combined = f"{name} {symbol}".lower()
    for term in BLOCKED_TERMS:
        if len(term) <= 4:
            if re.search(rf"\b{re.escape(term)}\b", combined):
                return True
        elif term in combined:
            return True
    return False


def is_token_blocked(name: str, symbol: str) -> bool:
    return is_blocked(name, symbol)


def mask_token_label(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return "***"
    return f"{cleaned[0]}***"


def validate_ai_summary(text: str) -> bool:
    """Rejects empty text or any response containing hype/banned words."""
    if not text or not text.strip():
        return False
    return not any(pat.search(text) for pat in _BANNED_WORD_PATTERNS)


def format_usd(value: float | None) -> str:
    """Shared USD formatter: >=1M -> $1.2M, >=1K -> $12.5K (round half up), <1K -> $547."""
    val = float(value or 0.0)
    if val <= 0:
        return "$0"
    d = Decimal(str(val))
    if val >= 1_000_000:
        rounded = (d / Decimal(1000000)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        return f"${rounded}M"
    if val >= 1_000:
        rounded = (d / Decimal(1000)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        return f"${rounded}K"
    rounded = d.quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return f"${rounded}"


MAX_SCORE = 90  # global cap on final risk score


def format_compact_usd(val: float) -> str:
    return format_usd(val)


def format_token_age(pair_created_at_ms: float | None) -> tuple[str, float | None]:
    """Returns (human_readable_age, age_minutes) from DexScreener pairCreatedAt (ms)."""
    if not pair_created_at_ms:
        return "Unknown", None
    try:
        created_ms = float(pair_created_at_ms)
    except (TypeError, ValueError):
        return "Unknown", None
    if created_ms <= 0:
        return "Unknown", None
    age_min = max(0.0, (time.time() * 1000.0 - created_ms) / 60_000.0)
    if age_min < 60:
        return f"{round(age_min)}m", age_min
    if age_min < 1440:
        return f"{round(age_min / 60.0)}h", age_min
    return f"{round(age_min / 1440.0)}d", age_min


def _extract_top10_pct(summary_data: dict[str, Any]) -> float | None:
    top_holders = summary_data.get("topHolders")
    if isinstance(top_holders, list) and top_holders:
        known_accounts = summary_data.get("knownAccounts") or {}
        non_lp_holders = [
            h
            for h in top_holders
            if isinstance(h, dict)
            and not h.get("isLP")
            and (
                (known_accounts.get(h.get("owner") or h.get("address") or "") or {}).get(
                    "type"
                )
                != "AMM"
            )
        ]
        target_holders = non_lp_holders if non_lp_holders else top_holders
        total = 0.0
        found = False
        for h in target_holders[:10]:
            if isinstance(h, dict) and h.get("pct") is not None:
                try:
                    total += float(h["pct"])
                    found = True
                except (TypeError, ValueError):
                    continue
        if found:
            return round(min(100.0, max(0.0, total)), 1)
    if summary_data.get("topHoldersPct") is not None:
        try:
            return round(float(summary_data["topHoldersPct"]), 1)
        except (TypeError, ValueError):
            return None
    return None


def classify_rugcheck_summary(
    summary_data: dict[str, Any] | None,
    liquidity_usd: float = 0.0,
    volume_5m: float = 0.0,
    volume_1h: float = 0.0,
    pair_created_at_ms: float | None = None,
    has_market_data: bool = True,
) -> dict[str, Any]:
    """
    Deterministic rule-based scorer (0 = highest risk, 100 = cleanest, None = UNVERIFIED)
    using verifiable DexScreener and RugCheck metrics.
    Returns:
      - risk_status / risk_level: "NO MAJOR FLAGS" | "CAUTION" | "HIGH RISK" | "UNVERIFIED"
      - risk_score: int (0..100) or None when UNVERIFIED
      - risk_reasons: list[str]
      - lp_locked_pct: float
      - checklist: list[dict] (4-item Verification Checklist)
    """
    age_label, age_min = format_token_age(pair_created_at_ms)

    if liquidity_usd <= 0 or not has_market_data or not summary_data or not isinstance(summary_data, dict):
        checklist = [
            {"label": "Mint Authority", "value": "Unknown", "status": "unknown"},
            {"label": "Top 10 Holders", "value": "N/A", "status": "unknown"},
            {
                "label": "Liquidity",
                "value": format_compact_usd(liquidity_usd),
                "status": "danger" if liquidity_usd <= 0 else "warn",
            },
            {"label": "Token Age", "value": age_label, "status": "unknown" if age_min is None else "ok"},
        ]
        return {
            "risk_status": "UNVERIFIED",
            "risk_level": "UNVERIFIED",
            "risk_score": None,
            "data_quality": "PARTIAL DATA",
            "top10_pct": None,
            "mint_authority": None,
            "age_minutes": age_min,
            "risk_reasons": ["Insufficient on-chain data for automated risk scan."],
            "lp_locked_pct": 0.0,
            "checklist": checklist,
        }

    risks_list = summary_data.get("risks") or []
    danger_count = 0
    warn_count = 0
    reasons: list[str] = []
    mint_flag_in_risks = False
    freeze_flag_in_risks = False

    for r in risks_list:
        if not isinstance(r, dict):
            continue
        lvl = str(r.get("level", "")).lower()
        name = str(r.get("name") or r.get("description") or "Risk detected")
        name_low = name.lower()
        if "mint" in name_low and ("authority" in name_low or "enabled" in name_low or "mutable" in name_low):
            mint_flag_in_risks = True
        if "freeze" in name_low and ("authority" in name_low or "enabled" in name_low):
            freeze_flag_in_risks = True
        if lvl in ("danger", "critical", "high", "error"):
            danger_count += 1
            reasons.append(f"🚨 {name}")
        elif lvl in ("warn", "warning", "medium"):
            warn_count += 1
            reasons.append(f"⚠️ {name}")
        else:
            reasons.append(f"ℹ️ {name}")

    mint_enabled = bool(summary_data.get("mintAuthority")) or mint_flag_in_risks
    freeze_enabled = bool(summary_data.get("freezeAuthority")) or freeze_flag_in_risks
    top10_pct = _extract_top10_pct(summary_data)
    raw_lp_locked = summary_data.get("lpLockedPct")
    if raw_lp_locked is None and isinstance(summary_data.get("markets"), list):
        for mkt in summary_data["markets"]:
            if isinstance(mkt, dict):
                lp_info = mkt.get("lp") or {}
                if lp_info.get("lpLockedPct") is not None:
                    raw_lp_locked = lp_info.get("lpLockedPct")
                    break
    lp_locked_opt: float | None = (
        float(raw_lp_locked) if raw_lp_locked is not None else None
    )
    lp_locked = lp_locked_opt if lp_locked_opt is not None else 0.0

    score = 100

    # 1. Mint Authority
    if mint_enabled:
        score -= 35
        mint_item = {"label": "Mint Authority", "value": "Enabled", "status": "danger"}
    else:
        mint_item = {"label": "Mint Authority", "value": "Disabled", "status": "ok"}

    # 2. Freeze Authority
    if freeze_enabled:
        score -= 25

    # 3. Top 10 Holders concentration
    if top10_pct is None:
        score -= 5
        holders_item = {"label": "Top 10 Holders", "value": "N/A", "status": "warn"}
    elif top10_pct >= 70.0:
        score -= 30
        holders_item = {"label": "Top 10 Holders", "value": f"{top10_pct:.0f}%", "status": "danger"}
    elif top10_pct >= 50.0:
        score -= 22
        holders_item = {"label": "Top 10 Holders", "value": f"{top10_pct:.0f}%", "status": "warn"}
    elif top10_pct >= 45.0:
        score -= 15
        holders_item = {"label": "Top 10 Holders", "value": f"{top10_pct:.0f}%", "status": "warn"}
    else:
        holders_item = {"label": "Top 10 Holders", "value": f"{top10_pct:.0f}%", "status": "ok"}

    # 4. Liquidity & LP Locked
    liq_str = format_compact_usd(liquidity_usd)
    if liquidity_usd < 2000:
        score -= 30
        liq_item = {"label": "Liquidity", "value": liq_str, "status": "danger"}
    elif liquidity_usd < 10000:
        score -= 15
        liq_item = {"label": "Liquidity", "value": liq_str, "status": "warn"}
    elif liquidity_usd < 25000 and lp_locked < 50.0:
        score -= 8
        liq_item = {"label": "Liquidity", "value": liq_str, "status": "warn"}
    else:
        liq_item = {"label": "Liquidity", "value": liq_str, "status": "ok"}

    if lp_locked < 50.0 and liquidity_usd < 50000:
        score -= 12
    elif lp_locked < 80.0:
        score -= 8

    # 5. Token Age & Volume
    if age_min is None:
        age_item = {"label": "Token Age", "value": "Unknown", "status": "warn"}
    elif age_min < 5.0:
        score -= 10
        age_item = {"label": "Token Age", "value": age_label, "status": "warn"}
    elif age_min < 30.0:
        score -= 5
        age_item = {"label": "Token Age", "value": age_label, "status": "warn"}
    else:
        age_item = {"label": "Token Age", "value": age_label, "status": "ok"}

    if volume_1h < 500.0 and volume_5m < 100.0:
        score -= 10

    # Additional RugCheck risk penalties not already counted via mint/freeze
    extra_dangers = max(0, danger_count - int(mint_flag_in_risks) - int(freeze_flag_in_risks))
    score -= min(2, extra_dangers) * 15
    score -= min(3, warn_count) * 5

    risk_score = max(0, min(100, round(score)))

    _field_labels = {
        "top10_pct": "Top 10 Holders",
        "lp_locked_pct": "LP Locked",
        "liquidity_usd": "Liquidity",
        "mint_authority": "Mint Authority",
        "age_minutes": "Token Age",
    }
    important_values: dict[str, Any] = {
        "top10_pct": top10_pct,
        "lp_locked_pct": lp_locked_opt,
        "liquidity_usd": liquidity_usd if liquidity_usd > 0 else None,
        "mint_authority": mint_enabled,
        "age_minutes": age_min,
    }
    missing_keys = [
        field
        for field in settings.IMPORTANT_TOKEN_FIELDS
        if important_values.get(field) is None
    ]
    missing_fields = tuple(_field_labels.get(f, f) for f in missing_keys)
    if missing_keys:
        data_quality = "PARTIAL DATA"
        risk_score = min(risk_score, settings.PARTIAL_DATA_SCORE_CAP)
    else:
        data_quality = "FULL DATA"
    risk_score = min(risk_score, MAX_SCORE)

    checklist = [mint_item, holders_item, liq_item, age_item]

    if mint_enabled or freeze_enabled or liquidity_usd < 1500 or risk_score < 45:
        risk_status = "HIGH RISK"
    elif risk_score < 75 or danger_count >= 1 or warn_count >= 2 or liquidity_usd < 10000:
        risk_status = "CAUTION"
    else:
        risk_status = "NO MAJOR FLAGS"

    if not reasons:
        if data_quality == "PARTIAL DATA":
            reasons = [f"⚠️ Partial data: {', '.join(missing_fields)} unavailable"]
        elif risk_status == "NO MAJOR FLAGS":
            reasons = ["✅ No major contract or liquidity flags detected"]
        elif risk_status == "CAUTION":
            reasons = ["⚠️ Moderate risk flags: verify liquidity and holder spread"]
        else:
            reasons = ["🚨 High risk flags detected in contract or liquidity"]
    elif data_quality == "PARTIAL DATA":
        reasons = [r for r in reasons if "No major contract" not in r]
        reasons.insert(0, f"⚠️ Partial data: {', '.join(missing_fields)} unavailable")

    return {
        "risk_status": risk_status,
        "risk_level": risk_status,
        "risk_score": risk_score,
        "data_quality": data_quality,
        "missing_fields": list(missing_fields),
        "top10_pct": top10_pct,
        "mint_authority": mint_enabled,
        "age_minutes": age_min,
        "risk_reasons": reasons[:4],
        "lp_locked_pct": round(lp_locked, 2),
        "checklist": checklist,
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


def build_snapshot_summary(snapshot: TokenSnapshot, extra_note: str = "") -> str:
    """Builds the summary strictly from TokenSnapshot numbers using shared format_usd."""
    if snapshot.risk_status == "UNVERIFIED" or snapshot.liquidity_usd <= 0:
        return "Insufficient on-chain data for automated risk scan."

    score_str = f"{snapshot.risk_score}/100" if snapshot.risk_score is not None else "N/A"
    lp_val = snapshot.lp_locked_pct if snapshot.lp_locked_pct is not None else 0.0
    liq_str = format_usd(snapshot.liquidity_usd)
    vol5m_str = format_usd(snapshot.vol5m)
    vol1h_str = format_usd(snapshot.vol1h)
    base = (
        f"${snapshot.symbol} has {liq_str} in pool liquidity, "
        f"{vol5m_str} in 5m volume ({vol1h_str} 1h), "
        f"with {snapshot.buys5m} buys and {snapshot.sells5m} sells. "
        f"Automated scan status: {snapshot.risk_status} ({score_str}, {lp_val:.0f}% LP locked)."
    )
    if snapshot.data_quality == "PARTIAL DATA":
        missing_str = (
            ", ".join(snapshot.missing_fields)
            if snapshot.missing_fields
            else "key on-chain fields"
        )
        base = f"{base} Partial data: {missing_str} unavailable."
    note = extra_note.strip()
    if note and not re.search(r"\d", note) and validate_ai_summary(note):
        return f"{base} {note}"
    return base


def _snapshot_from_dict(token_data: dict[str, Any]) -> TokenSnapshot:
    snap = token_data.get("_snapshot")
    if isinstance(snap, TokenSnapshot):
        return snap
    lp_raw = token_data.get("lp_locked_pct")
    return TokenSnapshot(
        mint=str(token_data.get("mint") or ""),
        symbol=str(token_data.get("symbol") or "TOKEN"),
        name=str(token_data.get("name") or token_data.get("symbol") or "Solana Token"),
        price_usd=float(token_data.get("price_usd") or 0.0),
        liquidity_usd=float(token_data.get("liquidity_usd") or 0.0),
        vol5m=float(token_data.get("volume_5m") or 0.0),
        vol1h=float(token_data.get("volume_1h") or 0.0),
        buys5m=int(token_data.get("buys_5m") or 0),
        sells5m=int(token_data.get("sells_5m") or 0),
        top10_pct=token_data.get("top10_pct"),
        mint_authority=token_data.get("mint_authority"),
        lp_locked_pct=float(lp_raw) if lp_raw is not None else None,
        age_minutes=token_data.get("age_minutes"),
        risk_status=str(
            token_data.get("risk_status") or token_data.get("risk_level") or "UNVERIFIED"
        ),
        risk_score=token_data.get("risk_score"),
        data_quality=str(token_data.get("data_quality") or "FULL DATA"),
        fetched_at=str(token_data.get("scanned_at") or datetime.now(UTC).isoformat()),
        missing_fields=tuple(token_data.get("missing_fields") or ()),
        is_blocked=bool(token_data.get("is_blocked", False)),
    )


def build_fallback_ai_verdict(token_data: dict[str, Any]) -> str:
    return build_snapshot_summary(_snapshot_from_dict(token_data))


async def generate_ai_verdict(token_data: dict[str, Any]) -> str:
    """
    Fills all numeric metrics deterministically from TokenSnapshot.
    Optionally calls Gemini 2.5 Flash for a short qualitative sentence with NO numbers.
    """
    snapshot = _snapshot_from_dict(token_data)
    if snapshot.risk_status == "UNVERIFIED" or snapshot.liquidity_usd <= 0:
        return "Insufficient on-chain data for automated risk scan."

    mint = snapshot.mint.strip()
    if mint and mint in _ai_verdict_cache:
        cached_note = _ai_verdict_cache[mint]
        if not re.search(r"\d", cached_note) and validate_ai_summary(cached_note):
            return build_snapshot_summary(snapshot, cached_note)

    fallback = build_snapshot_summary(snapshot)
    if not settings.GEMINI_API_KEY:
        return fallback

    prompt = (
        "You are an automated on-chain data reporter. Write ONLY one short qualitative sentence "
        "describing order flow and liquidity posture from these metrics. "
        "STRICT RULES: Plain text only, NO numbers or digits (0-9) anywhere in your reply, "
        "no markdown, no emojis, no financial advice, and never use words like "
        "safe, gem, moon, 100x, guaranteed, institutional-grade, or buy now.\n"
        f"- Token: ${snapshot.symbol}\n"
        f"- Liquidity: ${snapshot.liquidity_usd:,.0f} USD\n"
        f"- 5m Order Flow: {snapshot.buys5m} buys vs {snapshot.sells5m} sells\n"
        f"- Scan Status: {snapshot.risk_status}"
    )

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-flash-lite-latest:generateContent?key={settings.GEMINI_API_KEY}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 80,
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
                if not re.search(r"\d", cleaned) and validate_ai_summary(cleaned):
                    if mint:
                        _ai_verdict_cache[mint] = cleaned
                    return build_snapshot_summary(snapshot, cleaned)
                logger.warning("Gemini output rejected (digits or banned word) for %s", snapshot.symbol)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Gemini AI verdict fallback triggered for %s: %s", snapshot.symbol, exc)

    return fallback


def build_safe_gem_tts_text(token: dict[str, Any]) -> str:
    spoken_symbol = "Token" if token.get("is_blocked") else token.get("symbol", "Token")
    price_str = format_spoken_price(float(token.get("price_usd") or 0.0))
    liq = round(float(token.get("liquidity_usd") or 0.0))
    vol_1h = round(float(token.get("volume_1h") or 0.0))
    ai_verdict = str(token.get("ai_verdict") or "").strip()
    if token.get("is_blocked") and token.get("symbol"):
        ai_verdict = ai_verdict.replace(f"${token['symbol']}", "Token").replace(
            str(token["symbol"]), "Token"
        )
    base_text = (
        f"Token spotlight: {spoken_symbol}, trading at {price_str} dollars, "
        f"with {liq} dollars in liquidity and {vol_1h} dollars in one-hour volume. "
        f"Automated scan status: No major flags."
    )
    return f"{base_text} Summary: {ai_verdict}" if ai_verdict else base_text


def build_audit_tts_text(token: dict[str, Any]) -> str:
    spoken_symbol = "Token" if token.get("is_blocked") else token.get("symbol", "TOKEN")
    status = token.get("risk_status") or token.get("risk_level") or "UNVERIFIED"
    liq = round(float(token.get("liquidity_usd") or 0.0))
    ai_verdict = str(token.get("ai_verdict") or "").strip()
    if token.get("is_blocked") and token.get("symbol"):
        ai_verdict = ai_verdict.replace(f"${token['symbol']}", "Token").replace(
            str(token["symbol"]), "Token"
        )
    requested_by = str(token.get("requested_by") or "").strip()
    requester_prefix = f"Requested by {requested_by}. " if requested_by else ""
    base_text = (
        f"{requester_prefix}Audit complete for {spoken_symbol}. "
        f"Scan status is {status}, liquidity is {liq} dollars."
    )
    return f"{base_text} Summary: {ai_verdict}" if ai_verdict else base_text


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
            "unverified_count": 0,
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
        volume_5m: float = 0.0,
        volume_1h: float = 0.0,
        pair_created_at_ms: float | None = None,
        has_market_data: bool = True,
    ) -> dict[str, Any]:
        """
        Calls `https://api.rugcheck.xyz/v1/tokens/{mint}/report/summary`
        with a 5-minute in-memory cache per mint to avoid rate limits.
        """
        now = time.time()
        cached = self._rugcheck_cache.get(mint)
        if cached and (now - cached[0]) < 300:
            return cached[1]

        report_url = f"{settings.RUGCHECK_BASE_URL}/v1/tokens/{mint}/report"
        summary_url = f"{settings.RUGCHECK_BASE_URL}/v1/tokens/{mint}/report/summary"
        summary_data: dict[str, Any] | None = None
        for url in (report_url, summary_url):
            try:
                resp = await client.get(url, timeout=6.0)
                if resp.status_code == 200:
                    summary_data = resp.json()
                    break
            except Exception as exc:  # noqa: BLE001
                logger.debug("RugCheck fetch failed for %s (%s): %s", mint, url, exc)

        result = classify_rugcheck_summary(
            summary_data,
            liquidity_usd=liquidity_usd,
            volume_5m=volume_5m,
            volume_1h=volume_1h,
            pair_created_at_ms=pair_created_at_ms,
            has_market_data=has_market_data,
        )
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

        raw_symbol = str(base.get("symbol") or "SOLMEME").upper()[:14]
        raw_name = str(base.get("name") or base.get("symbol") or "Solana Memecoin")[:36]
        blocked = is_blocked(raw_name, raw_symbol)
        display_symbol = mask_token_label(raw_symbol) if blocked else raw_symbol
        display_name = mask_token_label(raw_name) if blocked else raw_name
        fetched_at = datetime.now(UTC).isoformat()
        buys_5m = int(txns_m5.get("buys") or 0)
        sells_5m = int(txns_m5.get("sells") or 0)

        snapshot = TokenSnapshot(
            mint=mint,
            symbol=display_symbol,
            name=display_name,
            price_usd=price_usd,
            liquidity_usd=round(liquidity_usd, 2),
            vol5m=round(volume_5m, 2),
            vol1h=round(volume_1h, 2),
            buys5m=buys_5m,
            sells5m=sells_5m,
            top10_pct=rug_info.get("top10_pct"),
            mint_authority=rug_info.get("mint_authority"),
            lp_locked_pct=rug_info.get("lp_locked_pct"),
            age_minutes=rug_info.get("age_minutes"),
            risk_status=rug_info.get("risk_status", rug_info["risk_level"]),
            risk_score=rug_info["risk_score"],
            data_quality=rug_info.get("data_quality", "FULL DATA"),
            fetched_at=fetched_at,
            missing_fields=tuple(rug_info.get("missing_fields") or ()),
            is_blocked=blocked,
        )

        token_dict = {
            "mint": snapshot.mint,
            "symbol": snapshot.symbol,
            "name": snapshot.name,
            "is_blocked": snapshot.is_blocked,
            "pair_address": str(pair.get("pairAddress") or ""),
            "dex_id": str(pair.get("dexId") or "raydium"),
            "price_usd": snapshot.price_usd,
            "liquidity_usd": snapshot.liquidity_usd,
            "volume_5m": snapshot.vol5m,
            "volume_1h": snapshot.vol1h,
            "change_5m": round(change_5m, 2),
            "change_1h": round(change_1h, 2),
            "fdv_usd": round(fdv, 2),
            "buys_5m": snapshot.buys5m,
            "sells_5m": snapshot.sells5m,
            "icon": icon_url,
            "dex_url": str(pair.get("url") or f"https://dexscreener.com/solana/{mint}"),
            "risk_status": snapshot.risk_status,
            "risk_level": rug_info["risk_level"],
            "risk_score": snapshot.risk_score,
            "data_quality": snapshot.data_quality,
            "missing_fields": list(snapshot.missing_fields),
            "top10_pct": snapshot.top10_pct,
            "mint_authority": snapshot.mint_authority,
            "age_minutes": snapshot.age_minutes,
            "risk_reasons": rug_info["risk_reasons"],
            "lp_locked_pct": rug_info["lp_locked_pct"],
            "checklist": [
                {**item, "value": format_usd(snapshot.liquidity_usd)}
                if item.get("label") == "Liquidity"
                else dict(item)
                for item in (rug_info.get("checklist") or [])
            ],
            "pair_created_at": pair.get("pairCreatedAt"),
            "scanned_at": snapshot.fetched_at,
        }
        cached_note = _ai_verdict_cache.get(mint, "")
        verdict = build_snapshot_summary(snapshot, cached_note)
        token_dict["ai_verdict"] = verdict
        token_dict["summary"] = verdict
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

            # Filter out junk ($0/low liquidity, minimal volume) before RugCheck
            # (blocked tokens are kept in data and masked in UI/TTS)
            filtered_mints: list[str] = []
            for mint, pair in best_pairs.items():
                liq = float((pair.get("liquidity") or {}).get("usd") or 0.0)
                vol_obj = pair.get("volume") or {}
                vol_5m = float(vol_obj.get("m5") or 0.0)
                vol_1h = float(vol_obj.get("h1") or 0.0)
                if liq <= 0 or liq < settings.MIN_FEED_LIQUIDITY_USD:
                    continue
                if vol_5m < settings.MIN_FEED_VOLUME_5M_USD and vol_1h < settings.MIN_FEED_VOLUME_5M_USD:
                    continue
                filtered_mints.append(mint)

            # Audit up to 12 tokens per 10s cycle concurrently so scan stays fast
            selected_mints = filtered_mints[:12]
            rug_tasks = [
                self.fetch_rugcheck_summary(
                    client,
                    mint,
                    liquidity_usd=float(
                        (best_pairs[mint].get("liquidity") or {}).get("usd") or 0.0
                    ),
                    volume_5m=float(
                        ((best_pairs[mint].get("volume") or {}).get("m5")) or 0.0
                    ),
                    volume_1h=float(
                        ((best_pairs[mint].get("volume") or {}).get("h1")) or 0.0
                    ),
                    pair_created_at_ms=best_pairs[mint].get("pairCreatedAt"),
                    has_market_data=True,
                )
                for mint in selected_mints
            ]
            rug_results = await asyncio.gather(*rug_tasks, return_exceptions=True)

            now = time.time()
            for mint, rug_res in zip(selected_mints, rug_results):
                pair = best_pairs[mint]
                if isinstance(rug_res, Exception):
                    rug_info = classify_rugcheck_summary(
                        None,
                        liquidity_usd=float((pair.get("liquidity") or {}).get("usd") or 0.0),
                        pair_created_at_ms=pair.get("pairCreatedAt"),
                        has_market_data=True,
                    )
                else:
                    rug_info = rug_res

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
                    lvl = token_payload["risk_status"]
                    if lvl == "NO MAJOR FLAGS":
                        self.stats["safe_count"] += 1
                    elif lvl == "CAUTION":
                        self.stats["warning_count"] += 1
                    elif lvl == "HIGH RISK":
                        self.stats["danger_count"] += 1
                    else:
                        self.stats["unverified_count"] += 1

                # Check if this is a newly discovered NO MAJOR FLAGS token (never spotlight blocked tokens)
                if (
                    not token_payload.get("is_blocked")
                    and token_payload["risk_status"] == "NO MAJOR FLAGS"
                    and (is_first_seen or self.latest_safe_gem is None)
                ):
                    if (
                        is_first_seen
                        and float(token_payload.get("liquidity_usd") or 0.0) >= 5000.0
                    ):
                        verdict = await generate_ai_verdict(token_payload)
                        token_payload["ai_verdict"] = verdict
                        token_payload["summary"] = verdict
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

            # If we don't have a focus token yet, pick the cleanest non-blocked token
            if self.latest_safe_gem is None and self.tokens:
                non_blocked = [t for t in self.tokens if not t.get("is_blocked")]
                clean_candidates = [
                    t for t in non_blocked if t.get("risk_status") == "NO MAJOR FLAGS"
                ]
                if clean_candidates:
                    self.latest_safe_gem = clean_candidates[0]
                elif non_blocked:
                    self.latest_safe_gem = non_blocked[0]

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
            vol_obj = (pair.get("volume") or {}) if pair else {}
            vol_5m = float(vol_obj.get("m5") or 0.0)
            vol_1h = float(vol_obj.get("h1") or 0.0)
            created_ms = pair.get("pairCreatedAt") if pair else None

            # Force fresh RugCheck check on manual !check
            self._rugcheck_cache.pop(mint, None)
            rug_info = await self.fetch_rugcheck_summary(
                client,
                mint,
                liquidity_usd=liq_usd,
                volume_5m=vol_5m,
                volume_1h=vol_1h,
                pair_created_at_ms=created_ms,
                has_market_data=bool(pair),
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
                    "risk_status": rug_info.get("risk_status", "UNVERIFIED"),
                    "risk_level": rug_info["risk_level"],
                    "risk_score": rug_info["risk_score"],
                    "risk_reasons": rug_info["risk_reasons"],
                    "lp_locked_pct": rug_info["lp_locked_pct"],
                    "checklist": rug_info.get("checklist") or [],
                    "pair_created_at": None,
                    "scanned_at": datetime.now(UTC).isoformat(),
                }

            payload["is_manual_check"] = True
            verdict = await generate_ai_verdict(payload)
            payload["ai_verdict"] = verdict
            payload["summary"] = verdict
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
