"""Local cache tests: synthesize the print job; run the real PDF finalizer and verifier."""
from argparse import Namespace
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import paper
from net import Failure

try:
    import reading
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
except ModuleNotFoundError as exc:
    if exc.name not in ("lxml", "PIL", "pypdf"):
        raise
    reading = None

DOI = "10.1016/example.cache"
XML = (f"<full-text-retrieval-response><coredata><doi>{DOI}</doi></coredata>"
       "<originalText><article><head><title>Synthetic title</title></head>"
       '<body><para>Example paragraph<float-anchor refid="t"/></para></body>'
       '<floats><table id="t"><tgroup cols="1"><tbody><row><entry>Data</entry></row></tbody>'
       "</tgroup></table></floats></article></originalText></full-text-retrieval-response>").encode()


def synthetic_print(exe, work, html):
    writer = PdfWriter()
    page = writer.add_blank_page(width=500, height=700)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page["/Resources"][NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
    text = DecodedStreamObject()
    text.set_data(f"BT /F1 12 Tf 40 600 Td ({DOI}) Tj ET".encode())
    page.replace_contents(text)
    for name in ("authorinfo", "t"):
        writer.add_named_destination(name, 0)
    pdf = work / "printed.pdf"
    writer.write(pdf)
    return pdf


@unittest.skipIf(reading is None, "Optional reading dependencies not present")
class TestReadingCache(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(patch.dict(os.environ, {"LOCALAPPDATA": str(root)}))
        self.get = stack.enter_context(patch.object(reading.net, "get", side_effect=AssertionError("network")))
        self.browser = stack.enter_context(patch.object(reading, "browser", return_value="fake"))
        self.print = stack.enter_context(patch.object(reading, "print_pdf", side_effect=synthetic_print))
        self.xml = root / "示例.xml"
        self.xml.write_bytes(XML)
        self.pdf = root / "示例 [阅读版].pdf"
        self.state = self.pdf.with_suffix(".pdf.paperfetch.json")

    def conflict(self, **kwargs):
        before = [p.read_bytes() if p.is_file() else None for p in (self.xml, self.pdf, self.state)]
        calls = self.browser.call_count
        with self.assertRaises(Failure) as err:
            reading.convert(self.xml, {}, **kwargs)
        self.assertEqual(err.exception.code, "output_exists")
        self.assertEqual(before, [p.read_bytes() if p.is_file() else None for p in (self.xml, self.pdf, self.state)])
        self.assertEqual(self.browser.call_count, calls)
        self.get.assert_not_called()

    def test_repeated_download_reuses_xml_and_reading_copy(self):
        opts = Namespace(command="download", ids=[DOI], source="elsevier", format="auto",
                         refresh=False, reading_pdf=True)
        cfg = {"output": str(self.xml.parent)}
        xml = XML.replace(b"Example paragraph", b"Example paragraph " * 10)
        replies = [Failure("no_format", "no publisher PDF"), (xml, None)]
        with patch.object(paper.vault, "load", return_value=cfg), \
                patch.object(paper.Fetch, "_download", side_effect=replies) as fetch:
            first = paper.cli(opts)["results"][0]
            second = paper.cli(opts)["results"][0]
            self.assertTrue(first["ok"] and second["ok"])
            self.assertFalse(first["cached"])
            self.assertTrue(second["cached"] and second["download"]["cached"])
            self.assertEqual(first["path"], second["path"])
            target = Path(second["path"])
            target.write_bytes(b"modified")
            failed = paper.cli(opts)["results"][0]
            self.assertEqual(failed["code"], "output_exists")
            self.assertEqual(failed["download"]["path"], first["xml_path"])
            self.assertEqual(target.read_bytes(), b"modified")
            self.assertEqual(fetch.call_count, 2)
        self.browser.assert_called_once()
        self.get.assert_not_called()

    def test_reuse_verifies_pair_without_printing_or_fetching(self):
        first = reading.convert(self.xml, {"elsevier": "dummy-secret"}, reuse=True)
        self.assertIs(first["cached"], False)
        self.assertEqual(first["counts"], {"pages": 1, "images": 0, "paragraphs": 1,
                                           "tables": 1, "rows": 1, "anchored": 1})
        state = json.loads(self.state.read_bytes())
        self.assertEqual(state, {"generator": reading.GENERATOR, "counts": first["counts"],
                                 "xml_sha256": hashlib.sha256(XML).hexdigest(),
                                 "pdf_sha256": hashlib.sha256(self.pdf.read_bytes()).hexdigest()})
        with patch.object(reading, "images", side_effect=AssertionError("image lookup")):
            second = reading.convert(self.xml, {}, reuse=True)
        self.assertEqual(second, {**first, "cached": True})
        self.assertEqual(second["id"], DOI)
        self.assertEqual(second["bytes"], self.pdf.stat().st_size)
        self.browser.assert_called_once()
        self.print.assert_called_once()
        self.get.assert_not_called()
        self.conflict()

    def test_older_renderer_receipt_is_a_non_destructive_conflict(self):
        with patch.object(reading, "GENERATOR", "paperfetch-reading/1"):
            reading.convert(self.xml, {}, offline=True)
        self.conflict(reuse=True)

    def test_manual_conversion_requires_explicit_overwrite_and_renews_both_files(self):
        first = reading.convert(self.xml, {}, offline=True)
        self.assertNotIn("cached", first)
        self.assertEqual(reading.convert(self.xml, {}, reuse=True), {**first, "cached": True})
        self.xml.write_bytes(XML.replace(b"Synthetic title", b"Synthetic other"))
        self.conflict(reuse=True)
        self.conflict()
        replaced = reading.convert(self.xml, {}, offline=True, overwrite=True)
        self.assertNotEqual(first["sha256"], replaced["sha256"])
        self.assertEqual(reading.convert(self.xml, {}, reuse=True), {**replaced, "cached": True})
        self.assertEqual(self.print.call_count, 2)

    def test_changed_xml_cannot_be_relabelled_by_editing_sidecar(self):
        reading.convert(self.xml, {}, reuse=True)
        state = json.loads(self.state.read_bytes())
        self.xml.write_bytes(XML.replace(b"paragraph", b"different"))
        self.conflict(reuse=True)
        state["xml_sha256"] = hashlib.sha256(self.xml.read_bytes()).hexdigest()
        self.state.write_text(json.dumps(state), encoding="utf-8")
        self.conflict(reuse=True)

    def test_rejects_changed_pdf_and_invalid_pdf_even_with_matching_hash(self):
        reading.convert(self.xml, {}, reuse=True)
        self.pdf.write_bytes(self.pdf.read_bytes().replace(b"/Helvetica", b"/HelveticX"))
        self.conflict(reuse=True)
        self.pdf.write_bytes(b"bad")
        state = json.loads(self.state.read_bytes())
        state["pdf_sha256"] = hashlib.sha256(b"bad").hexdigest()
        self.state.write_text(json.dumps(state), encoding="utf-8")
        self.conflict(reuse=True)

    def test_rejects_old_malformed_oversized_or_modified_receipts(self):
        reading.convert(self.xml, {}, reuse=True)
        state = json.loads(self.state.read_bytes())
        counts = state["counts"]
        for data in [b"{", b"\xff", b" " * 4096 + self.state.read_bytes(), b"[]", b"null"]:
            self.state.write_bytes(data)
            self.conflict(reuse=True)
        for changes in [{"generator": "old"}, {"path": "../unknown.pdf"}, {"counts": []},
                        {"counts": {**counts, "path": 123}}, {"counts": {**counts, "pages": True}},
                        {"counts": {**counts, "tables": 2}}, {"counts": {**counts, "images": -1}}]:
            with self.subTest(changes=changes):
                self.state.write_text(json.dumps({**state, **changes}), encoding="utf-8")
                self.conflict(reuse=True)

    def test_neither_untracked_pdf_nor_orphaned_receipt_may_be_clobbered(self):
        self.pdf.write_bytes(b"existing")
        self.conflict(reuse=True)
        self.pdf.unlink()
        self.state.write_bytes(b"unrelated")
        self.conflict(reuse=True)
        self.browser.assert_not_called()

    def test_verification_failure_does_not_replace_an_existing_pair(self):
        reading.convert(self.xml, {}, reuse=True)
        before = (self.pdf.read_bytes(), self.state.read_bytes())
        with patch.object(reading, "verify_pdf", side_effect=Failure("invalid_reading_pdf", "invalid")):
            with self.assertRaises(Failure):
                reading.convert(self.xml, {}, overwrite=True)
        self.assertEqual(before, (self.pdf.read_bytes(), self.state.read_bytes()))

    def test_locked_pdf_preserves_previous_pair(self):
        first = reading.convert(self.xml, {}, reuse=True)
        self.xml.write_bytes(XML.replace(b"paragraph", b"different"))
        replace = os.replace

        def locked(src, dst):
            if dst == self.pdf:
                raise PermissionError("locked PDF")
            return replace(src, dst)

        with patch.object(reading.os, "replace", side_effect=locked):
            with self.assertRaises(PermissionError):
                reading.convert(self.xml, {}, overwrite=True)
        self.xml.write_bytes(XML)
        self.assertEqual(reading.convert(self.xml, {}, reuse=True), {**first, "cached": True})

    def test_concurrent_output_wins_without_leaving_an_orphan(self):
        for occupied, other in [(self.pdf, self.state), (self.state, self.pdf)]:
            def competing_print(*args):
                occupied.write_bytes(b"created by another writer")
                return synthetic_print(*args)

            self.print.side_effect = competing_print
            with self.assertRaises(Failure) as err:
                reading.convert(self.xml, {}, reuse=True)
            self.assertEqual(err.exception.code, "output_exists")
            self.assertEqual(occupied.read_bytes(), b"created by another writer")
            self.assertFalse(other.exists())
            occupied.unlink()

    def test_output_directory_and_renaming_use_current_paths(self):
        directory = self.xml.parent / "阅读版"
        first = reading.convert(self.xml, {}, directory, offline=True)
        current = directory / self.pdf.name
        self.assertEqual(first["path"], str(current))
        self.assertFalse(self.pdf.exists())
        self.assertFalse(self.state.exists())
        moved = directory.rename(directory.with_name("新位置"))
        hit = reading.convert(self.xml, {}, moved, reuse=True)
        self.assertEqual(hit, {**first, "cached": True, "path": str(moved / self.pdf.name)})
        self.browser.assert_called_once()
