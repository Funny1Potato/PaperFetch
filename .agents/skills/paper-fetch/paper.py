"""PaperFetch — public repositories and licensed full-text APIs; returns receipts, not article text."""
import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urlsplit

import net
import vault
from net import Failure

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/"
PMC = "https://pmc-oa-opendata.s3.amazonaws.com/"
ARXIV = re.compile(r"(?:[0-9]{4}\.[0-9]{4,5}|[a-z][a-z0-9.-]+/[0-9]{7})(?:v[1-9][0-9]*)?", re.I)
SOURCES = ("auto", "oa", "elsevier", "wiley", "pmc", "arxiv", "plos", "unpaywall", "openalex")
FORMATS = ("auto", "pdf", "xml")
RIGHTS = "机构授权内容仅限许可用途。不得默认传给外部模型或转发；按协议管理保存期限。"


def normalize(raw):
    text = raw.strip()
    if text.lower().startswith(("https://", "http://")):
        try:
            url = urlsplit(text)
            if url.hostname not in ("doi.org", "dx.doi.org", "www.doi.org"):
                raise Failure("invalid_id", "请传入 DOI、doi.org 链接、PMCID 或 arXiv 编号。")
            text = unquote(url.path.lstrip("/"))
        except ValueError:
            raise Failure("invalid_id", "DOI 链接格式无效。") from None
    text = re.sub(r"^doi:\s*", "", text, flags=re.I)
    if re.fullmatch(r"PMC[1-9][0-9]{0,11}", text, re.I):
        return text.upper()
    ax = re.sub(r"^(?:arxiv:|10\.48550/arxiv[.])", "", text, flags=re.I)
    if ARXIV.fullmatch(ax):
        return "arXiv:" + ax
    if (len(text) <= 300 and re.fullmatch(r"10\.\d{4,9}/[^\s\x00-\x1f\x7f\x22\\]+", text)
            and not {"", ".", ".."}.intersection(text.split("/"))):
        return text
    raise Failure("invalid_id", "请输入完整 DOI、doi.org 链接、PMCID 或 arXiv 编号。")


def search(query, limit=5, db="crossref"):
    if not query.strip() or len(query) > 400 or not 1 <= limit <= 20:
        raise Failure("invalid_query", "请提供 1–400 字的查询和 1–20 条结果上限。")
    hits = []
    if db == "europepmc":
        obj = net.metadata(EPMC + "search?" + urlencode({"query": query, "pageSize": limit, "format": "json"}))
        for item in obj["resultList"]["result"][:limit]:
            hits.append({"title": item.get("title", "")[:500], "year": item.get("pubYear"),
                         "journal": item.get("journalTitle"), "doi": item.get("doi"),
                         "pmcid": item.get("pmcid"), "open": item.get("isOpenAccess")})
    else:
        url = "https://api.crossref.org/works?" + urlencode({"query.bibliographic": query, "rows": limit,
               "select": "DOI,title,container-title,published,publisher,type"})
        for item in net.metadata(url)["message"]["items"][:limit]:
            hits.append({"title": (item.get("title") or [""])[0][:500],
                         "type": item.get("type"),
                         "year": item.get("published", {}).get("date-parts", [[None]])[0][0],
                         "journal": (item.get("container-title") or [None])[0],
                         "doi": item.get("DOI"), "publisher": item.get("publisher")})
    return {"ok": True, "source": db, "results": hits}


def _xml(data):
    if b"<!ENTITY" in data.upper() or b"\x00" in data:
        raise Failure("unsafe_xml", "XML 包含自定义实体或不支持的编码。")
    try:
        return ET.fromstring(data)
    except (ValueError, ET.ParseError, LookupError):
        raise Failure("invalid_xml", "未收到完整的 XML。") from None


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


def check_file(data, fmt, identifier=None, source=None):
    if fmt == "pdf":
        if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-4096:] or len(data) < 1024:
            raise Failure("invalid_pdf", "响应不是完整的 PDF，可能是登录页、错误页或截断文件。")
        if source == "elsevier":
            _require_elsevier_multipage(data)
        return
    root = _xml(data)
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
        return ["pmc"]
    selected = ["pmc"]
    if identifier.lower().startswith("10.1371/journal."):
        selected.append("plos")
    selected.extend(["unpaywall", "openalex"])
    pub = publisher(identifier)
    if source == "auto" and pub:
        selected.append(pub)
    return selected


