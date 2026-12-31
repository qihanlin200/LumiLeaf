"""Rank external discoveries before spending the read budget. Never rewrite a source URL."""
import re
from urllib.parse import parse_qsl, urlsplit

from lumileaf.services.retrieval import query_terms, terms
from .paper_reading import expanded


def search_terms(query):
    """Match local and external passages against the same bilingual terminology."""
    return query_terms(expanded(query))


def _identity(query, item):
    """A deduplication key, or None for intermediaries with no usable content."""
    if item.get("kind") == "academic":
        return str(item.get("id") or item.get("url") or "").casefold()
    url = str(item.get("url") or item.get("id") or "")
    try:
        parsed = urlsplit(url)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if not host:
        return url
    path = parsed.path.rstrip("/")
    if host in ("google.com", "www.google.com") and path.lower() in ("/goto", "/url"):
        return None
    if (host in ("openreview.net", "www.openreview.net") and path.lower() == "/revisions"
            and not re.search(r"\brevisions?\b|修订|版本历史", query, re.I)):
        return None
    # Keep document IDs, versions, etc. Only discard analytics parameters for comparison.
    params = sorted((k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                    if not k.lower().startswith("utm_") and k.lower() not in ("gclid", "fbclid", "msclkid"))
    return host, port, path, tuple(params)


def _score(keywords, item):
    """Prefer distinct topic matches, with an extra vote for each term in the title."""
    title = keywords.intersection(terms(item.get("title") or ""))
    # Crossref metadata consists of the venue, year and DOI, not an abstract.
    body = set() if item.get("level") == "题录" else keywords.intersection(terms(item.get("text") or ""))
    return 2 * len(title | body) + len(title)


def match_score(query, item):
    return _score(search_terms(query), item) if _identity(query, item) is not None else 0


def ranked_candidates(query, items, *, seen=None):
    """Keep provider order on ties or when the query and results share no vocabulary."""
    if seen is None:
        seen = set()
    keywords = search_terms(query)
    ranked = []
    for item in items:
        key = _identity(query, item)
        if key is not None and key not in seen:
            ranked.append((_score(keywords, item), key, item))
    ranked.sort(key=lambda row: row[0], reverse=True)
    results = []
    for score, key, item in ranked:
        if not score and ranked[0][0]:
            break
        if key not in seen:
            seen.add(key)
            results.append(item)
    return results
