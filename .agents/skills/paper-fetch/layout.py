"""Elsevier structured XML → print document. Never trust markup or links in input."""
from collections import Counter, defaultdict
from html import escape as esc
import math
from pathlib import Path
import re
import unicodedata
from urllib.parse import quote

from lxml import etree as ET

from net import Failure


# Elsevier Science Grid Bo0/Bo1: radical dot and pentagon. These are print
# equivalents, not assigned entity code points. Keep the surrounding sup/inf.
GLYPHS = {"sbnd": "–", "dbnd": "=", "tbnd": "≡", "rad": "•", "pent": "⬠"}
BLOCKS = {"display", "list", "def-list", "formula"}


def tag(node):
    return node.tag.rsplit("}", 1)[-1] if isinstance(node.tag, str) else ""


def allof(node, name):
    return [x for x in node.iter() if tag(x) == name] if node is not None else []


def first(node, name):
    return next((x for x in node.iter() if tag(x) == name), None) if node is not None else None


def subs(node, name):
    return [x for x in node if tag(x) == name] if node is not None else []


def sub(node, name):
    return next((x for x in node if tag(x) == name), None) if node is not None else None


def attr(node, name):
    if node is None:
        return ""
    return next((v for k, v in node.attrib.items() if k.rsplit("}", 1)[-1] == name), "")


def flat(value):
    return " ".join((value or "").split())


def txt(node):
    return flat("".join(node.itertext())) if node is not None else ""


def ident(node):
    return attr(node, "id")


def lab(node):
    return txt(sub(node, "label"))


def href(target, label):
    return f'<a href="{esc(target)}">{label}</a>'


def doi_link(doi):
    return href("https://doi.org/" + quote(doi, safe="/():.-_"), esc(doi))


def xml_path(node):
    """Local names and one-based sibling ordinals only; never include text, IDs or URIs."""
    parts = []
    while node is not None:
        name = tag(node)
        index = 1 + sum(tag(s) == name for s in node.itersiblings(preceding=True))
        parts.append(f"{name[:64]}[{index}]")
        node = node.getparent()
    return "/" + "/".join(reversed(parts))


def unsupported(node, reason, *, check=None, expected=None, actual=None):
    path = xml_path(node)
    info = {"reason": reason, "node": tag(node)[:64], "xml_path": path}
    detail = reason
    if check is not None:
        info.update(check=check, expected=expected, actual=actual)
        detail = f"{check}：预期 {expected}，实际 {actual}"
    if reason == "unknown_glyph" and re.fullmatch(r"[A-Za-z][A-Za-z0-9.-]{0,31}", attr(node, "name")):
        info["glyph"] = attr(node, "name")
        detail += ": " + info["glyph"]
    raise Failure("unsupported_structure", f"XML 结构不支持无损转排（{detail}），位置：{path}。已保留原文件。",
                  diagnostic=info) from None


def parse(data):
    if b"<!ENTITY" in data.upper() or b"\0" in data:
        raise Failure("unsafe_xml", "不支持自定义实体或此 XML 编码。")
    parser = ET.XMLParser(resolve_entities=False, load_dtd=False, no_network=True,
                          remove_comments=True, remove_pis=True, recover=False)
    try:
        root = ET.fromstring(data, parser)
    except (ET.XMLSyntaxError, ValueError, LookupError):
        raise Failure("invalid_xml", "XML 无法解析。") from None
    article = first(sub(root, "originalText"), "article")
    core = sub(root, "coredata")
    doi = txt(sub(core, "doi"))
    if (tag(root) != "full-text-retrieval-response" or article is None
            or sub(article, "head") is None or not txt(sub(sub(article, "head"), "title"))
            or not allof(sub(article, "body"), "para")):
        raise Failure("not_elsevier_article", "仅支持含结构化正文的 Elsevier Article Retrieval XML。")
    if (not re.fullmatch(r"10\.[0-9]{4,9}/[A-Za-z0-9._;()/:-]{1,280}", doi)
            or {"", ".", ".."}.intersection(doi.split("/"))):
        raise Failure("invalid_id", "缺少有效的文章 DOI。")
    other = txt(sub(sub(article, "item-info"), "doi"))
    if other and doi.casefold() != other.casefold():
        raise Failure("wrong_article", "元数据与文章的 DOI 不一致。")
    # IDs are interpolated as local anchors only. Reject malformed IDs, never repair by truncation.
    for x in article.iter():
        if ident(x) and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", ident(x)):
            unsupported(x, "invalid_id")
    return root, doi


