"""Local typesetting for PaperFetch. No article text in receipts or browser logs."""
from collections import Counter
import hashlib
from io import BytesIO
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
from net import Failure

MAX_IMAGE = 32 * 1024 * 1024
MAX_IMAGES = 100
OBJECT_API = "https://api.elsevier.com/content/object/doi/"


def browser():
    for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if os.environ.get(var):
            for relative in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
                exe = Path(os.environ[var]) / relative
                if exe.is_file():
                    return exe
    raise Failure("missing_browser", "本机未找到 Chrome 或 Edge，无法离线打印。")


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
        w, h, size = (int(obj.get(k, 0)) for k in ("width", "height", "size"))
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


def finish(doc, original):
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
    writer.add_metadata({"/Title": doc.title + " | XML reading copy", "/Keywords": doc.doi,
                         "/Subject": doc.journal + " · " + doc.doi + " · Not the publisher PDF.",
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


def convert(source, cfg, output_dir=None, offline=False, overwrite=False):
    path = Path(source).resolve()
    if path.suffix.lower() != ".xml" or not path.is_file() or path.stat().st_size > net.MAX_FILE:
        raise Failure("invalid_input", "请指定一个不超过 96 MiB 的本地 XML 文件。")
    directory = Path(output_dir).resolve() if output_dir else path.parent
    target = directory / (path.stem + " [阅读版].pdf")
    if target.is_symlink() or (target.exists() and not overwrite):
        raise Failure("output_exists", "已存在同名阅读版，请换目录或确认后使用 --overwrite。")
    root, doi = layout.parse(path.read_bytes())
    doc = layout.Layout(root, doi)
    exe = browser()
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pf-print-", ignore_cleanup_errors=True) as temp:
        work = Path(temp).resolve()
        try:
            images(doc, root, work, path.with_suffix(".images"), cfg, offline)
            html = doc.make()
        except (ValueError, KeyError, TypeError, IndexError, RecursionError):
            layout.unsupported()
        printed = print_pdf(exe, work, html)
        logger = logging.getLogger("pypdf")
        previous = logger.level
        try:
            logger.setLevel(logging.CRITICAL + 1)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                data = finish(doc, printed)
        finally:
            logger.setLevel(previous)
    with tempfile.TemporaryDirectory(prefix="pf-save-", dir=directory) as temp:
        stage = Path(temp) / "verified.pdf"
        stage.write_bytes(data)
        if overwrite:
            os.replace(stage, target)
        elif os.name == "nt":
            os.rename(stage, target)  # Windows rename refuses to overwrite an existing destination.
        else:
            os.link(stage, target)  # Exclusive publication: never replace a concurrently created copy.
    return {"ok": True, "id": doi, "format": "pdf", "edition": "reading", "source": "elsevier",
            "xml_path": str(path), "path": str(target), "sha256": sha(data), "bytes": len(data),
            "counts": dict(doc.counts)}
