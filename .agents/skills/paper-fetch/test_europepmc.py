"""Europe PMC full text: exact identifier, rights, JATS body and offline reuse."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import net
import paper
from discovery import EPMC

DOI = "10.1234/ABC+1"
PMC = "PMC234"
HIT = {"doi": DOI.lower(), "pmcid": PMC, "isOpenAccess": "Y", "hasSuppl": "Y"}
TEXT = "PRIVATE_TEXT" * 20
ARTICLE = ('<article xmlns="urn:jats"><front><article-meta>'
           f'<article-id pub-id-type="pmc">234</article-id><article-id pub-id-type="doi">{DOI}</article-id>'
           f'</article-meta></front><body><p>{TEXT}</p></body></article>').encode()


def response(*hits):
    return {"resultList": {"result": list(hits)}, "hitCount": len(hits)}


class EuropePMC(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = {"output": tmp.name, "elsevier": "PRIVATE_KEY"}
        self.mock("vault.load", return_value=self.cfg)
        self.meta = self.mock("net.metadata", return_value=response(HIT))
        self.get = self.mock("net.get", return_value=ARTICLE)

    def mock(self, target, **kw):
        p = patch(target, **kw)
        self.addCleanup(p.stop)
        return p.start()

    def one(self, identifier=DOI, *args, source="europepmc"):
        result = paper.cli(paper.parse_args(["download", identifier, "--source", source, *args]))
        self.assertNotRegex(json.dumps(result), "PRIVATE_|unexpected")
        return result["results"][0]

    def test_doi_and_pmcid_query_and_cache(self):
        for identifier, query in [(DOI, f'DOI:"{DOI}"'), (PMC, "PMCID:" + PMC)]:
            row = self.one(identifier)
            self.assertEqual((row["source"], row["format"], row["cached"]), ("europepmc", "xml", False))
            self.assertEqual(Path(row["path"]).read_bytes(), ARTICLE)
            url = self.meta.call_args.args[0]
            self.assertTrue(url.startswith(EPMC + "search?"))
            params = parse_qs(urlsplit(url).query)
            self.assertEqual((params["query"], params["resultType"]), ([query], ["core"]))
            self.get.assert_called_once_with(EPMC + PMC + "/fullTextXML", accept="application/xml")
            self.assertTrue(self.one(identifier, source="auto")["cached"])
            self.meta.assert_called_once()
            self.get.reset_mock()
            self.meta.reset_mock()

    def test_id_only_pmc_record_without_doi(self):
        self.meta.return_value = response(dict(HIT, doi=None))
        self.get.return_value = ARTICLE.replace(b'<article-id pub-id-type="doi">10.1234/ABC+1</article-id>', b"")
        self.assertTrue(self.one(PMC)["ok"])

    def test_reject_malformed_ambiguous_or_unlicensed_hits(self):
        for data in [{}, dict(response(HIT), errCode=1), response(), response(dict(HIT, doi="10.1234/other")),
                     response(dict(HIT, pmcid="PMC234/fullTextXML")), response(dict(HIT, isOpenAccess="N")),
                     response(dict(HIT, inEPMC="N")), response(HIT, dict(HIT, pmcid="PMC456")),
                     dict(response(HIT), hitCount=11)]:
            self.meta.return_value = data
            self.assertFalse(self.one()["ok"])
        self.get.assert_not_called()

    def test_retractions_stop_without_downloading(self):
        for flag in [{"isRetracted": "Y"}, {"pubTypeList": {"pubType": ["Retracted Publication"]}},
                     {"commentCorrectionList": {"commentCorrection": [{"type": "RetractionIn"}]}}]:
            self.meta.return_value = response(dict(HIT, **flag))
            self.assertEqual(self.one()["code"], "retracted")
        self.get.assert_not_called()

    def test_no_mismatches_bodyless_wrappers_or_unsafe_xml(self):
        for invalid in [b"<html>PRIVATE_ERROR</html>", b"<article/>", ARTICLE.replace(b"234<", b"999<"),
                        ARTICLE.replace(DOI.encode(), b"10.1234/different"), ARTICLE.replace(b"body", b"abstract"),
                        ARTICLE.replace(TEXT.encode(), b""), b'<!DOCTYPE article [<!ENTITY x "value">]>' + ARTICLE]:
            self.get.return_value = invalid
            self.assertFalse(self.one()["ok"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_invalid_cache_and_bad_refresh_are_not_reported_as_fulltext(self):
        path = Path(self.one(PMC)["path"])
        self.get.return_value = b"<error/>"
        self.assertFalse(self.one(PMC, "--refresh")["ok"])
        self.assertEqual(path.read_bytes(), ARTICLE)
        path.write_bytes(ARTICLE.replace(b"234<", b"999<"))
        self.assertFalse(self.one(PMC)["ok"])
        self.assertEqual(self.get.call_count, 3)

    def test_oa_fallback_from_cloud_and_reading_exclusion(self):
        self.mock("pmc.article", side_effect=net.Failure("no_pmc_release", "not available"))
        self.assertEqual(self.one(PMC, source="oa")["source"], "europepmc")
        self.assertFalse(self.one(PMC, "--reading-pdf", source="oa")["ok"])
        self.assertEqual(self.one(PMC, "--format", "pdf")["code"], "unsupported_format")
        self.assertFalse(self.one("arXiv:2101.00001")["ok"])
        self.get.assert_called_once()
        self.meta.assert_called_once()

    def test_real_resolver_bundle_contract_only_requests_zip(self):
        from test_supp_validate import package
        self.get.return_value = package({"extra.txt": b"test data"})
        row = self.one(PMC, "--supplements")
        self.assertEqual((row["status"], row["bundle_successes"]), ("bundle_downloaded", 1))
        self.assertEqual(self.get.call_count, 1)
        self.assertIn("/supplementaryFiles?", self.get.call_args.args[0])
        self.assertTrue(self.get.call_args.kwargs["supplement"])

    def test_rate_limit_metadata_and_xml_stop_queue(self):
        for stage in [self.meta, self.get]:
            stage.side_effect = net.Failure("http_429", "pause")
            result = paper.cli(paper.parse_args(["download", DOI, PMC, "--source", "europepmc"]))
            self.assertEqual((result["stopped"], result["not_attempted"]), ("http_429", 1))
            stage.side_effect = None
        self.get.assert_called_once()
