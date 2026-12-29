"""Supplement-only jobs: discover locally, verify each source and resume by file."""
from pathlib import Path
from urllib.parse import quote

import jobs
import net
import pmc
import supp_elsevier
import supp_pmc
import supp_wiley
from discovery import normalize
from net import Failure
from supp_store import Receipt, folder, local, read_file, read_json, save_json, sha, write
from supp_validate import SUPPORTED

MAX_ITEMS = 200
MAX_MANIFEST = 8 * 1024 * 1024


def arguments(parser):
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--list-supplements", action="store_true", help="只读枚举本地 XML 或本地附件清单，不联网")
    modes.add_argument("--supplements", action="store_true", help="只获取独立附件；复核成功项后续传，不下载正文")
    modes.add_argument("--import-supplement", metavar="FILE", help="离线导入用户从官方渠道取得的已知附件")
    parser.add_argument("--ref", help="仅选一项：附件编号或完整文件名")
    parser.add_argument("--wiley-file", metavar="NAME", help="给定 Wiley DOI 时指定官网列出的附件文件名")
    parser.add_argument("--wiley-url", metavar="URL", help="与 --wiley-file 配合，指定同一 DOI 的 Wiley 入口或直链")
    parser.add_argument("--pmc-file", metavar="RELATIVE", help="无 JATS 时指定已知的 PMC 附件相对路径，仍核验版本和媒体清单")


def requested(opts):
    # An empty argument must never fall through to article download or select all files.
    for key in ("import_supplement", "ref", "wiley_file", "wiley_url", "pmc_file"):
        value = getattr(opts, key, None)
        if value is not None and not value.strip():
            raise Failure("invalid_options", "请提供非空附件参数。")
    return any(getattr(opts, key, None) for key in ("supplements", "list_supplements", "import_supplement",
                                                    "ref", "wiley_file", "wiley_url", "pmc_file"))


def summarize(path):
    from supp_summary import summarize as structure
    return {"ok": True, **structure(local(path))}


def _source_xml(path, source, identifier, publisher):
    raw = read_file(local(path))
    root = pmc.parse_xml(raw)
    tag = supp_pmc.tag(root)
    if tag == "full-text-retrieval-response":
        catalog = supp_elsevier.discover(root)
    elif source == "wiley" or tag in ("component", "document"):
        catalog = supp_wiley.discover(root)
    elif tag == "article" and root.find("./{*}front/{*}article-meta") is None:
        catalog = supp_wiley.discover(root)
    else:
        catalog = supp_pmc.discover(root)
        if (source == "auto" and not catalog["pmcid"] and catalog["doi"]
                and publisher(catalog["doi"]) == "wiley"):
            catalog = supp_wiley.discover(root)
    if source not in ("auto", catalog["source"]):
        raise Failure("wrong_source", "XML 与指定的附件来源不符。")
    if identifier and identifier.lower() not in {str(catalog[k]).lower() for k in ("doi", "pmcid")}:
        raise Failure("wrong_article", "缓存 XML 与请求的文章编号不符。")
    if catalog["source"] == "pmc":
        catalog.update(local_sha256=sha(raw), local_md5=pmc.checksum(raw), local_format="xml")
    return catalog


def _headers(cfg):
    if not cfg.get("elsevier"):
        raise Failure("not_configured", "Elsevier 对象下载需要本机 API Key 和相应授权。")
    fields = {"X-ELS-APIKey": cfg["elsevier"]}
    if cfg.get("insttoken"):
        fields["X-ELS-Insttoken"] = cfg["insttoken"]
    return fields


def _objects(doi, directory, cfg, online):
    path = directory / "objects.xml"
    if path.exists() or path.is_symlink():
        data = read_file(path, MAX_MANIFEST)
    elif online:
        url = supp_elsevier.OBJECT_API + quote(doi, safe="/") + "?view=META"
        data = net.get(url, headers=_headers(cfg), accept="text/xml", limit=MAX_MANIFEST)
    else:
        raise Failure("no_inventory", "本地没有该 DOI 的 XML 或对象清单。仅下载附件可请求官方对象清单。")
    catalog = supp_elsevier.discover_objects(pmc.parse_xml(data), doi)
    if online and not path.exists():
        write(path, data)
    return catalog


