"""Offline contract for the four open PDF routes. No real records or keys."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import net
import paper
import settings

FRONT = "10.3389/fdemo.2099.00001"
MDPI = "10.3390/demo000001"
APS = "10.1103/PhysRevExample.0.000000"
ELIFE = "10.7554/eLife.00000"
CC = "https://creativecommons.org/licenses/by/4.0/"
PRIMARY = "https://www.mdpi.com/0000-0000/1/2/3"
ELIFE_PDF = "https://cdn.elifesciences.org/articles/00000/elife-00000-v3.pdf"
PDF = b"%PDF-1.6\n<</Type/Pages/Count 2>><</Type/Page>><</Type/Page>>" + b"0" * 1200 + b"\n%%EOF"


def registry(doi=ELIFE, url=ELIFE_PDF):
    return {"status": "ok", "message": {
        "DOI": doi, "type": "journal-article", "resource": {"primary": {"URL": PRIMARY}},
        "license": [{"URL": CC, "content-version": "vor", "start": {"timestamp": 1}}],
        "link": [{"URL": url, "content-type": "application/pdf", "content-version": "vor",
                  "intended-application": "text-mining"}]}}


class TestPublisherRoutes(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.folder = Path(td.name)
        self.cfg = {"output": td.name, "elsevier": "DUMMY_A", "wiley": "DUMMY_B"}
        self.meta = self.mock("net.metadata")
        self.get = self.mock("net.get", return_value=PDF)
        self.mock("vault.load", return_value=self.cfg)

    def mock(self, target, **options):
        p = patch(target, **options)
        self.addCleanup(p.stop)
        return p.start()

    def fetch(self, doi, src, fmt="auto", **kw):
        result = paper.Fetch(doi, self.cfg, src, fmt, **kw).run()
        self.assertNotRegex(json.dumps(result), "DUMMY_|local-only|https://api[.]")
        return result

    def test_automatic_and_gui_routes(self):
        self.assertEqual(set(settings.OPTIONS.values()), set(paper.SOURCES))
        self.assertEqual(set(paper.publishers.SOURCES), {"frontiers", "mdpi", "aps", "elife"})
        repositories = ["pmc", "unpaywall", "openalex", "semanticscholar", "core", "europepmc"]
        for mode in ("auto", "oa"):
            for doi, src in [(ELIFE, "elife"), (FRONT, "frontiers"), (MDPI, "mdpi"), (APS, "aps")]:
                self.assertEqual(paper.routes(doi, mode), [src, *repositories])
        self.assertEqual(paper.routes("PMC123", "auto"), ["pmc", "europepmc"])
        self.assertEqual(paper.routes("10.1234/demo", "oa"), repositories)
        self.assertEqual(paper.routes("arXiv:9912.99999", "auto"), ["arxiv"])

    def test_supported_pasted_urls_are_parsed_offline(self):
        for url, expected in [("https://www.frontiersin.org/journals/demo/articles/" + FRONT + "/full", FRONT),
                              ("https://www.frontiersin.org/articles/" + FRONT + "/pdf", FRONT),
                              ("https://elifesciences.org/articles/00000", ELIFE),
                              ("https://link.aps.org/doi/" + APS, APS)]:
            self.assertEqual(paper.normalize(url + "?ref=ignored#part"), expected)
        for url in ["https://www.frontiersin.org.invalid/articles/" + FRONT + "/pdf",
                    "https://link.aps.org/doi/" + MDPI, "https://elifesciences.org/articles/00000/reviews",
                    PRIMARY, "https://elsewhere.invalid/" + FRONT]:
            with self.assertRaises(net.Failure):
                paper.normalize(url)
        self.get.assert_not_called()
        self.meta.assert_not_called()

    def test_wrong_sources_formats_and_path_inputs_do_not_connect(self):
        for src in paper.publishers.SOURCES:
            self.assertFalse(self.fetch("10.1234/unknown", src)["ok"])
            self.assertEqual(self.fetch(FRONT, src, "xml")["code"], "unsupported_format")
        for doi in (FRONT + "/file", FRONT + "#token", FRONT + "%2Furl", "10.3389/example"):
            self.assertFalse(self.fetch(doi, "frontiers")["ok"])
        self.assertFalse(self.fetch(ELIFE + ".fig1", "elife")["ok"])
        self.meta.assert_not_called()
        self.get.assert_not_called()

    def test_frontiers_needs_no_lookup_or_credentials(self):
        r = self.fetch(FRONT.upper(), "oa")
        self.assertEqual(r["source"], "frontiers")
        self.get.assert_called_once_with("https://www.frontiersin.org/articles/" + FRONT + "/pdf", accept="application/pdf")
        self.assertTrue(self.fetch(FRONT, "auto")["cached"])
        self.meta.assert_not_called()
        self.assertEqual(self.get.call_count, 1)

    def test_mdpi_uses_canonical_oa_page_not_similarity_links(self):
        self.meta.return_value = registry(MDPI, "https://unknown.invalid/other.pdf")
        self.assertEqual(self.fetch(MDPI, "mdpi")["license"], CC)
        self.get.assert_called_once_with(PRIMARY + "/pdf", accept="application/pdf")
        for bad in [PRIMARY + "?secret=stop", PRIMARY + "/../4", PRIMARY.replace("mdpi.com", "mdpi.com.invalid")]:
            self.meta.return_value["message"]["resource"]["primary"]["URL"] = bad
            self.assertFalse(self.fetch(MDPI, "mdpi", refresh=True)["ok"])
        self.assertEqual(self.get.call_count, 1)

    def test_aps_rights_and_id_must_match(self):
        for consent, doi in [(False, APS), ("true", APS), (True, "10.1103/other")]:
            self.meta.return_value = {"data": {"identifiers": {"doi": doi}, "rights": {"creativeCommons": consent}}}
            self.assertFalse(self.fetch(APS, "aps")["ok"])
        self.get.assert_not_called()
        self.meta.return_value = {"data": {"identifiers": {"doi": APS}, "rights": {"creativeCommons": True}}}
        self.assertTrue(self.fetch(APS, "aps")["ok"])
        self.assertEqual(self.meta.call_args.kwargs["accept"], "application/vnd.tesseract.article+json")
        self.get.assert_called_once_with("https://harvest.aps.org/v2/journals/articles/" + APS.lower(), accept="application/pdf")

    def test_elife_requires_registered_version_and_reuses_cache(self):
        self.meta.return_value = registry()
        result = self.fetch(ELIFE, "elife")
        self.assertEqual(result["license"], CC)
        self.assertTrue(self.fetch(ELIFE, "oa")["cached"])
        self.get.assert_called_once_with(ELIFE_PDF, accept="application/pdf")
        self.assertEqual(self.meta.call_count, 1)

    def test_reject_unlicensed_future_or_ambiguous_versions(self):
        for changes in [{"content-version": "am"}, {"content-version": "tdm"}, {"start": {}},
                        {"start": {"timestamp": 10**15}}, {"URL": CC + "?x=1"}, {"URL": "https://not-cc.invalid/"}]:
            self.meta.return_value = registry()
            self.meta.return_value["message"]["license"][0].update(changes)
            self.assertEqual(self.fetch(ELIFE, "elife")["attempts"][0]["code"], "no_oa_license")
        self.meta.return_value = registry(ELIFE, ELIFE_PDF)
        self.meta.return_value["message"]["link"].append(dict(self.meta.return_value["message"]["link"][0],
                                                              URL=ELIFE_PDF.replace("-v3", "-v2")))
        self.assertFalse(self.fetch(ELIFE, "elife")["ok"])
        self.get.assert_not_called()

    def test_no_trust_in_unknown_wrong_or_other_purpose_links(self):
        for changes in [{"content-version": "am"}, {"intended-application": "similarity-checking"},
                        {"content-type": "text/html"}, {"URL": ELIFE_PDF.replace("00000", "00001")},
                        {"URL": ELIFE_PDF.replace(".org/", ".org.invalid/")}, {"URL": ELIFE_PDF + "?token=x"}]:
            self.meta.return_value = registry()
            self.meta.return_value["message"]["link"][0].update(changes)
            self.assertEqual(self.fetch(ELIFE, "elife")["attempts"][0]["code"], "no_tdm_pdf")
        self.get.assert_not_called()

    def test_wrong_id_or_retraction_prevents_download(self):
        self.meta.return_value = registry("10.7554/elife.00001")
        self.assertEqual(self.fetch(ELIFE, "elife")["attempts"][0]["code"], "wrong_article")
        self.meta.return_value = registry()
        self.meta.return_value["message"]["updated-by"] = [{"type": "retraction"}]
        self.assertEqual(self.fetch(ELIFE, "auto")["code"], "retracted")
        self.assertEqual(self.meta.call_count, 2)
        self.get.assert_not_called()

    def test_auto_falls_back_to_pmc_on_unavailable_publisher(self):
        self.meta.return_value = registry(MDPI)
        self.meta.return_value["message"]["license"] = []
        with patch("pmc.article", return_value=("https://example.invalid/demo", {"pdf_url": True})) as route:
            result = self.fetch(MDPI, "auto")
        self.assertEqual(result["source"], "pmc")
        self.assertEqual(result["attempts"][0]["code"], "no_oa_license")
        route.assert_called_once_with(MDPI)
        self.get.assert_called_once_with("https://example.invalid/demo.pdf")
        self.assertTrue(self.fetch(MDPI, "auto")["cached"])
        self.assertEqual(self.meta.call_count, 1)

    def test_old_http_record_is_upgraded_before_whitelisting(self):
        self.meta.return_value = registry(ELIFE, ELIFE_PDF.replace("https:", "http:"))
        self.assertTrue(self.fetch(ELIFE, "elife")["ok"])
        self.get.assert_called_once_with(ELIFE_PDF, accept="application/pdf")

    def test_no_html_and_no_overwrite(self):
        r = self.fetch(FRONT, "frontiers")
        self.get.return_value = b"<html>login</html>"
        self.assertFalse(self.fetch(FRONT, "frontiers", refresh=True)["ok"])
        self.assertEqual(Path(r["path"]).read_bytes(), PDF)
        self.assertFalse(list(self.folder.glob("*.part")))

    def test_rate_limit_stops_in_metadata_or_file_request(self):
        for during_metadata in (True, False):
            self.get.reset_mock()
            self.meta.reset_mock()
            limited = net.Failure("http_429", "stop")
            self.meta.side_effect = limited if during_metadata else None
            self.meta.return_value = registry(MDPI)
            self.get.side_effect = limited
            result = paper.cli(paper.parse_args(["download", MDPI, FRONT, "--source", "auto"]))
            self.assertEqual((result["stopped"], result["not_attempted"]), ("http_429", 1))
            self.assertEqual(self.meta.call_count, 1)
            self.assertEqual(self.get.call_count, int(not during_metadata))


class TestPublisherNetwork(unittest.TestCase):
    @patch("net._pace")
    @patch("http.client.HTTPSConnection")
    def test_new_hosts_never_receive_credentials(self, connection, pace):
        for host in net.PUBLISHERS:
            with self.assertRaisesRegex(net.Failure, "认证"):
                net.get("https://" + host + "/", headers={"X-ELS-APIKey": "dummy"})
            self.assertFalse(net.archive_link("https://" + host + "/"))
        connection.assert_not_called()

    @patch("net._pace")
    @patch("http.client.HTTPSConnection")
    def test_redirect_and_rate_boundaries(self, connection, pace):
        a, b = MagicMock(), MagicMock()
        a.status, b.status, b.length = 302, 200, len(PDF)
        b.read.return_value = PDF
        a.getheader.return_value = "https://mdpi-res.com/example.pdf"
        connection.return_value.getresponse.side_effect = [a, b, a]
        self.assertEqual(net.get(PRIMARY + "/pdf"), PDF)
        self.assertEqual(pace.call_count, 2)
        a.getheader.return_value = "https://mdpi-res.com.invalid/example.pdf"
        with self.assertRaises(net.Failure) as err:
            net.get(PRIMARY + "/pdf")
        self.assertEqual(err.exception.code, "blocked_redirect")
        self.assertEqual(connection.call_count, 3)


if __name__ == "__main__":
    unittest.main()
