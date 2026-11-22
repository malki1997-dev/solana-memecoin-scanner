import os
from pathlib import Path
from typing import ClassVar

from dotenv import load_dotenv

# Load root .env if present
ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")
load_dotenv(Path(__file__).resolve().parent / ".env")


class Settings:
    BACKEND_HOST: str = os.getenv("BACKEND_HOST", "0.0.0.0")
    BACKEND_PORT: int = int(os.getenv("BACKEND_PORT", "8000"))
    PUBLIC_BACKEND_URL: str = os.getenv(
        "PUBLIC_BACKEND_URL", "http://localhost:8000"
    ).rstrip("/")
    CORS_ORIGINS: ClassVar[list[str]] = [
        o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()
    ]

    # External APIs (configurable via environment, no hardcoded endpoints in logic)
    DEXSCREENER_BASE_URL: str = os.getenv(
        "DEXSCREENER_BASE_URL", "https://api.dexscreener.com"
    ).rstrip("/")
    RUGCHECK_BASE_URL: str = os.getenv(
        "RUGCHECK_BASE_URL", "https://api.rugcheck.xyz"
    ).rstrip("/")
    CRYPTOPANIC_BASE_URL: str = os.getenv(
        "CRYPTOPANIC_BASE_URL", "https://cryptopanic.com/api/free/v1/posts/"
    )
    _raw_cp_key: str = os.getenv("CRYPTOPANIC_API_KEY", "").strip()
    CRYPTOPANIC_API_KEY: str = (
        "" if _raw_cp_key in ("", "your_cryptopanic_api_key_here") else _raw_cp_key
    )
    _raw_gemini_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    GEMINI_API_KEY: str = (
        "" if _raw_gemini_key in ("", "your_gemini_api_key_here") else _raw_gemini_key
    )
    # YouTube Live Chat & 24/7 RTMP Streamer Configuration
    _raw_yt_id: str = os.getenv("YOUTUBE_VIDEO_ID", "").strip()
    YOUTUBE_VIDEO_ID: str = (
        "" if _raw_yt_id in ("", "your_youtube_video_id_here") else _raw_yt_id
    )
    _raw_yt_stream_key: str = os.getenv("YOUTUBE_STREAM_KEY", "").strip()
    YOUTUBE_STREAM_KEY: str = (
        ""
        if _raw_yt_stream_key in ("", "your_youtube_stream_key_here")
        else _raw_yt_stream_key
    )
    YOUTUBE_CHECK_COOLDOWN_SEC: int = int(os.getenv("YOUTUBE_CHECK_COOLDOWN_SEC", "20"))
    # Official YouTube Data API v3 (comma-separated keys allowed for quota rotation)
    YOUTUBE_API_KEY: str = os.getenv("YOUTUBE_API_KEY", "").strip()
    YOUTUBE_CHAT_POLL_SECONDS: float = float(os.getenv("YOUTUBE_CHAT_POLL_SECONDS", "45"))
    RSS_FALLBACK_URL: str = os.getenv(
        "RSS_FALLBACK_URL", "https://cointelegraph.com/rss"
    )

    # Intervals & Thresholds
    SCAN_INTERVAL_SEC: int = int(os.getenv("SCAN_INTERVAL_SEC", "10"))
    NEWS_INTERVAL_SEC: int = int(os.getenv("NEWS_INTERVAL_SEC", "60"))
    WHALE_VOLUME_5M_THRESHOLD_USD: float = float(
        os.getenv("WHALE_VOLUME_5M_THRESHOLD_USD", "25000")
    )
    WHALE_LIQUIDITY_RATIO_THRESHOLD: float = float(
        os.getenv("WHALE_LIQUIDITY_RATIO_THRESHOLD", "0.35")
    )
    MIN_FEED_LIQUIDITY_USD: float = float(
        os.getenv("MIN_FEED_LIQUIDITY_USD", "500")
    )
    MIN_FEED_VOLUME_5M_USD: float = float(
        os.getenv("MIN_FEED_VOLUME_5M_USD", "50")
    )
    BLOCKED_KEYWORDS: ClassVar[list[str]] = [
        kw.strip().lower()
        for kw in os.getenv(
            "BLOCKED_KEYWORDS",
            "nsfw,porn,xxx,hentai,nude,sex,onlyfans,cock,dick,pussy,fuck,shit,bitch,"
            "whore,slut,nigga,nigger,faggot,retard,kike,chink,spic,tranny,nazi,hitler,"
            "isis,terrorist,rape,pedo,suicide,kill,murder,trump,biden,kamala,obama,"
            "maga,democrat,republican,israel,palestine,gaza,hamas",
        ).split(",")
        if kw.strip()
    ]

    # Missing-data score cap & required important fields
    PARTIAL_DATA_SCORE_CAP: int = 80
    IMPORTANT_TOKEN_FIELDS: ClassVar[tuple[str, ...]] = (
        "top10_pct",
        "lp_locked_pct",
        "liquidity_usd",
    )

    # Audio / TTS
    TTS_VOICE: str = os.getenv("TTS_VOICE", "en-US-BrianNeural")
    TTS_RATE: str = os.getenv("TTS_RATE", "-10%")
    TTS_VOLUME: str = os.getenv("TTS_VOLUME", "+20%")
    TTS_ENABLED: bool = os.getenv("TTS_ENABLED", "true").lower() in ("true", "1", "yes")
    AUDIO_DIR: Path = Path(__file__).resolve().parent / "audio_cache"


settings = Settings()
settings.AUDIO_DIR.mkdir(parents=True, exist_ok=True)
