"""Bounded in-memory checks for supplements. Not a malware scan or a reader.

ZIP members are CRC-checked, never extracted or recursively unpacked. Binary
Office, PDF, images and media are identified by container structure, not rendered.
"""
import csv
from io import BytesIO, TextIOWrapper
import re
import struct
import xml.etree.ElementTree as ET
from xml.parsers import expat
import zipfile
import zlib

import net
from net import Failure

_OOXML = {
    # package part, MIME suffix, root element
    "docx": ("word/document.xml", "wordprocessingml.document", "document"),
    "xlsx": ("xl/workbook.xml", "spreadsheetml.sheet", "workbook"),
    "pptx": ("ppt/presentation.xml", "presentationml.presentation", "presentation"),
}
_OFFICE = "application/vnd.openxmlformats-officedocument."
_ZIP = {"application/zip", "application/x-zip-compressed", "application/x-zip"}
_MIMES = {
    **{ext: {_OFFICE + meta[1], *_ZIP} for ext, meta in _OOXML.items()},
    "doc": {"application/msword", "application/vnd.ms-word", "application/word"},
    "xls": {"application/vnd.ms-excel", "application/msexcel", "application/x-msexcel", "application/excel"},
    "ppt": {"application/vnd.ms-powerpoint", "application/mspowerpoint", "application/ppt"},
    "pdf": {"application/pdf", "application/x-pdf"},
    "zip": _ZIP,
    "csv": {"text/csv", "application/csv", "text/plain", "application/vnd.ms-excel"},
    "tsv": {"text/tab-separated-values", "text/tsv", "text/plain"},
    "txt": {"text/plain"},
    "jpeg": {"image/jpeg", "image/jpg", "image/pjpeg"},
    "png": {"image/png", "image/x-png"},
    "gif": {"image/gif"},
    "tiff": {"image/tiff", "image/tif", "image/x-tiff"},
    "mp4": {"video/mp4", "application/mp4", "video/x-m4v"},
    "mov": {"video/quicktime", "video/mov"},
    "avi": {"video/avi", "video/x-msvideo", "video/msvideo"},
    "wav": {"audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave"},
}
# Article Retrieval uses these family names even for Open XML. Keep full
# package validation and do not accept a different Office family.
_MIMES["docx"].add("application/word")
_MIMES["xlsx"].add("application/excel")
_ALIASES = {"jpg": "jpeg", "tif": "tiff"}
SUPPORTED = frozenset(_MIMES) | frozenset(_ALIASES)
_GENERIC = {"", "application/octet-stream", "binary/octet-stream", "application/binary"}


def ambiguous_document(name):
    """A repository dataset may also contain the main article. Require an SI marker."""
    return name.lower().endswith((".pdf", ".doc", ".docx")) and not re.search(
        r"(?:^|[ ._-])(?:supp(?:l|lement(?:ary|al)?)?|si|s[0-9]+)(?:[ ._0-9-]|$)", name, re.I)


def _require(condition):
    if not condition:
        raise Failure("invalid_supplement", "附件格式与内容不符，或文件不完整。")


def validate(data: bytes, filename: str, mime=None, expected_bytes=None) -> str:
    """Return a canonical format or a safe Failure; never return source content."""
    _require(isinstance(data, bytes) and data and isinstance(filename, str))
    if len(data) > net.MAX_FILE:
        raise Failure("too_large", "附件超出大小上限。")
    if expected_bytes is not None and (type(expected_bytes) is not int or len(data) != expected_bytes):
        raise Failure("size_mismatch", "附件字节数与记录不符。")
    name, _, ext = filename.lower().rpartition(".")
    if not name or ext not in SUPPORTED:
        raise Failure("unsupported_format", "不支持此补充文件格式。")
    fmt = _ALIASES.get(ext, ext)
    _require(mime is None or isinstance(mime, str))
    declared = (mime or "").partition(";")[0].strip().lower()
    if declared not in _GENERIC and declared not in _MIMES[fmt]:
        raise Failure("mime_mismatch", "附件声明的媒体类型与扩展名不符。")
    try:
        if fmt in _OOXML or fmt == "zip":
            _archive(data, fmt)
        elif fmt in ("doc", "xls", "ppt"):
            _legacy(data, fmt)
        elif fmt in ("csv", "tsv", "txt"):
            _text(data, fmt)
        elif fmt == "pdf":
            _pdf(data)
        elif fmt in ("mp4", "mov", "avi", "wav"):
            _media(data, fmt)
        else:
            _image(data, fmt)
    except (ValueError, LookupError, OSError, RuntimeError, EOFError, OverflowError, struct.error,
            csv.Error, ET.ParseError, expat.ExpatError, zipfile.BadZipFile, zlib.error):
        raise Failure("invalid_supplement", "附件结构损坏或编码不受支持。") from None
    return fmt


