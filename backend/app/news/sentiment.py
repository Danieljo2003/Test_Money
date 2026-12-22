import re
from collections.abc import Iterable
from typing import Any


POSITIVE_TERMS = frozenset(
    {
        "beat",
        "beats",
        "bullish",
        "growth",
        "gain",
        "gains",
        "improve",
        "improved",
        "innovation",
        "outperform",
        "profit",
        "record",
        "rise",
        "rises",
        "strong",
        "upgrade",
        "upgraded",
        "surge",
    }
)
NEGATIVE_TERMS = frozenset(
    {
        "bearish",
        "decline",
        "declines",
        "downgrade",
        "downgraded",
        "fall",
        "falls",
        "fraud",
        "investigation",
        "lawsuit",
        "miss",
        "misses",
        "loss",
        "losses",
        "outage",
        "recall",
        "recession",
        "weak",
        "warning",
    }
)
EVENT_CATEGORIES = {
    "earnings": ("earnings", "revenue", "quarterly results", "guidance"),
    "merger_acquisition": ("merger", "acquisition", "acquires", "buyout"),
    "regulatory": ("regulator", "sec ", "antitrust", "lawsuit", "investigation"),
    "executive": ("ceo", "chief executive", "steps down", "appointed"),
    "macro": ("federal reserve", "inflation", "unemployment", "interest rate"),
}
TOKEN_PATTERN = re.compile(r"[a-z]+")


def analyze_news_article(article: dict[str, Any], symbol: str) -> dict[str, Any]:
    headline = str(article.get("headline") or "")
    summary = str(article.get("summary") or "")
    text = f"{headline} {summary}".lower()
    tokens = TOKEN_PATTERN.findall(text)
    positive = sum(token in POSITIVE_TERMS for token in tokens)
    negative = sum(token in NEGATIVE_TERMS for token in tokens)
    evidence = positive + negative
    sentiment = (positive - negative) / evidence if evidence else 0.0
    sentiment = max(-1.0, min(1.0, sentiment))

    if abs(sentiment) >= 0.5:
        impact = "high"
    elif abs(sentiment) >= 0.2:
        impact = "medium"
    else:
        impact = "low"
    category = next(
        (
            name
            for name, phrases in EVENT_CATEGORIES.items()
            if any(phrase in text for phrase in phrases)
        ),
        "general",
    )
    symbols = [str(value).upper() for value in article.get("symbols", [])]
    return {
        "symbol": symbol.upper(),
        "sentiment": round(sentiment, 4),
        "sentiment_label": (
            "positive" if sentiment > 0 else "negative" if sentiment < 0 else "neutral"
        ),
        "impact": impact,
        "relevance": 1.0 if symbol.upper() in symbols else 0.0,
        "category": category,
        "method": "transparent_keyword_baseline",
        "evidence_terms": {
            "positive": sorted(
                {token for token in tokens if token in POSITIVE_TERMS}
            ),
            "negative": sorted(
                {token for token in tokens if token in NEGATIVE_TERMS}
            ),
        },
    }


def deduplicate_articles(articles: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for article in articles:
        external_id = str(article.get("external_id") or "")
        if not external_id:
            raise ValueError("Cada noticia debe tener external_id")
        unique.setdefault(external_id, article)
    return list(unique.values())