def _pmc_record(identifier):
    pmcid = identifier
    if identifier.startswith("10."):
        query = urlencode({"query": f'DOI:"{identifier}"', "format": "json", "pageSize": 10})
        hits = net.metadata(EPMC + "search?" + query)["resultList"]["result"]
        pmcid = next((x["pmcid"] for x in hits if x.get("pmcid") and
                      str(x.get("doi")).lower() == identifier.lower()), "")
    if not re.fullmatch(r"PMC[1-9]\d{0,11}", pmcid):
        raise Failure("no_pmcid", "Europe PMC 未匹配到该 DOI 的 PMCID。")
    listing = _xml(net.get(PMC + "?list-type=2&prefix=" + pmcid + ".&delimiter=/", limit=512000))
    versions = [int(m[1]) for node in listing.findall("./{*}CommonPrefixes/{*}Prefix")
                if (m := re.fullmatch(pmcid + r"\.(\d+)/", node.text or ""))]
    if not versions:
        raise Failure("no_pmc_release", "PMC 公开数据集中没有可用版本。")
    base = f"{pmcid}.{max(versions)}"
    url = PMC + base + "/" + base
    record = net.metadata(url + ".json")
    if record.get("pmcid") != pmcid or (identifier.startswith("10.") and
            str(record.get("doi")).lower() != identifier.lower()):
        raise Failure("wrong_article", "PMC 记录与请求的文章不符。")
    if record.get("is_retracted"):
        raise Failure("retracted", "PMC 已标记撤稿，停止自动下载。")
    if record.get("is_pmc_openaccess") is not True:
        raise Failure("not_oa", "不是 PMC 开放获取子集。")
    return url, record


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
    def __init__(self, identifier, settings, source="auto", fmt="auto", refresh=False):
        self.id = normalize(identifier)
        self.cfg = settings
        self.dest = Path(settings["output"])
        self.sources = routes(self.id, source)
        self.formats = ["pdf", "xml"] if fmt == "auto" else [fmt]
        self.refresh = refresh
        self.attempts = []
        self.pmc = None
        self.excluded = set()
        label = re.sub(r"[^0-9a-z._-]+", "_", self.id.lower())[:90]
        self.stem = label + "_" + hashlib.sha256(self.id.lower().encode()).hexdigest()[:10]

    def _path(self, src, fmt):
        return self.dest / f"{self.stem}_{src}.{fmt}"

    def _receipt(self, src, fmt, path, data, cached, license_code=None):
        result = {"ok": True, "id": self.id, "source": src, "format": fmt, "cached": cached,
                  "path": str(path), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                  "attempts": self.attempts}
        if src in ("wiley", "elsevier"):
            result["rights"] = RIGHTS
        if license_code:
            result["license"] = str(license_code)[:90]
        return result

    def _download(self, src, fmt):
        if src == "arxiv":
            if not self.id.startswith("arXiv:"):
                raise Failure("wrong_id", "arXiv 需要 arXiv 编号。")
            return net.get("https://arxiv.org/pdf/" + self.id[6:]), None
        if src == "pmc":
            if self.pmc is None:
                self.pmc = _pmc_record(self.id)
            base, rec = self.pmc
            if not rec.get(fmt + "_url"):
                raise Failure("no_format", "PMC 该版本未提供此格式。")
            return net.get(base + "." + fmt), rec.get("license_code")
        if not self.id.startswith("10."):
            raise Failure("wrong_id", "此来源需要 DOI。")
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
        return [s for s in self.sources if fmt == "pdf" or s in ("pmc", "elsevier")]

    def _cached(self):
        for fmt in self.formats:
            for src in self._available(fmt):
                path = self._path(src, fmt)
                try:
                    if path.is_file() and not path.is_symlink() and path.stat().st_size <= net.MAX_FILE:
                        data = path.read_bytes()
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
                try:
                    data, license_code = self._download(src, fmt)
                    check_file(data, fmt, self.id, src)
                except Failure as err:
                    self.attempts.append({"source": src, "format": fmt, "code": err.code, "message": err.hint})
                    if err.code == "retracted":
                        return {"ok": False, "id": self.id, "code": "retracted", "attempts": self.attempts}
                    if (src == "pmc" and self.pmc is None) or err.code in ("http_429", "not_configured", "busy", "tls"):
                        self.excluded.add(src)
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
                    os.replace(temp, path)
                finally:
                    if temp:
                        temp.unlink(missing_ok=True)
                return self._receipt(src, fmt, path, data, False, license_code)
        return {"ok": False, "id": self.id, "code": "unavailable" if self.attempts else "unsupported_format",
                "attempts": self.attempts}


