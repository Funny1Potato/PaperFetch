"""Discover JATS supplements locally. Only the caller can bind a path to a verified OA release."""
import re
from urllib.parse import unquote

from net import Failure

XLINK = "{http://www.w3.org/1999/xlink}href"
REF = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,95}")
MIME = re.compile(r"[a-zA-Z0-9.+_-]{1,64}/[a-zA-Z0-9.+_-]{1,128}")
_PMC = re.compile(r"(?:PMC)?([1-9][0-9]{0,11})(?:[.]([1-9][0-9]{0,8}))?", re.I | re.ASCII)
_SUPP = {"supplementary-material", "inline-supplementary-material", "supplementary-data", "supplement"}
_SKIP = {"ref-list", "bibliography", "sub-article", "response", "fig", "figure", "caption", "journal-meta"}
_FILES = {"media", "file", "file-name", "filename", "ext-link"}
_MARKERS = ("content-type", "sec-type", "specific-use", "ext-link-type")


def tag(node):
    return node.tag.rsplit("}", 1)[-1].lower()


def check_doi(value):
    if (not isinstance(value, str) or len(value) > 300
            or not re.fullmatch(r"10[.][0-9]{4,9}/[A-Za-z0-9._+()/,:-]+", value)
            or {"", ".", ".."}.intersection(value.split("/"))):
        raise Failure("invalid_id", "请核对文章 DOI。")
    return value


def unique(values):
    if len(values) > 1:
        raise Failure("wrong_article", "XML 中的文章编号或版本相互矛盾。")
    return next(iter(values), None)


def has_body(root):
    """Require paragraphs under a single JATS body, not captions, abstracts or references."""
    stack = root.findall("{*}body")
    if len(stack) != 1 or "abstract" in root.get("article-type", "").lower():
        return False
    remaining = 120
    while stack:
        node = stack.pop()
        kind = tag(node)
        if kind == "p":
            remaining -= len("".join(node.itertext()).strip())
            if remaining <= 0:
                return True
        elif kind in {"body", "sec"}:
            role = node.get("sec-type", "").lower()
            heading = node.findtext("{*}title", "").strip().lower()
            if "abstract" not in role and role != "references" and heading not in {"abstract", "references"}:
                stack.extend(node)
    return False


def jats_identity(root):
    """Only article metadata is authoritative, never citations or supplementary object IDs."""
    metas = root.findall("./{*}front/{*}article-meta")
    if tag(root) != "article" or len(metas) != 1:
        raise Failure("invalid_xml", "需要单篇 JATS 文章及其 article-meta。")
    dois, pmcids, versions = {}, set(), set()

    def version(value):
        if not re.fullmatch(r"[1-9][0-9]{0,8}", value):
            raise Failure("invalid_version", "无法核对 PMC 版本号。")
        versions.add(int(value))

    for node in metas[0]:
        kind = node.get("pub-id-type", "").lower()
        text = (node.text or "").strip()
        if tag(node) == "article-version":
            # A publisher revision (e.g. VoR) is not the PMC S3 version.
            if node.get("article-version-type", "").lower() in {"pmc", "pmc-version", "pmc-ver"}:
                version(text)
        elif tag(node) == "article-id":
            if kind == "doi":
                dois[text.lower()] = check_doi(text)
            elif kind in {"pmc", "pmcid", "pmc-uid", "pmc-id"}:
                match = _PMC.fullmatch(text)
                if not match:
                    raise Failure("invalid_id", "无法核对 XML 中的 PMCID。")
                pmcids.add("PMC" + match[1])
                if match[2]:
                    version(match[2])
                if "version" in node.attrib:
                    version(node.get("version"))
            elif kind in {"pmc-version", "pmc-ver"}:
                version(text)
    return unique(dois.values()), unique(pmcids), unique(versions)


def _safe_part(part):
    # Keep Windows path syntax, device names, shell operators and residual escapes out.
    return (re.fullmatch(r"[\w][\w .(),+-]{0,199}", part) and not part.endswith((".", " "))
            and not re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9¹²³]",
                                 part.split(".", 1)[0].rstrip().upper()))


