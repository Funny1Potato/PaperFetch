"""Local typesetting for PaperFetch. No article text in receipts or browser logs."""
from collections import Counter
from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import quote
import warnings

from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import Fit

import layout
import net
from doctor import browser
from net import Failure

MAX_IMAGE = 32 * 1024 * 1024
MAX_IMAGES = 100
OBJECT_API = "https://api.elsevier.com/content/object/doi/"
GENERATOR = "paperfetch-reading/2"  # Bump when changing output or validation semantics.
MAX_RECEIPT = 4096
COUNT_KEYS = {"pages", "images", "anchored", "by_reference", "figures", "tables", "graphical_abstracts",
              "paragraphs", "rows", "math", "references", "supplements", "local_images",
              "downloaded_images", "high_resolution", "standard_resolution"}
EXISTS_HINT = "已存在同名阅读版或校验文件，请换目录或确认后使用 --overwrite。"


def download_image(doi, key, quality, cfg):
    if not cfg.get("elsevier"):
        raise Failure("not_configured", "下载插图需要在本机配置 Elsevier API Key。")
    headers = {"X-ELS-APIKey": cfg["elsevier"]}
    if cfg.get("insttoken"):
        headers["X-ELS-Insttoken"] = cfg["insttoken"]
    url = OBJECT_API + quote(doi, safe="/") + "/ref/" + key + "/" + quality
    return net.get(url, headers=headers, accept="image/jpeg", limit=MAX_IMAGE)


def verify_jpeg(data, width, height, size):
    if len(data) == size and data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
        try:
            with Image.open(BytesIO(data), formats=["JPEG"]) as img:
                if img.size == (width, height) and width * height <= 60000000:
                    img.load()
                    return
        except (Image.DecompressionBombError, OSError, SyntaxError, ValueError):
            pass
    raise Failure("image_mismatch", "图片解码、像素或字节数与 XML 记录不符，未输出缺图版。")


def images(doc, root, work, local, cfg, offline):
    keys = list(dict.fromkeys(layout.locator(x) for x in doc.images))
    if len(keys) > MAX_IMAGES or len(set(k.lower() for k in keys)) != len(keys):
        raise Failure("image_limit", "图片超过单篇上限或编号冲突。")
    objects = {(x.get("ref"), x.get("category")): x for x in layout.allof(root, "object")}
    total = 0
    for i, key in enumerate(keys):
        quality = "high" if (key, "high") in objects else "standard"
        obj = objects.get((key, quality))
        if obj is None:
            raise Failure("missing_object", "缺少插图对象清单，无法可靠匹配原图。")
        try:
            w, h, size = (int(obj.get(k, 0)) for k in ("width", "height", "size"))
        except ValueError:
            layout.unsupported(obj, "invalid_image_dimensions")
        total += size
        if min(w, h, size) < 1 or size > MAX_IMAGE or total > 256 * 1024 * 1024 or w * h > 60000000:
            raise Failure("image_limit", "图像规格缺失或超出大小上限。")
        jpg = local / f"{key}_{quality}.jpg"
        if jpg.is_file() and not jpg.is_symlink() and jpg.resolve().parent == local and jpg.stat().st_size == size:
            data = jpg.read_bytes()
            doc.counts["local_images"] += 1
        elif offline:
            raise Failure("missing_image", "离线原图不全或文件大小不符。请核对同名 .images 目录。")
        else:
            data = download_image(doc.doi, key, quality, cfg)
            doc.counts["downloaded_images"] += 1
        verify_jpeg(data, w, h, size)
        dest = work / f"img-{i}.jpg"
        dest.write_bytes(data)
        doc.assets[key] = (dest, w, h)
        doc.counts[quality + "_resolution"] += 1


def print_pdf(exe, work, html):
    page, pdf = work / "article.html", work / "article.pdf"
    page.write_text(html, encoding="utf-8")
    # Isolated profile with no extensions, login cookies, scripts or remote assets.
    args = [str(exe), "--headless", "--disable-gpu", "--disable-background-networking",
            "--disable-sync", "--disable-extensions", "--disable-component-update", "--disable-default-apps",
            "--disable-translate", "--no-first-run", "--no-default-browser-check", "--no-pdf-header-footer",
            "--disable-breakpad", "--disable-crash-reporter", "--disable-logging",
            "--host-resolver-rules=MAP * ~NOTFOUND", "--proxy-server=http://127.0.0.1:1",
            "--user-data-dir=" + str(work / "profile"), "--print-to-pdf=" + str(pdf), page.as_uri()]
    try:
        subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, check=True)
    except (subprocess.SubprocessError, OSError):
        raise Failure("print_failed", "本地打印超时或失败，请检查 Chrome 或 Edge。") from None
    if not pdf.is_file() or not pdf.stat().st_size:
        raise Failure("print_failed", "本地打印未生成 PDF。")
    return pdf