def _wiley(doi, directory, opts, writable):
    # Reparse handoffs as untrusted input every time, including before a retry.
    path = directory / "wiley.paperfetch.json"
    existing = path.exists() or path.is_symlink()
    rows = {}
    if existing:
        saved = read_json(path)
        if (saved.get("schema") != "paperfetch-wiley/1" or saved.get("doi") != doi.lower()
                or not isinstance(saved.get("entries"), list) or len(saved["entries"]) > MAX_ITEMS):
            raise Failure("invalid_receipt", "Wiley 附件清单无效，未覆盖。")
        for row in saved["entries"]:
            if not isinstance(row, dict):
                raise Failure("invalid_receipt", "无效的 Wiley 附件记录。")
            item = supp_wiley.from_entry(doi, row.get("filename"), row.get("link"), row.get("ref"))["items"][0]
            rows[item["filename"]] = item
    if opts.wiley_file:
        name = opts.wiley_file
        prior = rows.get(name, {})
        ref = prior.get("ref", f"supp-{len(rows) + 1}")
        catalog = supp_wiley.from_entry(doi, name, opts.wiley_url or prior.get("url") or prior.get("entry"), ref)
        rows[name] = catalog["items"][0]
        if len(rows) > MAX_ITEMS:
            raise Failure("attachment_limit", "Wiley 附件清单超过上限。")
        if writable:
            entries = [{"filename": it["filename"], "link": it["url"] or it["entry"], "ref": it["ref"]}
                       for it in rows.values()]
            save_json(path, {"schema": "paperfetch-wiley/1", "doi": doi.lower(), "entries": entries},
                      replace=existing)
        return catalog
    if not rows:
        raise Failure("needs_wiley_entry", "Wiley 正文 API 不列出附件，请提供授权 XML 或官网文件名及可选官方链接。")
    return {"source": "wiley", "doi": doi, "pmcid": None, "version": None,
            "items": list(rows.values()), "warnings": []}


def _manual_pmc(job, name):
    if not name:
        raise Failure("no_inventory", "需要本地 JATS 或用 --pmc-file 指定已确认的附件路径，不能把全部媒体当作附件。")
    relative = supp_pmc.relative_path(name)
    identifier = job.id
    pmcid = identifier if identifier.startswith("PMC") else None
    cat = {"source": "pmc", "doi": None if pmcid else identifier, "pmcid": pmcid, "version": None,
           "items": [{"ref": "supp-1", "filename": relative.split("/")[-1], "relative": relative,
                      "mime": None, "url": None, "entry": None, "expected_bytes": None}],
           "warnings": ["user_selected_media"]}
    path = job._path("pmc", "pdf")
    if path.exists():
        data = read_file(path)
        cat.update(local_sha256=sha(data), local_md5=pmc.checksum(data), local_format="pdf")
    return cat


