"""Offline Europe PMC bundle jobs. No article, live credentials or remote lookups."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import call, patch

import net
import paper
from discovery import EPMC
from test_supp_validate import package

DOI = "10.1234/example"
PMC = "PMC123"
URL = EPMC + PMC + "/supplementaryFiles?includeInlineImage=false"
RECORD = {"pmcid": PMC, "doi": DOI, "has_suppl": True}
BUNDLE = package({"extra.csv": b"a,b\n1,2\n", "images/figure.jpg": b"PRIVATE_FIGURE"})


class TestEuropePmcBundle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        cfg = {"output": str(self.root), "elsevier": "SECRET_A", "wiley": "SECRET_B"}
        self.mock("vault.load", return_value=cfg)
        self.resolve = self.mock("europepmc.resolve", return_value=RECORD)
        self.get = self.mock("net.get", return_value=BUNDLE)
        for name in ("paper.Fetch.run", "net.metadata"):
            block = self.mock(name, side_effect=AssertionError("unexpected request"))
            self.addCleanup(block.assert_not_called)

    def mock(self, name, **kw):
        p = patch(name, **kw)
        self.addCleanup(p.stop)
        return p.start()

    def cli(self, *args):
        opts = paper.parse_args(["download", "--source", "europepmc", *map(str, args)])
        out = paper.safe_call(paper.cli, opts)
        self.assertNotRegex(json.dumps(out), "SECRET_|PRIVATE_|unexpected")
        return out

    def one(self, *args):
        row, = self.cli(*args)["results"]
        return row

    def test_doi_single_unmodified_zip_not_an_attachment_inventory(self):
        row = self.one(DOI, "--supplements")
        self.assertTrue(row["ok"])
        self.assertEqual((row["article"]["status"], row["status"]), ("not_requested", "bundle_downloaded"))
        self.assertTrue(row["inventory_incomplete"])
        self.assertEqual((row["bundle_successes"], row["attachment_successes"]), (1, 0))
        item, = row["supplements"]
        self.assertEqual((item["kind"], item["format"], item["pmcid"], item["doi"]), ("bundle", "zip", PMC, DOI))
        self.assertEqual(item["sha256"], hashlib.sha256(BUNDLE).hexdigest())
        self.assertEqual(Path(item["path"]).read_bytes(), BUNDLE)
        receipt = Path(item["receipt"])
        saved = json.loads(receipt.read_bytes())
        self.assertTrue(saved["inventory_incomplete"])
        self.assertEqual(saved["kind"], "bundle")
        self.assertEqual({p for p in self.root.rglob("*") if p.is_file()}, {Path(item["path"]), receipt})
        saved.update(url="https://bad.invalid/PRIVATE_URL", path="PRIVATE_PATH")
        receipt.write_text(json.dumps(saved), encoding="utf-8")
        before = receipt.read_bytes()
        listed = self.one(DOI, "--list-supplements", "--ref", "bundle")
        self.assertEqual(listed["status"], "listed")
        self.assertEqual(listed["supplements"][0]["url"], URL)
        self.assertEqual(receipt.read_bytes(), before)
        self.assertTrue(self.one(DOI.upper(), "--supplements")["cached"])
        self.resolve.assert_called_once_with(DOI)
        self.get.assert_called_once_with(URL, accept="application/zip", supplement=True)

    def test_no_local_inventory_and_unsupported_inputs_do_not_request_anything(self):
        dest = self.root / "absent"
        row = self.one(PMC, "--list-supplements", "--output-dir", dest)
        self.assertEqual((row["code"], row["supplements"]), ("no_inventory", []))
        self.assertFalse(dest.exists())
        for args in [("arXiv:2401.12345", "--supplements"), (PMC, "--supplements", "--ref", "fig1"),
                     (PMC, "--supplements", "--pmc-file", "a.zip"), (DOI, "--supplements", "--wiley-file", "a.zip"),
                     (DOI, "--import-supplement", "supplementaryFiles.zip")]:
            self.assertFalse(self.cli(*args)["ok"])
        self.assertEqual(list(self.root.iterdir()), [])
        self.get.assert_not_called()
        self.resolve.assert_not_called()

    def test_pmcid_image_only_bundle_resume_and_invalid_cache_use_original_input(self):
        self.resolve.return_value = dict(RECORD, doi=None, has_suppl=None)
        self.get.return_value = package({"figure.jpg": b"PRIVATE_FIGURE"})
        queue = self.root / "list.txt"
        queue.write_text(PMC.lower(), encoding="utf-8")
        args = ["--input-file", queue, "--supplements", "--resume"]
        row = self.one(*args)
        self.assertEqual((row["bundle_successes"], row["attachment_successes"]), (1, 0))
        self.assertTrue(row["inventory_incomplete"])
        self.assertEqual(self.cli(*args)["resumed"], 1)
        self.resolve.assert_called_once_with(PMC)
        self.get.assert_called_once()
        item, = row["supplements"]
        path, receipt = Path(item["path"]), Path(item["receipt"])
        saved = json.loads(receipt.read_bytes())
        saved.update(url="https://bad.invalid/PRIVATE_URL", pmcid="PMC999", doi="10.1234/wrong")
        receipt.write_text(json.dumps(saved), encoding="utf-8")
        before = receipt.read_bytes()
        wrong = self.one(PMC, "--list-supplements")
        self.assertFalse(wrong["ok"])
        self.assertEqual(wrong["supplements"][0]["code"], "wrong_article")
        self.assertIsNone(wrong["supplements"][0]["path"])
        path.write_bytes(b"!" * len(self.get.return_value))
        self.assertEqual(self.one(PMC, "--list-supplements")["supplements"][0]["status"], "cache_invalid")
        self.assertEqual(receipt.read_bytes(), before)
        self.get.assert_called_once()
        self.resolve.assert_called_once()
        retry, = self.one(*args)["supplements"]
        self.assertTrue(retry["ok"])
        self.assertNotEqual(retry["path"], str(path))
        self.assertEqual(self.resolve.call_args_list, [call(PMC)] * 2)
        self.assertEqual(self.get.call_args_list, [call(URL, accept="application/zip", supplement=True)] * 2)

    def test_bad_receipt_is_not_a_download_instruction(self):
        item, = self.one(DOI, "--supplements")["supplements"]
        receipt = Path(item["receipt"])
        receipt.write_bytes(b"corrupt")
        for mode in ("--list-supplements", "--supplements"):
            self.assertEqual(self.one(DOI, mode)["supplements"][0]["code"], "invalid_receipt")
        self.assertEqual(receipt.read_bytes(), b"corrupt")
        self.get.assert_called_once()
        self.resolve.assert_called_once()

    def test_no_bundle_on_negative_metadata_or_failed_authorization(self):
        self.resolve.side_effect = [dict(RECORD, has_suppl=False), dict(RECORD, pmcid="PMC123/fullTextXML"),
                                    net.Failure("not_open", "denied")]
        for code in ("no_supplements", "wrong_article", "not_open"):
            row = self.one(DOI, "--supplements")
            self.assertFalse(row["ok"])
            self.assertEqual(row["supplements"][0]["code"], code)
        self.get.assert_not_called()

    def test_non_zip_traversal_and_high_compression_are_not_saved(self):
        for data in (b"<html>PRIVATE_ERROR</html>", b"%PDF-1.7", package({"../bad": b"x"}),
                     package({"large": b"0" * 100000})):
            self.get.return_value = data
            row = self.one(PMC, "--supplements")
            self.assertFalse(row["ok"])
            self.assertEqual(row["supplements"][0]["validation"], "failed")
            self.assertFalse(list(self.root.rglob("*.zip")))

    def test_bundle_server_error_offers_separate_discovery_not_silent_fallback(self):
        for code in ("http_500", "network", "timeout", "http_403", "http_429"):
            self.get.reset_mock()
            self.get.side_effect = net.Failure(code, "no file")
            row = self.one(DOI, "--supplements")
            self.assertFalse(row["ok"])
            self.assertEqual(row["bundle_successes"], 0)
            self.assertEqual(row["supplements"][0]["code"], code)
            if code in ("http_403", "http_429"):
                self.assertNotIn("alternatives", row)
            else:
                self.assertEqual([a["source"] for a in row["alternatives"]], ["pmcmedia", "biostudies"])
                self.assertTrue(all(a["id"] == PMC for a in row["alternatives"]))
            self.get.assert_called_once()

    def test_rate_limit_stops_batch_at_either_stage(self):
        for request in (self.resolve, self.get):
            request.side_effect = net.Failure("http_429", "wait")
            out = self.cli(DOI, "PMC456", "--supplements")
            self.assertEqual((out["stopped"], out["not_attempted"]), ("http_429", 1))
            request.side_effect = None
        self.assertEqual(self.resolve.call_args_list, [call(DOI)] * 2)
        self.get.assert_called_once()


class TestEuropePmcRedirect(unittest.TestCase):
    @patch("net._pace")
    @patch("http.client.HTTPSConnection")
    def test_block_article_redirects_before_following(self, connection, pace):
        response = connection.return_value.getresponse.return_value
        response.status = 302
        for target in (EPMC + PMC + "/fullTextXML", "https://europepmc.org/articles/PMC123?pdf=render"):
            connection.reset_mock()
            response.getheader.return_value = target
            with self.assertRaisesRegex(net.Failure, "跳转"):
                net.metadata(EPMC + "search?query=PMCID:PMC123")
            connection.assert_called_once()
            connection.reset_mock()
            with self.assertRaises(net.Failure) as caught:
                net.get(URL, accept="application/zip", supplement=True)
            self.assertEqual(caught.exception.code, "blocked_redirect")
            connection.assert_called_once()
            response.read.assert_not_called()
