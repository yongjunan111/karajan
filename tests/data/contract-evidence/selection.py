from datetime import timezone, datetime
from urllib.parse import urlsplit, urlunsplit


def _parse_time(value):
    """Return an aware datetime for an ISO8601 string, or None if invalid."""
    if not isinstance(value, str):
        return None
    text = value[:-1] + "+00:00" if value[-1:] in ("Z", "z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
        return None
    return parsed


def _identifier(url):
    """Return the canonical identifier for an HTTP(S) URL, or None if invalid."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        host = parts.hostname
    except ValueError:
        return None
    if scheme not in ("http", "https") or not host:
        return None
    pairs = []
    for pair in parts.query.split("&"):
        if not pair:
            continue
        key = pair.split("=", 1)[0]
        if key.startswith("utm_"):
            continue
        pairs.append((key, pair))
    pairs.sort()
    query = "&".join(pair for _, pair in pairs)
    path = parts.path or "/"
    return urlunsplit((scheme, parts.netloc.lower(), path, query, ""))


def _is_valid(record):
    """Return (identifier, datetime, title) for a valid record, else None."""
    if not isinstance(record, dict):
        return None
    title = record.get("title")
    if not isinstance(title, str) or not title.strip():
        return None
    identifier = _identifier(record.get("url"))
    if identifier is None:
        return None
    moment = _parse_time(record.get("published_at"))
    if moment is None:
        return None
    return identifier, moment.astimezone(timezone.utc), title.strip()


def select_articles(records, limit=5):
    """Return a selection and diagnostics for the article reporter."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise ValueError("limit must be a non-negative integer")

    rejected = 0
    valid = 0
    best = {}
    for record in records:
        checked = _is_valid(record)
        if checked is None:
            rejected += 1
            continue
        valid += 1
        identifier, moment, title = checked
        kept = best.get(identifier)
        if kept is None or moment > kept[0]:
            best[identifier] = (moment, title)

    duplicates = valid - len(best)

    ordered = sorted(best.items(), key=lambda item: item[0])
    ordered.sort(key=lambda item: item[1][0], reverse=True)

    articles = [
        {
            "title": title,
            "url": identifier,
            "published_at": moment.astimezone(timezone.utc).isoformat(),
        }
        for identifier, (moment, title) in ordered[:limit]
    ]
    return {"articles": articles, "rejected": rejected, "duplicates": duplicates}