def sha(data):
    return hashlib.sha256(data).hexdigest()


@contextmanager
def quiet_pdf():
    logger = logging.getLogger("pypdf")
    previous = logger.level
    try:
        logger.setLevel(logging.CRITICAL + 1)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            yield
    finally:
        logger.setLevel(previous)


def _stamp(xml_sha256, counts):
    # Bind the receipt to this PDF, so editing the JSON alone cannot re-label an old copy.
    return sha(json.dumps([GENERATOR, xml_sha256, counts], sort_keys=True).encode("ascii"))


def finish(doc, original, xml_sha256):
    reader = PdfReader(BytesIO(original.read_bytes()))
    writer = PdfWriter(clone_from=reader)
    targets = {str(k).lstrip("/"): v for k, v in reader.named_destinations.items()}
    parent = writer.add_outline_item("Overview & abstract", 0)
    prev = 0
    for text, key, nested in doc.bookmarks:
        dest = targets.get(key)
        page = reader.get_destination_page_number(dest) if dest else None
        if page is None or not prev <= page < len(reader.pages):
            raise Failure("anchor_mismatch", "章节或图表在打印后顺序异常，未输出 PDF。")
        prev = page
        fit = Fit.fit_horizontally(float(dest.top) + 14) if dest.top is not None else Fit.fit()
        mark = writer.add_outline_item(text, page, parent=parent if nested else None, fit=fit)
        if not nested:
            parent = mark
    counts = dict(doc.counts, pages=len(reader.pages), images=len(doc.drawn))
    writer.add_metadata({"/Title": doc.title + " | XML reading copy", "/Keywords": doc.doi,
                         "/Subject": doc.journal + " · " + doc.doi + " · Not the publisher PDF.",
                         "/PaperFetchReceipt": _stamp(xml_sha256, counts),
                         "/Creator": "PaperFetch | Elsevier XML reading edition"})
    buf = BytesIO()
    writer.write(buf)
    result = buf.getvalue()
    verify_pdf(doc, result, len(reader.pages))
    return result


def verify_pdf(doc, data, count):
    pdf = PdfReader(BytesIO(data), strict=True)
    if (not count or len(pdf.pages) != count or b"file:///" in data or b"/JavaScript" in data
            or layout.compact(doc.doi) not in layout.compact(pdf.pages[0].extract_text())):
        raise Failure("invalid_reading_pdf", "未能确认阅读版身份或页数。")
    # Compare the actual print operations, not just unused entries in page resource dictionaries.
    expected = Counter(sha(doc.assets[k][0].read_bytes()) for k in doc.drawn)
    found = Counter()
    for page in pdf.pages:
        content = page.get_contents()
        if content is None:
            raise Failure("invalid_reading_pdf", "打印产生空白页。")
        for args, op in content.operations:
            if op == b"Do":
                obj = page["/Resources"]["/XObject"][args[0]]
                if obj.get("/Subtype") == "/Image":
                    found[sha(obj.get_data())] += 1
    if expected != found:
        raise Failure("pdf_image_mismatch", "打印后图片数量或内容不符，未输出不完整文件。")
    doc.counts.update(pages=count, images=sum(found.values()))


def _receipt(path, target, doi, digest, size, counts):
    return {"ok": True, "id": doi, "format": "pdf", "edition": "reading", "source": "elsevier",
            "xml_path": str(path), "path": str(target), "sha256": digest, "bytes": size, "counts": counts}


