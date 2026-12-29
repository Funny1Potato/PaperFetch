"""Bounded, read-only statistics on one validated local attachment; no cell values leave here.

Rows include inferred headings. The four disjoint counts exclude
those rows: explicit missing tokens, empty/padded cells, finite decimal literals
and everything else (including text, booleans, formulas and their caches).
XLSX numbers are counted as stored, not interpreted through display styles.
Column labels and replicate numbers are hints only, never evidence of design.
"""
import csv
import io
import math
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from net import Failure
from supp_columns import has_label, hints, summary_label
from supp_validate import validate

MAX_BYTES = 8 * 1024 * 1024
MAX_EXPANDED = 32 * 1024 * 1024
MAX_TABLES = 32
MAX_ROWS = 50_000
MAX_COLUMNS = 256
MAX_CELLS = 250_000
MAX_CHARS = 8192
PREVIEW = 6

_MISSING = {"na", "n/a", "n.a.", "#n/a", "nan", "null", "nd", "n.d.", "not detected",
            "not available", "缺测", "未检出"}
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")


def _limit(exceeded):
    if exceeded:
        raise Failure("summary_limit", "表格超出本地摘要的安全读取上限，未生成部分统计。")


def _kind(value):
    if value is None:  # A non-literal XLSX cell; do not use even its cached value.
        return "unparsed"
    if not value:
        return "empty"
    if value.casefold() in _MISSING:
        return "missing"
    if _NUMBER.fullmatch(value) and math.isfinite(float(value)):
        return "numeric"
    return "unparsed"


def _plain_text(value):
    return bool(value) and not value.startswith(("=", "+", "-", "@"))


_PAIRED = re.compile(rf"({_NUMBER.pattern})\s*(?:±|[+]/-)\s*({_NUMBER.pattern})")


def _headings(preview, width, spans):
    """Prefer a denser label row after a sparse title. Never skip a literal or formula."""
    depth = used = 0
    for pos, row in enumerate(preview, 1):
        if any(v != "" and (not _plain_text(v) or _kind(v) != "unparsed" or _PAIRED.fullmatch(v)
                            or re.match(r"[<>≤≥]\s*[+-]?[0-9.]", v)) for v in row):
            break
        filled = sum(bool(v) for v in row)
        if not filled:
            if used:
                break
            continue
        inherited = 0
        if used:
            band = any(start == depth and right > col for (start, col), (_, right) in spans.items())
            # Vertically merged labels are occupied but stored only at their origin.
            inherited = sum(1 for (start, col), (end, right) in spans.items()
                            if start < pos <= end and col == right and col <= width
                            and col <= len(preview[start - 1]) and preview[start - 1][col - 1]
                            and (col > len(row) or not row[col - 1]))
            if filled + inherited <= used or (not band and (used * 2 > width or not has_label(row))):
                break
        depth, used = pos, filled + inherited
    if not depth:
        return 0, [""] * width, {}, False
    headers = preview[depth - 1] + [""] * (width - len(preview[depth - 1]))
    parents, scoped = {}, set()
    # Propagate only explicit horizontal merge spans, never a guessed fill-right.
    # A title spanning the whole table is not a measurement label.
    for (start, col), (end, last) in sorted(spans.items()):
        if start >= depth or col > width or col > len(preview[start - 1]):
            continue
        label = preview[start - 1][col - 1]
        if not label:
            continue
        if col == last and end >= depth and not headers[col - 1]:
            scoped.add((start, col))
            headers[col - 1] = label
        elif col < last and end < depth and not (col == 1 and last >= width):
            scoped.add((start, col))
            for i in range(col, min(last, width) + 1):
                parents.setdefault(i, []).append(label)
    ambiguous = any((r, c) not in scoped and summary_label(value)
                    for r, row in enumerate(preview[:depth - 1], 1) for c, value in enumerate(row, 1))
    # Vertically merged headings can occupy an extra, otherwise blank, row.
    ends = [spans.get((depth, col), (depth, col))[0]
            for col, v in enumerate(headers, 1) if v]
    while depth < min(min(ends, default=depth), len(preview)) and all(v == "" for v in preview[depth]):
        depth += 1
    return depth, headers, parents, ambiguous


