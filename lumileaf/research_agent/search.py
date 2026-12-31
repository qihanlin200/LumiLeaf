"""External discovery providers. Evidence levels describe what was retrieved."""
import json
import re
from time import monotonic
from urllib.parse import quote_plus, urljoin, urlsplit

from lumileaf.services.identity import KEYRING_SERVICE
from lumileaf.services.profiles import SEARCH_ENGINES
from lumileaf.services.lazy import httpx, keyring
from .policy import Exhausted
from .search_ranking import ranked_candidates, search_terms
from lumileaf.logger import get_logger, preview, response_size


log = get_logger(__name__)

SEARCH_ACCOUNTS = {"Bright Data": "search-brightdata"}
BRIGHTDATA_ZONE_ACCOUNT = "search-brightdata-serp-zone"


def _source_label(url):
    """Keep diagnostic addresses useful without recording URL query credentials."""
    try:
        parsed = urlsplit(str(url or ""))
    except ValueError:
        return "无效地址"
    return f"{parsed.netloc.rsplit('@', 1)[-1]}{parsed.path}" if parsed.netloc else parsed.path or "未知地址"


def _safe_error_message(exc):
    message = str(exc)
    message = re.sub(r"https?://[^\s'\"<>]+", lambda match: _source_label(match.group()), message)
    return preview(message, 200)


def search_key(provider):
    try:
        return keyring.get_password(KEYRING_SERVICE, SEARCH_ACCOUNTS[provider]) or ""
    except keyring.errors.KeyringError:
        return ""


def brightdata_zone():
    try:
        return keyring.get_password(KEYRING_SERVICE, BRIGHTDATA_ZONE_ACCOUNT) or ""
    except keyring.errors.KeyringError:
        return ""


def search_web(query, *, start=0, engine="bing", timeout=90):
    if engine not in SEARCH_ENGINES:
        raise ValueError("不支持的 Bright Data 搜索引擎")
    key = search_key("Bright Data")
    if not key:
        raise ValueError("未配置 Bright Data API Key")
    zone = brightdata_zone()
    if not zone:
        raise ValueError("未配置 Bright Data SERP Zone")
    url = f"https://www.{engine}.com/search?q={quote_plus(query)}&brd_json=1"
    if start:
        url += f"&{'first' if engine == 'bing' else 'start'}={start + 1 if engine == 'bing' else start}"
    started = monotonic()
    log.info("网页搜索请求：Bright Data，搜索引擎 {}，起点 {}，查询 {}", engine, start, preview(query, 200))
    response = httpx.post(
        "https://api.brightdata.com/request",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={"zone": zone, "url": url, "format": "json"},
        timeout=timeout,
    )
    log.info("网页搜索 HTTP 响应：{}，{} 字节，用时 {:.2f} 秒", response.status_code,
             response_size(response), monotonic() - started)
    if type(response.status_code) is int and response.status_code >= 400:
        log.warning("Bright Data 网页搜索返回 HTTP {}", response.status_code)
    response.raise_for_status()
    try:
        payload = response.json()
        if "body" in payload:
            if payload.get("status_code") != 200:
                raise ValueError(f"Bright Data 搜索失败（HTTP {payload.get('status_code')}）")
            payload = json.loads(payload["body"])
        organic = payload["organic"]
        if not isinstance(organic, list):
            raise ValueError("Bright Data 搜索结果格式异常")
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise ValueError("Bright Data 未返回有效的搜索结果") from exc
    results = []
    for item in organic:
        if not isinstance(item, dict):
            continue
        target = item.get("link") or item.get("url")
        title = item.get("title")
        if not isinstance(target, str) or not isinstance(title, str) or not title.strip():
            continue
        try:
            parsed = urlsplit(target)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.port not in (None, 80, 443):
                continue
        except ValueError:
            continue
        snippet = item.get("description") or item.get("snippet")
        results.append(dict(kind="web", id=target, url=target, title=title,
                            level="搜索摘要", text=snippet if isinstance(snippet, str) else ""))
    log.info("网页搜索返回：{} 条；前 3 项 {}", len(results),
             [preview(item["title"], 100) for item in results[:3]])
    for rank, item in enumerate(results, start=1):
        log.debug("网页搜索候选：第 {} 条，站点 {}，标题 {}", rank,
                  urlsplit(item["url"]).hostname, preview(item["title"], 160))
    return results


