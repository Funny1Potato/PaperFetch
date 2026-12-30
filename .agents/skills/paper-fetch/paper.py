"""PaperFetch — public repositories and licensed full-text APIs; returns receipts, not article text."""
import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote, urlencode

import aggregators
import editions
import europepmc
import jobs
import net
import pmc
import publishers
import supplements
import vault
from discovery import EPMC, normalize, search
from net import VERSION, Failure

# Parse old source names for offline cache/import and actionable JSON errors.
_KNOWN = ("auto", "oa", "elsevier", "wiley", "pmc", "arxiv", "plos", "unpaywall", "openalex",
          *publishers.SOURCES, *aggregators.SOURCES, "europepmc", *editions.PROVIDERS, *supplements.REPOSITORIES)
SOURCES = tuple(src for src in _KNOWN if src not in net.PAUSED)
XML_ONLY = ("europepmc", *editions.PROVIDERS)
FORMATS = ("auto", "pdf", "xml")
RIGHTS = "机构授权内容仅限许可用途。不得默认传给外部模型或转发；按协议管理保存期限。"


def _require_elsevier_multipage(data):
    # The API can return HTTP 200, a valid PDF and the correct DOI for page 1 alone.
    # A preview can contain unreachable page objects. Only trust an unambiguous
    # flat tree or a consistent linearized header; otherwise walk the active tree.
    first = data[:2048].split(b"endobj", 1)[0]
    linear = re.search(rb"/N\s+([0-9]{1,8})\b", first) if b"/Linearized" in first else None
    declared = re.search(rb"/L\s+([0-9]{1,12})\b", first) if linear else None
    count = int(linear[1]) if linear and declared and int(declared[1]) == len(data) else None
    if count is None and b"/ObjStm" not in data and data.count(b"%%EOF") == 1:
        visible = len(re.findall(rb"/Type\s*/Page\b", data))
        counts = re.findall(rb"/Count\s+([0-9]{1,8})\b", data)
        if (visible and len(re.findall(rb"/Type\s*/Pages\b", data)) == 1
                and len(counts) == 1 and int(counts[0]) == visible):
            count = visible
    if count is None:
        try:
            from io import BytesIO
            import logging
            import warnings
            from pypdf import PdfReader
            logger = logging.getLogger("pypdf")
            quiet = logging.NullHandler()
            previous = logger.propagate
            logger.addHandler(quiet)
            logger.propagate = False
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    count = len(PdfReader(BytesIO(data), strict=True).pages)
            finally:
                logger.removeHandler(quiet)
                logger.propagate = previous
        except Exception:
            raise Failure("unverified_pdf", "无法确认 Elsevier PDF 页数，未作为全文保存。") from None
    if count < 2:
        raise Failure("single_page_pdf", "Elsevier 仅返回单页，可能是首页预览，不作为完整论文保存。")


def check_file(data, fmt, identifier=None, source=None, *, record=None):
    if fmt == "pdf":
        if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-4096:] or len(data) < 1024:
            raise Failure("invalid_pdf", "响应不是完整的 PDF，可能是登录页、错误页或截断文件。")
        if source == "elsevier":
            _require_elsevier_multipage(data)
        return
    root = pmc.parse_xml(data)
    if source == "europepmc":
        return europepmc.validate(root, identifier, record)

    def tag(node):
        return node.tag.rsplit("}", 1)[-1].lower()

    if tag(root) not in {"full-text-retrieval-response", "article", "book-part", "doc"}:
        raise Failure("invalid_xml", "不是支持的全文 XML。")
    if identifier and identifier.startswith("10."):
        ids = root.findall("./{*}coredata/{*}doi")
        ids += root.findall("./{*}front/{*}article-meta/{*}article-id[@pub-id-type='doi']")
        if any(x.text and x.text.strip().lower() != identifier.lower() for x in ids):
            raise Failure("wrong_article", "全文与请求的 DOI 不一致。")
    stack = [root]
    while stack:
        node = stack.pop()
        if tag(node) in {"coredata", "abstract", "references", "ref-list", "bibliography", "back"}:
            continue
        if tag(node) in {"body", "rawtext", "sections", "bodytext"} and len("".join(node.itertext()).strip()) >= 120:
            return
        stack.extend(node)
    raise Failure("metadata_only", "XML 中未检测到正文；摘要和元数据不算全文。")


