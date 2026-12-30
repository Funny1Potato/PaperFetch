"""Discover public Zenodo data via the records API; pin every file to its version."""
import re
from urllib.parse import quote, urlencode

import net
from net import Failure
from supp_pmc import check_doi, valid_filename
from supp_validate import ambiguous_document

API = "https://zenodo.org/api/records"
_ID = r"[1-9][0-9]{0,17}"
_DIRECT = re.compile(rf"(?:zenodo:|10[.]5281/zenodo[.])({_ID})", re.I | re.ASCII)
_LIMIT = 5


def file_url(record, file_id):
    if not isinstance(record, str) or not re.fullmatch(_ID, record) or not valid_filename(file_id):
        raise Failure("unsafe_path", "请核对 Zenodo 记录号和附件文件名。")
    return f"{API}/{record}/files/{quote(file_id, safe='')}/content"


def _search(doi, warnings):
    # Filter the index, but never rely on query matching or index freshness for identity/access.
    query = (f'(metadata.related_identifiers.identifier:"{doi}" AND '
             f'metadata.related_identifiers.relation_type.id:issupplementto) OR '
             f'(pids.doi.identifier:"{doi}" AND metadata.resource_type.id:dataset)')
    result = net.metadata(API + "?" + urlencode({"q": query, "size": _LIMIT, "all_versions": "false"}))
    hits = result.get("hits")
    if not isinstance(hits, dict) or not isinstance(hits.get("hits"), list) or result.get("error"):
        raise Failure("invalid_response", "Zenodo 未返回有效的记录列表。")
    rows, total = hits["hits"], hits.get("total", len(hits["hits"]))
    if isinstance(total, dict):
        total = total.get("value")
    if type(total) is not int or total < 0:
        raise Failure("invalid_response", "Zenodo 记录数量异常。")
    links = result.get("links")
    if total > len(rows) or len(rows) > _LIMIT or (isinstance(links, dict) and links.get("next")):
        warnings.add("records_truncated")
    ids = []
    for row in rows[:_LIMIT]:
        record = str(row.get("id")) if isinstance(row, dict) else ""
        if not re.fullmatch(_ID, record) or record in ids:
            warnings.add("invalid_record")
        else:
            ids.append(record)
    return ids


def _supplements(meta, doi):
    related = meta.get("related_identifiers", [])
    if not isinstance(related, list):
        return False
    for entry in related:
        if (not isinstance(entry, dict) or entry.get("relation") != "isSupplementTo"
                or entry.get("scheme", "doi") != "doi" or not isinstance(entry.get("identifier"), str)):
            continue
        value = entry["identifier"].lower().removeprefix("https://doi.org/")
        try:
            if check_doi(value) and doi in (None, value):
                return True
        except Failure:
            continue
    return False


def _identity(row, meta, requested, direct, identifier):
    record = str(row.get("id"))
    doi = row.get("doi", meta.get("doi"))
    if doi is not None:
        doi = check_doi(doi).lower()
    if (not re.fullmatch(_ID, record) or str(row.get("recid", record)) != record
            or ("doi" in meta and str(meta["doi"]).lower() != doi)
            or (doi and doi.startswith("10.5281/zenodo.") and doi != "10.5281/zenodo." + record)):
        raise Failure("invalid_metadata", "Zenodo 记录号与 DOI 不一致。")
    # A concept identifier resolves to the latest version. Never upgrade an explicit version.
    relations = meta.get("relations")
    versions = relations.get("version") if isinstance(relations, dict) else None
    latest = (isinstance(versions, list) and len(versions) == 1 and isinstance(versions[0], dict)
              and versions[0].get("is_last") is True)
    if record != requested and not (direct and str(row.get("conceptrecid")) == requested and latest):
        raise Failure("wrong_record", "Zenodo 记录号或版本不符合请求。")
    if not direct and versions is not None and not latest:
        return None, None
    if direct and identifier.startswith("10."):
        bound = doi if record == requested else row.get("conceptdoi")
        if not isinstance(bound, str) or bound.lower() != identifier:
            raise Failure("wrong_record", "Zenodo 未确认请求的 DOI。")
    return record, doi


def _files(row, record, doi, warnings):
    files = row.get("files", [])
    if not isinstance(files, list):
        raise Failure("invalid_response", "Zenodo 文件列表格式异常。")
    items = {}
    for file in files:
        key = file.get("key") if isinstance(file, dict) else None
        if not valid_filename(key):
            warnings.add("unsafe_path")
            continue
        if ambiguous_document(key):
            warnings.add("ambiguous_document")
            continue
        size, checksum = file.get("size"), file.get("checksum")
        if ((size is not None and (type(size) is not int or size <= 0))
                or (checksum is not None and not re.fullmatch(r"md5:[0-9a-fA-F]{32}", str(checksum)))):
            warnings.add("invalid_metadata")
            continue
        if key in items:
            raise Failure("conflicting_attachment", "Zenodo 存在重复的附件标识。")
        items[key] = {"record": record, "record_doi": doi, "file_id": key, "filename": key,
                      "expected_bytes": size, "md5": checksum[4:].lower() if checksum else None}
    return list(items.values())


def discover(identifier):
    direct = _DIRECT.fullmatch(identifier) if isinstance(identifier, str) else None
    if not direct and check_doi(identifier).lower().startswith("10.5281/zenodo."):
        raise Failure("invalid_id", "请核对 Zenodo 记录号。")
    identifier = identifier.lower()
    items, warnings = [], set()
    for requested in [direct[1]] if direct else _search(identifier, warnings):
        row = net.metadata(f"{API}/{requested}")
        meta = row.get("metadata")
        if not isinstance(meta, dict) or row.get("error"):
            raise Failure("invalid_response", "Zenodo 未返回有效的记录详情。")
        record, doi = _identity(row, meta, requested, direct, identifier)
        if record is None:
            warnings.add("stale_version")
            continue
        if (meta.get("access_right") != "open" or row.get("status", "published") != "published"
                or row.get("state", "done") != "done" or row.get("submitted", True) is not True):
            warnings.add("not_public")
            continue
        resource = meta.get("resource_type")
        kind = resource.get("type") if isinstance(resource, dict) else None
        if kind not in ("dataset", "image", "video", "other"):
            warnings.add("unsupported_record_type")
            continue
        if not (kind == "dataset" and (direct or doi == identifier)) and not _supplements(
                meta, None if direct else identifier):
            warnings.add("unverified_relation")
            continue
        items.extend(_files(row, record, doi, warnings))
    return items, sorted(warnings)