def locator(node):
    key = attr(sub(node, "link"), "locator")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", key):
        raise Failure("invalid_locator", "插图缺少有效的对象编号。")
    return key


def placement(body, floats):
    """Collect all anchors before resolving any references. Emit each float exactly once."""
    by_id = {}
    for obj in floats:
        key = ident(obj)
        if not key or key in by_id:
            unsupported(obj, "invalid_float_id")
        by_id[key] = obj
    anchors, mentions = {}, {}
    for order, marker in enumerate(body.iter()):
        name = tag(marker)
        if name not in ("float-anchor", "cross-ref", "cross-refs"):
            continue
        # A list inside a paragraph can have paragraphs of its own. The nearest
        # paragraph owns the marker, not the first ancestor visited in a tree walk.
        para = next((x for x in marker.iterancestors() if tag(x) == "para"), None)
        if para is None:
            continue
        target = anchors if name == "float-anchor" else mentions
        for offset, key in enumerate(attr(marker, "refid").split()):
            target.setdefault(key.lstrip("#"), (order, offset, para))
    planned, counts = defaultdict(list), Counter()
    for key, node in by_id.items():
        pos = anchors.get(key, mentions.get(key))
        if pos is None:
            raise Failure("unplaced_float", "存在既没有段落锚点也没有正文引用的图表，未将它猜放在文末。")
        counts["anchored" if key in anchors else "by_reference"] += 1
        planned[pos[2]].append((pos[:2], node))
    return {p: [x for _, x in sorted(items, key=lambda t: t[0])] for p, items in planned.items()}, counts


def aligned_equations(table):
    """A single alignment point per row can be typeset as two flush MathML columns."""
    for row in table:
        if tag(row) != "mtr" or len(row) != 1 or tag(row[0]) != "mtd":
            return False
        cell = row[0]
        if len(subs(cell, "malignmark")) != 1 or any(
                tag(x) == "maligngroup" and i != 0 for i, x in enumerate(cell)):
            return False
    return bool(len(table))


def mathml(node, *, align=False):
    name = tag(node)
    if name in ("maligngroup", "malignmark"):
        if len(node) or (node.text or "").strip():
            unsupported(node, "nonempty_alignment_marker")
        if name == "malignmark" and node.get("edge", "left") not in ("left", "right"):
            unsupported(node, "invalid_alignment_edge")
        # Both markers have zero width. Emitting an unknown element inside mn/mi
        # makes Chromium break the token across lines. Its tail belongs to the parent.
        return ""
    if name not in ("math mi mn mo mfrac msup mrow msqrt mtable mtr mtd mtext mspace msub "
                    "msubsup mover munder munderover menclose mstyle mroot mpadded mfenced").split():
        unsupported(node, "unknown_mathml")
    attrs = "".join(f' {k}="{esc(v)}"' for k, v in node.attrib.items()
                    if k in ("mathvariant", "stretchy", "width", "displaystyle", "open", "close"))
    if name == "mtable":
        align = aligned_equations(node)
    parts = [esc(node.text or "")]
    before = None
    for x in node:
        parts.append(mathml(x, align=align and name in ("mtable", "mtr")))
        if align and name == "mtd" and tag(x) == "malignmark":
            before, parts = "".join(parts), []
        parts.append(esc(x.tail or ""))
    inner = "".join(parts)
    if before is not None:
        return (f'<mtd{attrs} class="eq-before">{before}</mtd>'
                f'<mtd{attrs} class="eq-after">{inner}</mtd>')
    return f"<{name}{attrs}>{inner}</{name}>"


