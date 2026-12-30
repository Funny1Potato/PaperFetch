"""Public BioStudies data only. Search hits are candidates, never proof of a paper link."""
import re
from urllib.parse import quote, urlencode

import net
from net import Failure
from supp_pmc import check_doi, relative_path

_BASE = "https://www.ebi.ac.uk/biostudies"
_API = _BASE + "/api/v1"
_LIMIT = 5
_EXCLUDE = re.compile(r"(?:^|[^a-z])(?:fig(?:ure)?s?|gr|illustration|image|graphic|article|paper|main|"
                      r"full[ _-]?text|manuscript|body|references?|citations?|bibliography)(?:[^a-z]|$)", re.I)
_SUPPLEMENT = re.compile(r"(?:^|[^a-z])(?:supp|appendi[xc]|data|tables?|moesm|mmc[0-9]|s[0-9])", re.I)


def _record(value):
    return isinstance(value, str) and "--" not in value and re.fullmatch(r"[SE]-[A-Z][A-Z0-9-]{0,44}[0-9]", value)


def file_url(record, file_id):
    # The API returns literal paths, not percent-encoded URLs.
    if not _record(record) or relative_path(file_id) != file_id:
        raise Failure("unsafe_path", "需要有效的 BioStudies 记录编号及附件相对路径。")
    return f"{_BASE}/files/{record}/{quote(file_id)}"


def _require(ok):
    if not ok:
        raise Failure("invalid_metadata", "无法核对 BioStudies 的公开状态、记录结构或附件信息。")


def _rows(node, key):
    # In BioStudies JSON, a table is a list nested inside the list of sections/files.
    rows = node.get(key, [])
    _require(isinstance(rows, list))
    for group in rows:
        for row in group if isinstance(group, list) else [group]:
            _require(isinstance(row, dict))
            yield row


def _values(node, *names):
    return {str(a.get("value", "")).strip().lower() for a in _rows(node, "attributes")
            if str(a.get("name", "")).lower() in names}


def _public(node):
    access = _values(node, "access", "access type", "access status")
    if "access" in node:
        access.add(str(node["access"]).lower())
    return (node.get("isPublic", True) is True
            and not any(node.get(flag) for flag in ("restricted", "private", "isPrivate", "isRestricted"))
            and access <= {"public", "open", "open access"})


def _matches(publication, identifier):
    fields = ("pmc", "pmcid") if identifier.startswith("PMC") else ("doi",)
    ids = _values(publication, *fields)
    for link in _rows(publication, "links"):
        types = _values(link, "type")
        if len(types) == 1 and types.intersection(fields):
            ids.add(str(link.get("url", "")).strip().lower())
    return ids == {identifier.lower()}


def _eligible(row, path, supplement):
    roles = " ".join(_values(row, "type", "file type", "role", "file role"))
    ext = path.rsplit(".", 1)[-1].lower()
    if (not _public(row) or row.get("type", "file") != "file" or _EXCLUDE.search(path + " " + roles)
            or ext in {"jpg", "jpeg", "gif", "png", "tif", "tiff", "svg", "webp", "bmp", "eps",
                       "xml", "nxml", "tex", "epub"}):
        return False
    # A generic document may be the paper. Require an explicit data/supplement marker.
    return ext not in {"pdf", "doc", "docx", "rtf", "odt"} or supplement or _SUPPLEMENT.search(path + " " + roles)


def _files(study, identifier, warnings):
    record = study["accno"]
    matched = identifier == record
    files = {}
    stack = [(study["section"], False)]
    while stack:
        section, supplement = stack.pop()
        kind = str(section.get("type", ""))
        if not _public(section) or _EXCLUDE.search(kind):
            warnings.add("excluded_section")
            continue
        if kind.lower() == "publication":
            matched = matched or _matches(section, identifier)
            if section.get("files"):
                warnings.add("excluded_file")
            continue  # Never use publication links or manuscript files as attachments.
        supplement = supplement or bool(_SUPPLEMENT.search(kind))
        stack.extend((s, supplement) for s in _rows(section, "subsections"))
        if _values(section, "file list"):
            warnings.add("external_file_list")
        for row in _rows(section, "files"):
            path = row.get("path")
            try:
                file_url(record, path)
            except Failure:
                warnings.add("unsafe_path")
                continue
            if not _eligible(row, path, supplement):
                files[path] = None  # An excluded duplicate must not reappear via another row.
                warnings.add("excluded_file")
                continue
            if path in files and files[path] is None:
                continue
            size = row.get("size")
            md5 = row.get("md5")
            if ((size is not None and (type(size) is not int or size <= 0))
                    or (md5 is not None and (not isinstance(md5, str) or not re.fullmatch("[0-9a-fA-F]{32}", md5)))):
                warnings.add("invalid_file_metadata")
                files[path] = None
                continue
            item = {"record": record, "file_id": path, "filename": path.rsplit("/", 1)[-1],
                    "expected_bytes": size, "md5": md5 and md5.lower()}
            _require(path not in files or files[path] == item)
            files[path] = item
    if not matched:
        warnings.add("unverified_publication")
        return []
    return [item for item in files.values() if item is not None]


def _candidates(identifier, warnings):
    if _record(identifier):
        return [{"accession": identifier}]
    if isinstance(identifier, str) and re.fullmatch(r"PMC[1-9][0-9]{0,11}", identifier):
        return [{"accession": "S-E" + identifier}]
    query = urlencode({"query": f'"{check_doi(identifier)}"', "pageSize": _LIMIT})
    search = net.metadata(f"{_API}/search?{query}")
    hits, total = search.get("hits"), search.get("totalHits")
    _require(isinstance(hits, list) and type(total) is int and total >= 0)
    if total > min(len(hits), _LIMIT) or len(hits) > _LIMIT or search.get("isTotalHitsExact") is False:
        warnings.add("records_truncated")
    return hits[:_LIMIT]


def discover(identifier):
    items, warnings, seen = [], set(), set()
    for hit in _candidates(identifier, warnings):
        record = hit.get("accession") if isinstance(hit, dict) else None
        if not _record(record) or record in seen:
            warnings.add("invalid_record")
            continue
        seen.add(record)
        url = f"{_API}/studies/{record}"
        try:
            # Anonymous study details do not include isPublic; /info and search do.
            info = hit if "isPublic" in hit else net.metadata(url + "/info")
            _require(isinstance(info.get("isPublic"), bool))
            if info.get("accno", record) != record or str(info.get("relPath", record)).rsplit("/", 1)[-1] != record:
                warnings.add("unverified_record")
                continue
            if not _public(info):
                warnings.add("restricted_record")
                continue
            study = net.metadata(url)
        except Failure as exc:
            if exc.code != "http_404":
                raise
            warnings.add("record_not_found")
            continue
        if study.get("accno") != record or not _public(study):
            warnings.add("unverified_record")
            continue
        _require(isinstance(study.get("section"), dict))
        items.extend(_files(study, identifier, warnings))
    return items, sorted(warnings)
