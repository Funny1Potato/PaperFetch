"""Offline tests for print ordering, authorisation boundaries, and CLI receipts."""
import argparse
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import paper
from net import Failure

compute = True
try:
    import layout
    import reading
    from PIL import Image
except ModuleNotFoundError as exc:
    if exc.name not in ("lxml", "PIL", "pypdf"):
        raise
    compute = False

DOI = "10.1016/example.123"
BEFORE = '<para>Before <cross-ref refid="f1">Fig. 1</cross-ref>.</para>'
ANCHOR = '<para>Middle <float-anchor refid="f1"/>rest of sentence.</para>'
AFTER = '<para>Next <cross-ref refid="f1">Fig. 1</cross-ref>.</para>'
FIG = ('<figure id="f1"><label>Fig. 1</label><caption><simple-para>Original caption</simple-para>'
       '</caption><link locator="gr1"/></figure>')


def record(paras=BEFORE + ANCHOR + AFTER, floats=FIG, head="", objects=""):
    return (f"<full-text-retrieval-response><coredata><doi>{DOI}</doi></coredata>{objects}"
            f"<originalText><article><head><title>Test &amp; title</title>{head}</head>"
            f'<body><sections><section id="s1"><section-title>Body</section-title>{paras}'
            f"</section></sections></body><floats>{floats}</floats><tail/></article></originalText>"
            "</full-text-retrieval-response>").encode()


