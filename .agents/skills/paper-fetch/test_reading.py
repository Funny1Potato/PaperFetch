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