def _discover(raw, opts, cfg, fetch, publisher, result, cache_only):
    source = {"oa": "pmc"}.get(opts.source, opts.source)
    writable = not opts.list_supplements and not cache_only
    directory = None
    try:
        identifier = normalize(raw)
    except Failure:
        if not raw.lower().endswith((".xml", ".nxml")) or "://" in raw:
            raise
        identifier = None
    if identifier is None:
        if opts.wiley_file or opts.pmc_file:
            raise Failure("invalid_options", "显式文件名用于论文编号，不能覆盖 XML 清单。")
        xml = local(raw)
        dest = Path(cfg["output"]) if opts.output_dir else xml.parent
        result["article"] = {"status": "xml_input", "path": str(xml)}
        catalog = _source_xml(xml, source, None, publisher)
    else:
        if identifier.startswith("arXiv:"):
            raise Failure("wrong_id", "独立附件需要 DOI、PMCID 或本地 XML。")
        job = fetch(raw, cfg, "auto", "pdf")
        dest = job.dest
        result["id"] = identifier
        # Never call Fetch.run(): a cached article is informative, not job success.
        pdf = job._cached()
        if pdf:
            result["article"] = {"status": "cached_pdf", "path": pdf["path"], "source": pdf["source"]}
        if opts.wiley_file:
            source = "wiley"
        elif opts.pmc_file:
            source = "pmc"
        preferred = publisher(identifier) or "pmc"
        order = list(dict.fromkeys([preferred, "pmc", "elsevier", "wiley"])) if source == "auto" else [source]
        paths = [(s, job._path(s, "xml")) for s in order if job._path(s, "xml").is_file()]
        if paths and not opts.wiley_file:
            selected, xml = paths[0]
            result["article"]["inventory_xml"] = str(xml)
            if not pdf:
                result["article"]["status"] = "xml_input"
            catalog = _source_xml(xml, selected, identifier, publisher)
            if len(paths) > 1:
                catalog["warnings"].append("other_cached_sources")
            if opts.pmc_file:
                relative = supp_pmc.relative_path(opts.pmc_file)
                catalog["items"] = [i for i in catalog["items"] if i["relative"] == relative]
                if not catalog["items"]:
                    raise Failure("missing_media", "路径未在该版本 XML 的附件中列出。")
        else:
            if source == "auto":
                source = preferred
            result["source"] = source
            if source != "pmc" and not identifier.startswith("10."):
                raise Failure("wrong_id", "此来源需要 DOI。")
            directory = folder(dest, source, identifier)
            if source == "elsevier":
                catalog = _objects(identifier, directory, cfg, writable and opts.supplements)
            elif source == "wiley":
                result["entry"] = "https://onlinelibrary.wiley.com/doi/" + quote(identifier)
                catalog = _wiley(identifier, directory, opts, writable)
            else:
                catalog = _manual_pmc(job, opts.pmc_file)
    ident = catalog["doi"] or catalog["pmcid"]
    directory = directory or folder(dest, catalog["source"], ident)
    if (catalog["source"] == "elsevier" and "unconfirmed_filename" in catalog["warnings"]
            and any(i["ref"] == i["filename"] and opts.ref in (None, i["ref"]) for i in catalog["items"])):
        # A component locator may be the only hint in the article. Supplement
        # it from the object inventory, never from another full-text request.
        cached = (directory / "objects.xml").is_file()
        if cached or (opts.supplements and writable):
            try:
                extra = _objects(ident, directory, cfg, writable and opts.supplements)
            except Failure as err:
                if err.code == "http_429":
                    raise
                # Do not lose known attachments just because other metadata is unavailable.
                catalog["warnings"].append(err.code)
                extra = {"items": []}
            by_ref = {x["ref"]: x for x in extra["items"]}
            for item in catalog["items"]:
                other = by_ref.get(item["ref"])
                if not other or item["filename"] != item["ref"]:
                    continue
                if any(item[k] and other[k] and item[k] != other[k] for k in ("mime", "expected_bytes")):
                    catalog["warnings"].append("conflicting_attachment")
                    continue
                item.update({k: other[k] for k in ("filename", "mime", "expected_bytes") if other[k]})
            if all(i["filename"] != i["ref"] for i in catalog["items"]):
                catalog["warnings"].remove("unconfirmed_filename")
    result.update(id=ident, source=catalog["source"], warnings=catalog["warnings"])
    if set(catalog["warnings"]) - {"no_pmcid", "other_cached_sources", "user_selected_media"}:
        result["inventory_incomplete"] = True
    return catalog, directory


def _obtain(receipt, cfg, imported, resolve):
    item = receipt.item
    source = item["source"]
    if Path(item["filename"]).suffix.lower()[1:] not in SUPPORTED:
        raise Failure("unsupported_format", "未确认或暂不支持的附件格式，不下载。")
    if (item["expected_bytes"] or 0) > net.MAX_FILE:
        raise Failure("too_large", "附件超出大小上限。")
    if imported:
        original = local(imported)
        if original.name != item["filename"]:
            raise Failure("filename_mismatch", "请核对官方附件的原始文件名后导入。")
        receipt.accept(read_file(original), imported=True)
        return
    headers = None
    digest = None
    if source == "pmc":
        metadata = resolve()
        if metadata.get("code"):
            raise Failure(metadata["code"], metadata["message"])
        pmcid, version, doi, paths = metadata["verified"]
        item.update(pmcid=pmcid, version=version, doi=doi)
        name = item["relative"]
        if name not in paths or name in {f"{pmcid}.{version}.{suffix}" for suffix in ("pdf", "txt", "xml", "json")}:
            raise Failure("missing_media", "该路径不在已核验版本的独立媒体清单中。")
        item["url"] = pmc.media_url(pmcid, version, name)
        digest = paths[name]
    elif source == "elsevier":
        headers = _headers(cfg)
    elif not item["url"]:
        raise Failure("manual_required", "已发现附件，缺少受支持的官方直链。请从官方入口取得后导入。")
    data = net.get(item["url"], headers=headers, supplement=True)
    receipt.accept(data, md5=digest)