def _table(rows, index, remaining, spans=None):
    height = width = chars = 0
    counts = {"numeric": 0, "missing": 0, "unparsed": 0}
    preview = []
    numbers, text, paired = set(), set(), set()

    def count(row):
        for col, value in enumerate(row, 1):
            kind = _kind(value)
            if kind != "empty":
                counts[kind] += 1
            if kind == "numeric":
                numbers.add(col)
            elif kind == "unparsed" and value:
                # A formatted mean ± error is not one parseable decimal literal.
                match = _PAIRED.fullmatch(value)
                if match and all(math.isfinite(float(v)) for v in match.groups()):
                    paired.add(col)
                elif _plain_text(value):
                    text.add(col)

    for height, row in enumerate(rows, 1):
        width = max(width, len(row))
        _limit(height > MAX_ROWS or width > MAX_COLUMNS or height * width > remaining)
        # Repeated references to a single shared string may far exceed the XML size.
        for value in row:
            if value is not None:
                chars += len(value)
                _limit(len(value) > MAX_CHARS or chars > MAX_EXPANDED)
        row = [v.strip() if v is not None else None for v in row]
        if height <= PREVIEW:
            preview.append(row)
        else:
            count(row)
    # XLSX merge declarations follow sheetData. Keep only a bounded prefix until EOF.
    header_rows, headers, parents, ambiguous = _headings(preview, width, spans or {})
    for row in preview[header_rows:]:
        count(row)
    empty = (height - header_rows) * width - sum(counts.values())
    return {"index": index, "rows": height, "columns": width, "header_rows": header_rows,
            "empty": empty, **counts, **hints(headers, parents, numbers, text, paired, ambiguous)}


# Read only conventional OOXML workbook, sheet and shared-string parts. Never
# extract ZIP members, follow links, launch Office, or evaluate formulas.
_X = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def _position(ref):
    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", ref)
    if not match:
        raise ValueError
    column = 0
    for ch in match[1]:
        column = 26 * column + ord(ch) - ord("A") + 1
    return int(match[2]), column


def _merge(spans, ref):
    # No allocation proportional to an untrusted range: a title may span A:XFD.
    first, sep, last = ref.partition(":")
    if not sep:
        return
    row, col = _position(first)
    if row > PREVIEW or col > MAX_COLUMNS:
        return
    bottom, right = _position(last)
    if bottom < row or right < col or bottom > 1_048_576 or right > 16_384:
        raise ValueError
    for (r, c), (end, last_col) in spans.items():
        if row <= end and r <= bottom and col <= last_col and c <= right:
            raise ValueError
    spans[row, col] = bottom, right


def _nodes(book, part, path, spans=None):
    """Stream the requested elements; discard completed rows and irrelevant subtrees."""
    info = book.getinfo(part)
    with book.open(info) as source:
        raw = source.read(info.file_size + 1)
    if len(raw) != info.file_size:
        raise ValueError
    if b"\x00" in raw or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError
    tags = []
    count = subtree = 0
    seen_parent = False
    parser = ET.XMLParser(encoding="utf-8")
    for event, node in ET.iterparse(io.BytesIO(raw), events=("start-ns", "start", "end"), parser=parser):
        if event == "start-ns":
            _limit(len(node[1]) > 512)
        elif event == "start":
            if not tags and node.tag != path[0]:
                raise ValueError
            tags.append(node.tag)
            count += 1
            _limit(len(tags) > 64 or count > 750_000 or len(node.attrib) > 128)
            if spans is not None and tags == [_X + "worksheet", _X + "mergeCells", _X + "mergeCell"]:
                _merge(spans, node.attrib["ref"])
            if tags == path[:-1]:
                if seen_parent:
                    raise ValueError
                seen_parent = True
            if tags == path:
                subtree = count
            elif len(tags) > len(path) and tags[:len(path)] == path:
                _limit(count - subtree > 16_384)
        else:
            if tags == path:
                yield node
            if len(tags) <= len(path) or tags[:len(path)] != path:
                node.clear()
            tags.pop()
    if not seen_parent:
        raise ValueError


def _string(node):
    # Include rich text runs but not phonetic guides or extension metadata.
    return node.findtext(_X + "t") or "".join(t.text or "" for t in node.iterfind(_X + "r/" + _X + "t"))


def _cell(node, shared):
    kind = node.get("t", "n")
    if node.find(_X + "f") is not None:
        return None
    if kind == "inlineStr":
        inline = node.find(_X + "is")
        return _string(inline) if inline is not None else ""
    value = node.findtext(_X + "v", "")
    if kind == "s":
        if not re.fullmatch(r"[0-9]{1,9}", value):
            raise ValueError
        return shared[int(value)]
    if kind in ("n", "str") or (kind == "e" and value == "#N/A"):
        return value
    return None