def publisher(identifier):
    prefix = identifier.split("/", 1)[0]
    if prefix in {"10.1016", "10.1053", "10.1067", "10.1006", "10.1157"}:
        return "elsevier"
    if prefix in {"10.1002", "10.1111", "10.1155", "10.1046", "10.1113"}:
        return "wiley"
    return None


def routes(identifier, source):
    if source not in ("oa", "auto"):
        return [source]
    if identifier.startswith("arXiv:"):
        return ["arxiv"]
    if identifier.startswith("PMC"):
        return ["pmc", "europepmc"]
    # Try a verified publisher PDF before a slower DOI-to-PMC lookup.
    direct = publishers.source_for(identifier)
    selected = [direct, "pmc"] if direct else ["pmc"]
    if identifier.lower().startswith("10.1371/journal."):
        selected.append("plos")
    selected.extend(["unpaywall", "openalex", "semanticscholar", "core", "europepmc"])
    pub = publisher(identifier)
    if source == "auto" and pub:
        selected.append(pub)
    return selected


def _repository(identifier, email):
    data = net.metadata("https://api.unpaywall.org/v2/" + quote(identifier, safe="/") + "?" + urlencode({"email": email}))
    if str(data.get("doi")).lower() != identifier.lower() or not data.get("is_oa"):
        raise Failure("no_oa", "Unpaywall 未返回匹配的开放版本。")
    records = [data.get("best_oa_location")] + (data.get("oa_locations") or [])
    urls = {}
    for item in records:
        if item and net.archive_link(item.get("url_for_pdf")):
            urls[item["url_for_pdf"]] = item.get("license")
    if not urls:
        raise Failure("no_archive_pdf", "没有受支持的开放仓储 PDF；不会自动抓取出版商网页。")
    return list(urls.items())[:3]


def _openalex(identifier, key):
    params = urlencode({"api_key": key})
    obj = net.metadata("https://api.openalex.org/works/https://doi.org/" + quote(identifier, safe="/") + "?" + params)
    work = str(obj["id"]).split("/")[-1]
    if not re.fullmatch(r"W\d+", work) or str(obj.get("doi")).lower() != "https://doi.org/" + identifier.lower():
        raise Failure("wrong_article", "OpenAlex DOI 不匹配。")
    if obj.get("is_retracted"):
        raise Failure("retracted", "OpenAlex 标记为撤稿，停止自动下载。")
    if not obj.get("open_access", {}).get("is_oa") or not (obj.get("has_content") or {}).get("pdf"):
        raise Failure("no_oa_pdf", "OpenAlex 未提供开放 PDF 缓存。")
    return "https://content.openalex.org/works/" + work + ".pdf?" + params, (obj.get("best_oa_location") or {}).get("license")