def _process(catalog, directory, opts, cfg, cache_only, result, safe_call):
    items = catalog["items"]
    if len(items) > MAX_ITEMS:
        raise Failure("attachment_limit", "单篇附件超过 200 项，未自动截断或下载。")
    if catalog.get("entry"):
        result["entry"] = catalog["entry"]
    if opts.ref:
        items = [i for i in items if opts.ref in (i["ref"], i["filename"])]
        if len(items) != 1:
            raise Failure("ambiguous_attachment", "请从清单选择一个唯一编号或文件名。")
    if opts.import_supplement:
        items = [i for i in items if i["filename"] == Path(opts.import_supplement).name]
        if len(items) != 1:
            raise Failure("filename_mismatch", "原件名称需要与一项附件匹配，重名时加 --ref。")
    if not items:
        result.update(ok=bool(opts.list_supplements), status="no_candidates", supplements=[],
                      attachment_successes=0, attachment_not_attempted=0)
        return
    receipts = [Receipt(directory, catalog, item) for item in items]
    result["supplements"] = [r.item for r in receipts]
    metadata = None

    def resolve():
        nonlocal metadata
        if metadata is None:
            metadata = safe_call(pmc.media, catalog, catalog.get("local_md5"), catalog.get("local_format"))
        return metadata if isinstance(metadata, dict) else {"verified": metadata}

    pending = 0
    for idx, receipt in enumerate(receipts):
        item = receipt.item
        item["article_status"] = result["article"]["status"]
        cached = safe_call(receipt.restore)
        if isinstance(cached, dict):
            item.update(cached, status="receipt_error")
            continue
        if cached and opts.import_supplement:
            duplicate = safe_call(_duplicate, opts.import_supplement, item["sha256"])
            if duplicate:
                item.update(duplicate, status="import_conflict")
        if cached or cache_only or opts.list_supplements:
            continue
        if not opts.import_supplement and item.get("access_denied") and item["source"] == "wiley":
            item.update(status="discovered_not_downloaded", code="http_403",
                        message="官方访问被拒，请从上述入口取得文件，再在本机导入。")
            continue
        item.pop("code", None)
        failure = safe_call(_obtain, receipt, cfg, opts.import_supplement, resolve)
        if failure:
            item.update(failure, status="discovered_not_downloaded")
            if item["source"] == "wiley" and failure["code"] == "http_403":
                item.update(access_denied=True, access_code="http_403",
                            message="Wiley 拒绝访问（403），请从官方入口取得后本机导入。")
        saved = safe_call(receipt.save)
        if saved:
            item.update(ok=False, receipt_error=saved["code"])
        if item.get("code") == "http_429" or saved:
            result["code"] = "http_429" if item.get("code") == "http_429" else "receipt_error"
            pending = len(receipts) - idx - 1
            for other in receipts[idx + 1:]:
                other.item.update(status="not_attempted")
            break
    success = sum(r.item["ok"] for r in receipts)
    if opts.list_supplements:
        result.update(ok=not any(r.item["status"] == "receipt_error" for r in receipts), status="listed")
    else:
        ok = success == len(items)
        result.update(ok=ok, status="complete" if ok else "partial" if success else "discovered_not_downloaded",
                      cached=ok and all(r.item["cached"] for r in receipts))
    result.update(attachment_successes=success, attachment_not_attempted=pending)


def _duplicate(original, digest):
    if sha(read_file(local(original))) != digest:
        raise Failure("import_conflict", "已有不同内容的合格附件，未覆盖。请核对版本或更换目录。")


def run(opts, cfg, rows, fetch, publisher, safe_call):
    if (not (opts.supplements or opts.list_supplements or opts.import_supplement)
            or opts.source not in ("auto", "oa", "elsevier", "pmc", "wiley")
            or opts.format != "auto" or opts.refresh or opts.reading_pdf or opts.name_style != "id"
            or (opts.resume and not opts.supplements)
            or (opts.wiley_url and not opts.wiley_file)
            or (opts.wiley_file and opts.source not in ("auto", "wiley"))
            or (opts.pmc_file and opts.source not in ("auto", "oa", "pmc"))
            or (opts.pmc_file and opts.wiley_file)
            or (len(rows) != 1 and (opts.wiley_file or opts.pmc_file or opts.import_supplement or opts.ref))):
        raise Failure("invalid_options", "请单独使用附件模式；单文件选项只适用于一篇，不支持正文格式、刷新或重排。")

    def worker(raw, cache_only):
        result = {"ok": False, "article": {"status": "not_requested"}, "supplements": []}

        def process():
            catalog, directory = _discover(raw, opts, cfg, fetch, publisher, result, cache_only)
            _process(catalog, directory, opts, cfg, cache_only, result, safe_call)

        failure = safe_call(process)
        if failure:
            result.update(failure, status="inventory_error")
        return result

    return jobs.run(rows, opts, cfg, worker, safe_call)