_MARKUP = re.compile(r"<\s*/?(?:!doctype|html|head|body|title|script|iframe|meta|form|div|h[1-6]|link|"
                     r"style|table|img|input|svg|article|error|service-error|full-text-retrieval-response)\b", re.I)
_ERROR = re.compile(r"(?:HTTP/|[45]\d\d(?: |$)|access\s*denied|unauthori[sz]ed|forbidden|not found|bad gateway|"
                    r"(?:please )?(?:log ?in|sign ?in)|just a moment|too many requests|service unavailable|"
                    r"request (?:rejected|blocked)|captcha|error(?:[: ]|$)|请登录|访问被拒|无权访问)", re.I)


def _text(data, fmt):
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"

    def lines(stream):
        first = True
        while line := stream.readline(1024 * 1024 + 1):
            _require(len(line) <= 1024 * 1024 and not re.search(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f]", line))
            if _MARKUP.search(line):
                raise Failure("error_response", "收到网页或错误响应，不是补充文件。")
            if first:
                start = line.lstrip()
                if not start:
                    continue
                if start.startswith(("<", "{", "[", "%PDF-", "#!")) or _ERROR.match(start):
                    raise Failure("error_response", "收到错误响应或非预期文本。")
                first = False
            yield line
        _require(not first)

    with TextIOWrapper(BytesIO(data), encoding=encoding, newline="") as stream:
        checked = lines(stream)
        if fmt == "txt":
            for _ in checked:
                pass
            return
        width = rows = 0
        for row in csv.reader(checked, delimiter="," if fmt == "csv" else "\t", strict=True):
            if row:
                width = width or len(row)
                _require(2 <= width == len(row))
                rows += 1
        _require(rows >= 2)


def _pdf(data):
    # Supplements may be single-page. Validate the cross-reference pointer
    # without following objects, decompressing streams or running a PDF viewer.
    _require(re.match(rb"%PDF-(?:1\.[0-7]|2\.0)\s", data))
    trailer = re.search(rb"startxref\s+(\d{1,12})\s+%%EOF\s*\Z", data[-4096:])
    _require(trailer and b"endobj" in data and b"/Root" in data)
    pos = int(trailer[1])
    ref = data[pos:pos + 4096]
    _require(re.match(rb"xref\s+\d+\s+\d+", ref) or
             (re.match(rb"\d+\s+\d+\s+obj\b", ref) and re.search(rb"/Type\s*/XRef\b", ref)))


def _archive(data, fmt):
    # Bound metadata *before* ZipFile builds a ZipInfo for every entry. No
    # multi-disk, concatenated or ZIP64 archives are needed at these sizes.
    end = data.rfind(b"PK\x05\x06", -65557)
    _require(data.startswith(b"PK\x03\x04") and end >= 30 and data[end-20:end-16] != b"PK\x06\x07")
    disk, start, count, total, length, offset, comment = struct.unpack_from("<4H2IH", data, end + 4)
    _require(disk == start == 0 and count == total and offset + length == end and end + 22 + comment == len(data))
    if not 0 < count <= 4096 or length > 2 * 1024 * 1024:
        raise Failure("archive_limit", "压缩包目录为空或超过安全上限。")
    with zipfile.ZipFile(BytesIO(data)) as archive:
        members = archive.infolist()
        _require(len(members) == count and min(x.header_offset for x in members) == 0)
        names = set()
        expanded = 0
        for item in members:
            name = item.orig_filename.removesuffix("/").casefold()
            _require(name not in names and not re.search(r"[\x00-\x1f:\\]", name)
                     and all(part.rstrip(" .") for part in name.split("/"))
                     and (item.external_attr >> 28) != 10 and not item.flag_bits & 1)
            names.add(name)
            expanded += item.file_size
            if (expanded > 384 * 1024 * 1024 or item.file_size > 200 * item.compress_size
                    or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                raise Failure("archive_limit", "压缩方式、解压大小或压缩比超出安全限制。")
            _require(not item.is_dir() or not item.file_size)
            _require(item.compress_type or item.compress_size == item.file_size)
        _require(expanded)
        for item in sorted(members, key=lambda x: x.header_offset, reverse=True):
            # Let ZipFile verify each local header and its filename. Reading via
            # ZipExtFile alone truncates at a forged size, even in testzip().
            with archive.open(item):
                _check_payload(data, item, offset)
            offset = item.header_offset
        if fmt in _OOXML:
            _require(not any(name.endswith("vbaproject.bin") for name in names))
            _office(archive, fmt)


def _check_payload(data, item, limit):
    pos = item.header_offset
    method = struct.unpack_from("<H", data, pos + 8)[0]
    pos += 30 + sum(struct.unpack_from("<HH", data, pos + 26))
    end = pos + item.compress_size
    _require(method == item.compress_type and end <= limit)
    view = memoryview(data)[pos:end]
    if method == zipfile.ZIP_STORED:
        _require(zlib.crc32(view) == item.CRC)
        return
    size = crc = 0
    inflater = zlib.decompressobj(-15)  # raw DEFLATE, bounded input and output
    for pos in range(0, len(view), 65536):
        block = view[pos:pos + 65536]
        while block:
            out = inflater.decompress(block, 256 * 1024)
            size += len(out)
            _require(size <= item.file_size and not inflater.unused_data)
            crc = zlib.crc32(out, crc)
            block = inflater.unconsumed_tail
    _require(inflater.eof and size == item.file_size and crc == item.CRC)


def _office(archive, fmt):
    def metadata(name, root):
        _require(archive.getinfo(name).file_size <= 1024 * 1024)
        raw = archive.read(name)
        _require(b"\0" not in raw and b"<!DOCTYPE" not in raw and b"<!ENTITY" not in raw)
        node = ET.fromstring(raw.decode("utf-8-sig"))
        _require(node.tag == root)
        return node

    part, suffix, root = _OOXML[fmt]
    package = "http://schemas.openxmlformats.org/package/2006/"
    types = "{" + package + "content-types}"
    rels = "{" + package + "relationships}"
    manifest = metadata("[Content_Types].xml", types + "Types")
    _require(not any(re.search("vba|macroenabled|macrosheet", x.get("ContentType", ""), re.I) for x in manifest))
    _require([x.get("ContentType") for x in manifest.findall(types + "Override")
              if x.get("PartName") == "/" + part] == [_OFFICE + suffix + ".main+xml"])
    links = metadata("_rels/.rels", rels + "Relationships")
    main = [x for x in links.findall(rels + "Relationship") if x.get("Type", "").endswith("/officeDocument")]
    _require(len(main) == 1 and main[0].get("TargetMode", "Internal") == "Internal"
             and main[0].get("Target") in (part, "/" + part))

    # Validate the entire main XML without building a potentially huge tree.
    vocab = suffix.split(".")[0]
    allowed = {f"http://schemas.openxmlformats.org/{vocab}/2006/main}}{root}",
               f"http://purl.oclc.org/ooxml/{vocab}/main}}{root}"}

    depth = 0

    def enter(tag, attrs):
        nonlocal depth
        _require(depth < 256 and (depth or tag in allowed))
        depth += 1

    def leave(tag):
        nonlocal depth
        depth -= 1

    _require(archive.getinfo(part).file_size <= 32 * 1024 * 1024)
    parser = expat.ParserCreate(encoding="utf-8", namespace_separator="}")
    parser.StartDoctypeDeclHandler = lambda *_: _require(False)
    parser.StartElementHandler = enter
    parser.EndElementHandler = leave
    with archive.open(part) as stream:
        parser.ParseFile(stream)


def _legacy(data, fmt):
    # Read only the compound-file directory via its FAT, not arbitrary UTF-16
    # strings in payloads (and never the contents of any macro streams).
    _require(data.startswith(bytes.fromhex("D0CF11E0A1B11AE1")))
    version, order, shift, mini = struct.unpack_from("<4H", data, 26)
    _require((version, shift) in ((3, 9), (4, 12)) and order == 0xfffe and mini == 6)
    size = 1 << shift
    sectors = len(data) // size - 1
    nfat, directory = struct.unpack_from("<II", data, 44)
    _require(not len(data) % size and 0 < nfat <= sectors and nfat * size >= sectors * 4)

    def sector(index):
        _require(index < sectors)
        return data[(index + 1) * size:(index + 2) * size]

    fat = list(struct.unpack_from("<109I", data, 76))
    link = struct.unpack_from("<I", data, 68)[0]
    while len(fat) < nfat:
        fat.extend(struct.unpack(f"<{size // 4}I", sector(link)))
        link = fat.pop()
    fat = fat[:nfat]
    _require(len(set(fat)) == nfat and max(fat) < sectors)
    streams = {"doc": {"WordDocument"}, "xls": {"Workbook", "Book"}, "ppt": {"PowerPoint Document"}}
    visited = set()
    found = False
    while directory != 0xfffffffe:
        _require(directory not in visited and len(visited) * size < 4 * 1024 * 1024)
        block = sector(directory)
        if not visited:
            _require(block[66] == 5 and block.startswith("Root Entry".encode("utf-16-le")))
        visited.add(directory)
        for pos in range(0, size, 128):
            length, kind = struct.unpack_from("<HB", block, pos + 64)
            if kind == 2:
                _require(2 < length <= 64 and length % 2 == 0)
                name = block[pos:pos + length - 2].decode("utf-16-le")
                if name in streams[fmt]:
                    start, count = struct.unpack_from("<IQ", block, pos + 116)
                    _require(0 < count <= len(data) and start < (sectors if count >= 4096 else len(data) // 64))
                    found = True
        offset = directory * 4
        directory = struct.unpack_from("<I", sector(fat[offset // size]), offset % size)[0]
    _require(found)


def _image(data, fmt):
    if fmt == "png":
        _require(data.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"))
        width, height = struct.unpack_from(">II", data, 16)
        pos, payload = 8, 0
        for _ in range(65536):
            length, chunk = struct.unpack_from(">I4s", data, pos)
            end = pos + 8 + length
            _require(end + 4 <= len(data) and zlib.crc32(memoryview(data)[pos + 4:end]) ==
                     struct.unpack_from(">I", data, end)[0])
            pos = end + 4
            if chunk == b"IDAT":
                payload += length
            if chunk == b"IEND":
                break
        _require(chunk == b"IEND" and not length and pos == len(data) and payload)
    elif fmt == "jpeg":
        _require(data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"))
        pos = 2
        for _ in range(4096):
            marker, length = struct.unpack_from(">HH", data, pos)
            _require(marker >> 8 == 0xff and length >= 2 and pos + length + 2 < len(data))
            if marker in (0xffc0, 0xffc1, 0xffc2):
                _require(length >= 11 and data.find(b"\xff\xda", pos + length + 2) != -1)
                height, width = struct.unpack_from(">HH", data, pos + 5)
                break
            pos += 2 + length
        else:
            _require(False)
    elif fmt == "gif":
        _require(data.startswith((b"GIF87a", b"GIF89a")) and data.endswith(b";")
                 and data.find(b",", 13, -12) != -1)
        width, height = struct.unpack_from("<HH", data, 6)
    else:
        _require(fmt == "tiff" and data.startswith((b"II*\0", b"MM\0*")))
        order = "<" if data[:2] == b"II" else ">"
        offset = struct.unpack_from(order + "I", data, 4)[0]
        count = struct.unpack_from(order + "H", data, offset)[0]
        _require(offset >= 8 and offset + 6 + 12 * count <= len(data))
        dims = {}
        payload = False
        for pos in range(offset + 2, offset + 2 + count * 12, 12):
            tag, kind, n = struct.unpack_from(order + "HHI", data, pos)
            if tag in (256, 257) and n == 1 and kind in (3, 4):
                dims[tag] = struct.unpack_from(order + ("H" if kind == 3 else "I"), data, pos + 8)[0]
            if tag in (273, 324) and n and kind in (3, 4):  # strip or tile offsets
                size = 2 if kind == 3 else 4
                start = pos + 8 if n * size <= 4 else struct.unpack_from(order + "I", data, pos + 8)[0]
                _require(start + n * size <= len(data))
                first = struct.unpack_from(order + ("H" if kind == 3 else "I"), data, start)[0]
                payload = 8 <= first < len(data)
        width, height = dims[256], dims[257]
        _require(payload)
    _require(0 < width * height <= 100_000_000)


def _media(data, fmt):
    # Inspect container framing only, without invoking a multimedia codec.
    if fmt in ("avi", "wav"):
        magic, length, form = struct.unpack_from("<4sI4s", data)
        _require(magic == b"RIFF" and length + 8 == len(data))
        _require(form == (b"AVI " if fmt == "avi" else b"WAVE"))
        needed = {b"hdrl", b"movi"} if fmt == "avi" else {b"fmt ", b"data"}
        pos = 12
        for _ in range(65536):
            tag, size = struct.unpack_from("<4sI", data, pos)
            pos += 8
            _require(pos + size <= len(data))
            if fmt == "avi" and tag == b"LIST" and size > 4:
                needed.discard(data[pos:pos + 4])
            elif fmt == "wav" and size >= (16 if tag == b"fmt " else 1):
                needed.discard(tag)
            pos += size
            if pos < len(data):
                pos += size % 2  # RIFF pads odd-sized chunks to a word boundary
            if pos == len(data):
                break
        _require(not needed and pos == len(data))
        return
    pos = 0
    boxes = set()
    for _ in range(65536):
        size, tag = struct.unpack_from(">I4s", data, pos)
        header = 8
        if size == 1:
            size = struct.unpack_from(">Q", data, pos + 8)[0]
            header = 16
        elif size == 0:
            size = len(data) - pos
        _require(header <= size <= len(data) - pos)
        if tag == b"ftyp":
            _require(size >= header + 8 and (data[pos + header:pos + header + 4] == b"qt  ") == (fmt == "mov"))
        if size > header:
            boxes.add(tag)
        pos += size
        if pos == len(data):
            break
    _require(pos == len(data) and {b"moov", b"mdat"} <= boxes and (fmt == "mov" or b"ftyp" in boxes))