class Layout:
    def __init__(self, root, doi):
        self.doi = doi
        self.core = sub(root, "coredata")
        self.article = first(sub(root, "originalText"), "article")
        self.head, self.body, self.tail = (sub(self.article, k) for k in ("head", "body", "tail"))
        self.title = txt(sub(self.head, "title"))
        self.journal = txt(sub(self.core, "publicationName"))
        self.floats = list(sub(self.article, "floats")) if sub(self.article, "floats") is not None else []
        for obj in self.floats:
            if tag(obj) not in ("figure", "table"):
                unsupported(obj, "unknown_float")
        self.plan, self.counts = placement(self.body, self.floats)
        self.rendered = set()
        self.graphical = allof(self.head, "figure")
        self.refs = allof(self.tail, "bib-reference")
        self.images = [x for x in self.article.iter() if tag(x) in ("figure", "inline-figure")
                       or (tag(x) == "biography" and sub(x, "link") is not None)]
        self.assets = {}
        self.drawn, self.bookmarks = [], []
        self.section_count = 0
        self.keys = {ident(x) for x in self.article.iter() if ident(x) and tag(x) in
                     ("section", "affiliation", "correspondence", "footnote", "bib-reference",
                      "figure", "table", "table-footnote", "formula", "e-component")}

    def count(self, node, key):
        if node in self.rendered:
            unsupported(node, "duplicate_render", check=key, expected=1, actual=2)
        self.rendered.add(node)
        self.counts[key] += 1

    def image(self, node, cls, style=""):
        key = locator(node)
        path, width, height = self.assets[key]
        self.drawn.append(key)
        return (f'<img src="{esc(path.as_uri())}" alt="{key}" class="{cls}" '
                f'width="{width}" height="{height}" style="{style}">')

    def inline(self, node):
        if node is None:
            return ""
        return esc(node.text or "") + "".join(self.token(x) + esc(x.tail or "") for x in node)

    def token(self, x):
        name = tag(x)
        if name == "math":
            self.count(x, "math")
            return mathml(x)
        if name == "inline-figure":
            return self.image(x, "inlineimg")
        if name == "glyph":
            if len(x) or (x.text or "").strip():
                unsupported(x, "nonempty_glyph")
            glyph = GLYPHS.get(attr(x, "name"))
            if glyph is None:
                unsupported(x, "unknown_glyph")
            return glyph
        if name in ("hsp", "float-anchor"):
            return "&thinsp;" if name == "hsp" else ""
        if name == "def-list":
            return self.definitions(x)
        if name == "list":
            items = (f"<li>{self.inline(y)}</li>" for y in subs(x, "list-item"))
            return "<ul>" + "".join(items) + "</ul>"
        if name == "label" and tag(x.getparent()) == "list-item":
            return self.inline(x) + " "
        if name == "para" and tag(x.getparent()) in ("list-item", "def-description"):
            return self.paragraph(x)
        if name == "display":
            return "".join(self.token(y) for y in x)
        if name == "formula":
            size = 10 if len(txt(x)) > 50 else 11.8
            eq = "".join(self.token(y) for y in x if tag(y) != "label")
            return (f'<div id="{ident(x)}" class="equation" style="font-size:{size}pt">'
                    f'<span class="label">{esc(lab(x))}</span>{eq}</div>')
        if name == "e-component":
            self.counts["supplements"] += 1
            cap = self.inline(sub(x, "caption"))
            return (f'<div id="{ident(x)}" class="aside">{esc(lab(x))} {cap} '
                    f'Supplementary file not included. {doi_link(self.doi)}</div>')
        content = self.inline(x)
        mark = {"italic": "i", "bold": "b", "inf": "sub", "sup": "sup", "underline": "u",
                "monospace": "code"}.get(name)
        if mark:
            return f"<{mark}>{content}</{mark}>"
        if name == "small-caps":
            return f'<span class="sc">{content}</span>'
        if name in ("cross-ref", "cross-refs"):
            for key in attr(x, "refid").split():
                if key.lstrip("#") in self.keys:
                    return href("#" + key.lstrip("#"), content)
        if name == "inter-ref" and attr(x, "href").startswith("https://doi.org/"):
            return href(attr(x, "href"), content)
        return content

    def definitions(self, node):
        # Elsevier uses adjacent term/description elements, not a wrapper per pair.
        if (node.text or "").strip() or not len(node):
            unsupported(node, "invalid_definition_list")
        parts = ["<dl>"]
        for child in node:
            name = tag(child)
            if (child.tail or "").strip():
                unsupported(child, "unexpected_definition_text")
            if name == "def-term":
                parts.append(f"<dt>{self.inline(child)}</dt>")
            elif name == "def-description" and len(parts) > 1:
                parts.append(f"<dd>{self.inline(child)}</dd>")
            else:
                unsupported(child, "invalid_definition_item")
        if tag(node[-1]) != "def-description":
            unsupported(node[-1], "missing_definition_description")
        return "".join(parts) + "</dl>"

    def paragraph(self, node):
        self.count(node, "paragraphs")
        parts, text = [], esc(node.text or "")
        for child in node:
            if tag(child) in BLOCKS:
                if text.strip():
                    parts.append(f"<p>{text}</p>")
                parts.append(self.token(child))
                text = ""
            else:
                text += self.token(child)
            text += esc(child.tail or "")
        if text.strip():
            parts.append(f"<p>{text}</p>")
        # An anchor can occur mid-sentence. Finish the paragraph before inserting the float.
        group = self.plan.get(node, [])
        for obj in group:
            parts.append(self.figure(obj) if tag(obj) == "figure" else self.table(obj))
        return "".join(parts)

    def section(self, node, level=2):
        title = sub(node, "section-title")
        result = []
        if title is not None:
            self.section_count += 1
            sid = ident(node) or f"section-{self.section_count}"
            heading = flat(lab(node) + " " + txt(title))
            if level == 2:
                self.bookmarks.append((heading, sid, False))
            h = min(level, 6)
            prefix = f'<span class="num">{esc(lab(node))}</span>' if lab(node) else ""
            result.append(f'<h{h} id="{sid}">{prefix}{self.inline(title)}</h{h}>')
        for child in node:
            name = tag(child)
            if name in ("section-title", "label"):
                continue
            if name == "para":
                result.append(self.paragraph(child))
            elif name in ("section", "sections", "conflict-of-interest", "acknowledgment", "appendices",
                          "acknowledgments", "appendix", "data-availability", "author-contributions"):
                result.append(self.section(child, level + int(title is not None)))
            elif name in BLOCKS:
                result.append(self.token(child))
            else:
                unsupported(child, "unknown_section_child")
        return "".join(result)

    def figure(self, node, graphical=False):
        key = ident(node) or f"abstract-{len(self.bookmarks)}"
        label = "Graphical abstract" if graphical else lab(node) or "Figure"
        self.bookmarks.append((label, key, True))
        self.count(node, "graphical_abstracts" if graphical else "figures")
        caption = sub(node, "caption")
        lines = subs(caption, "simple-para")
        content = "".join(f"<p>{self.inline(p)}</p>" for p in lines) or self.inline(caption)
        # Reserve space for the caption, constrain tall panels, never distort the source ratio.
        _, w, h = self.assets[locator(node)]
        estimate = math.ceil(len(txt(caption)) / 90) + len(lines)
        height = min(99 if graphical else 158, max(72, 204 - 5 * estimate))
        width = min(146 if graphical else 165, height * w / h, w * 0.19)
        img = self.image(node, "full", f"width:{width:.2f}mm;height:auto")
        return (f'<figure id="{key}"><div class="image">{img}</div>'
                f'<figcaption class="caption"><strong>{esc(label)}</strong>{content}</figcaption></figure>')

    def table(self, node):
        if len(subs(node, "tgroup")) != 1:
            unsupported(node, "table_groups", check="tgroup", expected=1, actual=len(subs(node, "tgroup")))
        group = sub(node, "tgroup")
        try:
            cols = int(attr(group, "cols"))
        except ValueError:
            unsupported(group, "invalid_column_count")
        if not 1 <= cols <= 40:
            unsupported(group, "invalid_column_count")
        self.count(node, "tables")
        names = {x.get("colname"): i for i, x in enumerate(subs(group, "colspec"))}
        key, label = ident(node), lab(node) or "Table"
        self.bookmarks.append((label, key, True))
        weights = [5.0] * cols
        rows = []
        for part, cell_tag in (("thead", "th"), ("tbody", "td")):
            covered = [0] * cols
            rows.append(f"<{part}>")
            for row in subs(sub(group, part), "row"):
                col = 0
                self.count(row, "rows")
                rows.append("<tr>")
                for cell in subs(row, "entry"):
                    while col < cols and covered[col]:
                        col += 1
                    name = cell.get("namest") or cell.get("colname")
                    try:
                        start = names[name] if name else col
                        end = names[cell.get("nameend")] + 1 if cell.get("nameend") else start + 1
                        span = int(cell.get("morerows", 0)) + 1
                    except (KeyError, ValueError):
                        unsupported(cell, "invalid_cell_span")
                    if not (col <= start < end <= cols and 1 <= span <= 65534) or any(covered[start:end]):
                        unsupported(cell, "invalid_cell_span")
                    for j in range(col, start):
                        if not covered[j]:
                            rows.append(f"<{cell_tag}></{cell_tag}>")
                    covered[start:end] = [span] * (end - start)
                    weight = min(110, len(txt(cell))) / (end - start)
                    if first(cell, "inline-figure") is not None:
                        weight = max(weight, 68)
                    for j in range(start, end):
                        weights[j] = max(weights[j], weight)
                    cl = "group" if cell.get("role") in ("rowgroup", "colgroup") else ""
                    rows.append(f'<{cell_tag} class="{cl}" colspan="{end-start}" rowspan="{span}">'
                                f"{self.inline(cell)}</{cell_tag}>")
                    col = end
                for j in range(col, cols):
                    if not covered[j]:
                        rows.append(f"<{cell_tag}></{cell_tag}>")
                covered = [max(c - 1, 0) for c in covered]
                rows.append("</tr>")
            rows.append(f"</{part}>")
        weights = [math.sqrt(v) for v in weights]
        widths = "".join(f'<col style="width:{100*v/sum(weights):.3f}%">' for v in weights)
        notes = "".join(f'<div class="meta" id="{ident(x)}"><b>{esc(lab(x))}</b> '
                        f'{self.inline(sub(x, "note-para"))}</div>' for x in subs(node, "table-footnote"))
        mode = "wide dense" if cols >= 5 else ""
        caption = self.inline(sub(node, "caption"))
        return (f'<div class="tabledata {mode}" id="{key}"><div class="caption">'
                f'<strong>{esc(label)}</strong> &nbsp; {caption}</div><table><colgroup>{widths}</colgroup>'
                + "".join(rows) + "</table>" + notes + "</div>")

    def front(self):
        authors, notes = [], []
        note_tags = {"affiliation": "textfn", "footnote": "note-para", "correspondence": "text"}
        for group in subs(self.head, "author-group"):
            for node in group:
                name = tag(node)
                if name in ("author", "collaboration"):
                    who = " ".join(self.inline(y) for y in node if tag(y) in
                                   ("given-name", "surname", "suffix", "text")) or esc(txt(node))
                    marks = ", ".join(self.token(y) for y in subs(node, "cross-ref"))
                    authors.append(who + marks)
                elif name in note_tags:
                    note = " ".join(self.inline(y) for y in subs(node, note_tags[name]))
                    note = note or esc(txt(sub(node, "source-text")))
                    notes.append(f'<div class="aff" id="{ident(node)}"><b>{esc(lab(node))}</b> {note}</div>')
        self.notes = "".join(notes)
        details = [txt(sub(self.core, x)) for x in ("publicationName", "coverDate", "volume", "article-number")]
        if details[2]:
            details[2] = "Vol. " + details[2]
        source = " &nbsp; / &nbsp; ".join(esc(x) for x in details if x)
        parts = [f'<div class="intro" id="top">{source}</div>',
                 "<h1>" + self.inline(sub(self.head, "title")) + "</h1>",
                 '<div class="author">' + " &nbsp;·&nbsp; ".join(authors) + "</div>",
                 f'<div class="meta"><b>DOI</b> &nbsp;{doi_link(self.doi)} · Reformatted from Elsevier XML</div>']
        for abstract in subs(self.head, "abstract"):
            if abstract.get("class") == "graphical" or first(abstract, "figure") is not None:
                continue
            parts.append('<div class="abstract"><h2>' + (esc(txt(sub(abstract, "section-title")))
                                                         or "Abstract") + "</h2>")
            for sec in subs(abstract, "abstract-sec") or [abstract]:
                if sec is not abstract and sub(sec, "section-title") is not None:
                    parts.append("<h3>" + self.inline(sub(sec, "section-title")) + "</h3>")
                for p in subs(sec, "simple-para"):
                    parts.append("<p>" + self.inline(p) + "</p>")
            parts.append("</div>")
        for group in subs(self.head, "keywords"):
            title = self.inline(sub(group, "section-title")) or "Keywords"
            terms = [" / ".join(self.inline(y) for y in allof(x, "text")) or esc(txt(x))
                     for x in subs(group, "keyword")]
            parts.append(f'<div class="keyword"><b>{title}</b> &nbsp;' + " · ".join(terms) + "</div>")
        parts.extend(self.figure(x, graphical=True) for x in self.graphical)
        return "".join(parts)

    def author_info(self):
        self.bookmarks.append(("Author information", "authorinfo", False))
        info = ['<div class="affiliations" id="authorinfo"><h2>Author information</h2>', self.notes]
        for bio in subs(self.tail, "biography"):
            portrait = self.image(bio, "portrait") if sub(bio, "link") is not None else ""
            text = " ".join(self.inline(p) for p in subs(bio, "simple-para"))
            info.append(f'<div class="bio"><div>{portrait}</div><div>{text}</div></div>')
        cp = txt(sub(self.core, "copyright")) or txt(first(sub(self.article, "item-info"), "copyright"))
        info.append(f'<div class="meta">{esc(cp)}</div></div>')
        return "".join(info)

    def reference(self, node, index):
        # Keep source-text when complete. Some records carry only a partial source string.
        source = txt(sub(node, "source-text"))
        ref = sub(node, "reference")
        host, con = sub(ref, "host"), sub(ref, "contribution")
        doi, year = txt(first(host, "doi")), txt(first(host, "date"))
        title = txt(sub(con, "title"))
        values = [title, txt(first(con, "surname")), year]
        if ref is None:
            val = self.inline(first(node, "textref")) or esc(source)
        elif len(source) >= 42 and all(compact(v) in compact(source) for v in values):
            val = esc(source)
        else:
            names = []
            authors = sub(con, "authors")
            if authors is not None:
                for y in authors:
                    if tag(y) == "author":
                        names.append(flat(" ".join(txt(sub(y, k)) for k in ("given-name", "surname", "suffix"))))
                    else:
                        names.append("et al." if tag(y) == "et-al" else txt(y))
            pages = [txt(first(host, k)) for k in ("first-page", "last-page")]
            pg = "–".join(filter(None, pages)) or txt(first(host, "article-number"))
            where = [txt(first(host, k)) for k in ("title", "volume-nr")] + [pg]
            issue = txt(first(host, "issue-nr"))
            if issue:
                where[1] += f"({issue})"
            where += [txt(first(host, k)) for k in ("publisher", "inter-ref")]
            parts = [", ".join(names), f"({year})" if year else "", title,
                     ", ".join(filter(None, where)), txt(sub(ref, "comment"))]
            val = esc(". ".join(v.rstrip(".") for v in parts if v) + ".")
            if len(val) < 34 and len(source) > len(val):
                val = esc(source)
        if re.fullmatch(r"10\.[0-9]{4,9}/[^\s]+", doi) and compact(doi) not in compact(val):
            val += f' &nbsp;<span class="refdoi">{doi_link(doi)}</span>'
        if len(val.strip()) < 3:
            unsupported(node, "incomplete_reference")
        self.counts["references"] += 1
        return f'<div class="entry" id="{ident(node)}"><span class="idx">{index:02d}</span>{val}</div>'

    def verify_structure(self):
        expected = Counter(locator(x) for x in self.images)
        drawn = Counter(self.drawn)
        if expected != drawn:
            key = next(iter((expected - drawn) or (drawn - expected)))
            node = next((x for x in self.images if locator(x) == key), self.article)
            unsupported(node, "image_mismatch", check="image_occurrences",
                        expected=expected[key], actual=drawn[key])
        # Match source nodes as well as totals: a duplicate must never mask an omission.
        for key, nodes, actual in (
                ("rows", allof(self.article, "row"), self.counts["rows"]),
                ("math", allof(self.article, "math"), self.counts["math"]),
                ("floats", self.floats, self.counts["tables"] + self.counts["figures"]),
                ("paragraphs", allof(self.body, "para") + allof(self.head, "para"), self.counts["paragraphs"])):
            missing = next((x for x in nodes if x not in self.rendered), None)
            if missing is not None or actual != len(nodes):
                unsupported(missing if missing is not None else self.article, "count_mismatch",
                            check=key, expected=len(nodes), actual=actual)

    def make(self):
        css = Path(__file__).with_name("reading.css").read_text(encoding="utf-8")
        # Only the journal name enters a CSS string. Keep markup and CSS syntax out.
        journal = re.sub(r"[^\w .,:&()–-]", "", self.journal)[:62]
        css = css.replace("@@JOURNAL@@", journal)
        csp = "default-src 'none'; img-src file:; style-src 'unsafe-inline'; base-uri 'none'"
        page = ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
                f'<meta http-equiv="Content-Security-Policy" content="{csp}">'
                f"<title>{esc(self.title)}</title><style>{css}</style></head><body>")
        front = self.front()
        main = self.section(self.body)
        for block in subs(self.head, "data-availability"):
            main += self.section(block)
        main += self.author_info()
        if self.refs:
            self.bookmarks.append(("References", "bibliography", False))
            main += '<div id="bibliography" class="bibliography"><h2>References</h2>'
            main += "".join(self.reference(x, i) for i, x in enumerate(self.refs, 1)) + "</div>"
        self.verify_structure()
        # Explicit anchors let Chromium expose print-page destinations including fallback figures.
        links = "".join(href("#" + key, esc(text)) for text, key, _ in self.bookmarks)
        return page + front + '<nav class="map">' + links + "</nav><main>" + main + "</main></body></html>"


def compact(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text).casefold() if c.isalnum())
