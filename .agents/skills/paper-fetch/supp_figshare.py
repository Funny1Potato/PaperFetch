"""Resolve public Figshare data files by record identity or explicit supplement links."""
import json
import re
from urllib.parse import urlencode

import net
from supp_pmc import check_doi, valid_filename
from supp_validate import ambiguous_document

_API = "https://api.figshare.com/v2/articles"
_ID = r"[1-9][0-9]{0,11}"
_VERSION = r"[1-9][0-9]{0,8}"
_NATIVE = re.compile(rf"10[.]6084/m9[.]figshare[.]({_ID})(?:[.]v({_VERSION}))?")
_TYPES = {1: "figure", 2: "media", 3: "dataset", 9: "software", 24: "workflow", 29: "model"}
_LIMIT = 5


def file_url(record, file_id):
    # Figshare assigns globally unique file IDs. Never replay a metadata URL.
    if (not isinstance(record, str) or not re.fullmatch(rf"{_ID}[.]v{_VERSION}", record)
            or not isinstance(file_id, str) or not re.fullmatch(_ID, file_id)):
        raise net.Failure("invalid_id", "请核对 Figshare 记录、版本和文件编号。")
    return f"https://ndownloader.figshare.com/files/{file_id}"


def _doi(value):
    if isinstance(value, str) and value.isascii():
        value = re.sub(r"^(?:https?://(?:dx[.])?doi[.]org/|doi:)", "", value.strip().lower())
        try:
            return check_doi(value)
        except net.Failure:
            pass
    return None


def _linked(data, doi):
    # Current directed relations take precedence over the deprecated resource DOI.
    related = data.get("related_materials", [])
    if not isinstance(related, list):
        return False
    matched = [r for r in related if isinstance(r, dict) and _doi(r.get("identifier")) == doi]
    if matched:
        return any(r.get("identifier_type") == "DOI" and r.get("relation") == "IsSupplementTo" for r in matched)
    return _doi(data.get("resource_doi")) == doi


def _candidates(doi, warnings):
    # Some publishers register their own DOIs for Figshare datasets.
    for field in ("resource_doi", "doi"):
        query = urlencode({field: doi, "page_size": _LIMIT + 1})
        try:
            rows = json.loads(net.get(f"{_API}?{query}", limit=1024 * 1024, accept="application/json"))
        except (ValueError, RecursionError):
            rows = None
        if not isinstance(rows, list):
            raise net.Failure("invalid_json", "Figshare 未返回有效的记录列表。")
        if not rows:
            continue
        if len(rows) > _LIMIT:
            warnings.add("records_truncated")
        ids = []
        for row in rows[:_LIMIT]:
            rid = row.get("id") if isinstance(row, dict) else None
            if type(rid) is not int or not 0 < rid < 10**12 or rid in ids:
                warnings.add("invalid_record")
            else:
                ids.append(rid)
        return ids, field
    return [], None


def _file_info(file):
    if not isinstance(file, dict) or file.get("is_link_only") is not False:
        return None
    fid, name, size = file.get("id"), file.get("name"), file.get("size")
    if (type(fid) is not int or not 0 < fid < 10**12 or not valid_filename(name)
            or (size is not None and (type(size) is not int or not 0 < size < 10**18))):
        return None
    md5 = None
    for value in (file.get("computed_md5"), file.get("supplied_md5")):
        if value in (None, ""):
            continue
        if (not isinstance(value, str) or not re.fullmatch("[a-fA-F0-9]{32}", value)
                or md5 not in (None, value.lower())):
            return None
        md5 = value.lower()
    return {"file_id": str(fid), "filename": name, "expected_bytes": size, "md5": md5}


def discover(identifier):
    items, warnings = [], set()
    if not isinstance(identifier, str) or not identifier.isascii():
        raise net.Failure("invalid_id", "请提供 DOI 或 Figshare 记录编号。")
    identifier = identifier.lower()
    direct = re.fullmatch(rf"figshare:({_ID})", identifier)
    native = _NATIVE.fullmatch(identifier)
    if direct or native:
        ids, field = [int((direct or native)[1])], None
    else:
        if identifier.startswith("10.6084/m9.figshare."):
            raise net.Failure("invalid_id", "需要单条 Figshare 数据记录 DOI 和有效版本号。")
        ids, field = _candidates(check_doi(identifier), warnings)
    for rid in ids:
        suffix = f"/versions/{native[2]}" if native and native[2] else ""
        data = net.metadata(f"{_API}/{rid}{suffix}")
        if "id" not in data or data.get("error"):
            raise net.Failure("invalid_response", "Figshare 未返回有效的记录详情。")
        version = data.get("version")
        doi = _doi(data.get("doi"))
        own = _NATIVE.fullmatch(doi or "")
        if (type(data["id"]) is not int or data["id"] != rid
                or type(version) is not int or not 0 < version < 10**9
                or (data.get("doi") and not doi) or (doi and doi.startswith("10.6084/m9.figshare.") and not own)
                or (own and (int(own[1]) != rid or own[2] and int(own[2]) != version))
                or (native and (not own or native[2] and int(native[2]) != version))
                or (field == "resource_doi" and not _linked(data, identifier))
                or (field == "doi" and doi != identifier)):
            warnings.add("record_mismatch")
            continue
        if (data.get("is_public") is not True or data.get("is_embargoed") is not False
                or data.get("is_confidential") is not False or data.get("is_metadata_record") is not False
                or data.get("is_active", True) is not True or data.get("status", "public") != "public"):
            warnings.add("not_public")
            continue
        kind = data.get("defined_type")
        if (type(kind) is not int or kind not in _TYPES
                or data.get("defined_type_name", _TYPES[kind]) != _TYPES[kind]):
            warnings.add("unsupported_record_type")
            continue
        files = data.get("files")
        if files is None:
            warnings.add("missing_files")
            continue
        if not isinstance(files, list):
            raise net.Failure("invalid_response", "Figshare 文件列表格式异常。")
        seen = set()
        for file in files:
            info = _file_info(file)
            if not info:
                warnings.add("invalid_file")
                continue
            if ambiguous_document(info["filename"]):
                warnings.add("ambiguous_document")
                continue
            if info["file_id"] in seen:
                raise net.Failure("conflicting_attachment", "Figshare 存在重复的附件编号。")
            seen.add(info["file_id"])
            items.append({"record": f"{rid}.v{version}", "record_doi": doi, **info})
    return items, sorted(warnings)
