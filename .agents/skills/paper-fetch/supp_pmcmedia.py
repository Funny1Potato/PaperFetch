"""Explicit PMC OA supplement candidates from a single public release, never the paper."""
from pathlib import PurePosixPath
import re

import pmc
from net import Failure
from supp_pmc import relative_path
from supp_validate import SUPPORTED

# Media lists contain figures and other article assets too. Even a PDF is not
# a supplement without a clear marker. Require a deliberate --ref selection.
_SI = re.compile(r"(?:^|[ ._-])(?:moesm[0-9]+|esm|supp(?:l|lement(?:ary|al)?)?|si|s[0-9]+|mmc[0-9]+|sapp|sd[0-9]+)"
                 r"(?=[ ._0-9-]|$)", re.I | re.ASCII)
_RECORD = re.compile(r"(PMC[1-9][0-9]{0,11})[.]([1-9][0-9]{0,7})")


def file_url(record, file_id):
    match = _RECORD.fullmatch(record) if isinstance(record, str) else None
    if not match or relative_path(file_id) != file_id or not _SI.search(PurePosixPath(file_id).name):
        raise Failure("invalid_id", "未确认 PMC 开放版本和附件编号。")
    return pmc.media_url(match[1], int(match[2]), file_id)


def discover(identifier):
    if not isinstance(identifier, str) or not re.fullmatch(r"PMC[1-9][0-9]{0,11}", identifier):
        raise Failure("wrong_id", "请用 PMCID 查询 PMC 开放附件清单。")
    # No PDF or JATS retrieval and no implicit choice among multiple releases.
    pmcid, version, doi, media = pmc.media({"pmcid": identifier, "version": None, "doi": None}, None, None)
    record = f"{pmcid}.{version}"
    files, warnings = [], {"filename_candidates_only"}
    for key, md5 in media.items():
        name = PurePosixPath(key).name
        if not _SI.search(name) or name.rpartition(".")[-1].lower() not in SUPPORTED:
            continue
        try:
            file_url(record, key)
        except Failure:
            warnings.add("invalid_file")
            continue
        if not md5:
            warnings.add("missing_checksum")
            continue
        files.append({"record": record, "record_doi": doi, "file_id": key, "filename": name,
                      "expected_bytes": None, "md5": md5})
    return files, sorted(warnings)