@unittest.skipUnless(compute, "Optional reading dependencies not present")
class TestReading(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.xml = self.tmp / "示例.xml"
        self.xml.write_bytes(record())
        jpg = BytesIO()
        Image.new("RGB", (32, 16), "teal").save(jpg, "JPEG")
        self.jpg = jpg.getvalue()
        obj = ('<object ref="gr1" category="high" type="IMAGE-HIGH-RES" '
               f'size="{len(self.jpg)}" width="32" height="16"/>')
        self.full = record(objects=obj)

    def html(self, **params):
        doc = layout.Layout(*layout.parse(record(**params)))
        doc.assets = {k: (self.tmp / (k + ".jpg"), 32, 16) for k in ("gr1", "gr2", "ga1")}
        page = doc.make()
        self.assertEqual(page.count('<figure id="f1">'), 1)
        return page, doc.counts

    def test_anchor_beats_earlier_citation_and_finishes_the_sentence(self):
        page, counts = self.html()
        self.assertLess(page.index("rest of sentence."), page.index("<figure"))
        self.assertLess(page.index("Original caption"), page.index("Next"))
        self.assertEqual(counts["anchored"], 1)

    def test_first_reference_wins_without_anchor(self):
        page, counts = self.html(paras=BEFORE + "<para>Middle</para>" + AFTER)
        self.assertLess(page.index("Before"), page.index("<figure"))
        self.assertLess(page.index("</figure>"), page.index("Middle"))
        self.assertEqual(counts["by_reference"], 1)

    def test_list_of_targets_uses_citation_order_not_float_storage_order(self):
        fig2 = FIG.replace("f1", "f2").replace("gr1", "gr2")
        page, counts = self.html(paras='<para><cross-refs refid="f2 f1">Both</cross-refs></para>' + AFTER,
                                 floats=FIG + fig2)
        self.assertLess(page.index('<figure id="f2"'), page.index('<figure id="f1"'))
        self.assertEqual(counts["figures"], 2)

    def test_abstract_and_table_stay_with_their_content(self):
        ga = FIG.replace("f1", "ga").replace("gr1", "ga1")
        head = f'<abstract class="graphical"><abstract-sec><display>{ga}</display></abstract-sec></abstract>'
        table = ('<table id="t"><label>Table 1</label><tgroup cols="2"><colspec colname="a"/>'
                 '<colspec colname="b"/><tbody><row><entry namest="a" nameend="b">Data</entry>'
                 '</row></tbody></tgroup></table>')
        page, _ = self.html(head=head, floats=FIG + table,
                            paras=ANCHOR + '<para>Table paragraph<float-anchor refid="t"/></para>' + AFTER)
        self.assertLess(page.index('<figure id="ga"'), page.index("<main>"))
        self.assertLess(page.index("Table paragraph"), page.index("<table>"))
        self.assertIn('colspan="2"', page)
        self.assertLess(page.index("</table>"), page.index("Next"))

    def test_unplaced_float_does_not_become_an_end_plate(self):
        with self.assertRaises(Failure) as err:
            self.html(paras="<para>No target</para>")
        self.assertEqual(err.exception.code, "unplaced_float")

    def test_xml_not_executable(self):
        page, _ = self.html(paras=ANCHOR + '<para>&lt;script&gt;<inter-ref href="file:///x">X</inter-ref></para>')
        self.assertNotIn("<script>", page)
        self.assertNotIn('href="file:', page)
        for data in (b"<!DOCTYPE x [<!ENTITY x SYSTEM 'file:///x'>]><x>&x;</x>", b"<article/>",
                     record().replace(b"f1", b'bad&amp;id')):
            with self.assertRaises(Failure):
                layout.parse(data)
        with self.assertRaises(Failure):
            self.html(floats=FIG.replace("gr1", "../gr1"))

    def test_credentialed_request_has_fixed_endpoint(self):
        root, doi = layout.parse(self.full)
        doc = layout.Layout(root, doi)
        with patch.object(reading.net, "get", return_value=self.jpg) as get:
            reading.images(doc, root, self.tmp, self.tmp, {"elsevier": "test", "insttoken": "demo"}, False)
            get.assert_called_once_with("https://api.elsevier.com/content/object/doi/" + DOI + "/ref/gr1/high",
                                        headers={"X-ELS-APIKey": "test", "X-ELS-Insttoken": "demo"},
                                        accept="image/jpeg", limit=32 * 1024 * 1024)
        self.assertEqual(doc.counts["downloaded_images"], 1)
        for w, h, size in [(33, 16, len(self.jpg)), (32, 16, len(self.jpg) - 1)]:
            with self.assertRaises(Failure):
                reading.verify_jpeg(self.jpg, w, h, size)

    def test_offline_missing_does_not_touch_credentials_network_or_old_pdf(self):
        self.xml.write_bytes(self.full)
        target = self.tmp / "示例 [阅读版].pdf"
        target.write_bytes(b"old")
        args = argparse.Namespace(command="convert", ids=[self.xml], output_dir=None, offline=True, overwrite=False)
        with patch.object(paper.vault, "load") as vault, patch.object(reading.net, "get") as get, \
                patch.object(reading, "browser", return_value="dummy"):
            self.assertEqual(paper.cli(args)["results"][0]["code"], "output_exists")
            args.overwrite = True
            self.assertEqual(paper.cli(args)["results"][0]["code"], "missing_image")
            vault.assert_not_called()
            get.assert_not_called()
        self.assertEqual(target.read_bytes(), b"old")
        self.assertEqual(self.xml.read_bytes(), self.full)


@unittest.skipUnless(compute, "Optional reading dependencies not present")
class TestReadingStructure(unittest.TestCase):
    # Structural reproductions only. Do not put licensed text or object records in fixtures.
    def render(self, paras, *, head="", floats=""):
        doc = layout.Layout(*layout.parse(record(paras=paras, head=head, floats=floats)))
        doc.assets["gr1"] = (Path.cwd() / "unused.jpg", 32, 16)
        return doc.make().split("<main>", 1)[1], doc.counts

    def test_definition_list_paragraph_totals(self):
        for doi, outer, definitions, total in (
                ("10.1016/j.fbio.2021.101473", 41, 29, 70),
                ("10.1016/j.scitotenv.2021.146454", 35, 11, 46)):
            with self.subTest(doi=doi):
                items = "".join(f"<def-term><italic>T{i}</italic></def-term>"
                                f"<def-description><para>D{i}</para></def-description>"
                                for i in range(definitions))
                body = "<para>Other</para>" * (outer - 1)
                body += f"<para>Start<def-list>{items}</def-list>End</para>"
                page, counts = self.render(body)
                self.assertEqual(counts["paragraphs"], total)
                self.assertIn("<p>Start</p><dl><dt><i>T0</i></dt><dd><p>D0</p></dd>", page)
                self.assertIn("</dl><p>End</p>", page)
                self.assertEqual(page.count("<dt>"), definitions)
                self.assertEqual(page.count("<dd>"), definitions)

    def test_nested_lists_count_and_anchor_the_innermost_paragraph(self):
        paras = ("<para>Intro<def-list><def-term>A</def-term><def-description>"
                 "<para>First<list><list-item><label>1.</label>" + ANCHOR +
                 "<para>Second</para></list-item></list></para><para>Third</para>"
                 "</def-description></def-list>After</para>")
        page, counts = self.render(paras, floats=FIG)
        self.assertEqual(counts["paragraphs"], 5)
        self.assertEqual(counts["anchored"], 1)
        self.assertIn("1. <p>Middle rest of sentence.</p><figure", page)
        self.assertIn("</figure><p>Second</p></li></ul><p>Third</p></dd>", page)
        self.assertEqual(page.count("<figure"), 1)

    def test_script_glyphs_in_body_and_caption(self):
        # 10.1016/j.ijbiomac.2019.10.128: nine in the body, four in captions.
        dot = '<sup><glyph name="rad"/></sup>'
        bonds = "".join(f'<glyph name="{key}"/>' for key in ("sbnd", "dbnd", "tbnd"))
        paras = ANCHOR + '<para>' + dot * 9 + bonds + '<inf><glyph name="pent"/></inf></para>'
        page, _ = self.render(paras, floats=FIG.replace("Original caption", dot * 4))
        self.assertEqual(page.count("<sup>•</sup>"), 13)
        self.assertIn("–=≡<sub>⬠</sub>", page)

    def test_aligned_equation_preserves_both_sides_and_empty_leading_cell(self):
        # 10.1016/j.jff.2015.10.022: one direct mark per row, second at the start.
        body = ('<para><math xmlns="http://www.w3.org/1998/Math/MathML"><mtable>'
                '<mtr><mtd><maligngroup/><mi>A</mi><mo>=</mo><malignmark/><mi>B</mi></mtd></mtr>'
                '<mtr><mtd><maligngroup/><malignmark edge="right"/><mtext> C &amp; D </mtext>'
                '<mo>+</mo><mi>E</mi></mtd></mtr></mtable></math></para>')
        page, counts = self.render(body)
        self.assertEqual(counts["math"], 1)
        self.assertEqual(page.count('<mtd class="eq-after">'), 2)
        self.assertIn('<mi>A</mi><mo>=</mo></mtd><mtd class="eq-after"><mi>B</mi>', page)
        self.assertIn('<mtd class="eq-before"></mtd><mtd class="eq-after"><mtext> C &amp; D </mtext>', page)
        self.assertIn("<mo>+</mo><mi>E</mi>", page)

    def test_inline_alignment_mark_retains_escaped_tail_but_no_event_attributes(self):
        body = ('<para><math><mn>10<malignmark edge="right" onclick="unsafe()"/>.02</mn>'
                '<mtext>&lt;sample&gt;</mtext></math></para>')
        page, _ = self.render(body)
        self.assertIn("<mn>10.02</mn>", page)
        self.assertNotIn("unsafe()", page)
        self.assertIn("&lt;sample&gt;", page)

    def test_invalid_marker_or_glyph_or_list_still_fails(self):
        for xml, reason in (
                ('<math><malignmark edge="bad"/></math>', "invalid_alignment_edge"),
                ("<math><malignmark><mn>9</mn></malignmark></math>", "nonempty_alignment_marker"),
                ("<math><maligngroup>lost</maligngroup></math>", "nonempty_alignment_marker"),
                ("<math><mystery/></math>", "unknown_mathml"),
                ('<glyph name="rad">lost</glyph>', "nonempty_glyph"),
                ("<def-list><def-term>A</def-term></def-list>", "missing_definition_description"),
                ("<def-list><def-description>B</def-description></def-list>", "invalid_definition_item")):
            with self.subTest(reason=reason):
                err = paper.safe_call(self.render, f"<para>{xml}</para>")
                self.assertEqual(err["code"], "unsupported_structure")
                self.assertEqual(err["diagnostic"]["reason"], reason)

    def test_missing_and_duplicate_nodes_cannot_cancel(self):
        skipped = "<para>Outside<unhandled><para>Hidden</para></unhandled></para>"
        err = paper.safe_call(self.render, skipped)
        info = err["diagnostic"]
        self.assertEqual(err["code"], "unsupported_structure")
        self.assertEqual((info["check"], info["expected"], info["actual"]), ("paragraphs", 2, 1))
        self.assertTrue(info["xml_path"].endswith("/para[1]/unhandled[1]/para[1]"))
        self.assertNotIn("Hidden", str(err))
        doc = layout.Layout(*layout.parse(record(paras="<para>A</para><para>B</para>", floats="")))
        para = layout.first(doc.body, "para")
        doc.paragraph(para)
        self.assertEqual(paper.safe_call(doc.paragraph, para)["diagnostic"]["reason"], "duplicate_render")

    def test_cli_batch_reports_indexed_node_and_difference_without_content(self):
        xml = ('<para>Text</para><para id="secret-id">Private<sup><glyph name="notKnown"/></sup></para>')
        head = "<unknown><para>Not rendered</para></unknown>"
        with tempfile.TemporaryDirectory() as tmp, patch.object(reading, "browser", return_value="dummy"), \
                patch.object(reading, "print_pdf") as printer, patch.object(paper.vault, "load") as vault:
            a, b = Path(tmp) / "a.xml", Path(tmp) / "b.xml"
            a.write_bytes(record(paras=xml, floats=""))
            b.write_bytes(record(paras="<para>Body</para>", floats="", head=head))
            results = paper.cli(paper.parse_args(["convert", str(a), str(b), "--offline"]))["results"]
            self.assertEqual([r["code"] for r in results], ["unsupported_structure"] * 2)
            first, second = (r["diagnostic"] for r in results)
            self.assertEqual((first["node"], first["glyph"]), ("glyph", "notKnown"))
            self.assertTrue(first["xml_path"].endswith("/section[1]/para[2]/sup[1]/glyph[1]"))
            self.assertIn(first["xml_path"], results[0]["message"])
            self.assertEqual((second["check"], second["expected"], second["actual"]), ("paragraphs", 2, 1))
            self.assertTrue(second["xml_path"].endswith("/head[1]/unknown[1]/para[1]"))
            for value in ("Private", "secret-id", "Not rendered", tmp):
                self.assertNotIn(value, str(results))
            printer.assert_not_called()
            vault.assert_not_called()


class TestReadingCli(unittest.TestCase):
    def test_pdf_passthrough_and_elsevier_xml_conversion(self):
        args = argparse.Namespace(command="download", ids=[DOI, DOI], source="auto", format="auto",
                                  refresh=False, reading_pdf=True)
        native = {"ok": True, "source": "pmc", "format": "pdf", "path": "original.pdf"}
        xml = {"ok": True, "source": "elsevier", "format": "xml", "id": DOI, "path": "file.xml", "attempts": []}
        with patch.object(paper.vault, "load", return_value={}), patch.object(paper, "Fetch") as fetch, \
                patch.object(paper, "reading_copy", return_value={"ok": True, "edition": "reading"}) as conv:
            fetch.return_value.run.side_effect = [native, xml]
            result = paper.cli(args)
            self.assertEqual(result["successes"], 2)
            self.assertEqual(result["results"][0]["path"], "original.pdf")
            self.assertEqual(result["results"][1]["download"], xml)
            conv.assert_called_once_with("file.xml", {}, reuse=True)

    def test_stop_after_image_rate_limit(self):
        args = argparse.Namespace(command="convert", ids=["1.xml", "2.xml"], offline=False,
                                  overwrite=False, output_dir=None)
        with patch.object(paper.vault, "load", return_value={}), \
                patch.object(paper, "reading_copy", side_effect=Failure("http_429", "limited")) as conv:
            result = paper.cli(args)
            self.assertFalse(result["ok"])
            self.assertEqual(result["not_attempted"], 1)
            conv.assert_called_once()