def valid_filename(name):
    return (isinstance(name, str) and _safe_part(name) and re.search(r"[.][A-Za-z0-9]{1,16}$", name)
            and name.rsplit(".", 1)[-1].lower() not in {
                "html", "htm", "xhtml", "exe", "cmd", "bat", "ps1", "js", "vbs", "lnk", "com", "scr", "msi"})


def relative_path(value: str) -> str:
    """Decode one safe relative object name, never a URL or a local filesystem path."""
    try:
        if not isinstance(value, str) or len(value) > 2048 or re.search(r"%2f|%5c", value, re.I):
            raise ValueError
        decoded = unquote(value, errors="strict")
        parts = decoded.split("/")
        if not valid_filename(parts[-1]) or not all(map(_safe_part, parts[:-1])):
            raise ValueError
        return decoded
    except ValueError:
        raise Failure("unsafe_path", "需要安全的附件相对路径，不能包含网址、上级目录或特殊字符。") from None


def supplement_nodes(root, extra_blocks=(), extra_files=()):
    """Visit explicit SI containers, propagating only bounded IDs and MIME declarations."""
    stack = [(root, False, None, None)]
    while stack:
        node, active, ref, mime = stack.pop()
        name = tag(node)
        if name in _SKIP or (node is not root and name in {"article", "component"}):
            continue
        block = name in _SUPP or name in extra_blocks
        if block or (name in {"media", "sec", "ext-link", "section"} and any(
                node.get(key, "").lower() in _SUPP for key in _MARKERS)):
            active = True
        if active:
            ident = node.get("id") or node.get("{http://www.w3.org/XML/1998/namespace}id", "")
            if REF.fullmatch(ident):
                ref = ident
            declared = (node.get("mimetype") or node.get("mimeType") or node.get("mime-type")
                        or node.get("content-type", ""))
            if "/" not in declared and node.get("mime-subtype"):
                declared += "/" + node.get("mime-subtype")
            if MIME.fullmatch(declared):
                mime = declared.lower()
            if block or name in _FILES or name in extra_files:
                yield node, ref, mime
        stack.extend((child, active, ref, mime) for child in reversed(node))


def locations(node):
    href = node.get(XLINK) or node.get("href") or node.get("src") or node.get("url")
    filename = node.get("filename") or node.get("fileName") or node.get("file-name") or node.get("file")
    if not filename and tag(node) in {"filename", "file-name", "file"}:
        filename = (node.text or "").strip()
    return href, filename


def file_size(node):
    values = {node.get(k).strip() for k in ("size", "file-size", "fileSize", "filesize", "bytes") if node.get(k)}
    if not values:
        return None
    if len(values) != 1 or not re.fullmatch("[0-9]{1,18}", next(iter(values))):
        raise Failure("invalid_metadata", "附件大小不是明确的字节数。")
    return int(next(iter(values)))


def discover(root):
    doi, pmcid, version = jats_identity(root)
    if not (pmcid or doi):
        raise Failure("no_pmcid", "文章元数据缺少 PMCID 和 DOI。")
    entry = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/" if pmcid else None
    items, warnings = {}, set() if pmcid else {"no_pmcid"}
    for node, ref, mime in supplement_nodes(root):
        href, filename = locations(node)
        raw = href or filename
        if not raw:
            continue
        if re.match(r"(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)", raw):
            warnings.add("external_link")
            continue
        try:
            relative = relative_path(raw)
            leaf = relative.rsplit("/", 1)[-1]
            size = file_size(node)
            if href and filename and relative_path(filename) not in {relative, leaf}:
                warnings.add("filename_mismatch")
                continue
        except Failure as exc:
            warnings.add(exc.code)
            continue
        if relative not in items:
            items[relative] = {"ref": ref or f"supp-{len(items) + 1}", "filename": leaf, "relative": relative,
                               "mime": mime, "expected_bytes": size, "url": None, "entry": entry}
        else:
            item = items[relative]
            if size is not None and item["expected_bytes"] not in (None, size):
                raise Failure("conflicting_attachment", "同一附件的大小相互矛盾。")
            if size is not None:
                item["expected_bytes"] = size
            item["mime"] = item["mime"] or mime
    return {"source": "pmc", "doi": doi, "pmcid": pmcid, "version": version,
            "items": list(items.values()), "warnings": sorted(warnings)}
