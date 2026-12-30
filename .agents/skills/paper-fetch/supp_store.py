"""Local, per-attachment receipts. Never follow paths or URLs from a receipt."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

import net
import pmc
from net import Failure
from supp_validate import validate


def sha(data):
    return hashlib.sha256(data).hexdigest()


def local(path):
    path = Path(path).expanduser()
    if path.drive.startswith("\\") or any(":" in part for part in path.parts[1:]) or path.is_symlink():
        raise Failure("unsafe_path", "只支持本机普通文件。")
    path = path.resolve()
    if path.drive.startswith("\\"):
        raise Failure("unsafe_path", "不访问网络共享路径。")
    return path


def read_file(path, limit=net.MAX_FILE):
    if path.is_symlink() or not path.is_file() or local(path).parent != path.parent.resolve():
        raise Failure("invalid_file", "不是可读取的本机普通文件。")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise Failure("too_large", "本地文件超出大小限制。")
    return data


def write(path, data, *, replace=False):
    if path.is_symlink() or path.parent.is_symlink():
        raise Failure("unsafe_output", "输出目标不可为符号链接。")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        stage = Path(temp) / "data.part"
        with stage.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:  # Only for an existing, recognized PaperFetch receipt.
            os.replace(stage, path)
        elif os.name == "nt":
            os.rename(stage, path)
        else:
            os.link(stage, path)


def read_json(path):
    try:
        result = json.loads(read_file(path, 1024 * 1024))
        if isinstance(result, dict):
            return result
    except (RecursionError, ValueError):
        pass
    raise Failure("invalid_receipt", "本地附件回执无效，未覆盖。请移走异常回执或更换目录。")


def save_json(path, value, *, replace):
    data = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
    if len(data) > 1024 * 1024:
        raise Failure("too_large", "附件清单过大，未保存。")
    write(path, data, replace=replace)


def folder(dest, source, identifier):
    parent = local(dest)
    path = parent / (source + "-" + sha(identifier.lower().encode())[:20] + ".supplements")
    if path.is_symlink() or path.resolve() != path or (path.exists() and not path.is_dir()):
        raise Failure("unsafe_output", "附件目录不能重定向或被同名文件占用。")
    return path


def _name(item, key, digest, slot):
    # Never use a raw name from XML. Two identically named supplements may differ.
    base, _, ext = item["filename"].rpartition(".")
    label = re.sub(r"[^A-Za-z0-9_-]+", "_", base)[:48].strip("_")
    if not re.fullmatch(r"[a-zA-Z0-9]{1,10}", ext):
        raise Failure("invalid_file", "附件扩展名无效。")
    suffix = f"-{slot}" if slot else ""
    return f"si-{key[:12]}-{label}-{digest[:16]}{suffix}.{ext.lower()}"


class Receipt:
    def __init__(self, directory, catalog, item):
        self.item = {**item, **{k: catalog[k] for k in ("source", "doi", "pmcid", "version")}}
        identity = [self.item.get(k) for k in ("source", "doi", "pmcid", "version", "relative",
                                               "ref", "filename", "mime", "expected_bytes")]
        if identity[1]:
            identity[1] = identity[1].lower()
        # An unversioned local JATS must not silently inherit a different version.
        if catalog["source"] == "pmc":
            identity.append(catalog.get("local_sha256"))
        self.key = sha(json.dumps(identity).encode())[:32]
        self.path = directory / (self.key + ".paperfetch.json")
        self.item.update(receipt=str(self.path), status="discovered", cached=False, bytes=None,
                         sha256=None, time=None, path=None, validation="not_checked", ok=False)
        self.previous = None

    def restore(self):
        if not self.path.exists() and not self.path.is_symlink():
            return False
        prior = read_json(self.path)
        if prior.get("schema") != "paperfetch-si/1" or prior.get("key") != self.key:
            raise Failure("invalid_receipt", "附件回执与清单不匹配，未覆盖。")
        self.previous = prior
        out = self.item
        when = prior.get("time")
        if isinstance(when, str) and re.fullmatch(r"[0-9T:.+Z-]{16,40}", when):
            out["time"] = when
        if prior.get("access_denied") is True:
            out.update(access_denied=True, access_code="http_403")
        if not prior.get("ok"):
            code = prior.get("code")
            if isinstance(code, str) and re.fullmatch("[a-z0-9_]{1,60}", code):
                out["code"] = code
            out["status"] = "discovered_not_downloaded"
            return False
        digest = prior.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            raise Failure("invalid_receipt", "附件 SHA-256 记录无效。")
        slot = prior.get("slot", 0)
        if type(slot) is not int or not 0 <= slot < 20:
            raise Failure("invalid_receipt", "附件冲突序号无效。")
        target = self.path.parent / _name(out, self.key, digest, slot)
        try:
            data = read_file(target)
            if len(data) != prior.get("bytes") or sha(data) != digest:
                raise Failure("cache_mismatch", "已有附件与回执不符。")
            if out.get("md5") and pmc.checksum(data) != out["md5"]:
                raise Failure("cache_mismatch", "已有附件与仓储校验值不符。")
            fmt = validate(data, out["filename"], out["mime"], out["expected_bytes"])
        except (OSError, Failure):
            out.update(status="cache_invalid", code="cache_mismatch")
            return False
        if out["source"] == "pmc":
            pmcid, version = prior.get("pmcid"), prior.get("version")
            if (isinstance(pmcid, str) and re.fullmatch(r"PMC[1-9][0-9]{0,11}", pmcid)
                    and type(version) is int and 0 < version < 100_000_000
                    and out["pmcid"] in (None, pmcid) and out["version"] in (None, version)):
                out.update(pmcid=pmcid, version=version, url=pmc.media_url(pmcid, version, out["relative"]))
            if not out["doi"] and isinstance(prior.get("doi"), str):
                from discovery import normalize
                out["doi"] = normalize("doi:" + prior["doi"])
        out.update(ok=True, format=fmt, validation="passed", path=str(target), sha256=digest, slot=slot,
                   bytes=len(data), status="imported" if prior.get("status") == "imported" else "downloaded",
                   cached=True)
        return True

    def save(self):
        self.item["time"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        save_json(self.path, {"schema": "paperfetch-si/1", "key": self.key, **self.item},
                  replace=self.previous is not None)

    def accept(self, data, imported=False, md5=None):
        item = self.item
        item.update(bytes=len(data), sha256=sha(data), validation="failed")
        fmt = validate(data, item["filename"], item["mime"], item["expected_bytes"])
        digest = md5 or item.get("md5")
        if digest and pmc.checksum(data) != digest:
            raise Failure("checksum_mismatch", "附件与来源提供的校验值不一致。")
        item.update(format=fmt, validation="passed")
        for slot in range(20):
            target = self.path.parent / _name(item, self.key, item["sha256"], slot)
            if target.is_symlink():
                continue
            if not target.exists():
                write(target, data)
                break
            if target.is_file() and target.stat().st_size == len(data) and sha(read_file(target)) == item["sha256"]:
                break
        else:
            raise Failure("output_exists", "同名冲突过多，保留原件，请换目录。")
        item.update(ok=True, status="imported" if imported else "downloaded", path=str(target), slot=slot)