class Fetch:
    def __init__(self, identifier, settings, source="auto", fmt="auto", refresh=False, *, reading_pdf=False):
        if source in supplements.REPOSITORIES:
            raise Failure("invalid_options", "数据仓储仅提供附件，请加 --discover-supplements 或 --supplements。")
        self.id = normalize(identifier)
        self.reading_pdf = reading_pdf
        self.cfg = settings
        self.dest = Path(settings["output"])
        self.source = source
        self.sources = routes(self.id, source)
        self.formats = ["pdf", "xml"] if fmt == "auto" else [fmt]
        self.refresh = refresh
        self.attempts = []
        self.pmc = None
        self.epmc = None
        self.excluded = set()
        label = re.sub(r"[^0-9a-z._-]+", "_", self.id.lower())[:90]
        self.stem = label + "_" + hashlib.sha256(self.id.lower().encode()).hexdigest()[:10]

    def _path(self, src, fmt):
        return self.dest / f"{self.stem}_{src}.{fmt}"

    def _receipt(self, src, fmt, path, data, cached, license_code=None, info=None):
        result = {"ok": True, "id": self.id, "source": src, "format": fmt, "cached": cached,
                  "path": str(path), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                  "attempts": self.attempts}
        if src in ("wiley", "elsevier"):
            result["rights"] = RIGHTS
        if src in aggregators.SOURCES:
            # Neither DOI equality nor PDF syntax establishes an edition.
            result["edition"] = "unverified"
        if license_code:
            result["license"] = str(license_code)[:90]
        if info:
            result.update(info, receipt=str(path) + ".paperfetch.json")
        return result

    def _download(self, src, fmt):
        if src == "arxiv":
            if not self.id.startswith("arXiv:"):
                raise Failure("wrong_id", "arXiv 需要 arXiv 编号。")
            return net.get("https://arxiv.org/pdf/" + self.id[6:]), None
        if src == "pmc":
            if self.pmc is None:
                self.pmc = pmc.article(self.id)
            base, rec = self.pmc
            if not rec.get(fmt + "_url"):
                raise Failure("no_format", "PMC 该版本未提供此格式。")
            return net.get(base + "." + fmt), rec.get("license_code")
        if src == "europepmc":
            self.epmc = europepmc.resolve(self.id)
            return net.get(EPMC + self.epmc["pmcid"] + "/fullTextXML", accept="application/xml"), None
        if not self.id.startswith("10."):
            raise Failure("wrong_id", "此来源需要 DOI。")
        if src in aggregators.SOURCES:
            return aggregators.pdf(self.id, src, self.cfg.get(src), check_file)
        if src in publishers.SOURCES:
            return publishers.pdf(src, self.id)
        doi = quote(self.id, safe="/")
        if src == "plos":
            match = re.fullmatch(r"10\.1371/journal\.([a-z]+)\.\d+", self.id.lower())
            journals = {"pone": "plosone", "pmed": "plosmedicine", "pbio": "plosbiology",
                        "ppat": "plospathogens", "pcbi": "ploscompbiol", "pgen": "plosgenetics",
                        "pntd": "plosntds", "pwat": "water", "pgph": "globalpublichealth"}
            if not match or match[1] not in journals:
                raise Failure("not_plos", "该 DOI 不在支持的 PLOS 期刊中。")
            url = "https://journals.plos.org/" + journals[match[1]] + "/article/file?id=" + doi + "&type=printable"
            return net.get(url), None
        if not self.cfg.get(src):
            raise Failure("not_configured", "未配置该来源，请在本机设置窗口填写。")
        if src == "unpaywall":
            last = None
            for url, license_code in _repository(self.id, self.cfg[src]):
                try:
                    data = net.get(url)
                    check_file(data, "pdf")
                    return data, license_code
                except Failure as err:
                    if err.code == "http_429":
                        raise
                    last = err
            raise last
        if src == "openalex":
            url, license_code = _openalex(self.id, self.cfg[src])
            return net.get(url), license_code
        if src == "wiley":
            url = "https://api.wiley.com/onlinelibrary/tdm/v1/articles/" + quote(self.id, safe="")
            return net.get(url, headers={"Wiley-TDM-Client-Token": self.cfg[src]}, accept="application/pdf"), None
        if src == "elsevier":
            headers = {"X-ELS-APIKey": self.cfg[src]}
            if self.cfg.get("insttoken"):
                headers["X-ELS-Insttoken"] = self.cfg["insttoken"]
            url = "https://api.elsevier.com/content/article/doi/" + doi + "?view=FULL"
            return net.get(url, headers=headers, accept="application/pdf" if fmt == "pdf" else "text/xml"), None
        raise Failure("unknown_source", "未知文献源。")

    def _available(self, fmt):
        if fmt == "pdf":
            return [s for s in self.sources if s not in XML_ONLY]
        # JATS is a valid download, but not a usable input for our reading edition.
        allowed = ("elsevier",) if self.reading_pdf else ("pmc", "elsevier", *XML_ONLY)
        return [s for s in self.sources if s in allowed]

    def _cached(self):
        for fmt in self.formats:
            for src in self._available(fmt):
                path = self._path(src, fmt)
                try:
                    if path.is_file() and not path.is_symlink() and path.stat().st_size <= net.MAX_FILE:
                        data = path.read_bytes()
                        if src in editions.PROVIDERS:
                            info = editions.receipt(path, data, self.id, src)
                            return self._receipt(src, fmt, path, data, True, info=info)
                        check_file(data, fmt, self.id, src)
                        return self._receipt(src, fmt, path, data, True)
                except Failure:
                    continue  # Do not return a damaged local copy.
        return None

    def run(self):
        if not self.refresh and (prior := self._cached()):
            return prior
        for fmt in self.formats:
            for src in self._available(fmt):
                if src in self.excluded:
                    continue
                # Unkeyed Semantic Scholar shares a heavily throttled public pool.
                # Do not let it stop an automatic batch before licensed routes.
                if self.source in ("auto", "oa") and src in aggregators.SOURCES and not self.cfg.get(src):
                    continue
                info = license_code = None
                try:
                    net.require_online(src)
                    if src in editions.PROVIDERS:
                        data, fields = editions.PROVIDERS[src].download(self.id, src, fmt)
                        info = editions.verify(data, self.id, src, fmt, fields)
                    else:
                        data, license_code = self._download(src, fmt)
                        check_file(data, fmt, self.id, src, record=self.epmc)
                except Failure as err:
                    self.attempts.append({"source": src, "format": fmt, "code": err.code, "message": err.hint})
                    if err.code in ("retracted", "http_429") or src in net.PAUSED:
                        return {"ok": False, "id": self.id, "code": err.code, "message": err.hint,
                                "attempts": self.attempts}
                    if (src == "pmc" and self.pmc is None) or err.code in ("not_configured", "busy", "tls"):
                        self.excluded.add(src)
                    if src == "pmc" and err.code == "no_pmcid":
                        self.excluded.add("europepmc")  # Same DOI lookup already missed.
                    continue
                except (ValueError, AttributeError, TypeError, KeyError, IndexError):
                    self.attempts.append({"source": src, "format": fmt, "code": "invalid_response", "message": "来源数据结构异常。"})
                    continue
                self.dest.mkdir(parents=True, exist_ok=True)
                path = self._path(src, fmt)
                temp = None
                try:
                    with tempfile.NamedTemporaryFile(dir=self.dest, suffix=".part", delete=False) as f:
                        temp = Path(f.name)
                        f.write(data)
                        f.flush()
                        os.fsync(f.fileno())
                    if info:
                        editions.receipt(path, data, self.id, src, info)
                    os.replace(temp, path)
                finally:
                    if temp:
                        temp.unlink(missing_ok=True)
                return self._receipt(src, fmt, path, data, False, license_code, info)
        if not self.attempts:
            return {"ok": False, "id": self.id, "code": "unsupported_format", "attempts": [],
                    "message": "所选来源不支持该格式。作者稿、EFetch、预印本专用渠道及 Europe PMC 仅 XML；仅 Elsevier 可转排。"}
        return {"ok": False, "id": self.id, "code": "unavailable", "attempts": self.attempts}


