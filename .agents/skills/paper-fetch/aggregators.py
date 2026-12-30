"""Bounded DOI-to-PDF candidates. Do not forward API keys to repository links."""
import re
from urllib.parse import quote, urlencode, urlsplit

import net
from discovery import ARXIV
from net import Failure

CORE = "https://api.core.ac.uk/v3/"
S2 = "https://api.semanticscholar.org/graph/v1/paper/DOI:"
SOURCES = ("core", "semanticscholar")
# Only switch repositories for retrieval failures, never for an access block.
_S2_FALLBACK = {"timeout", "network", "truncated", "http_404", "http_408",
                "http_410", "http_500", "http_502", "http_503", "http_504"}


def _archive(url):
    # Never treat a returned API URL as a request for a credentialed download.
    return net.archive_link(url) and urlsplit(url).hostname not in net.API_HOSTS


def _arxiv_pdf(value):
    # Only a bare ID, not a URL, DOI or user-facing arXiv: alias. Both modern
    # and old-style IDs encode YYMM followed by a nonzero sequence number.
    if not isinstance(value, str) or len(value) > 64 or not ARXIV.fullmatch(value):
        return None
    number = value.rsplit("/", 1)[-1].lower().partition("v")[0]
    if not ("01" <= number[2:4] <= "12") or not int(number[4:].lstrip(".")):
        return None
    return "https://arxiv.org/pdf/" + value


def _semantic(doi, token):
    path = S2 + quote(doi, safe="/") + "?fields=externalIds,isOpenAccess,openAccessPdf"
    item = net.metadata(path, headers={"x-api-key": token} if token else None)
    ids = item.get("externalIds")
    if not isinstance(ids, dict) or str(ids.get("DOI")).lower() != doi.lower():
        raise Failure("wrong_article", "记录与请求的 DOI 不一致。")
    if item.get("isRetracted") or item.get("is_retracted"):
        raise Failure("retracted", "记录标记为撤稿，停止自动下载。")
    pdf = item.get("openAccessPdf")
    if (item.get("isOpenAccess") is not True or not isinstance(pdf, dict) or not pdf.get("url")
            or str(pdf.get("status")).strip().upper() == "CLOSED"):
        raise Failure("no_oa_pdf", "未提供开放 PDF 链接。")
    url = pdf["url"]
    # A DOI landing page is not a PDF. Only map an ACL record when the
    # DOI suffix and the independent Anthology identifier agree exactly.
    acl = ids.get("ACL")
    if (isinstance(url, str) and url.lower() == "https://doi.org/" + doi.lower()
            and isinstance(acl, str) and re.fullmatch(r"[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)+", acl)
            and doi.lower() == "10.18653/v1/" + acl.lower()):
        url = "https://aclanthology.org/" + acl + ".pdf"
    # Some old CVF records predate HTTPS. Upgrade only the exact official host.
    if isinstance(url, str) and url.startswith("http://openaccess.thecvf.com/"):
        url = "https:" + url[5:]
    arxiv = _arxiv_pdf(ids.get("ArXiv"))
    # An APS resolver is not a repository. Never fetch it here; only an exact
    # same-DOI pointer can corroborate the open record for its arXiv copy.
    if (arxiv and isinstance(url, str) and doi.startswith("10.1103/")
            and url.lower() in {"https://link.aps.org/" + kind + doi.lower() for kind in ("pdf/", "doi/")}):
        return [(arxiv, None)]
    if not _archive(url):
        raise Failure("no_archive_pdf", "链接不在受支持的 HTTPS 仓储范围内。")
    # One alternative at most, from the same OA record. A preprint is not
    # evidence of a published edition; keep the unverified aggregator receipt.
    link = urlsplit(url)
    candidates = [(link._replace(fragment="").geturl(), None)]
    if arxiv and link.hostname != "arxiv.org" and not link.hostname.endswith(".arxiv.org"):
        candidates.append((arxiv, None))
    return candidates


