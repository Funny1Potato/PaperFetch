"""Read Elsevier XML attachment metadata only. Never follow links supplied in XML."""
import re
from urllib.parse import quote

from net import Failure


OBJECT_API = "https://api.elsevier.com/content/object/doi/"
_MMC = re.compile(r"mmc[0-9]{1,12}", re.I | re.ASCII)
_OBJECT_EID = re.compile(r"https://api[.]elsevier[.]com/content/object/eid/"
                         r"(1-s2[.]0-[A-Za-z0-9]{1,64})-(mmc[0-9]{1,12})[.]([A-Za-z0-9]{1,12})")
_FILE_REF = re.compile(r"(?:^|[._-])(mmc[0-9]+)(?=\.|$)", re.I | re.ASCII)
_OBJECT_FILE = re.compile(r"(?:[a-z0-9][a-z0-9._-]*-)?mmc[0-9]{1,12}\.[a-z0-9]{1,12}", re.I | re.ASCII)
_FILENAME = re.compile(r"[\w][\w. ()-]{0,179}")
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])", re.I)
_MIME = re.compile(r"[a-z0-9][a-z0-9.+_-]{0,63}/[a-z0-9][a-z0-9.+_-]{0,127}")


def _tag(node):
    return node.tag.rsplit("}", 1)[-1].lower() if isinstance(node.tag, str) else ""


def _attr(node, *names):
    values = {v.strip() for k, v in node.attrib.items()
              if k.rsplit("}", 1)[-1].lower().replace("-", "").replace("_", "") in names and v.strip()}
    # Object Retrieval META uses <attachment><ref>...</ref>...</attachment>,
    # whereas the article inventory usually puts fields on object attributes.
    if _tag(node) in {"attachment", "object"}:
        values.update(child.text.strip() for child in node if not len(child) and child.text
                      and _tag(child).replace("-", "").replace("_", "") in names and child.text.strip())
    if len(values) > 1:
        raise Failure("conflicting_attachment", "对象清单中存在冲突的属性。")
    return next(iter(values), "")


def _identity(root, supplied=None):
    # Only article-level identifiers count. Never read DOIs in references or captions.
    cores = [n for n in root if _tag(n) == "coredata"]
    ids = [(n.text or "").strip() for core in cores for n in core if _tag(n) == "doi"]
    doi = supplied if supplied is not None else next(iter(ids), "")
    if (not isinstance(doi, str) or not re.fullmatch(r"10\.[0-9]{4,9}/[A-Za-z0-9._;()/:-]{1,280}", doi)
            or {"", ".", ".."}.intersection(doi.split("/"))):
        raise Failure("invalid_id", "缺少有效的文章 DOI。")
    # An Object Retrieval list can put identity on the wrapper or individual objects.
    for node in (root.iter() if supplied is not None else [root, *cores]):
        if value := _attr(node, "doi"):
            ids.append(value)
        for child in node:
            if _tag(child) == "doi":
                ids.append((child.text or "").strip())
            elif _tag(child) == "identifier":
                value = (child.text or "").strip()
                if value.lower().startswith("doi:"):
                    ids.append(value[4:].strip())
    for original in root:
        if _tag(original) == "originaltext":
            for article in original.iter():
                if _tag(article) == "article":
                    ids.extend((n.text or "").strip() for info in article if _tag(info) == "item-info"
                               for n in info if _tag(n) == "doi")
    if any(value.lower() != doi.lower() for value in ids):
        raise Failure("wrong_article", "文章或对象清单的 DOI 不一致。")
    return doi


def _components(original, refs, warnings):
    for node in original.iter():
        if _tag(node) == "link":
            locator = _attr(node, "locator").lower()
            if _MMC.fullmatch(locator):
                refs.add(locator)
        elif _tag(node) == "e-component":
            locators = [_attr(n, "locator") for n in node if _tag(n) == "link"]
            if not locators:
                locators = [_attr(node, "locator") or _attr(node, "id")]
            for ref in locators:
                if _MMC.fullmatch(ref):
                    refs.add(ref.lower())
                else:
                    warnings.add("unresolved_component")


