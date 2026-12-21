"""
freshness.py: finds questions whose answer changes over time
(people in a role, rankings, prices, news, versions).
Used by the planner and the researcher.
"""
import re
from datetime import datetime, timezone

_FRESH_WORDS = [
    # time words
    "latest", "current", "currently", "right now", "today", "tonight",
    "this year", "this month", "this week", "now", "newest", "recent",
    "recently", "news", "update", "updates", "trending", "trend",
    # rankings and "who" questions
    "richest", "wealthiest", "tallest", "biggest", "largest", "fastest",
    "oldest", "youngest", "most popular", "highest", "lowest",
    "top", "best", "worst", "ranking", "ranked", "rank",
    "who is", "who are",
    # roles
    "ceo", "president", "prime minister", "chief minister",
    # numbers that change
    "price", "pricing", "cost", "stock", "net worth", "salary", "score",
    "winner", "won", "champion", "population", "how much", "how many",
    # releases and comparisons
    "release", "released", "version", "benchmark", "review", "rating",
    "compare", "vs", "versus", "weather", "election",
]

_FRESH_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in sorted(_FRESH_WORDS, key=len, reverse=True)) + r")\b"
)
_YEAR_PATTERN = re.compile(r"\b20(?:2[3-9]|[3-9]\d)\b")


def needs_fresh_data(text: str) -> bool:
    """True if the answer may have changed since the model's training data."""
    t = text.lower()
    return bool(_FRESH_PATTERN.search(t) or _YEAR_PATTERN.search(t))


def add_current_year(query: str, original_text: str = "") -> str:
    """Add the current year to a search query when the topic changes over time."""
    if not needs_fresh_data(original_text or query):
        return query
    if re.search(r"\b20\d{2}\b", query):
        return query
    return f"{query} {datetime.now(timezone.utc).year}"