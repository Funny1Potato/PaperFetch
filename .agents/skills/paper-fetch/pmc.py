"""PMC OA version selection shared by article and supplement requests."""
import hashlib
import re
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

import net
from discovery import EPMC, normalize
from net import Failure

PMC = "https://pmc-oa-opendata.s3.amazonaws.com/"


def parse_xml(data):
    if b"<!ENTITY" in data.upper() or b"\x00" in data:
        raise Failure("unsafe_xml", "XML 包含自定义实体或不支持的编码。")
    try:
        return ET.fromstring(data)
    except (ValueError, ET.ParseError, LookupError):
        raise Failure("invalid_xml", "未收到完整的 XML。") from None


def _lookup(identifier):
    pmcid = identifier
    if identifier.startswith("10."):
        query = urlencode({"query": f'DOI:"{identifier}"', "format": "json", "pageSize": 10})
        hits = net.metadata(EPMC + "search?" + query)["resultList"]["result"]
        pmcid = next((x["pmcid"] for x in hits if x.get("pmcid") and
                      str(x.get("doi")).lower() == identifier.lower()), "")
    if not re.fullmatch(r"PMC[1-9]\d{0,11}", pmcid):
        raise Failure("no_pmcid", "Europe PMC 未匹配到该 DOI 的 PMCID。")
    return pmcid


def _versions(pmcid):
    listing = parse_xml(net.get(PMC + "?list-type=2&prefix=" + pmcid + ".&delimiter=/", limit=512000))
    versions = [int(m[1]) for node in listing.findall("./{*}CommonPrefixes/{*}Prefix")
                if (m := re.fullmatch(pmcid + r"\.([1-9][0-9]{0,7})/", node.text or ""))]
    if not versions:
        raise Failure("no_pmc_release", "PMC 公开数据集中没有可用版本。")
    return sorted(set(versions), reverse=True)


def _metadata(pmcid, version):
    base = f"{pmcid}.{version}"
    url = PMC + base + "/" + base
    record = net.metadata(url + ".json")
    if (record.get("pmcid") != pmcid or str(record.get("version", version)) != str(version)):
        raise Failure("wrong_article", "PMC 元数据的编号或版本不匹配。")
    return url, record


def _check(record, doi):
    if doi and str(record.get("doi")).lower() != doi.lower():
        raise Failure("wrong_article", "PMC 记录与请求的 DOI 不符。")
    if record.get("is_retracted"):
        raise Failure("retracted", "PMC 已标记撤稿，停止自动下载。")
    if record.get("is_pmc_openaccess") is not True:
        raise Failure("not_oa", "不是 PMC 开放获取子集。")


def article(identifier):
    pmcid = _lookup(identifier)
    url, record = _metadata(pmcid, _versions(pmcid)[0])
    _check(record, identifier if identifier.startswith("10.") else None)
    return url, record


def _object(value, prefix):
    # Only compare paths. Never send a URL, query or hostname read from a record.
    if not isinstance(value, str):
        return None, None
    try:
        p = urlsplit(value)
        if (p.scheme, p.netloc) not in {("s3", "pmc-oa-opendata"),
                                       ("https", "pmc-oa-opendata.s3.amazonaws.com"),
                                       ("https", "pmc-oa-opendata.s3.us-east-1.amazonaws.com")}:
            return None, None
        path = unquote(p.path, errors="strict")
        if not path.startswith("/" + prefix + "/"):
            return None, None
        checksums = parse_qs(p.query, keep_blank_values=True).get("md5", [])
        if checksums and (len(checksums) != 1 or not re.fullmatch("[a-fA-F0-9]{32}", checksums[0])):
            return None, None
        return path[len(prefix) + 2:], checksums[0].lower() if checksums else None
    except ValueError:
        return None, None


def checksum(data):
    # Compare the public service’s object checksum, not a security signature.
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def media(catalog, local_md5, fmt):
    """Resolve a single licensed version. Never select a newer version by accident."""
    doi = catalog["doi"]
    pmcid = _lookup(catalog["pmcid"] or doi)
    pinned = catalog["version"]
    if pinned is not None and not re.fullmatch(r"[1-9][0-9]{0,7}", str(pinned)):
        raise Failure("wrong_article", "无效的 PMC 版本号。")
    versions = [int(pinned)] if pinned else _versions(pmcid)
    for version in versions[:8]:
        prefix = f"{pmcid}.{version}"
        _, record = _metadata(pmcid, version)
        # Require an exact checksum for ambiguous versions; a named version or
        # unique release may have no checksum, but never ignore a mismatch.
        if local_md5:
            location = record.get(fmt + "_url")
            name, md5 = _object(location, prefix)
            if (location and name != prefix + "." + fmt) or (md5 and md5 != local_md5):
                continue
            if not md5 and len(versions) != 1:
                continue
        elif len(versions) != 1:
            break
        _check(record, doi)
        if str(record.get("version")) != str(version) or record.get("is_retracted") is not False:
            raise Failure("unverified_version", "PMC 未明确确认此版本或撤稿状态。")
        if not doi and record.get("doi"):
            doi = normalize("doi:" + str(record["doi"]))
        urls = record.get("media_urls")
        if not isinstance(urls, list):
            raise Failure("missing_media", "PMC 版本未列出可核验的媒体文件。")
        media = {}
        for url in urls:
            path, digest = _object(url, prefix)
            if path:
                if path in media and media[path] != digest:
                    raise Failure("conflicting_attachment", "PMC 同一路径出现不同的附件校验值。")
                media[path] = digest
        return pmcid, version, doi, media
    raise Failure("unverified_version", "无法将本地文件与 PMC 公开版本匹配，未获取附件。")


def media_url(pmcid, version, relative):
    return PMC + f"{pmcid}.{version}/" + quote(relative, safe="/")
