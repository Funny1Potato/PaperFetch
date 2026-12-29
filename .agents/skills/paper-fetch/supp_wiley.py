"""Local WileyML/JATS and explicit SI manifests. Wiley TDM does not supply SI links."""
import re
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

import net
from net import Failure
from supp_pmc import (MIME, REF, check_doi, file_size, jats_identity, locations, relative_path,
                      supplement_nodes, tag, unique, valid_filename)

_ORIGIN = "https://onlinelibrary.wiley.com"
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?[.])*onlinelibrary[.]wiley[.]com(?::443)?")
_BLOCKS = {"supportinginformation", "supportinginformationgroup", "supportinginformationitem",
           "supportinginfo", "supportinginfogroup", "supportinginfoitem", "supporting-information",
           "supplementarymaterial", "supplementarymaterialitem"}
_FILES = {"mediaresource", "mediaresourcegroup", "resource", "attachment", "link"}


def _entry(doi):
    return _ORIGIN + "/doi/" + quote(doi)


def _link(doi, url):
    """Return (filename, download URL, landing page). Never replay arbitrary input URLs."""
    try:
        if (not isinstance(url, str) or len(url) > 2048 or not url.isascii() or not url.isprintable()
                or " " in url or "#" in url or "\\" in url):
            raise ValueError
        parts = urlsplit(url)
        if parts.scheme != "https" or not _HOST.fullmatch(parts.netloc.lower()):
            raise ValueError
        if parts.path == "/action/downloadSupplement":
            args = dict(parse_qsl(parts.query, strict_parsing=True, errors="strict", max_num_fields=2))
            if args.keys() != {"doi", "file"}:
                raise ValueError
            actual, name = args["doi"], args["file"]
            query = urlencode({"doi": doi, "file": name}, quote_via=quote)
            direct = _ORIGIN + "/action/downloadSupplement?" + query
        elif "?" in url:
            raise ValueError
        elif parts.path.startswith("/doi/suppl/") and "/supinfo/" in parts.path:
            raw_doi, _, raw_name = parts.path[len("/doi/suppl/"):].partition("/supinfo/")
            actual = unquote(raw_doi, errors="strict")
            name = unquote(raw_name, errors="strict")
            direct = f"{_ORIGIN}/doi/suppl/{quote(doi)}/supinfo/{quote(name)}"
        else:
            page = re.fullmatch(r"(/doi/(?:full/|abs/|suppl/)?)(.+)", parts.path)
            if page and unquote(page[2], errors="strict").lower() == doi.lower():
                return None, None, _ORIGIN + page[1] + quote(doi)
            raise ValueError
        if actual.lower() != doi.lower() or not valid_filename(name):
            raise ValueError
        return name, direct, _entry(doi)
    except ValueError:
        raise Failure("unsafe_url", "仅支持同一 DOI 的 Wiley 官方文章入口或无额外参数的附件链接。") from None


def _result(doi, items, entry, warnings=(), pmcid=None, version=None):
    return {"source": "wiley", "doi": doi, "pmcid": pmcid, "version": version, "entry": entry,
            "items": list(items), "warnings": sorted(warnings)}


def from_entry(doi, filename, url=None, ref=None, mime=None, expected_bytes=None):
    """Build one item. Without an explicit SI URL, only a manual landing page is available."""
    check_doi(doi)
    if not valid_filename(filename):
        raise Failure("unsafe_filename", "请提供附件原始文件名，不含目录、脚本或特殊字符。")
    if (ref is not None and (not isinstance(ref, str) or not REF.fullmatch(ref))
            or mime is not None and (not isinstance(mime, str) or not MIME.fullmatch(mime))
            or expected_bytes is not None and (type(expected_bytes) is not int
                                               or not 0 < expected_bytes <= net.MAX_FILE)):
        raise Failure("invalid_metadata", "请核对附件标识、MIME 或字节数。")
    name, direct, entry = _link(doi, url) if url is not None else (None, None, _entry(doi))
    if name and filename != name:
        raise Failure("filename_mismatch", "Wiley 附件链接与文件名不一致。")
    item = {"ref": ref or "supp-1", "filename": filename, "mime": mime.lower() if mime else None,
            "expected_bytes": expected_bytes, "url": direct, "entry": entry}
    return _result(doi, [item], entry)


def _identity(root):
    if tag(root) == "article" and root.find("./{*}front/{*}article-meta") is not None:
        return jats_identity(root)
    if tag(root) not in {"component", "article", "document"}:
        raise Failure("invalid_xml", "需要单篇 WileyML 或 JATS 文章。")
    # WileyML also has product (journal) and part (issue) DOIs. Only use the article.
    parents = [root] + root.findall("./{*}header")
    units = [meta for parent in parents for meta in parent.findall("./{*}publicationMeta")
             if meta.get("level") in {"unit", "article"}]
    dois = {}
    for parent in parents + units:
        values = [(node.text or "").strip() for node in parent.findall("./{*}doi")]
        if "doi" in parent.attrib:
            values.append(parent.get("doi"))
        for value in values:
            dois[value.lower()] = check_doi(value)
    return unique(dois.values()), None, None


def discover(root):
    doi, pmcid, version = _identity(root)
    if not doi:
        raise Failure("invalid_id", "缺少 Wiley 文章 DOI，无法核对附件来源。")
    items, warnings = {}, set()
    landing = _entry(doi)
    for node, ref, mime in supplement_nodes(root, _BLOCKS, _FILES):
        href, filename = locations(node)
        if not (href or filename):
            continue
        name, direct, entry = None, None, _entry(doi)
        try:
            size = file_size(node)
            if href and href.startswith(("/doi/", "/action/")):
                href = _ORIGIN + href
            if href and (":" in href or href.startswith("/")):
                name, direct, entry = _link(doi, href)
            elif href:
                name = relative_path(href).rsplit("/", 1)[-1]
            if filename:
                leaf = relative_path(filename).rsplit("/", 1)[-1]
                if name and name != leaf:
                    warnings.add("filename_mismatch")
                    continue
                name = leaf
        except Failure as exc:
            warnings.add(exc.code)
            continue
        if entry != _entry(doi):
            landing = entry
        if not name:
            warnings.add("entry_only")
            continue
        if name not in items:
            items[name] = {"ref": ref or f"supp-{len(items) + 1}", "filename": name, "mime": mime,
                           "expected_bytes": size, "url": direct, "entry": entry}
        else:
            item = items[name]
            if size is not None and item["expected_bytes"] not in (None, size):
                raise Failure("conflicting_attachment", "同一附件的大小相互矛盾。")
            if size is not None:
                item["expected_bytes"] = size
            item["url"] = item["url"] or direct
            item["mime"] = item["mime"] or mime
    for item in items.values():
        if item["entry"] == _entry(doi):
            item["entry"] = landing
    return _result(doi, items.values(), landing, warnings, pmcid, version)
