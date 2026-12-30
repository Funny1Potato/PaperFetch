"""Explicit, version-sensitive JATS sources. Never substitute a different edition."""
import re

import manuscripts
import preprints
from net import Failure
from supp_pmc import check_doi
from supp_store import read_json, save_json, sha

PROVIDERS = {"pmcmanuscript": manuscripts, "efetch": manuscripts,
             "biorxiv": preprints, "medrxiv": preprints}
SCHEMA = "paperfetch-edition/1"


def _check(condition):
    if not condition:
        raise Failure("invalid_edition", "版本、许可或本地回执与文章不一致。")


def _number(value):
    return type(value) is int and 0 < value < 100_000_000


def verify(data, identifier, source, fmt, fields):
    """Both the live API and the cached receipt must agree with the XML itself."""
    provider = PROVIDERS[source]
    verified = provider.validate(data, identifier, source, fmt)
    _check(isinstance(fields, dict) and all(fields[k] == verified[k] for k in fields.keys() & verified.keys()))
    info = {**verified, **fields}
    license_code = info.get("license")
    if license_code is not None:
        _check(isinstance(license_code, str) and license_code in provider.LICENSES)
    if provider is preprints:
        _check(info.keys() <= {"edition", "preprint_version", "published_doi", "license", "acquisition"})
        if "acquisition" in info:
            _check(info["acquisition"] == "local_import" and "published_doi" not in info)
            if not verified.get("preprint_version") or not verified.get("license"):
                raise Failure("unverified_edition", "离线导入需要 JATS 明示版本号和开放许可。")
        _check(info.get("edition") == "preprint" and _number(info.get("preprint_version")) and license_code)
        if "published_doi" in info:
            check_doi(info["published_doi"])
    else:
        _check(info.keys() <= {"edition", "pmcid", "article_version", "license"})
        _check(info.get("edition") in ("author_manuscript", "unverified"))
        _check(isinstance(info.get("pmcid"), str) and re.fullmatch(r"PMC[1-9][0-9]{0,11}", info["pmcid"]))
        if "article_version" in info or source == "pmcmanuscript":
            _check(_number(info.get("article_version")))
        if source == "pmcmanuscript":
            _check(info["edition"] == "author_manuscript" and license_code)
        else:
            _check(info == verified)  # EFetch provides no separate license or version metadata.
    return info


def receipt(path, data, identifier, source, info=None, *, create_only=False):
    """Read or write a small sidecar; never take a URL or path from disk."""
    target = path.with_suffix(path.suffix + ".paperfetch.json")
    identity = {"schema": SCHEMA, "id": identifier.lower(), "source": source}
    exists = target.exists() or target.is_symlink()
    if create_only and exists:
        raise Failure("output_exists", "预印本回执已存在，未覆盖。")
    if info is None or exists:
        old = read_json(target)
        _check(all(old.get(key) == value for key, value in identity.items()))
        if info is None:
            _check(old.get("sha256") == sha(data))
            return verify(data, identifier, source, "xml", old.get("info"))
    save_json(target, {**identity, "sha256": sha(data), "info": info}, replace=exists)