def _rows(book, part, shared, spans=None):
    previous = 0
    for row in _nodes(book, part, [_X + "worksheet", _X + "sheetData", _X + "row"], spans):
        position = row.get("r", str(previous + 1))
        if not re.fullmatch(r"[1-9][0-9]{0,6}", position):
            raise ValueError
        number = int(position)
        _limit(number > MAX_ROWS)
        if number <= previous:
            raise ValueError
        for _ in range(previous + 1, number):
            yield []
        previous = number
        values = []
        for cell in row.iterfind(_X + "c"):
            column = len(values) + 1
            if "r" in cell.attrib:
                cell_row, column = _position(cell.attrib["r"])
                if cell_row != number:
                    raise ValueError
            _limit(column > MAX_COLUMNS)
            if column <= len(values):
                raise ValueError
            values.extend([""] * (column - len(values) - 1))
            values.append(_cell(cell, shared))
        yield values


def _xlsx(data):
    tables = []
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        parts = book.infolist()
        _limit(len(parts) > 512 or sum(p.file_size for p in parts) > MAX_EXPANDED)
        if any(p.flag_bits & 1 or p.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
               or p.filename.lower().endswith("vbaproject.bin") for p in parts):
            raise ValueError
        targets = {}
        for link in _nodes(book, "xl/_rels/workbook.xml.rels", [_PKG + "Relationships", _PKG + "Relationship"]):
            if link.get("Type") == _REL + "/worksheet":
                target = link.get("Target", "")
                if (link.get("TargetMode", "Internal") != "Internal" or link.get("Id") in targets
                        or not re.fullmatch(r"(?:/xl/)?worksheets/[A-Za-z0-9_-]+\.xml", target)):
                    raise ValueError
                targets[link.attrib["Id"]] = "xl/" + target.removeprefix("/xl/")
        sheets = []
        for sheet in _nodes(book, "xl/workbook.xml", [_X + "workbook", _X + "sheets", _X + "sheet"]):
            sheets.append(targets[sheet.attrib["{" + _REL + "}id"]])
            _limit(len(sheets) > MAX_TABLES)
        if not sheets or len(set(sheets)) != len(sheets):
            raise ValueError
        shared = []
        if "xl/sharedStrings.xml" in book.namelist():
            for entry in _nodes(book, "xl/sharedStrings.xml", [_X + "sst", _X + "si"]):
                value = _string(entry)
                _limit(len(shared) >= MAX_CELLS or len(value) > MAX_CHARS)
                shared.append(value)
        remaining = MAX_CELLS
        for index, part in enumerate(sheets, 1):
            spans = {}
            table = _table(_rows(book, part, shared, spans), index, remaining, spans)
            remaining -= table["rows"] * table["columns"]
            tables.append(table)
    return tables


def summarize(path: str | Path) -> dict:
    """Return only table/column indices (one-based), dimensions, counts and hints."""
    try:
        if str(path).replace("\\", "/").startswith("//"):
            raise ValueError
        path = Path(path)
        ext = path.suffix.lower()
        if ext not in {".xlsx", ".csv", ".tsv"}:
            raise Failure("summary_unsupported", "本地摘要仅支持 XLSX、UTF-8 CSV 和 TSV。")
        if path.is_symlink() or not path.is_file():
            raise ValueError
        with path.open("rb") as source:
            data = source.read(MAX_BYTES + 1)
        _limit(len(data) > MAX_BYTES)
        if ext == ".xlsx":
            try:
                validate(data, path.name)
            except Failure:
                raise ValueError from None
            return {"tables": _xlsx(data)}
        text = data.decode("utf-8-sig")
        if (not text.strip() or "\x00" in text or re.search(
                r"<\s*(?:!doctype|html|head|body|script|form|table)\b", text, re.I)):
            raise ValueError
        rows = csv.reader(io.StringIO(text, newline=""), delimiter="," if ext == ".csv" else "\t", strict=True)
        return {"tables": [_table(rows, 1, MAX_CELLS)]}
    except Failure:
        raise
    except Exception:
        # Codec, CSV, XML and ZIP errors can include the path, values or private URIs.
        raise Failure("summary_invalid", "无法安全读取该本地表格，请检查格式及编码。") from None
