"""Explicit-only PMC XML sources. A manuscript is neither a VoR nor necessarily OA."""
import re
from urllib.parse import urlencode

import europepmc
import net
import pmc
import supp_pmc
from net import Failure

EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
LICENSES = frozenset({"TDM", "CC0", "CC BY", "CC BY-SA", "CC BY-ND", "CC BY-NC", "CC BY-NC-SA", "CC BY-NC-ND"})


def _check_request(identifier, source, fmt):
    if source not in ("pmcmanuscript", "efetch") or fmt != "xml":
        raise Failure("unsupported_format", "PMC 作者稿和 EFetch 仅支持 XML。")
    if identifier.startswith("10."):
        supp_pmc.check_doi(identifier)
    elif not re.fullmatch(r"PMC[1-9][0-9]{0,11}", identifier):
        raise Failure("wrong_id", "需要 DOI 或 PMCID。")


def _manuscript(pmcid, identifier):
    # PMC assigns numbers in processing order, not in order of preference.
    versions = pmc._versions(pmcid)
    if len(versions) > 8:
        raise Failure("ambiguous_record", "PMC 版本过多，无法逐一确认唯一作者稿。")
    selected = None
    for version in versions:
        base, record = pmc._metadata(pmcid, version)
        if record.get("is_retracted") is True:
            raise Failure("retracted", "PMC 已标注撤稿，停止自动下载。")
        if (str(record.get("version")) != str(version) or record.get("is_retracted") is not False
                or type(record.get("is_manuscript")) is not bool):
            raise Failure("unverified_version", "PMC 未确认版本、作者稿类型或撤稿状态。")
        if not record["is_manuscript"]:
            continue
        if identifier.startswith("10.") and str(record.get("doi")).lower() != identifier.lower():
            raise Failure("wrong_article", "PMC 作者稿 DOI 与请求不符。")
        if selected:
            raise Failure("ambiguous_record", "PMC 返回多份作者稿，无法确定目标版本。")
        selected = base, version, record
    if not selected:
        raise Failure("not_manuscript", "PMC 未提供可确认的作者稿。")
    base, version, record = selected
    license_code = record.get("license_code")
    # The Author Manuscript Dataset separately permits TDM XML, not general OA reuse.
    if (not isinstance(license_code, str) or license_code not in LICENSES
            or record.get("is_pmc_openaccess") is not (license_code != "TDM")):
        raise Failure("unverified_license", "PMC 作者稿许可缺失或与开放状态不符。")
    prefix = f"{pmcid}.{version}"
    name, digest = pmc._object(record.get("xml_url"), prefix)
    if name != prefix + ".xml" or not digest:
        raise Failure("unverified_version", "PMC 未提供匹配的 XML 对象和校验值。")
    data = net.get(base + ".xml", accept="application/xml")
    if pmc.checksum(data) != digest:
        raise Failure("checksum_mismatch", "作者稿与 PMC 官方校验值不一致。")
    return data, {"pmcid": pmcid, "edition": "author_manuscript", "article_version": version, "license": license_code}


def download(identifier, source, fmt):
    _check_request(identifier, source, fmt)
    # EFetch also needs the retraction check for direct PMCID requests.
    pmcid = identifier
    if source == "efetch" or identifier.startswith("10."):
        pmcid = europepmc.match(identifier)["pmcid"]
    if source == "pmcmanuscript":
        return _manuscript(pmcid, identifier)
    query = urlencode({"db": "pmc", "id": pmcid[3:], "retmode": "xml", "tool": "PaperFetch"})
    # Keep the original response intact. Only its JATS metadata can establish edition.
    return net.get(EFETCH + "?" + query, accept="application/xml"), {"pmcid": pmcid}


def _properties(meta):
    flags = {}
    for item in meta.findall("./{*}custom-meta-group/{*}custom-meta"):
        key = (item.findtext("{*}meta-name") or "").strip().lower()
        if key not in {"pmc-prop-manuscript", "pmc-prop-preprint", "pmc-status-embargo", "pmc-prop-pdf-only",
                       "pmc-prop-retracted", "pmc-status-retracted", "pmc-prop-retraction"}:
            continue
        value = (item.findtext("{*}meta-value") or "").strip().lower()
        if value not in ("yes", "no") or flags.get(key, value) != value:
            raise Failure("invalid_metadata", "PMC 文章状态缺失或相互矛盾。")
        flags[key] = value
    return {key for key, value in flags.items() if value == "yes"}


def validate(data, identifier, source, fmt):
    """Check both new and cached responses offline. Never infer edition from a generic manuscript ID."""
    _check_request(identifier, source, fmt)
    root = pmc.parse_xml(data)
    if source == "efetch" and supp_pmc.tag(root) == "pmc-articleset" and len(root) == 1:
        root = root[0]
    if supp_pmc.tag(root) != "article" or root.find(".//{*}article") is not None:
        raise Failure("invalid_xml", "需要单篇 PMC JATS 文章。")
    # PMC added these aliases to JATS in 2025. Check all IDs together, excluding pmcaiid (instance ID).
    for node in root.findall("./{*}front/{*}article-meta/{*}article-id"):
        key = node.get("pub-id-type", "").lower()
        if key == "pmcid-ver" and "." not in (node.text or ""):
            raise Failure("invalid_version", "PMC XML 缺少版本号。")
        if key in ("pmcaid", "pmcid-ver"):
            node.set("pub-id-type", "pmcid")
    doi, pmcid, version = supp_pmc.jats_identity(root)
    if not pmcid or identifier.lower() not in (pmcid.lower(), (doi or "").lower()):
        raise Failure("wrong_article", "PMC 正文与请求编号不符。")
    if version and version >= 100_000_000:
        raise Failure("invalid_version", "PMC 版本号超出支持范围。")
    meta = root.find("./{*}front/{*}article-meta")
    flags = _properties(meta)
    kind = root.get("article-type", "").strip().lower()
    if (kind in {"retracted-article", "retracted", "retraction", "withdrawn-article", "withdrawal", "withdrawn"}
            or flags & {"pmc-prop-retracted", "pmc-status-retracted", "pmc-prop-retraction"}
            or any(n.get("related-article-type", "").lower() in {"retraction-forward", "retracted-article"}
                   for n in meta.findall("{*}related-article"))):
        raise Failure("retracted", "PMC XML 标记撤稿或撤稿通知，停止自动下载。")
    if flags & {"pmc-status-embargo", "pmc-prop-pdf-only"} or not supp_pmc.has_body(root):
        raise Failure("metadata_only", "PMC 未返回可核验的公开 JATS 正文。")
    manuscript = "pmc-prop-manuscript" in flags
    if manuscript and (kind == "preprint" or "pmc-prop-preprint" in flags):
        raise Failure("unverified_version", "PMC XML 的作者稿与预印本标记冲突。")
    if source == "pmcmanuscript" and not (manuscript and version):
        raise Failure("unverified_version", "PMC XML 缺少明确作者稿标记或版本。")
    info = {"pmcid": pmcid, "edition": "author_manuscript" if manuscript else "unverified"}
    if version:
        info["article_version"] = version
    return info