def safe_call(fn, *args, **kwargs):
    # Neither network exception text, full URLs nor response bodies belong in Agent logs.
    try:
        return fn(*args, **kwargs)
    except Failure as err:
        result = {"ok": False, "code": err.code, "message": err.hint}
        if err.diagnostic is not None:
            result["diagnostic"] = err.diagnostic
        return result
    except vault.SettingsError as err:
        return {"ok": False, "code": "settings_error", "message": str(err)}
    except OSError:
        return {"ok": False, "code": "local_io", "message": "无法读写本地文件，请检查下载目录权限和文件占用。"}
    except Exception:
        return {"ok": False, "code": "unexpected", "message": "响应结构或运行环境异常，未确认成功。"}


def reading_copy(path, cfg, output_dir=None, offline=False, overwrite=False, *, reuse=False):
    try:
        from reading import convert
    except ImportError:
        raise Failure("missing_dependencies", "转换需 lxml、Pillow 和 pypdf。请用 DSH 内置 Python 或配置阅读版依赖。") from None
    return {**convert(path, cfg, output_dir, offline, overwrite, reuse=reuse), "rights": RIGHTS}


def import_preprint(opts):
    """Verify an existing JATS file without a publisher request or a vault read."""
    xml = supplements.local(opts.xml)
    if xml.suffix.lower() not in (".xml", ".nxml"):
        raise Failure("invalid_file", "请选择本机 JATS XML 或 NXML 文件。")
    dest = supplements.local(opts.output_dir) if opts.output_dir else xml.parent
    job = Fetch(opts.doi, {"output": str(dest)}, opts.source, "xml")
    data = supplements.read_file(xml)
    info = editions.verify(data, job.id, opts.source, "xml", {"acquisition": "local_import"})
    target = job._path(opts.source, "xml")
    sidecar = target.with_suffix(".xml.paperfetch.json")
    if prior := job._cached():
        if prior["sha256"] == hashlib.sha256(data).hexdigest():
            return prior
    if target.exists() or target.is_symlink() or sidecar.exists() or sidecar.is_symlink():
        raise Failure("output_exists", "已有预印本或回执，未覆盖。请另选输出目录。")
    supplements.write(target, data)
    editions.receipt(target, data, job.id, opts.source, info, create_only=True)
    return job._receipt(opts.source, "xml", target, data, False, info=info)


