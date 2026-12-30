"""Explicit bioRxiv / medRxiv preprint DOIs; no version-of-record lookup or scraping."""
import re
from datetime import date

import net
import pmc
from net import Failure
from supp_pmc import XLINK, check_doi, has_body, jats_identity

DOI = re.compile(r"10[.](?:1101|64898)/(?:[0-9]{4}[.][0-9]{2}[.][0-9]{2}[.])?[0-9]{1,12}")
LICENSES = {"cc0", "cc_by", "cc_by_nc", "cc_by_nd", "cc_by_nc_nd", "cc_by_sa", "cc_by_nc_sa"}
_CC = re.compile(r"https?://creativecommons[.]org/(?:licenses/(by[-a-z]*)/[1-4][.]0|publicdomain/zero/1[.]0)/?")
_STATUS = re.compile(r"withdrawn|withdrawal|retract(?:ed|ion)|removed", re.I)
_NOTICE = re.compile(r"(?:^\s*|[\[(])(?:withdrawn|retracted|removed)\b|^\s*(?:withdrawal|retraction)\s*:|"
                     r"\b(?:preprint|manuscript|article|paper) (?:has been |is |was )?(?:withdrawn|retracted)\b|"
                     r"\b(?:withdrawn?|retract(?:ed)?) (?:their|this|the) (?:preprint|manuscript|article|paper)\b", re.I)


def _check(identifier, source, fmt):
    if source not in ("biorxiv", "medrxiv") or not isinstance(identifier, str) or not DOI.fullmatch(identifier):
        raise Failure("wrong_id", "请提供对应预印本的 DOI，不接受期刊版 DOI。")
    if fmt != "xml":
        raise Failure("unsupported_format", "预印本接口仅支持开放的 JATS XML。")


def _withdrawn(status, title, abstract, flagged=False):
    if flagged or _STATUS.search(status) or _NOTICE.search(title) or _NOTICE.search(abstract[:600]):
        raise Failure("retracted", "预印本存在撤回或撤稿标记，停止自动下载。")


def _latest(identifier, source):
    result = net.metadata(f"https://api.biorxiv.org/details/{source}/{identifier}/na/json")
    rows, messages = result.get("collection"), result.get("messages")
    if (not isinstance(rows, list) or not isinstance(messages, list) or not messages
            or any(not isinstance(m, dict) or m.get("status") != "ok" for m in messages)):
        raise Failure("invalid_response", "预印本接口未正常返回版本记录。")
    versions = {}
    for row in rows:
        if (not isinstance(row, dict) or row.get("doi") != identifier
                or str(row.get("server")).lower() != source):
            raise Failure("wrong_article", "预印本记录的 DOI 或服务器不符。")
        flags = ("withdrawn", "retracted", "is_withdrawn", "is_retracted", "isWithdrawn", "isRetracted")
        _withdrawn(" ".join(str(row.get(k)) for k in ("type", "status", "published")),
                   str(row.get("title")), str(row.get("abstract")),
                   any(str(row.get(k, "")).lower() not in ("", "false", "0", "no", "n") for k in flags))
        version = str(row.get("version"))
        if not re.fullmatch(r"[1-9][0-9]{0,5}", version) or int(version) in versions:
            raise Failure("unverified_version", "预印本版本号缺失、无效或重复。")
        versions[int(version)] = row
    if not versions:
        raise Failure("wrong_article", "没有对应的预印本版本记录。")
    latest = max(versions)
    return latest, versions[latest]


def download(identifier, source, fmt):
    _check(identifier, source, fmt)
    version, row = _latest(identifier, source)
    license_code = row.get("license")
    if not isinstance(license_code, str) or license_code not in LICENSES:
        raise Failure("no_oa_license", "最新预印本未明确提供支持的开放许可。")
    # The API names a dated object, not a DOI resolver. Never request an arbitrary record URL.
    try:
        posted = date.fromisoformat(row.get("date")).isoformat().replace("-", "/")
    except (ValueError, TypeError):
        raise Failure("invalid_response", "预印本发布日期无效。") from None
    url = f"https://www.{source}.org/content/early/{posted}/{identifier.split('/')[1]}.source.xml"
    if row.get("jatsxml") != url:
        raise Failure("unsafe_url", "预印本接口没有提供与来源、日期和编号一致的 JATS 地址。")
    info = {"edition": "preprint", "preprint_version": version, "license": license_code}
    published = row.get("published")
    if published and published not in ("NA", identifier):
        try:
            info["published_doi"] = check_doi(published)
        except Failure:
            pass  # Optional link only. Never follow it or expose an unverified value.
    return net.get(url, accept="application/xml"), info


def validate(data, identifier, source, fmt):
    """Read only the local JATS. Missing optional fields must not overwrite verified API data."""
    _check(identifier, source, fmt)
    root = pmc.parse_xml(data)
    doi, _, _ = jats_identity(root)
    journal = "./{*}front/{*}journal-meta/"
    names = {str(n.text).strip().lower() for path in ("{*}journal-id", "{*}journal-title-group/{*}journal-title")
             for n in root.findall(journal + path)}
    if doi != identifier or names.intersection({"biorxiv", "medrxiv"}) != {source}:
        raise Failure("wrong_article", "JATS 前置信息未确认同一预印本 DOI 和来源。")
    meta = root.find("./{*}front/{*}article-meta")
    title = " ".join(t for n in meta.findall("./{*}title-group/{*}article-title") for t in n.itertext())
    abstract = " ".join(t for n in meta.findall("./{*}abstract") for t in n.itertext())
    _withdrawn(root.get("article-type", ""), title, abstract,
               any(_STATUS.search(n.get("related-article-type", "")) for n in meta.findall("./{*}related-article")))
    if not has_body(root):
        raise Failure("metadata_only", "预印本未返回可核验的 JATS 正文段落。")
    info = {"edition": "preprint"}
    for node in meta.findall("./{*}article-version"):
        match = re.fullmatch(r"(?:v(?:ersion\s*)?)?([1-9][0-9]{0,5})", (node.text or "").strip(), re.I)
        if not match or "preprint_version" in info:
            raise Failure("unverified_version", "无法确认 JATS 预印本版本。")
        info["preprint_version"] = int(match[1])
    for node in meta.findall("./{*}permissions/{*}license"):
        link = node.get(XLINK) or node.get("href")
        if (node.get("license-type", "").lower() in ("restricted", "closed", "cc_no")
                or re.search(r"all rights reserved|no reuse allowed", " ".join(node.itertext()), re.I)):
            raise Failure("no_oa_license", "JATS 标记了受限许可。")
        if link:
            match = _CC.fullmatch(link)
            if not match:
                raise Failure("no_oa_license", "JATS 未提供支持的开放许可地址。")
            code = "cc_" + match[1].replace("-", "_") if match[1] else "cc0"
            if code not in LICENSES or info.get("license", code) != code:
                raise Failure("no_oa_license", "无法核对 JATS 开放许可。")
            info["license"] = code
    return info