def _cached(path, target, sidecar):
    # Never follow paths or import article metadata from the sidecar. A mismatch is
    # a conflict, not permission to reprint or replace either file.
    try:
        with sidecar.open("rb") as f:
            raw = f.read(MAX_RECEIPT + 1)
        if len(raw) > MAX_RECEIPT:
            return None
        state = json.loads(raw)
        if (not isinstance(state, dict) or set(state) != {"generator", "xml_sha256", "pdf_sha256", "counts"}
                or state["generator"] != GENERATOR or raw != json.dumps(state, sort_keys=True).encode("ascii")):
            return None
        counts = state["counts"]
        if (not isinstance(counts, dict) or not {"pages", "images"} <= counts.keys() <= COUNT_KEYS
                or any(type(n) is not int or not 0 <= n <= net.MAX_FILE for n in counts.values())
                or not counts["pages"]):
            return None
        xml = path.read_bytes()
        xml_sha256 = sha(xml)
        if xml_sha256 != state["xml_sha256"]:
            return None
        doi = layout.parse(xml)[1]
        del xml
        digest = hashlib.sha256()
        with target.open("rb") as f, quiet_pdf():
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(chunk)
            size = f.tell()
            if digest.hexdigest() != state["pdf_sha256"]:
                return None
            f.seek(0)
            pdf = PdfReader(f, strict=True)
            if (pdf.metadata.get("/PaperFetchReceipt") != _stamp(xml_sha256, counts)
                    or pdf.metadata.get("/Keywords") != doi or len(pdf.pages) != counts["pages"]):
                return None
        return {**_receipt(path, target, doi, digest.hexdigest(), size, counts), "cached": True}
    except Exception:
        # A damaged or inaccessible JSON/XML/PDF must never bypass overwrite protection.
        return None


def _publish(stage, target, overwrite):
    if overwrite:
        os.replace(stage, target)
    elif os.name == "nt":
        os.rename(stage, target)  # Windows rename refuses to overwrite an existing destination.
    else:
        os.link(stage, target)  # Exclusive publication: never replace a concurrently created copy.


def _save(target, sidecar, data, state, overwrite):
    with tempfile.TemporaryDirectory(prefix="pf-save-", dir=target.parent) as temp:
        stage = Path(temp) / "verified.pdf"
        record = Path(temp) / "receipt.json"
        prior = Path(temp) / "previous.json"
        stage.write_bytes(data)
        record.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
        # Publish the PDF last. If it is locked or a competing writer wins, undo
        # only our receipt. An interrupted pair will fail the hashes on the next run.
        ours = record.stat()
        published = False
        if overwrite and sidecar.is_file():
            os.replace(sidecar, prior)
        try:
            _publish(record, sidecar, False)
            published = True
            _publish(stage, target, overwrite)
        except OSError as err:
            if published and sidecar.exists() and os.path.samestat(ours, sidecar.lstat()):
                sidecar.unlink()
            if prior.exists():
                _publish(prior, sidecar, False)
            if isinstance(err, FileExistsError):
                raise Failure("output_exists", EXISTS_HINT) from None
            raise


def convert(source, cfg, output_dir=None, offline=False, overwrite=False, *, reuse=False):
    path = Path(source).resolve()
    if path.suffix.lower() != ".xml" or not path.is_file() or path.stat().st_size > net.MAX_FILE:
        raise Failure("invalid_input", "请指定一个不超过 96 MiB 的本地 XML 文件。")
    directory = Path(output_dir).resolve() if output_dir else path.parent
    target = directory / (path.stem + " [阅读版].pdf")
    sidecar = target.with_suffix(".pdf.paperfetch.json")
    if any(p.is_symlink() or (p.exists() and not p.is_file()) for p in (target, sidecar)):
        raise Failure("output_exists", EXISTS_HINT)
    if not overwrite and (target.exists() or sidecar.exists()):
        if reuse and target.is_file() and sidecar.is_file():
            if cached := _cached(path, target, sidecar):
                return cached
        raise Failure("output_exists", EXISTS_HINT)
    xml = path.read_bytes()
    xml_sha256 = sha(xml)
    root, doi = layout.parse(xml)
    del xml
    doc = layout.Layout(root, doi)
    exe = browser()
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pf-print-", ignore_cleanup_errors=True) as temp:
        work = Path(temp).resolve()
        try:
            images(doc, root, work, path.with_suffix(".images"), cfg, offline)
            html = doc.make()
        except (ValueError, KeyError, TypeError, IndexError, RecursionError):
            layout.unsupported(doc.article, "invalid_structure")
        printed = print_pdf(exe, work, html)
        with quiet_pdf():
            data = finish(doc, printed, xml_sha256)
    result = _receipt(path, target, doi, sha(data), len(data), dict(doc.counts))
    state = {"generator": GENERATOR, "xml_sha256": xml_sha256,
             "pdf_sha256": result["sha256"], "counts": result["counts"]}
    _save(target, sidecar, data, state, overwrite)
    if reuse:
        result["cached"] = False
    return result