def _metadata(obj, ref, article_eids):
    filename = _attr(obj, "filename", "attachmentfilename", "name")
    # Article Retrieval embeds the name in an EID link, sometimes with a query.
    # Extract only a constrained identifier. Never store or request the XML link.
    if not len(obj) and obj.text and len(obj.text) <= 4096:
        candidate = obj.text.strip()
        match = _OBJECT_EID.fullmatch(candidate.partition("?")[0])
        if match:
            eid, locator, ext = match.groups()
            name = f"{eid}-{locator}.{ext}"
            if ((article_eids and article_eids != {eid}) or locator != ref
                    or (filename and filename != name)):
                return None
            filename = name
        elif not filename and _OBJECT_FILE.fullmatch(candidate):
            filename = candidate
    mime = _attr(obj, "mimetype", "mime", "contenttype", "mediatype").lower()
    if not mime:
        for field in ("multimediatype", "type"):
            value = _attr(obj, field).lower()
            if "/" in value:
                mime = value
                break
    size = _attr(obj, "size", "filesize", "bytes")
    if filename and (not _FILENAME.fullmatch(filename) or filename.endswith((".", " "))
                     or _DEVICE.fullmatch(filename.split(".")[0].rstrip())
                     or any(key.lower() != ref for key in _FILE_REF.findall(filename))):
        return None
    if (mime and not _MIME.fullmatch(mime)) or (size and not re.fullmatch(r"[1-9][0-9]{0,17}", size)):
        return None
    return {"filename": filename or None, "mime": mime or None, "expected_bytes": int(size) if size else None}


def _discover(root, doi):
    refs, blocked, warnings = set(), set(), set()
    article_eids = {(n.text or "").strip() for core in root if _tag(core) == "coredata"
                    for n in core if _tag(n) == "eid" and (n.text or "").strip()}
    variants = set()
    metadata = {}
    # API objects are siblings of originalText, not arbitrary embedded article markup.
    containers = [root] + [n for n in root if _tag(n) in {"objects", "attachments"}]
    for node in root:
        if _tag(node) == "originaltext":
            _components(node, refs, warnings)
    for obj in (n for container in containers for n in container if _tag(n) in {"object", "attachment"}):
        ref = _attr(obj, "ref").lower()
        category = _attr(obj, "category").lower()
        kind = _attr(obj, "type").lower()
        if "manuscript" in kind or ref in {"am", "aam", "manuscript"}:
            if _MMC.fullmatch(ref):
                blocked.add(ref)
            continue
        if not _MMC.fullmatch(ref):
            if category == "attachment" or ref.startswith("mmc"):
                warnings.add("unresolved_attachment")
            continue
        # The article API marks standalone files as STANDARD too. Exclude inline images.
        standard = category == "standard" and kind in {"application", "multimedia", "audio", "video", "image-mmc"}
        if ((category and category != "attachment" and not standard)
                or (kind.startswith("image-") and kind != "image-mmc")):
            # Thumbnail/inline variants are not the attachment, even for the same ref.
            variants.add(ref)
            continue
        if not category and _tag(obj) != "attachment":
            warnings.add("unconfirmed_category")
        refs.add(ref)
        new = _metadata(obj, ref, article_eids)
        old = metadata.setdefault(ref, {})
        if new is None or any(old.get(k) not in (None, v) for k, v in new.items() if v is not None):
            blocked.add(ref)
        else:
            old.update({k: v for k, v in new.items() if v is not None})

    if blocked:
        warnings.add("conflicting_attachment")
    if other := variants - metadata.keys():
        warnings.add("non_attachment_object")
        refs.difference_update(other)
    if not refs and not any(_tag(n) in {"body", "object", "attachment"} for n in root.iter()):
        warnings.add("unconfirmed_inventory")
    items = []
    for ref in sorted(refs - blocked, key=lambda key: (int(key[3:]), key)):
        data = metadata.get(ref, {})
        if not data.get("filename"):
            warnings.add("unconfirmed_filename")
        items.append({"ref": ref, "filename": data.get("filename", ref), "mime": data.get("mime"),
                      "expected_bytes": data.get("expected_bytes"), "entry": None,
                      "url": OBJECT_API + quote(doi, safe="/") + "/ref/" + ref})
    return {"source": "elsevier", "doi": doi, "pmcid": None, "version": None,
            "items": items, "warnings": sorted(warnings)}


def discover(root):
    """Use coredata DOI, component locators and the Article Retrieval object manifest."""
    if _tag(root) != "full-text-retrieval-response":
        raise Failure("not_elsevier_article", "不是 Elsevier 全文 XML。")
    return _discover(root, _identity(root))


def discover_objects(root, doi):
    """Read the separate Object Retrieval XML inventory, bound to the requested DOI."""
    if _tag(root) not in {"attachment-metadata-response", "object-retrieval-response", "objects", "attachments"}:
        raise Failure("invalid_xml", "不是 Elsevier 对象清单。")
    if not doi:
        raise Failure("invalid_id", "缺少有效的请求 DOI。")
    return _discover(root, _identity(root, doi))