def cli(opts):
    if opts.command == "import-preprint":
        return import_preprint(opts)
    if opts.command == "summarize-supplement":
        return supplements.summarize(opts.path)
    if opts.command == "search":
        return search(opts.query, opts.limit, opts.db)
    if opts.command == "doctor":
        import doctor
        return {"version": VERSION, "disabled_online_sources": sorted(net.PAUSED), **doctor.run()}
    si = opts.command == "download" and supplements.requested(opts)
    if si and opts.input_file:
        opts.input_file = str(supplements.local(opts.input_file))
    local_only = si and (opts.list_supplements or opts.import_supplement)
    if local_only and (opts.output_dir or (opts.ids and all(
            x.lower().endswith((".xml", ".nxml")) and not x.lower().startswith(("10.", "doi:", "https:", "http:"))
            for x in opts.ids))):
        cfg = {"output": str(vault.DEFAULT_OUTPUT)}
    else:
        cfg = {} if opts.command == "convert" and opts.offline else vault.load()
    if opts.command == "status":
        return {"ok": True, **vault.status(cfg)}
    reading_pdf = getattr(opts, "reading_pdf", False)
    if reading_pdf and opts.format != "auto":
        raise Failure("invalid_options", "--reading-pdf 只与 --format auto 搭配；只要原 PDF 请去掉 --reading-pdf。")
    if opts.command == "download" and getattr(opts, "output_dir", None):
        dest = Path(opts.output_dir).expanduser()
        if dest.drive.startswith("\\"):
            raise Failure("invalid_output", "请选择本机目录。")
        dest = dest.resolve()
        if dest.drive.startswith("\\") or (dest.exists() and not dest.is_dir()):
            raise Failure("invalid_output", "请选择本机目录。")
        cfg = dict(cfg, output=str(dest))
    rows = jobs.inputs(opts)
    if si:
        return supplements.run(opts, cfg, rows, Fetch, publisher, safe_call)

    def fetch_one(raw, cache_only):
        if opts.command == "convert":
            return reading_copy(raw, cfg, opts.output_dir, opts.offline, opts.overwrite)
        job = Fetch(raw, cfg, opts.source, opts.format, opts.refresh, reading_pdf=reading_pdf)
        rec = job._cached() if cache_only else job.run()
        if not rec or not (reading_pdf and rec["ok"] and rec["format"] == "xml"):
            return rec
        if rec["source"] != "elsevier":
            raise Failure("not_elsevier_article", "该来源的 XML 不支持随文转换。")
        xml = Path(rec["path"])
        target = xml.with_name(xml.stem + " [阅读版].pdf")
        if cache_only and not target.is_file():
            return None
        if cache_only:
            converted = safe_call(reading_copy, rec["path"], {}, offline=True, reuse=True)
        else:
            converted = safe_call(reading_copy, rec["path"], cfg, reuse=True)
        if converted.get("code") == "output_exists":
            converted["existing_path"] = str(target if target.exists() else target.with_suffix(".pdf.paperfetch.json"))
        return {"id": rec["id"], "download": rec, "attempts": rec["attempts"], **converted}

    return jobs.run(rows, opts, cfg, fetch_one, safe_call)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="PaperFetch | 检索并下载开放或获授权的文献全文")
    parser.add_argument("--version", action="version", version=f"PaperFetch {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="离线检查 Python、Tk、浏览器、转排依赖和配置状态")
    sub.add_parser("status", help="显示来源配置状态，不显示密钥")
    s = sub.add_parser("search", help="按标题或关键词检索")
    s.add_argument("query")
    s.add_argument("--db", choices=("crossref", "europepmc"), default="crossref")
    s.add_argument("--limit", type=int, default=5)
    d = sub.add_parser("download", help="逐篇下载到已设置的本地目录")
    d.add_argument("ids", nargs="*")
    d.add_argument("--input-file", metavar="LIST", help="UTF-8 TXT 或 CSV 文件，不与位置参数混用")
    d.add_argument("--output-dir", help="仅本次使用的本地目录，不改变已保存的设置")
    d.add_argument("--name-style", choices=("id", "citation"), default="id",
                   help="citation：另存 CSV 中年份、作者、期刊和标题组成的副本")
    d.add_argument("--resume", action="store_true", help="保存清单进度；重复命令复用完成项，每次最多尝试 20 条")
    d.add_argument("--progress", action="store_true", help="向 stderr 输出逐条 JSON 进度")
    d.add_argument("--source", choices=_KNOWN, default="auto", metavar="{" + ",".join(SOURCES) + "}",
                   help="作者稿、EFetch 需显式指定；zenodo / biostudies / pmcmedia 仅用于附件。")
    d.add_argument("--format", choices=FORMATS, default="auto")
    d.add_argument("--refresh", action="store_true", help="跳过已有副本，校验通过后替换")
    d.add_argument("--reading-pdf", action="store_true", help="保留原 PDF；仅获得 Elsevier XML 时转为图文阅读版")
    supplements.arguments(d)
    imp = sub.add_parser("import-preprint", help="离线核验并导入合法取得的预印本 JATS；不联网、不覆盖")
    imp.add_argument("xml", metavar="XML")
    imp.add_argument("--doi", required=True, help="待核对的预印本 DOI")
    imp.add_argument("--source", choices=("biorxiv", "medrxiv"), required=True)
    imp.add_argument("--output-dir", help="缓存目录，默认在输入文件旁")
    summary = sub.add_parser("summarize-supplement", help="仅在本机统计附件结构，不输出原始数据")
    summary.add_argument("path", metavar="FILE")
    c = sub.add_parser("convert", help="将本地 Elsevier XML 转为插图随文的 PDF 阅读版")
    c.add_argument("ids", metavar="XML", nargs="+")
    c.add_argument("--progress", action="store_true", help="向 stderr 输出逐条 JSON 进度")
    c.add_argument("--output-dir", help="输出目录，默认与 XML 同目录")
    c.add_argument("--offline", action="store_true", help="只用同名 .images 目录中已有的原图，不请求 API")
    c.add_argument("--overwrite", action="store_true", help="校验成功后替换同名阅读版，不修改原文")
    return parser.parse_args(argv)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    result = safe_call(cli, parse_args())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
