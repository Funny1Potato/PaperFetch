"""Supplement-only jobs: discover locally, verify each source and resume by file."""
from pathlib import Path
import re
from urllib.parse import quote

import jobs
import net
import pmc
import supp_elsevier
import supp_pmc
import supp_repositories
import supp_wiley
from discovery import EPMC, normalize
from net import Failure
from supp_repositories import MAX_ITEMS, REPOSITORIES
from supp_store import Receipt, folder, local, read_file, read_json, save_json, sha, write
from supp_validate import SUPPORTED

MAX_MANIFEST = 8 * 1024 * 1024


def arguments(parser):
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--discover-supplements", action="store_true", help="联网查询公开仓储，保存清单，不下载文件；默认按 DOI 查 Zenodo 和 BioStudies")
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
    return any(getattr(opts, key, None) for key in ("supplements", "list_supplements", "discover_supplements", "import_supplement",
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


def _epmc_bundle(raw, cfg, result):
    # Key the receipt on the requested identifier alone. Neither an XML inventory
    # nor a saved DOI-to-PMC mapping is needed to locate and verify the ZIP.
    identifier = normalize(raw)
    if identifier.startswith("arXiv:"):
        raise Failure("wrong_id", "Europe PMC 资料包需要 DOI 或 PMCID。")
    pmcid = identifier if identifier.startswith("PMC") else None
    result.update(id=identifier, source="europepmc", inventory_incomplete=True, warnings=["bundle_only"],
                  message="仅按 Europe PMC ZIP 资料包处理，可能含插图，未逐项确认附件及其数量。")
    item = {"ref": "bundle", "kind": "bundle", "filename": "supplementaryFiles.zip",
            "mime": "application/zip", "url": None, "entry": None, "expected_bytes": None,
            "inventory_incomplete": True}
    catalog = {"source": "europepmc", "doi": None if pmcid else identifier, "pmcid": pmcid,
               "version": None, "items": [item]}
    return catalog, folder(Path(cfg["output"]), "europepmc", identifier)


def _epmc_target(item, record):
    pmcid, doi = record.get("pmcid"), record.get("doi")
    if doi is not None:
        supp_pmc.check_doi(doi)
    if (not isinstance(pmcid, str) or not re.fullmatch(r"PMC[1-9][0-9]{0,11}", pmcid)
            or item["pmcid"] not in (None, pmcid)
            or (item["doi"] and item["doi"].lower() != (doi or "").lower())):
        raise Failure("wrong_article", "Europe PMC 资料包编号与请求不符。")
    item.update(pmcid=pmcid, doi=doi, url=EPMC + pmcid + "/supplementaryFiles?includeInlineImage=false")


def _discover(raw, opts, cfg, fetch, publisher, result, cache_only):
    source = {"oa": "pmc"}.get(opts.source, opts.source)
    if source == "europepmc":
        return _epmc_bundle(raw, cfg, result)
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
    if source in REPOSITORIES:
        receipt.accept(supp_repositories.obtain(item))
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
    elif source == "europepmc":
        import europepmc
        # Always resolve the original input again on a cache miss, even after
        # a previous failed download. Never follow a URL or alias from disk.
        record = europepmc.resolve(item["pmcid"] or item["doi"])
        _epmc_target(item, record)
        if record.get("has_suppl") is False:
            raise Failure("no_supplements", "Europe PMC 元数据未标注独立附件，未请求资料包。")
        try:
            data = net.get(item["url"], accept="application/zip", supplement=True)
        except Failure as exc:
            if exc.code in ("network", "timeout", "truncated", "http_500", "http_502", "http_503", "http_504"):
                item["alternatives"] = [{"id": item["pmcid"], "source": source, "mode": "discover-supplements"}
                                        for source in ("pmcmedia", "biostudies")]
                raise Failure(exc.code, exc.hint + " 可用同一 PMCID 单独查 PMC 或 BioStudies 附件清单。") from None
            raise
        receipt.accept(data)
        return
    elif source == "elsevier":
        headers = _headers(cfg)
    elif not item["url"]:
        raise Failure("manual_required", "已发现附件，缺少受支持的官方直链。请从官方入口取得后导入。")
    data = net.get(item["url"], headers=headers, supplement=True)
    receipt.accept(data, md5=digest)


_FIG_DENIED = {"http_403", "browser_challenge"}
_FIG_IMPORT = "Figshare 未提供文件。若已从官网合法取得原件，请保留原文件名，用 --ref 和 --import-supplement 离线校验导入。"


def _process(catalog, directory, opts, cfg, cache_only, result, safe_call):
    listing = opts.list_supplements or opts.discover_supplements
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
        result.update(ok=listing, status="no_candidates", supplements=[],
                      attachment_successes=0, attachment_not_attempted=0)
        return
    receipts = [Receipt(directory, catalog, item) for item in items]
    bundle = catalog["source"] == "europepmc"
    if bundle and opts.list_supplements and not (receipts[0].path.exists() or receipts[0].path.is_symlink()):
        raise Failure("no_inventory", "本地没有该编号的 Europe PMC 资料包回执。")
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
        if cached and bundle:
            # Display metadata only, after full validation; never enter _obtain.
            error = safe_call(_epmc_target, item, receipt.previous)
            if error:
                item.update(error, status="receipt_error", cached=False, path=None)
            continue
        if cached and opts.import_supplement:
            duplicate = safe_call(_duplicate, opts.import_supplement, item["sha256"])
            if duplicate:
                item.update(duplicate, status="import_conflict")
        if cached or cache_only or listing:
            if item["source"] == "figshare" and not cached and item.get("code") in _FIG_DENIED:
                item["message"] = _FIG_IMPORT
            continue
        if not opts.import_supplement and item.get("access_denied") and item["source"] == "wiley":
            item.update(status="discovered_not_downloaded", code="http_403",
                        message="官方访问被拒，请从上述入口取得文件，再在本机导入。")
            continue
        item.pop("code", None)
        failure = safe_call(_obtain, receipt, cfg, opts.import_supplement, resolve)
        if failure:
            item.update(failure, status="discovered_not_downloaded")
            if item["source"] == "figshare" and failure["code"] in _FIG_DENIED:
                item["message"] += " " + _FIG_IMPORT
            if item["source"] == "wiley" and failure["code"] == "http_403":
                item.update(access_denied=True, access_code="http_403",
                            message="Wiley 拒绝访问（403），请从官方入口取得后本机导入。")
        saved = safe_call(receipt.save)
        if saved:
            item.update(ok=False, receipt_error=saved["code"])
        denied = item["source"] == "figshare" and item.get("code") in _FIG_DENIED
        if item.get("code") == "http_429" or denied or saved:
            result["code"] = item["code"] if denied or item.get("code") == "http_429" else "receipt_error"
            if denied:
                result["message"] = item["message"]
            pending = len(receipts) - idx - 1
            for other in receipts[idx + 1:]:
                other.item.update(status="not_attempted")
            break
    success = sum(r.item["ok"] for r in receipts)
    if listing:
        result.update(ok=not any(r.item["status"] == "receipt_error" for r in receipts), status="listed")
    else:
        ok = success == len(items)
        result.update(ok=ok, status="complete" if ok else "partial" if success else "discovered_not_downloaded",
                      cached=ok and all(r.item["cached"] for r in receipts))
    result.update(attachment_successes=success, attachment_not_attempted=pending)
    if bundle:
        result.update(bundle_successes=success, attachment_successes=0)
        if receipts[0].item.get("alternatives"):
            result.update(alternatives=receipts[0].item["alternatives"], message=receipts[0].item["message"])
        if success and not opts.list_supplements:
            result["status"] = "bundle_downloaded"


def _duplicate(original, digest):
    if sha(read_file(local(original))) != digest:
        raise Failure("import_conflict", "已有不同内容的合格附件，未覆盖。请核对版本或更换目录。")


def _repositories(raw, opts, cfg, cache_only, safe_call):
    identifier, sources = supp_repositories.identify(raw, opts.source)
    found, checks = [], []
    for source in sources:
        result = {"id": identifier, "source": source, "ok": False,
                  "article": {"status": "not_requested"}, "supplements": []}

        def process():
            online = not cache_only and (opts.discover_supplements or opts.supplements)
            try:
                catalog, directory = supp_repositories.inventory(identifier, source, cfg["output"], online)
            except Failure as exc:
                if source != "figshare" or not online or exc.code not in _FIG_DENIED:
                    raise
                # The live denial remains the result. Never turn a stale list into download instructions.
                def local_snapshot():
                    old, root = supp_repositories.inventory(identifier, source, cfg["output"], False)
                    snapshot = {"article": result["article"]}
                    _process(old, root, opts, cfg, True, snapshot, safe_call)
                    return {"inventory": old["inventory"], "warnings": old["warnings"],
                            "supplements": [i for i in snapshot["supplements"] if i.get("ok") and i.get("cached")]}

                snapshot = safe_call(local_snapshot)
                result["inventory_incomplete"] = True
                if "inventory" in snapshot:
                    result["local_snapshot"] = snapshot
                    raise Failure(exc.code, exc.hint + " 仅复核了旧清单中的本地文件，未确认当前版本。") from None
                raise
            result.update(inventory=catalog["inventory"], warnings=catalog["warnings"],
                        inventory_incomplete=bool(catalog["warnings"]))
            _process(catalog, directory, opts, cfg, cache_only, result, safe_call)

        failure = safe_call(process)
        if failure:
            result.update(failure, status="inventory_error")
        if len(sources) == 1:
            return result
        found.extend(result.pop("supplements"))
        checks.append(result)
        if result.get("code") == "http_429":
            break
    # Automatic discovery is read-only with respect to files. An unanswered
    # service must not be counted as an empty inventory.
    ok = all(c["ok"] for c in checks)
    combined = {"id": identifier, "source": "auto", "ok": ok, "article": {"status": "not_requested"},
                "status": ("listed" if found else "no_candidates") if ok else ("partial" if found else "inventory_error"),
                "repositories": checks, "repositories_not_attempted": sources[len(checks):],
                "inventory_incomplete": not ok or any(c.get("inventory_incomplete") for c in checks),
                "supplements": found, "attachment_successes": sum(i["ok"] for i in found),
                "attachment_not_attempted": 0}
    if checks[-1].get("code") == "http_429":
        combined["code"] = "http_429"
    return combined


def run(opts, cfg, rows, fetch, publisher, safe_call):
    repository = opts.discover_supplements or opts.source in REPOSITORIES
    if opts.source == "pmcmedia" and (opts.supplements or opts.import_supplement) and not opts.ref:
        raise Failure("selection_required", "先用 --discover-supplements 查看 PMC 候选，再用 --ref 明确选择一个附件。")
    if (not (opts.supplements or opts.list_supplements or opts.discover_supplements or opts.import_supplement)
            or opts.source not in ("auto", "oa", "elsevier", "pmc", "europepmc", "wiley", *REPOSITORIES)
            or (opts.discover_supplements and (opts.source not in ("auto", *REPOSITORIES) or opts.ref))
            or (repository and (opts.wiley_file or opts.pmc_file))
            or (opts.source == "europepmc" and opts.import_supplement)
            or opts.format != "auto" or opts.refresh or opts.reading_pdf or opts.name_style != "id"
            or (opts.resume and not opts.supplements)
            or (opts.wiley_url and not opts.wiley_file)
            or (opts.wiley_file and opts.source not in ("auto", "wiley"))
            or (opts.pmc_file and opts.source not in ("auto", "oa", "pmc"))
            or (opts.pmc_file and opts.wiley_file)
            or (len(rows) != 1 and (opts.wiley_file or opts.pmc_file or opts.import_supplement or opts.ref))):
        raise Failure("invalid_options", "请单独使用附件模式；单文件选项只适用于一篇，不支持正文格式、刷新或重排。")

    def worker(raw, cache_only):
        if repository:
            return _repositories(raw, opts, cfg, cache_only, safe_call)
        result = {"ok": False, "article": {"status": "not_requested"}, "supplements": []}

        def process():
            catalog, directory = _discover(raw, opts, cfg, fetch, publisher, result, cache_only)
            _process(catalog, directory, opts, cfg, cache_only, result, safe_call)

        failure = safe_call(process)
        if failure:
            result.update(failure, status="inventory_error")
        return result

    return jobs.run(rows, opts, cfg, worker, safe_call)
