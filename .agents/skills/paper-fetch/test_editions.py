"""Cross-source CLI behavior, real XML validators and isolated caches."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import net
import paper
import test_manuscripts as pm
import test_preprints as rx


class EditionCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for target in ("net.get", "net.metadata", "vault.load"):
            fake = patch(target)
            self.addCleanup(fake.stop)
            setattr(self, target.partition(".")[2], fake.start())
        self.load.return_value = {"output": tmp.name, "elsevier": "PRIVATE_KEY"}
        self.metadata.return_value = rx.response(rx.HIT)
        self.get.return_value = rx.ARTICLE

    def run_cli(self, source, *args):
        opts = paper.parse_args(["download", "--source", source, *args])
        out = paper.safe_call(paper.cli, opts)
        self.assertNotRegex(json.dumps(out), "PRIVATE_|unexpected|https://")
        return out

    def one(self, source, *args):
        row, = self.run_cli(source, *args)["results"]
        return row

    def test_explicit_xml_only_no_fallback_or_conversion(self):
        for src in paper.editions.PROVIDERS:
            for mode in ("auto", "oa"):
                for key in (rx.DOI, pm.DOI, pm.PMC):
                    self.assertNotIn(src, paper.routes(key, mode))
            for flags in (("--format", "pdf"), ("--reading-pdf",)):
                self.assertEqual(self.one(src, rx.DOI, *flags)["code"], "unsupported_format")
            self.assertEqual(self.run_cli(src, rx.DOI, "--supplements")["code"], "invalid_options")
        self.get.assert_not_called()
        self.metadata.assert_not_called()

    @patch("net.PAUSED", {})
    def test_preprint_links_never_followed_and_cache_revalidated(self):
        for src in ("biorxiv", "medrxiv"):
            row = {k: str(v).replace("biorxiv", src).replace("bioRxiv", src) for k, v in rx.HIT.items()}
            self.metadata.return_value = rx.response(row)
            self.get.return_value = rx.ARTICLE.replace(b"bioRxiv", src.encode())
            first = self.one(src, rx.DOI)
            self.assertEqual((first["format"], first["edition"], first["preprint_version"]), ("xml", "preprint", 2))
            self.assertEqual(first["published_doi"], rx.HIT["published"])
            self.assertTrue(self.one(src, rx.DOI)["cached"])
            self.metadata.assert_called_once()
            self.get.assert_called_once_with(row["jatsxml"], accept="application/xml")
            self.get.reset_mock()
            self.metadata.reset_mock()

    @patch("net.PAUSED", {})
    def test_reject_cross_version_and_license_without_overwriting_cache(self):
        first = self.one("biorxiv", rx.DOI)
        for field in ({"version": "3"}, {"license": "cc_by"}):
            self.metadata.return_value = rx.response(dict(rx.HIT, **field))
            bad = self.one("biorxiv", rx.DOI, "--refresh")
            self.assertEqual(bad["attempts"][0]["code"], "invalid_edition")
            self.assertTrue(self.one("biorxiv", rx.DOI)["cached"])
        self.assertEqual(Path(first["path"]).read_bytes(), rx.ARTICLE)

    @patch("net.PAUSED", {})
    def test_tampered_fields_hash_and_missing_sidecar_do_not_prove_edition(self):
        first = self.one("biorxiv", rx.DOI)
        path = Path(first["receipt"])
        saved = json.loads(path.read_bytes())
        self.metadata.side_effect = net.Failure("offline", "offline")
        for field in ({"preprint_version": 3}, {"edition": "published"}, {"url": "PRIVATE_URL"}):
            invalid = dict(saved, info={**saved["info"], **field})
            path.write_text(json.dumps(invalid), encoding="utf-8")
            self.assertFalse(self.one("biorxiv", rx.DOI)["ok"])
        path.write_text(json.dumps(saved), encoding="utf-8")
        Path(first["path"]).write_bytes(rx.ARTICLE + b" ")
        self.assertFalse(self.one("biorxiv", rx.DOI)["ok"])
        Path(first["path"]).write_bytes(rx.ARTICLE)
        path.unlink()
        self.assertFalse(self.one("biorxiv", rx.DOI)["ok"])

    def offline_import(self, data, source="biorxiv", doi=rx.DOI):
        xml = self.root / "approved.xml"
        xml.write_bytes(data)
        opts = paper.parse_args(["import-preprint", str(xml), "--source", source, "--doi", doi,
                                 "--output-dir", str(self.root / "offline")])
        result = paper.safe_call(paper.cli, opts)
        self.assertNotRegex(json.dumps(result), "PRIVATE_|unexpected")
        self.load.assert_not_called()
        self.get.assert_not_called()
        self.metadata.assert_not_called()
        return result

    def test_import_validated_preprint_offline_and_reuse(self):
        for source, server in (("biorxiv", b"bioRxiv"), ("medrxiv", b"medRxiv")):
            data = rx.ARTICLE.replace(b"bioRxiv", server)
            result = self.offline_import(data, source)
            self.assertTrue(result["ok"])
            self.assertEqual(result["acquisition"], "local_import")
            self.assertEqual(result["preprint_version"], 2)
            self.assertEqual(result["edition"], "preprint")
            self.assertEqual(Path(result["path"]).read_bytes(), data)
            self.assertTrue(self.offline_import(data, source)["cached"])
            self.assertEqual(self.offline_import(data + b" ", source)["code"], "output_exists")
            self.assertEqual(Path(result["path"]).read_bytes(), data)
        row = self.one("medrxiv", rx.DOI, "--output-dir", str(self.root / "offline"))
        self.assertTrue(row["cached"])
        self.assertEqual(row["acquisition"], "local_import")
        self.get.assert_not_called()
        self.metadata.assert_not_called()

    def test_import_needs_positive_license_version_server_and_doi(self):
        for data, code in ((rx.ARTICLE.replace(b"<article-version>2</article-version>", b""), "unverified_edition"),
                           (rx.ARTICLE.replace(b"xlink:href", b"disabled"), "unverified_edition"),
                           (rx.ARTICLE.replace(b"bioRxiv", b"medRxiv"), "wrong_article"),
                           (rx.ARTICLE.replace(rx.DOI.encode(), b"10.1101/123456"), "wrong_article"),
                           (rx.ARTICLE.replace(b"<article-meta>", b"<article-meta><title-group><article-title>Withdrawn</article-title></title-group>"), "retracted"),
                           (rx.ARTICLE.replace(b"text " * 30, b"short"), "metadata_only")):
            with self.subTest(code=code):
                self.assertEqual(self.offline_import(data)["code"], code)
        self.assertFalse((self.root / "offline").exists())

    def test_import_does_not_overwrite_or_follow_existing_receipt(self):
        result = self.offline_import(rx.ARTICLE)
        sidecar = Path(result["receipt"])
        info = json.loads(sidecar.read_bytes())
        info["info"]["acquisition"] = "invalid"
        sidecar.write_text(json.dumps(info), encoding="utf8")
        self.assertEqual(self.offline_import(rx.ARTICLE)["code"], "output_exists")
        self.assertEqual(json.loads(sidecar.read_bytes()), info)

    def test_cloud_manuscript_and_efetch_version_separation(self):
        self.metadata.side_effect = [pm.RECORD, pm.RESULT]
        self.get.side_effect = [pm.listing(), pm.ARTICLE, pm.wrap(pm.ARTICLE.replace(pm.FLAG, b""))]
        manuscript = self.one("pmcmanuscript", pm.PMC)
        self.assertEqual((manuscript["license"], manuscript["edition"]), ("TDM", "author_manuscript"))
        other = self.one("efetch", pm.PMC)
        self.assertEqual(other["edition"], "unverified")
        self.assertNotEqual(manuscript["path"], other["path"])
        for src in ("pmcmanuscript", "efetch"):
            cached = self.one(src, pm.PMC)
            self.assertTrue(cached["cached"])
            self.assertEqual(cached["article_version"], 1)
        self.assertIsNone(paper.Fetch(pm.PMC, self.load.return_value, "oa")._cached())

    @patch("net.PAUSED", {})
    def test_stop_after_either_stage_is_rate_limited(self):
        for target in (self.metadata, self.get):
            target.side_effect = net.Failure("http_429", "wait")
            out = self.run_cli("medrxiv" if target is self.metadata else "biorxiv", rx.DOI, rx.DOI)
            self.assertEqual((out["stopped"], out["not_attempted"]), ("http_429", 1))
            target.side_effect = None
