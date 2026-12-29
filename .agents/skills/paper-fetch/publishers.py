"""Official PDF endpoints. Treat registry fields as data, not fetch instructions."""
import re
import time
from urllib.parse import quote

import net
from net import Failure


PREFIXES = {"10.3389": "frontiers", "10.3390": "mdpi", "10.1103": "aps", "10.7554": "elife"}
SOURCES = tuple(PREFIXES.values())
CC = re.compile(r"https?://creativecommons[.]org/(?:licenses/by(?:-sa)?|publicdomain/zero)/[1-4][.]0/?")
MDPI = re.compile(r"https://www[.]mdpi[.]com/[0-9]{4}-[0-9]{3}[0-9X]/[1-9][0-9]*/[0-9]+/[1-9][0-9]*/?")


def source_for(doi):
    return PREFIXES.get(doi.partition("/")[0])


def _crossref(doi):
    response = net.metadata("https://api.crossref.org/works/" + quote(doi, safe="/"))
    record = response.get("message")
    if response.get("status") != "ok" or not isinstance(record, dict):
        raise Failure("invalid_response", "Crossref 未返回有效记录。")
    if str(record.get("DOI")).lower() != doi or record.get("type") != "journal-article":
        raise Failure("wrong_article", "登记记录不是同一 DOI 的期刊文章。")
    for field in ("update-to", "updated-by"):
        for update in record.get(field, []):
            if update.get("type") in ("retraction", "withdrawal", "removal"):
                raise Failure("retracted", "登记记录涉及撤稿或撤回，停止自动下载。")
    return record


def _license(record):
    # A TDM agreement, an author manuscript or a future license is not open VOR access.
    for row in record.get("license", []):
        link = row.get("URL")
        start = row.get("start", {}).get("timestamp")
        if (row.get("content-version") == "vor" and type(start) is int and 0 <= start <= time.time() * 1000
                and isinstance(link, str) and CC.fullmatch(link)):
            return link
    raise Failure("no_oa_license", "未核实已生效的原刊开放许可，未请求出版商文件。")


def _elife_pdf(doi, record):
    # Only a matching version-of-record link for text mining can select a PDF.
    number = doi.rsplit(".", 1)[1]
    pattern = rf"https://cdn[.]elifesciences[.]org/articles/{number}/elife-{number}-v[1-9][0-9]*[.]pdf"
    urls = set()
    for link in record.get("link", []):
        url = link.get("URL")
        # Older deposits sometimes name an HTTP endpoint. Only make a request if its
        # HTTPS equivalent matches the complete publisher URL below. No HTTP fallback.
        if isinstance(url, str) and url.startswith("http://"):
            url = "https://" + url[7:]
        if (link.get("intended-application") == "text-mining" and link.get("content-version") == "vor"
                and link.get("content-type") == "application/pdf" and isinstance(url, str)
                and re.fullmatch(pattern, url, re.I | re.ASCII)):
            urls.add(url)
    if len(urls) != 1:
        raise Failure("no_tdm_pdf", "未找到唯一、同篇且供文本挖掘使用的原刊 PDF 链接。")
    return urls.pop()


def _aps(doi):
    endpoint = "https://harvest.aps.org/v2/journals/articles/" + doi
    article = net.metadata(endpoint, accept="application/vnd.tesseract.article+json").get("data", {})
    if str(article.get("identifiers", {}).get("doi")).lower() != doi:
        raise Failure("wrong_article", "APS 返回的 DOI 不匹配。")
    if article.get("retracted") or article.get("articleType") == "retraction":
        raise Failure("retracted", "APS 记录涉及撤稿，停止自动下载。")
    if article.get("rights", {}).get("creativeCommons") is not True:
        raise Failure("not_oa", "APS 未确认 Creative Commons 许可。")
    return endpoint, "Creative Commons"


def pdf(source, identifier):
    doi = identifier.lower()
    if (source_for(doi) != source or not identifier.isascii()
            or not re.fullmatch(r"10[.][0-9]{4}/[a-z0-9][a-z0-9._-]*", doi)
            or (source == "elife" and not re.fullmatch(r"10[.]7554/elife[.][0-9]+", doi))
            or (source == "frontiers" and not re.fullmatch(r"10[.]3389/[a-z0-9]+[.][0-9]{4}[.][0-9]+", doi))):
        raise Failure("wrong_id", "该来源不支持此 DOI 前缀或编号形式。")
    if source == "frontiers":
        url, license_code = "https://www.frontiersin.org/articles/" + doi + "/pdf", None
    elif source == "aps":
        url, license_code = _aps(doi)
    else:
        record = _crossref(doi)
        license_code = _license(record)
        if source == "mdpi":
            primary = record.get("resource", {}).get("primary", {}).get("URL")
            if not isinstance(primary, str) or not MDPI.fullmatch(primary):
                raise Failure("no_oa_pdf", "未核实 MDPI 正式期刊文章地址。")
            url = primary.rstrip("/") + "/pdf"
        else:
            url = _elife_pdf(doi, record)
    return net.get(url, accept="application/pdf"), license_code
