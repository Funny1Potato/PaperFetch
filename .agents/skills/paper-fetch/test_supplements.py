"""Offline CLI contract for supplements, using synthetic identifiers and materials."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import net
import paper
import pmc
from test_supp_validate import office_parts, package

ELS = "10.1016/example"
WILEY = "10.1002/example"
FILE = "data-sup-001.docx"
WLINK = f"https://onlinelibrary.wiley.com/doi/suppl/{WILEY}/supinfo/{FILE}"
CSV = b"a,b\n1,2\n"
PDF = b"%PDF-1.6\n" + b"P" * 1400 + b"\n%%EOF\n"
DOCX = package(office_parts("docx"))
OBJECTS = ('<objects><object category="attachment" ref="mmc1" filename="same.csv" size="8" type="text/csv"/>'
           '<object ref="mmc2" category="attachment" filename="same.csv" size="8"/>'
           '<object ref="mmc3" category="attachment" filename="third.docx"/>'
           '<object ref="gr1" category="high" filename="not_si.jpg"/></objects>')
XML = (f"<full-text-retrieval-response><coredata><doi>{ELS}</doi></coredata>{OBJECTS}"
       '<originalText><body><e-component><link locator="mmc3"/></e-component>'
       "PRIVATE_ARTICLE</body></originalText></full-text-retrieval-response>").encode()
JATS = ('<article><front><article-meta><article-id pub-id-type="pmc">PMC123</article-id>'
        '<article-id pub-id-type="doi">10.1234/example</article-id></article-meta></front>'
        '<body><supplementary-material id="s1" href="files/si%201.csv"/>'
        '<supplementary-material id="s2" href="extra.csv"/></body></article>').encode()
VERSIONS = (b"<List><CommonPrefixes><Prefix>PMC123.1/</Prefix></CommonPrefixes>"
            b"<CommonPrefixes><Prefix>PMC123.2/</Prefix></CommonPrefixes></List>")


def metadata(version=1, xml=JATS, **options):
    prefix = f"s3://pmc-oa-opendata/PMC123.{version}/"
    return {"pmcid": "PMC123", "doi": "10.1234/example", "version": version,
            "is_pmc_openaccess": True, "is_retracted": False,
            "xml_url": prefix + f"PMC123.{version}.xml?md5=" + pmc.checksum(xml),
            "media_urls": [prefix + "files/si%201.csv?md5=" + pmc.checksum(CSV),
                           prefix + "extra.csv", prefix + "figure.jpg"], **options}


class TestSupplementJobs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cfg = {"output": str(self.root), "elsevier": "SECRET_A", "wiley": "SECRET_B", "insttoken": "SECRET_C"}
        self.xml = self.root / "论文.xml"
        self.xml.write_bytes(XML)
        self.get = self.mock("net.get", side_effect=AssertionError("unexpected network"))
        self.meta = self.mock("net.metadata", side_effect=AssertionError("unexpected metadata"))
        self.vault = self.mock("vault.load", return_value=self.cfg)
        self.body = self.mock("paper.Fetch.run", side_effect=AssertionError("unexpected article request"))
        self.addCleanup(self.body.assert_not_called)

    def mock(self, name, **kw):
        mock = patch(name, **kw)
        self.addCleanup(mock.stop)
        return mock.start()

    def cli(self, *args, command="download"):
        opts = paper.parse_args([command, *map(str, args)])
        out = paper.safe_call(paper.cli, opts)
        self.assertNotRegex(json.dumps(out), "SECRET_|PRIVATE_|unexpected")
        return out

    def one(self, *args):
        out = self.cli(*args)
        self.assertIn("results", out)
        return out["results"][0]

    def test_readonly_nonexistent_output_and_explicit_selection(self):
        dest = self.root / "absent"
        row = self.one(self.xml, "--list-supplements", "--output-dir", dest, "--ref", "mmc2")
        self.assertTrue(row["ok"])
        self.assertEqual(row["supplements"][0]["expected_bytes"], 8)
        self.assertFalse(dest.exists())
        self.assertEqual(self.one(self.xml, "--list-supplements", "--ref", "same.csv")["code"],
                         "ambiguous_attachment")
        self.get.assert_not_called()
        self.meta.assert_not_called()
        self.vault.assert_not_called()
        self.assertEqual(self.xml.read_bytes(), XML)

    def test_unsupported_xml_supplement_keeps_metadata_without_requesting_it(self):
        self.xml.write_bytes(XML.replace(b'filename="same.csv" size="8" type="text/csv"',
                                         b'filename="extra.xml" size="64" type="text/xml"'))
        args = [self.xml, "--ref", "mmc1"]
        item, = self.one(*args, "--supplements")["supplements"]
        self.assertEqual((item["status"], item["code"]), ("discovered_not_downloaded", "unsupported_format"))
        self.assertIsNone(item["path"])
        saved = json.loads(Path(item["receipt"]).read_text(encoding="utf-8"))
        self.assertEqual((saved["filename"], saved["mime"], saved["expected_bytes"]), ("extra.xml", "text/xml", 64))
        again, = self.one(*args, "--list-supplements")["supplements"]
        self.assertEqual(again["code"], "unsupported_format")
        self.get.assert_not_called()
        self.meta.assert_not_called()

    def test_image_variants_do_not_inflate_independent_attachment_count(self):
        images = (b'<object ref="figs1" category="high" type="IMAGE-HIGH-RES"/>'
                  b'<object ref="figs1" category="thumbnail" type="IMAGE-THUMBNAIL"/>')
        self.xml.write_bytes(XML.replace(b"</objects>", images + b"</objects>").replace(
            b"</body>", b'<e-component><link locator="figs1"/></e-component></body>'))
        row = self.one(self.xml, "--list-supplements")
        self.assertEqual([s["ref"] for s in row["supplements"]], ["mmc1", "mmc2", "mmc3"])
        self.assertTrue(row["inventory_incomplete"])
        self.assertIn("unresolved_component", row["warnings"])
        self.get.assert_not_called()

    def test_cached_pdf_and_xml_ignore_body_recheck_only_failed_attachments(self):
        job = paper.Fetch(ELS, self.cfg)
        pdf, xml = job._path("pmc", "pdf"), job._path("elsevier", "xml")
        pdf.write_bytes(PDF)
        xml.write_bytes(XML)
        self.get.side_effect = [CSV, b"bad", b"<html>PRIVATE_403</html>", CSV, DOCX]
        first = self.one(ELS, "--supplements")
        self.assertEqual(first["article"]["status"], "cached_pdf")
        self.assertEqual(first["status"], "partial")
        a, b, c = first["supplements"]
        self.assertEqual((b["code"], b["bytes"], b["validation"]), ("size_mismatch", 3, "failed"))
        self.assertFalse(list(self.root.rglob("*.docx")))
        for item in (a, b, c):
            saved = json.loads(Path(item["receipt"]).read_bytes())
            self.assertTrue(saved["time"])
            self.assertEqual((saved["doi"], saved["source"]), (ELS, "elsevier"))
            self.assertNotIn("SECRET_", str(saved))
            self.assertEqual(saved["ok"], item["ok"])
        self.assertEqual(a["sha256"], hashlib.sha256(CSV).hexdigest())
        second = self.one(ELS, "--supplements")
        self.assertTrue(second["ok"])
        self.assertEqual(len({x["path"] for x in second["supplements"]}), 3)
        self.assertEqual([x["cached"] for x in second["supplements"]], [True, False, False])
        self.assertTrue(self.one(ELS, "--supplements")["cached"])
        self.assertEqual([c.args[0].split("/")[-1] for c in self.get.call_args_list],
                         ["mmc1", "mmc2", "mmc3", "mmc2", "mmc3"])
        self.assertTrue(all("/content/object/doi/" in c.args[0] for c in self.get.call_args_list))
        self.assertEqual((pdf.read_bytes(), xml.read_bytes()), (PDF, XML))

    def test_object_inventory_only_then_fully_offline_resume(self):
        paper.Fetch(ELS, self.cfg)._path("pmc", "pdf").write_bytes(PDF)
        self.assertEqual(self.one(ELS, "--list-supplements")["code"], "no_inventory")
        self.get.side_effect = [OBJECTS.encode(), CSV, CSV, DOCX]
        self.assertTrue(self.one(ELS, "--supplements")["ok"])
        self.assertTrue(self.one(ELS, "--supplements")["cached"])
        self.assertTrue(self.one(ELS, "--list-supplements")["ok"])
        self.assertEqual(self.get.call_count, 4)
        self.assertEqual(self.get.call_args_list[0].args[0],
                         "https://api.elsevier.com/content/object/doi/" + ELS + "?view=META")
        self.assertEqual(self.get.call_args.kwargs["headers"]["X-ELS-Insttoken"], "SECRET_C")

    def test_limit_stops_current_and_following_rows_then_resumes(self):
        queue = self.root / "jobs.txt"
        second = self.root / "second.xml"
        second.write_bytes(XML.replace(ELS.encode(), b"10.1016/second"))
        queue.write_text(f"{self.xml}\n{second}\n", encoding="utf-8")
        args = ["--input-file", queue, "--supplements", "--resume"]
        self.get.side_effect = [CSV, net.Failure("http_429", "wait"), CSV, CSV, DOCX, CSV, DOCX]
        batch = self.cli(*args)
        self.assertEqual((batch["not_attempted"], batch["stopped"], self.get.call_count), (1, "http_429", 2))
        row = batch["results"][0]
        self.assertEqual(row["attachment_not_attempted"], 1)
        self.assertEqual(row["supplements"][2]["status"], "not_attempted")
        self.assertTrue(self.cli(*args)["ok"])
        self.assertEqual(self.cli(*args)["resumed"], 2)
        self.assertEqual(self.get.call_count, 7)

    def test_wiley_denied_repeated_no_network_then_local_import(self):
        self.get.side_effect = net.Failure("http_403", "denied")
        request = [WILEY, "--supplements", "--wiley-file", FILE, "--wiley-url", WLINK]
        row = self.one(*request)
        item, = row["supplements"]
        self.assertEqual((row["status"], item["code"]), ("discovered_not_downloaded", "http_403"))
        self.assertIn(WILEY, item["entry"])
        self.assertEqual(item["filename"], FILE)
        self.assertIsNone(self.get.call_args.kwargs["headers"])
        self.assertEqual(self.one(WILEY, "--list-supplements")["supplements"][0]["code"], "http_403")
        self.assertFalse(self.one(WILEY, "--supplements")["ok"])
        source = self.root / FILE
        source.write_bytes(b"<html>PRIVATE_403</html>")
        args = [WILEY, "--import-supplement", source]
        self.assertFalse(self.one(*args)["ok"])
        self.assertEqual(list(self.root.rglob("*.docx")), [source])
        source.write_bytes(DOCX)
        saved, = self.one(*args)["supplements"]
        self.assertEqual((saved["status"], saved["access_denied"], saved["url"]), ("imported", True, WLINK))
        self.assertEqual(Path(saved["path"]).read_bytes(), source.read_bytes())
        self.assertTrue(self.one(*request)["cached"])
        self.assertEqual(self.get.call_count, 1)

    def test_wiley_missing_link_or_unsafe_target_never_scraped(self):
        self.assertEqual(self.one(WILEY, "--supplements")["code"], "needs_wiley_entry")
        args = [WILEY, "--supplements", "--wiley-file", FILE]
        self.assertEqual(self.one(*args)["supplements"][0]["code"], "manual_required")
        for url in [WLINK + "?token=SECRET_X", WLINK.replace("wiley.com", "example.org")]:
            self.assertFalse(self.one(*args, "--wiley-url", url)["ok"])
        self.get.assert_not_called()

    def test_pmc_old_version_exact_media_paths_one_failure_then_cache(self):
        self.xml.write_bytes(JATS)
        self.get.side_effect = [VERSIONS, CSV]
        self.meta.side_effect = [metadata(2, b"newer"), metadata(media_urls=[
            "s3://pmc-oa-opendata/PMC123.1/files/si%201.csv",
            "s3://pmc-oa-opendata/PMC123.2/extra.csv", "https://bad.invalid/PMC123.1/extra.csv"])]
        self.assertTrue(self.one(self.xml, "--list-supplements")["ok"])
        self.get.assert_not_called()
        row = self.one(self.xml, "--supplements")
        self.assertEqual(row["status"], "partial")
        a, b = row["supplements"]
        self.assertEqual((a["pmcid"], a["version"]), ("PMC123", 1))
        self.assertEqual(self.get.call_args.args[0], pmc.PMC + "PMC123.1/files/si%201.csv")
        self.assertEqual(b["code"], "missing_media")
        self.assertTrue(self.one(self.xml, "--supplements", "--ref", "s1")["cached"])
        self.assertEqual((self.get.call_count, self.meta.call_count), (2, 2))

    def test_pmc_oa_mismatch_retraction_and_429_fail_closed(self):
        pinned = JATS.replace(b"PMC123", b"PMC123.1")
        self.xml.write_bytes(pinned)
        self.meta.side_effect = [metadata(xml=pinned, **override) for override in [
            {"doi": "10.1234/wrong"}, {"is_retracted": True}, {"is_pmc_openaccess": False},
            {"pmcid": "PMC124"}, {"version": 2}]] + [net.Failure("http_429", "wait")]
        for _ in range(5):
            self.assertFalse(self.one(self.xml, "--supplements")["ok"])
        batch = self.cli(self.xml, ELS, "--supplements")
        self.assertEqual((batch["not_attempted"], batch["stopped"]), (1, "http_429"))
        self.get.assert_not_called()

    def test_pmc_known_file_without_xml_and_bad_digest(self):
        self.meta.side_effect = [metadata(media_urls=["s3://pmc-oa-opendata/PMC123.1/extra.csv?md5=" + "0" * 32])]
        self.get.side_effect = [b"<R><CommonPrefixes><Prefix>PMC123.1/</Prefix></CommonPrefixes></R>", CSV]
        row = self.one("PMC123", "--supplements", "--pmc-file", "extra.csv")
        item, = row["supplements"]
        self.assertEqual(item["code"], "checksum_mismatch")
        self.assertIsNone(item["path"])
        self.assertEqual(item["doi"], "10.1234/example")

    def test_local_summary_output_not_raw_table(self):
        path = self.root / "PRIVATE_NAME.csv"
        original = b"Compound,Rep1,Rep2,Group mean\nPRIVATE_DATA,6789012,ND,\n"
        path.write_bytes(original)
        result = self.cli(path, command="summarize-supplement")
        self.assertNotIn("6789012", str(result))
        table, = result["tables"]
        self.assertEqual((table["numeric"], table["missing"], table["empty"]), (1, 1, 1))
        self.assertEqual(table["column_hints"]["raw_measurement"], [])  # Rep2 has no numeric observation.
        self.assertEqual(path.read_bytes(), original)
        self.vault.assert_not_called()
        self.get.assert_not_called()

    def test_corrupted_cache_not_overwritten_and_receipt_paths_ignored(self):
        args = [self.xml, "--supplements", "--ref", "mmc1"]
        self.get.side_effect = [CSV, CSV]
        item, = self.one(*args)["supplements"]
        old = Path(item["path"])
        receipt = Path(item["receipt"])
        modified = json.loads(receipt.read_bytes())
        modified.update(url="https://evil.invalid/out", path=str(self.xml))
        receipt.write_text(json.dumps(modified), encoding="utf-8")
        old.write_bytes(b"a,b\n3,4\n")
        snapshot = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        listed, = self.one(self.xml, "--list-supplements", "--ref", "mmc1")["supplements"]
        self.assertEqual(listed["status"], "cache_invalid")
        self.assertEqual(snapshot, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        saved, = self.one(*args)["supplements"]
        self.assertTrue(saved["ok"])
        self.assertNotEqual(saved["path"], str(old))
        self.assertEqual(old.read_bytes(), b"a,b\n3,4\n")
        self.assertEqual(Path(saved["path"]).read_bytes(), CSV)
        self.assertTrue(self.one(*args)["cached"])
        self.assertEqual(self.get.call_count, 2)
        self.assertTrue(self.get.call_args.args[0].endswith("/ref/mmc1"))
        self.assertEqual(self.xml.read_bytes(), XML)

    def test_component_only_enrichment_uses_object_meta_not_body(self):
        self.xml.write_bytes(XML.replace(OBJECTS.encode(), b""))
        meta = (b"<object-retrieval-response><attachment><ref>mmc3</ref><filename>third.docx</filename>"
                b"<type>APPLICATION</type></attachment></object-retrieval-response>")
        self.get.side_effect = [meta, DOCX]
        before = self.one(self.xml, "--list-supplements")
        self.assertIn("unconfirmed_filename", before["warnings"])
        self.get.assert_not_called()
        item, = self.one(self.xml, "--supplements")["supplements"]
        self.assertTrue(item["ok"])
        self.assertEqual(item["filename"], "third.docx")
        self.assertTrue(self.one(self.xml, "--supplements")["cached"])
        self.assertEqual(self.get.call_count, 2)

    def test_read_only_corrupt_receipt_does_not_become_a_fetch(self):
        self.get.side_effect = [CSV]
        args = [self.xml, "--supplements", "--ref", "mmc1"]
        item, = self.one(*args)["supplements"]
        path = Path(item["receipt"])
        path.write_bytes(b"corrupt")
        self.assertEqual(self.one(*args)["supplements"][0]["code"], "invalid_receipt")
        self.assertEqual(path.read_bytes(), b"corrupt")
        self.assertEqual(self.get.call_count, 1)

    def test_wiley_import_conflict_keeps_source_and_prior(self):
        source = self.root / "table.csv"
        source.write_bytes(CSV)
        args = [WILEY, "--wiley-file", source.name, "--import-supplement", source]
        first, = self.one(*args)["supplements"]
        self.assertEqual(first["status"], "imported")
        self.assertTrue(self.one(*args)["cached"])
        source.write_bytes(b"a,b\n3,4\n")
        second, = self.one(*args)["supplements"]
        self.assertEqual(second["code"], "import_conflict")
        self.assertEqual(Path(first["path"]).read_bytes(), CSV)
        self.assertEqual(source.read_bytes(), b"a,b\n3,4\n")
        self.get.assert_not_called()

    def test_429_from_manifest_stops_before_other_papers(self):
        self.get.side_effect = net.Failure("http_429", "pause")
        batch = self.cli(ELS, self.xml, "--supplements")
        self.assertEqual((batch["stopped"], batch["not_attempted"]), ("http_429", 1))
        self.get.assert_called_once()

    def test_jats_size_and_manual_wiley_size_are_respected(self):
        self.xml.write_bytes(JATS.replace(b'id="s1"', b'id="s1" size="89"'))
        first, = self.one(self.xml, "--list-supplements", "--ref", "s1")["supplements"]
        self.assertEqual(first["expected_bytes"], 89)
        self.xml.write_bytes((f'<component><doi>{WILEY}</doi><supportingInfo fileName="data.csv"'
                              ' fileSize="89"/></component>').encode())
        source = self.root / "data.csv"
        source.write_bytes(CSV)
        failed, = self.one(self.xml, "--import-supplement", source)["supplements"]
        self.assertEqual((failed["code"], failed["bytes"]), ("size_mismatch", len(CSV)))
        self.get.assert_not_called()

    def test_no_body_or_metadata_on_invalid_inventory(self):
        self.xml.write_bytes(b"<html><body>PRIVATE_403</body></html>")
        self.assertEqual(self.one(self.xml, "--supplements")["code"], "invalid_xml")
        self.get.assert_not_called()
        self.meta.assert_not_called()


    def test_conflicting_options_and_invalid_xml(self):
        for args in [("--ref", ""), ("--import-supplement", ""), ("--supplements", "--ref", " ")]:
            self.assertEqual(self.cli(ELS, *args)["code"], "invalid_options")
        for args in [("--ref", "mmc1"), ("--supplements", "--refresh"), ("--supplements", "--source", "arxiv"),
                     ("--list-supplements", "--format", "pdf"), ("--supplements", "--reading-pdf"),
                     ("--supplements", "--wiley-file", FILE, "--source", "oa")]:
            self.assertFalse(self.cli(ELS, *args)["ok"])
        job = paper.Fetch(ELS, self.cfg)
        path = job._path("elsevier", "xml")
        path.write_bytes(XML.replace(ELS.encode(), b"10.1016/another"))
        self.assertEqual(self.one(ELS, "--supplements")["code"], "wrong_article")
        path.write_bytes(b'<!DOCTYPE x [<!ENTITY test "private">]><x/>')
        self.assertEqual(self.one(ELS, "--supplements")["code"], "unsafe_xml")
        self.get.assert_not_called()


class TestSupplementNetwork(unittest.TestCase):
    @patch("net._pace")
    @patch("http.client.HTTPSConnection")
    def test_reject_web_response_before_read(self, connection, pace):
        res = connection.return_value.getresponse.return_value
        res.status = 200
        res.getheader.return_value = "text/html; charset=utf-8"
        with self.assertRaises(net.Failure) as caught:
            net.get(WLINK, supplement=True)
        self.assertEqual(caught.exception.code, "error_response")
        res.read.assert_not_called()
        self.assertNotIn("Wiley-TDM-Client-Token", connection.return_value.request.call_args.kwargs["headers"])

    @patch("net._pace")
    @patch("http.client.HTTPSConnection")
    def test_no_credentials_to_wiley_site_or_article_redirect(self, connection, pace):
        with self.assertRaises(net.Failure):
            net.get(WLINK, supplement=True, headers={"Wiley-TDM-Client-Token": "SECRET_B"})
        connection.assert_not_called()
        res = connection.return_value.getresponse.return_value
        res.status, res.getheader.return_value = 302, "https://api.elsevier.com/content/article/doi/" + ELS
        with self.assertRaises(net.Failure) as caught:
            net.get("https://api.elsevier.com/content/object/doi/" + ELS + "/ref/mmc1", supplement=True)
        self.assertEqual(caught.exception.code, "blocked_redirect")
        connection.assert_called_once()