def _core_originals(row):
    # The same metadata may also list DOI resolvers, landing pages and thumbnails.
    for field in ("sourceFulltextUrls", "source_fulltext_urls", "urls"):
        entries = row.get(field)
        if not isinstance(entries, list):
            continue
        for entry in entries[:16]:
            if field == "urls":
                if not isinstance(entry, dict) or entry.get("type") != "fulltext":
                    continue
                entry = entry.get("url")
            if not _archive(entry):
                continue
            link = urlsplit(entry)
            if link.path.lower().endswith(".pdf") and not net.core_mirror(link.hostname):
                yield link._replace(fragment="").geturl()


def _core(doi, token):
    if not token:
        raise Failure("not_configured", "CORE 全文需要本机 API Key。")
    headers = {"Authorization": "Bearer " + token}
    query = urlencode({"q": f'doi:"{doi}"', "limit": 5})
    response = net.metadata(CORE + "search/outputs/?" + query, headers=headers)
    rows = response.get("results")
    if not isinstance(rows, list) or response.get("error"):
        raise Failure("invalid_response", "CORE 未返回有效的输出记录列表。")
    direct, mirrors, fallback = {}, {}, {}
    matched = False
    for row in rows[:5]:
        if not isinstance(row, dict) or str(row.get("doi")).lower() != doi.lower():
            continue
        matched = True
        if row.get("isRetracted") or row.get("is_retracted"):
            raise Failure("retracted", "CORE 标记为撤稿，停止自动下载。")
        # CORE v3 returns the enum ALLOWED for live records, not a boolean.
        if (row.get("deleted") not in (None, False, "ALLOWED") or row.get("disabled") not in (None, False)
                or any(row.get(k) not in (None, True) for k in ("isOpenAccess", "is_open_access"))):
            continue
        status = row.get("fulltextStatus", row.get("fulltext_status"))
        if status is not None and str(status).lower() != "enabled":
            continue
        url = row.get("downloadUrl") or row.get("download_url")
        if _archive(url):
            link = urlsplit(url)
            target = mirrors if net.core_mirror(link.hostname) else direct
            target[link._replace(fragment="").geturl()] = None
        if status is not None:  # Only use alternate links on explicitly enabled records.
            for original in _core_originals(row):
                direct[original] = None
        # The metered endpoint takes an OUTPUT id, never a work id or a URL.
        output = str(row.get("id"))
        if (status or (isinstance(url, str) and url)) and re.fullmatch(r"[1-9][0-9]{0,18}", output):
            fallback[CORE + "outputs/" + output + "/download"] = headers
    if not matched:
        raise Failure("no_match", "CORE 未返回完全匹配该 DOI 的记录。")
    direct.update(mirrors)  # A mirror may trigger a browser challenge; prefer the original repository.
    if not direct and not fallback:
        raise Failure("no_oa_pdf", "CORE 未提供可用的开放全文记录。")
    # Prefer repository copies. At most one metered download for this DOI.
    return list(direct.items())[:2] + list(fallback.items())[:1]


def pdf(doi, source, token, check_file):
    lookup = {"core": _core, "semanticscholar": _semantic}[source]
    try:
        candidates = lookup(doi, token)
    except Failure as err:
        if source == "semanticscholar":
            raise Failure(err.code, f"Semantic Scholar API 查询（已取得 0 个文件候选）：{err.hint}",
                          diagnostic=err.diagnostic) from None
        raise
    for index, (url, headers) in enumerate(candidates, 1):
        data = b""
        try:
            data = net.get(url, headers=headers, accept="application/pdf")
            check_file(data, "pdf", doi, source)
            return data, None
        except Failure as err:
            if source == "semanticscholar":
                # An HTML login or challenge can also arrive with status 200.
                broken_pdf = err.code == "invalid_pdf" and data.startswith(b"%PDF-")
                if index < len(candidates) and (err.code in _S2_FALLBACK or broken_pdf):
                    continue
                hint = f"Semantic Scholar 文件下载（已尝试 {index}/{len(candidates)} 个候选）：{err.hint}"
                raise type(err)(err.code, hint, diagnostic=err.diagnostic) from None
            if isinstance(err, net.CoreFileChallenge) or err.code in ("http_429", "retracted", "busy", "tls", "browser_challenge"):
                raise
            last = err
    raise last
