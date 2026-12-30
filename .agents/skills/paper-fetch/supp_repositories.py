"""Explicit repository inventories. Offline snapshots never authorize a network request."""
import json
from pathlib import Path
import re

import net
import supp_biostudies
import supp_figshare
import supp_pmcmedia
import supp_zenodo
from discovery import normalize
from net import Failure
from supp_pmc import check_doi, valid_filename
from supp_store import folder, read_json, save_json, sha
from supp_validate import SUPPORTED

REPOSITORIES = {"zenodo": supp_zenodo, "figshare": supp_figshare, "biostudies": supp_biostudies,
                "pmcmedia": supp_pmcmedia}
MAX_ITEMS = 200


def identify(raw, source):
    value = raw.strip()
    if re.fullmatch(r"(?:zenodo|figshare):[1-9][0-9]{0,17}", value, re.I | re.ASCII):
        identifier = value.lower()
        target = identifier.partition(":")[0]
    elif len(value) <= 48 and re.fullmatch(r"[SE]-[A-Z][A-Z0-9-]*[0-9]", value, re.I | re.ASCII):
        identifier, target = value.upper(), "biostudies"
    else:
        identifier = normalize(raw)
        if identifier.startswith("PMC"):
            target = "pmcmedia" if source == "pmcmedia" else "biostudies"
        else:
            check_doi(identifier)
            target = next((name for prefix, name in (("10.5281/zenodo.", "zenodo"),
                                                    ("10.6084/m9.figshare.", "figshare"))
                           if identifier.lower().startswith(prefix)), None)
    if target and source not in (target, "auto"):
        raise Failure("wrong_id", "记录编号与仓储不匹配。")
    if target or source != "auto":
        sources = [target or source]  # Never fan out a disabled native ID to other services.
    else:
        sources = [s for s in ("zenodo", "figshare", "biostudies") if s not in net.PAUSED]
    return identifier, sources


def _require(ok):
    if not ok:
        raise Failure("invalid_inventory", "无法核对仓储清单、附件名、大小或校验值。")


def _clean(rows, warnings, provider):
    _require(isinstance(rows, list) and isinstance(warnings, list)
             and all(isinstance(w, str) and re.fullmatch("[a-z0-9_]{1,60}", w) for w in warnings))
    if len(rows) > MAX_ITEMS:
        raise Failure("attachment_limit", "单个仓储清单超过 200 项，未自动截断或下载。")
    clean, seen = [], set()
    for row in rows:
        _require(isinstance(row, dict))
        record, key, name = (row.get(k) for k in ("record", "file_id", "filename"))
        size, md5, doi = (row.get(k) for k in ("expected_bytes", "md5", "record_doi"))
        _require(isinstance(record, str) and isinstance(key, str) and valid_filename(name)
                 and (size is None or type(size) is int and size > 0)
                 and (md5 is None or isinstance(md5, str) and re.fullmatch("[a-f0-9]{32}", md5)))
        if doi is not None:
            check_doi(doi)
        provider.file_url(record, key)  # validate even when offline; discard any supplied URL
        _require((record, key) not in seen)
        seen.add((record, key))
        clean.append({"record": record, "file_id": key, "filename": name, "record_doi": doi,
                      "expected_bytes": size, "md5": md5})
    return clean


def inventory(identifier, source, dest, online):
    if online:
        net.require_online(source)
    provider = REPOSITORIES[source]
    directory = folder(Path(dest), source, identifier)
    path = directory / "inventory.paperfetch.json"
    identity = {"schema": "paperfetch-repository/1", "source": source, "id": identifier.lower()}
    exists = path.exists() or path.is_symlink()
    if exists:
        old = read_json(path)
        _require(all(old.get(k) == v for k, v in identity.items()))
    if online:
        rows, warnings = provider.discover(identifier)
    elif exists:
        rows, warnings = old.get("files"), old.get("warnings")
    else:
        if source in net.PAUSED:
            raise Failure("no_inventory", "未找到已有清单，该仓储在线渠道已暂停。")
        raise Failure("no_inventory", "无本地仓储清单。先以相同来源和编号执行 --discover-supplements。")
    files = _clean(rows, warnings, provider)
    if source == "pmcmedia":
        _require(all(f["record"].partition(".")[0] == identifier and f["md5"]
                     and f["filename"] == f["file_id"].rsplit("/", 1)[-1] for f in files))
    if online:
        save_json(path, {**identity, "files": files, "warnings": warnings}, replace=exists)
    items = []
    for file in files:
        # Bind selections to the actual record/version, not the result order.
        ref = source + "-" + sha(json.dumps([identifier.lower(), file], sort_keys=True).encode())[:20]
        suffix = Path(file["filename"]).suffix[1:].lower()
        items.append({**file, "ref": ref, "kind": "repository_file", "mime": None,
                      "supported": suffix in SUPPORTED and (file["expected_bytes"] or 0) <= net.MAX_FILE})
    return {"source": source, "doi": identifier if identifier.startswith("10.") else None,
            "pmcid": identifier if identifier.startswith("PMC") else None, "version": None,
            "items": items, "warnings": warnings, "inventory": str(path)}, directory


def obtain(item):
    net.require_online(item["source"])
    url = REPOSITORIES[item["source"]].file_url(item["record"], item["file_id"])
    return net.get(url, supplement=True)
