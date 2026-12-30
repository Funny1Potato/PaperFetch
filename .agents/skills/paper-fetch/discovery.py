"""Local identifier parsing and public metadata search. Never fetch a pasted URL."""
import html
import re
import unicodedata
from urllib.parse import quote, unquote, urlencode, urlsplit

import net
from net import Failure

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/"
_WORKS = "https://api.crossref.org/works"
ARXIV = re.compile(r"(?:[0-9]{4}[.][0-9]{4,5}|[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*/[0-9]{7})"
                   r"(?:v[1-9][0-9]*)?", re.I | re.ASCII)
_WILEY = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?[.])*onlinelibrary[.]wiley[.]com")
_INVALID = "请核对编号和末尾标点，输入完整 DOI、PMCID、arXiv 编号或受支持的文章链接。"


def _arxiv(value):
    if len(value) > 300 or not ARXIV.fullmatch(value):
        raise Failure("invalid_id", _INVALID)
    return "arXiv:" + value


def _doi(value, confirmed=False):
    if (len(value) > 300 or not value.isprintable() or not re.fullmatch(r'10[.][0-9]{4,9}/[^ "\\]+', value)
            or {"", ".", ".."}.intersection(value.split("/"))):
        raise Failure("invalid_id", _INVALID)
    # Closing brackets can be part of the DOI itself, as in a numbered article.
    opening = {")": "(", "]": "[", "}": "{", ">": "<", "）": "（", "】": "【"}.get(value[-1])
    if not confirmed and (value[-1] in ".,;:!?'。，、；：！？…’”》"
                          or (opening and value.count(opening) < value.count(value[-1]))):
        raise Failure("invalid_id", "请确认 DOI 末尾的标点。若为引文标点请去掉；若属于编号，请用 doi: 前缀输入完整 DOI。")
    return value


def _url_identifier(text):
    try:
        url = urlsplit(text)
        host = url.hostname
        port = "443" if url.scheme == "https" else "80"
        if (not host or url.netloc.lower() not in (host, host + ":" + port)
                or " " in text or "\\" in text or re.search(r"%(?![0-9a-fA-F]{2})", url.path)):
            raise ValueError
        # Split first: %23, %3F and + in the path are data, not URL delimiters.
        path = unquote(url.path, errors="strict")
    except ValueError:
        raise Failure("invalid_id", _INVALID) from None

    if host in ("doi.org", "dx.doi.org", "www.doi.org"):
        return _doi(path.removeprefix("/"))
    if host == "www.frontiersin.org":
        match = re.fullmatch(r"/(?:journals/[a-z0-9-]+/)?articles/(10[.]3389/[^/]+)/(?:full|pdf)", path)
        if match:
            return _doi(match[1])
    if host == "elifesciences.org" and (match := re.fullmatch(r"/articles/([0-9]+)/?", path)):
        return _doi("10.7554/eLife." + match[1])
    if host == "link.aps.org" and (match := re.fullmatch(r"/(?:doi|pdf)/(10[.]1103/[^/]+)", path)):
        return _doi(match[1])
    if _WILEY.fullmatch(host):
        match = re.fullmatch(r"/doi/(?:(?:full|abs|pdf|epdf)/)?(.+)", path)
        if match:
            return _doi(match[1])
    if host in ("arxiv.org", "www.arxiv.org"):
        if path.startswith("/abs/"):
            return _arxiv(path[5:])
        if path.startswith("/pdf/"):
            return _arxiv(path[5:].removesuffix(".pdf"))
    raise Failure("invalid_id", _INVALID)


def _identifier(raw):
    if not isinstance(raw, str) or not raw.isprintable():
        raise Failure("invalid_id", _INVALID)
    text = raw.strip()
    if text.lower().startswith(("https://", "http://")):
        return _url_identifier(text)
    if text.lower().startswith("doi:"):
        return _doi(text[4:].lstrip(), confirmed=True)
    if re.fullmatch(r"PMC[1-9][0-9]{0,11}", text, re.I | re.ASCII):
        return text.upper()
    if text.startswith("10."):
        return _doi(text)
    return _arxiv(text[6:].lstrip() if text.lower().startswith("arxiv:") else text)


def normalize(raw):
    """Return a bare DOI, PMC… or arXiv:…; doi: confirms literal suffix punctuation."""
    value = _identifier(raw)
    if value.lower().startswith("10.48550/arxiv."):
        return _arxiv(value.split("/", 1)[1][6:])
    return value


def _first(value):
    return value[0] if isinstance(value, list) and value else None


def _text(value):
    # JSON may contain isolated surrogate escapes that cannot reach UTF-8 stdout.
    if isinstance(value, str) and value.strip() and not re.search(r"[\ud800-\udfff]", value):
        return value
    return None


def _record(item, db):
    if not isinstance(item, dict):
        return None
    if db == "europepmc":
        year = item.get("pubYear")
        hit = {"title": (_text(item.get("title")) or "")[:500],
               "journal": _text(item.get("journalTitle")), "doi": _text(item.get("doi")),
               "pmcid": _text(item.get("pmcid")), "open": _text(item.get("isOpenAccess"))}
    else:
        published = item.get("published")
        year = _first(_first(published.get("date-parts"))) if isinstance(published, dict) else None
        hit = {"title": (_text(_first(item.get("title"))) or "")[:500],
               "journal": _text(_first(item.get("container-title"))), "doi": _text(item.get("DOI")),
               "type": _text(item.get("type")), "publisher": _text(item.get("publisher"))}
    hit["year"] = year if type(year) in (str, int) and re.fullmatch(r"[0-9]{4}", str(year)) else None
    return hit if hit["title"] or hit["doi"] or hit.get("pmcid") else None