def safe_call(fn, *args):
    # Neither network exception text, full URLs nor response bodies belong in Agent logs.
    try:
        return fn(*args)
    except Failure as err:
        return {"ok": False, "code": err.code, "message": err.hint}
    except vault.SettingsError as err:
        return {"ok": False, "code": "settings_error", "message": str(err)}
    except OSError:
        return {"ok": False, "code": "local_io", "message": "无法读写本地文件，请检查下载目录权限和文件占用。"}
    except Exception:
        return {"ok": False, "code": "unexpected", "message": "响应结构或运行环境异常，未确认成功。"}


def reading_copy(path, cfg, output_dir=None, offline=False, overwrite=False):
    try:
        from reading import convert
    except ImportError:
        raise Failure("missing_dependencies", "转换需 lxml、Pillow 和 pypdf。请用 DSH 内置 Python 或配置阅读版依赖。") from None
    return {**convert(path, cfg, output_dir, offline, overwrite), "rights": RIGHTS}


def limited(result):
    return (result.get("code") == "http_429"
            or any(x.get("code") == "http_429" for x in result.get("attempts", [])))


def cli(opts):
    if opts.command == "search":
        return search(opts.query, opts.limit, opts.db)
    cfg = {} if opts.command == "convert" and opts.offline else vault.load()
    if opts.command == "status":
        return {"ok": True, **vault.status(cfg)}
    if len(opts.ids) > 20:
        raise Failure("batch_limit", "每次最多 20 篇。")

    def fetch_one(raw):
        if opts.command == "convert":
            return reading_copy(raw, cfg, opts.output_dir, opts.offline, opts.overwrite)
        rec = Fetch(raw, cfg, opts.source, opts.format, opts.refresh).run()
        if not (getattr(opts, "reading_pdf", False) and rec["ok"] and rec["format"] == "xml"):
            return rec
        if limited(rec):
            converted = {"ok": False, "code": "http_429", "message": "来源限流，保留 XML，暂不请求图片。"}
        elif rec["source"] != "elsevier":
            converted = {"ok": False, "code": "not_elsevier_article", "message": "此来源的 XML 不支持随文转换。"}
        else:
            converted = safe_call(reading_copy, rec["path"], cfg)
        return {"id": rec["id"], "download": rec, "attempts": rec["attempts"], **converted}

    results = []
    for i, raw in enumerate(opts.ids):
        result = safe_call(fetch_one, raw)
        results.append({"index": i + 1, **result})
        if limited(result):
            break
    return {"ok": len(results) == len(opts.ids) and all(r["ok"] for r in results),
            "successes": sum(r["ok"] for r in results), "not_attempted": len(opts.ids) - len(results), "results": results}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="PaperFetch | 检索并下载开放或获授权的文献全文")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="显示来源配置状态，不显示密钥")
    s = sub.add_parser("search", help="按标题或关键词检索")
    s.add_argument("query")
    s.add_argument("--db", choices=("crossref", "europepmc"), default="crossref")
    s.add_argument("--limit", type=int, default=5)
    d = sub.add_parser("download", help="逐篇下载到已设置的本地目录")
    d.add_argument("ids", nargs="+")
    d.add_argument("--source", choices=SOURCES, default="auto")
    d.add_argument("--format", choices=FORMATS, default="auto")
    d.add_argument("--refresh", action="store_true", help="跳过已有副本，校验通过后替换")
    d.add_argument("--reading-pdf", action="store_true", help="保留原 PDF；仅获得 Elsevier XML 时转为图文阅读版")
    c = sub.add_parser("convert", help="将本地 Elsevier XML 转为插图随文的 PDF 阅读版")
    c.add_argument("ids", metavar="XML", nargs="+")
    c.add_argument("--output-dir", help="输出目录，默认与 XML 同目录")
    c.add_argument("--offline", action="store_true", help="只用同名 .images 目录中已有的原图，不请求 API")
    c.add_argument("--overwrite", action="store_true", help="校验成功后替换同名阅读版，不修改原文")
    result = safe_call(cli, parser.parse_args())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