def public_address(url):
    """Check public HTTP(S) destinations before local reads and remote extraction."""
    from ipaddress import ip_address
    from socket import getaddrinfo

    parsed = urlsplit(url)
    if (parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username is not None
            or parsed.port not in (None, 80, 443) or "\\" in url or "%" in parsed.netloc
            or any(c.isspace() or ord(c) < 32 for c in url)):
        raise ValueError("仅支持不带凭据的公开网页地址")
    records = getaddrinfo(parsed.hostname, parsed.port or 443)
    if not records or not all(ip_address(record[4][0]).is_global for record in records):
        raise ValueError("目标解析到非公网地址")
    return parsed


def read_public_source(entry, query, limit):
    """Read a bounded public page or open PDF, retaining discovery metadata on failure."""
    from html.parser import HTMLParser

    from lumileaf.services.lazy import fitz
    from .operations import PDF_LOCK
    from lumileaf.services.retrieval import terms

    class PageText(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parts = []
            self.hidden = 0

        def handle_starttag(self, tag, attrs):
            if not self.hidden and tag in ("li", "td", "th", "tr", "h1", "h2", "h3", "p", "br"):
                self.parts.append("\n")
            if tag in ("script", "style", "head", "nav", "footer"):
                self.hidden += 1

        def handle_endtag(self, tag):
            if tag in ("script", "style", "head", "nav", "footer"):
                self.hidden = max(0, self.hidden - 1)

        def handle_data(self, data):
            if not self.hidden and data.strip():
                self.parts.append(" ".join(data.split()))

    urls = entry.get("pdf_urls", []) if entry["kind"] == "academic" else [entry["url"]]
    if not urls:
        log.warning("公开资料未读取：没有可用原文地址，来源 {}，标题 {}", entry["kind"],
                    preview(entry.get("title", ""), 100))
        return entry
    url = urls[0]
    started = monotonic()
    try:
        limit.before_dispatch()
        policy = getattr(getattr(limit, "allowance", None), "policy", {})
        ceiling = policy.get("max_download_bytes", 6_000_000) if isinstance(policy, dict) else 6_000_000
        visited = set()
        while True:
            parsed = public_address(url)
            if url in visited or len(visited) >= 20:
                raise ValueError("公开资料重定向过多或循环")
            visited.add(url)
            limit.before_dispatch()
            channel = "pdf" if entry["kind"] == "academic" else "web_read"
            timeout = limit.timeout(channel, 4) if hasattr(type(limit), "timeout") else 4
            with httpx.stream("GET", url, timeout=timeout, follow_redirects=False, trust_env=False) as response:
                if response.status_code in (301, 302, 303, 307, 308) and response.headers.get("location"):
                    url = urljoin(url, response.headers["location"])
                    continue
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_bytes():
                    limit.check()
                    if len(data) + len(chunk) > ceiling:
                        log.warning("公开资料未读取：超过下载预算 {} 字节，地址 {}", ceiling, _source_label(url))
                        return dict(entry, read_error=f"超过下载预算 {ceiling} 字节")
                    data.extend(chunk)
                encoding = response.encoding or "utf-8"
            if hasattr(type(limit), "observed"):
                limit.observed(channel, monotonic() - started)
            break
        if data.startswith(b"%PDF"):
            with PDF_LOCK, fitz.open(stream=bytes(data), filetype="pdf") as document:
                passages = []
                for page in range(len(document)):
                    limit.check()
                    passages.append((page + 1, " ".join(document[page].get_text().split())))
        elif entry["kind"] == "web":
            html = data.decode(encoding, errors="replace")
            parts = []
            if "local.html" in getattr(limit, "local_tools", ()):
                from .text_tools import article_text
                limit.before_dispatch()
                try:
                    parts = article_text(html).splitlines()
                except ValueError:
                    pass
            if not parts:
                parser = PageText()
                parser.feed(html)
                parts = [row.strip() for row in " ".join(parser.parts).splitlines() if row.strip()]
            passages = [(None, part) for part in parts]
        else:
            log.warning("公开资料未读取：学术来源不是 PDF，地址 {}，类型 {}", _source_label(url),
                        response.headers.get("content-type", ""))
            return entry
    except (httpx.HTTPError, OSError, ValueError, RuntimeError, LookupError) as exc:
        if isinstance(exc, httpx.HTTPStatusError):
            failed = exc.response
            log.warning("公开资料读取失败：HTTP {} {}，地址 {}，跳转地址 {}，用时 {:.2f} 秒",
                        failed.status_code, failed.reason_phrase, _source_label(failed.url),
                        _source_label(failed.headers.get("location")) if failed.headers.get("location") else "无",
                        monotonic() - started)
        else:
            log.warning("公开资料读取失败：{}，地址 {}，详情 {}，用时 {:.2f} 秒",
                        type(exc).__name__, _source_label(url), _safe_error_message(exc),
                        monotonic() - started)
        return entry
    keywords = search_terms(query)
    ranked = []
    seen = set()
    for page, passage in passages:
        if passage in seen or (page is None and passage == entry.get("title")):
            continue
        seen.add(passage)
        score = len(keywords.intersection(terms(passage)))
        if score:
            ranked.append((score, page, passage))
    if not ranked:
        log.warning("公开资料未读取：已获取页面但未找到与查询匹配的段落，地址 {}，提取段落 {}，用时 {:.2f} 秒",
                    _source_label(url), len(passages), monotonic() - started)
        return entry
    ranked.sort(key=lambda item: item[0], reverse=True)
    excerpts = [f"第 {page} 页：{excerpt}" if page else excerpt for _, page, excerpt in ranked]
    result = dict(entry, level="原文", text="\n\n".join(excerpts), original_url=url)
    log.info("公开资料返回：{} 字节，{} 段原文，用时 {:.2f} 秒", len(data), len(excerpts),
             monotonic() - started)
    return result


def retrieve_web_evidence(query, limit, emit, *, search=search_web, read=read_public_source, maximum=10, questions=()):
    """Spend more of the configured read budget only if initial results lack originals."""
    if maximum <= 0:
        return []
    limit.check()
    seen = set()
    unique = ranked_candidates(query, search(query), seen=seen)
    results = []
    initial = (maximum + 1) // 2
    for item in unique[:initial]:
        limit.check()
        results.append(read(item, query, limit))
    valid = sum(item.get("level") == "原文" and bool(item.get("text")) for item in results)
    from lumileaf.services.retrieval import terms
    hits = set(terms(" ".join(row.get("text", "") for row in results if row.get("level") == "原文")))
    unmet = [q for q in questions if (topics := search_terms(q)) and not topics.intersection(hits)]
    if (valid >= (initial + 1) // 2 and not unmet) or len(results) == maximum:
        emit("trace", f"网页检索 · 前 {len(results)} 页读取到 {valid} 条原文")
        return results
    emit("trace", f"网页检索 · 前 {len(results)} 页仅 {valid} 条有效原文，扩展至前 {maximum} 页")
    opened = {item["id"] for item in unique[:initial]}
    start = 10
    while len(unique) < maximum and start <= maximum:
        limit.check()
        before = len(unique)
        try:
            unique.extend(ranked_candidates(query, search(query, start=start), seen=seen))
        except Exhausted as exc:
            emit("trace", str(exc))
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
            emit("trace", "网页检索 · 补充结果暂不可用，继续使用已取得的网页")
        if len(unique) == before:
            break
        start += 10
    # An entire later page may be off-topic. Compare its fallback hits with earlier
    # matches, without assuming that the first page filled the initial budget.
    for item in ranked_candidates(query, unique):
        if len(results) >= maximum:
            break
        if item["id"] in opened:
            continue
        limit.check()
        results.append(read(item, query, limit))
    emit("trace", f"网页检索 · 共读取 {len(results)} 页，获得 "
         f"{sum(item.get('level') == '原文' and bool(item.get('text')) for item in results)} 条原文")
    return results