def _crossref_query(query, limit):
    text = query.strip()
    if re.match(r"(?:doi:|10[.][0-9]+/|[a-z]+://)", text, re.I | re.ASCII):
        # Preserve the literal DOI even when download routing would convert it to an arXiv ID.
        doi = _identifier(query)
        if not doi.startswith("10."):
            raise Failure("invalid_id", "Crossref 精确查询需要 DOI 或 DOI 链接。")
        prefix, suffix = doi.split("/", 1)
        return _WORKS + "/" + prefix + "/" + quote(suffix, safe=""), doi, None, 1

    # Keep short keyword and non-Latin searches bibliographic, including their original order.
    title = _words(text) if len(re.findall(r"[a-zA-Z]{2,}", text)) >= 4 else None
    rows = max(25, limit * 2) if title else limit
    field = "query.title" if title else "query.bibliographic"
    url = _WORKS + "?" + urlencode({field: query, "rows": rows,
                                   "select": "DOI,title,container-title,published,publisher,type"})
    return url, None, title, rows


def _words(text):
    text = html.unescape(re.sub(r"</?[a-zA-Z][^<>]*>", "", text))
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold())


def _rank_titles(words, hits, warnings):
    wanted = set(words)
    notices = {"comment", "comments", "commentary", "correction", "erratum", "corrigendum",
               "retraction", "reply", "response", "review"} - wanted

    def rank(entry):
        _, hit = entry
        title = _words(hit["title"])
        terms = set(title)
        notice = hit["type"] == "peer-review" or bool(notices.intersection(title[:3] + title[-2:]))
        overlap = 2 * len(terms & wanted) / (len(terms) + len(wanted))
        return (title == words and not notice, overlap * (0.5 if notice else 1), bool(hit["doi"]),
                hit["type"] == "journal-article", bool(hit["year"]))

    # Stable ties keep Crossref relevance. Deduplicate identifiers, never distinct editions.
    seen = set()
    ranked = []
    for _, hit in sorted(hits, key=rank, reverse=True):
        doi = (hit["doi"] or "").lower()
        if doi and doi in seen:
            continue
        if doi:
            seen.add(doi)
        # A warning about a ranked result should point to its displayed position.
        ranked.append((len(ranked) + 1, hit))
    exact = [index for index, hit in ranked if hit["doi"] and _words(hit["title"]) == words]
    if len(exact) > 1:
        warnings.append({"index": exact[0], "code": "ambiguous_title",
                         "message": "同名条目有多个 DOI，请核对期刊、年份和版本。"})
    return ranked


def search(query, limit=5, db="crossref"):
    if (not _text(query) or len(query) > 400
            or type(limit) is not int or not 1 <= limit <= 20):
        raise Failure("invalid_query", "请提供 1–400 字的查询和 1–20 条结果上限。")
    doi = title = None
    rows = limit
    if db == "europepmc":
        url = EPMC + "search?" + urlencode({"query": query, "pageSize": limit, "format": "json"})
        group, key = "resultList", "result"
    elif db == "crossref":
        url, doi, title, rows = _crossref_query(query, limit)
        group, key = "message", "items"
    else:
        raise Failure("invalid_query", "仅支持 crossref 或 europepmc。")

    obj = net.metadata(url)
    block = obj.get(group) if isinstance(obj, dict) else None
    if (not isinstance(block, dict) or obj.get("status", "ok") != "ok" or obj.get("error")
            or obj.get("errCode") not in (None, 0, "0")):
        raise Failure("invalid_response", f"{db} 未返回有效的检索列表。")
    if doi:
        actual = _text(block.get("DOI"))
        if not actual or obj.get("message-type", "work") != "work":
            raise Failure("invalid_response", "Crossref 未返回有效的 DOI 记录。")
        if actual.lower() != doi.lower():
            raise Failure("wrong_article", "Crossref 登记记录与查询 DOI 不符。")
        items = [block]
    else:
        items = block.get(key)
        if not isinstance(items, list):
            raise Failure("invalid_response", f"{db} 未返回有效的检索列表。")

    hits, warnings = [], []
    for index, item in enumerate(items[:rows], 1):
        hit = _record(item, db)
        if not hit:
            warnings.append({"index": index, "code": "invalid_record", "message": "条目缺少可用题名和编号，已跳过。"})
            continue
        hits.append((index, hit))
    if items and not hits:
        raise Failure("invalid_response", f"{db} 返回的条目均无法解析。")
    if title:
        hits = _rank_titles(title, hits, warnings)[:limit]
    for index, hit in hits:
        if not hit["title"] or not hit["year"] or not (hit["doi"] or hit.get("pmcid")):
            warnings.append({"index": index, "code": "incomplete_record", "message": "条目缺少题名、年份或可下载编号。"})
    warnings.sort(key=lambda warning: warning["index"])
    return {"ok": True, "source": db, "results": [hit for _, hit in hits], "warnings": warnings}
