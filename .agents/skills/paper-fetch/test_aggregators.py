"""Offline tests for DOI-specific CORE and Semantic Scholar PDF discovery."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import aggregators
import net
import paper

DOI = "10.1234/AB+C"
OTHER = "10.1234/different"
LINK = "https://zenodo.org/records/123/files/article.pdf"
MIRROR = "https://core.ac.uk/download/24.pdf"
RUG = "https://pure.rug.nl/ws/files/123/article.pdf"
PDF = b"%PDF-1.7\n" + b"0" * 1200 + b"\n%%EOF"
OUTPUT = {"doi": DOI.lower(), "id": 24, "downloadUrl": LINK, "fulltextStatus": "enabled"}
S2 = {"externalIds": {"DOI": DOI.lower()}, "isOpenAccess": True,
      "openAccessPdf": {"url": LINK, "status": "GREEN"}}
S2_ARXIV = dict(S2, externalIds={"DOI": DOI, "ArXiv": "1905.00001v2"})


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = {"output": tmp.name, "core": "FAKE_CORE", "semanticscholar": "FAKE_S2"}
        self.mock("vault.load", return_value=self.cfg)
        self.get = self.mock("net.get", return_value=PDF)
        self.meta = self.mock("net.metadata")

    def mock(self, target, **kw):
        p = patch(target, **kw)
        self.addCleanup(p.stop)
        return p.start()

    def run_cli(self, *args):
        result = paper.cli(paper.parse_args(["download", *args]))
        self.assertNotRegex(json.dumps(result), "FAKE_|https://|PRIVATE_|unexpected")
        return result

    def one(self, src, *args):
        return self.run_cli(DOI, "--source", src, *args)["results"][0]

    def test_core_exact_doi_prefers_repository_no_token_and_reuses_cache(self):
        self.meta.return_value = {"results": [dict(OUTPUT, doi=OTHER, downloadUrl="https://osf.io/wrong"), OUTPUT]}
        result = self.one("core")
        request = self.meta.call_args
        self.assertTrue(request.args[0].startswith(aggregators.CORE + "search/outputs/?"))
        self.assertEqual(parse_qs(urlsplit(request.args[0]).query)["q"], [f'doi:"{DOI}"'])
        self.assertEqual(request.kwargs["headers"], {"Authorization": "Bearer FAKE_CORE"})
        self.get.assert_called_once_with(LINK, headers=None, accept="application/pdf")
        self.assertEqual((result["format"], result["edition"]), ("pdf", "unverified"))
        self.assertEqual(Path(result["path"]).read_bytes(), PDF)
        self.cfg.clear()
        self.cfg["output"] = str(self.root)
        cached = self.one("oa")
        self.assertTrue(cached["cached"])
        self.assertEqual(cached["edition"], "unverified")
        self.meta.assert_called_once()

    def test_core_allowed_prefers_original_over_mirror(self):
        row = dict(OUTPUT, deleted="ALLOWED", disabled=False, downloadUrl=MIRROR,
                   sourceFulltextUrls=["https://doi.org/" + DOI, "https://osf.io/item/", RUG],
                   urls=[{"type": "fulltext", "url": RUG}])
        self.meta.return_value = {"results": [dict(OUTPUT, downloadUrl=MIRROR), row]}
        result = self.one("core")
        self.assertTrue(result["ok"])
        self.assertEqual(result["edition"], "unverified")
        self.get.assert_called_once_with(RUG, headers=None, accept="application/pdf")
        self.assertTrue(self.one("core")["cached"])
        self.meta.assert_called_once()
        self.get.assert_called_once()

    def test_core_originals_deduplicate_and_share_direct_budget(self):
        row = {"doi": DOI, "id": 24, "deleted": "ALLOWED", "disabled": 0, "fulltext_status": "enabled",
               "download_url": MIRROR, "source_fulltext_urls": [RUG, RUG + "#page=1"],
               "urls": [{"type": "fulltext", "url": RUG}, {"type": "fulltext", "url": LINK}]}
        self.meta.return_value = {"results": [row, dict(OUTPUT, id=25)]}
        self.get.side_effect = [b"<html>not a PDF</html>", net.Failure("http_403", "denied"), PDF]
        self.assertTrue(self.one("core")["ok"])
        calls = self.get.call_args_list
        self.assertEqual([c.args[0] for c in calls], [RUG, LINK, aggregators.CORE + "outputs/24/download"])
        self.assertEqual([c.kwargs["headers"] for c in calls], [None, None, {"Authorization": "Bearer FAKE_CORE"}])

    def test_core_originals_reject_unrelated_inactive_or_untrusted_links(self):
        base = dict(OUTPUT, downloadUrl=MIRROR, deleted="ALLOWED", sourceFulltextUrls=[RUG])
        for fields in ({"doi": OTHER}, {"deleted": True}, {"deleted": "DELETED"}, {"deleted": "UNKNOWN"},
                       {"disabled": True}, {"isOpenAccess": False}, {"is_open_access": False},
                       {"fulltextStatus": "disabled"}, {"is_retracted": True}):
            with self.subTest(fields=fields):
                self.meta.return_value = {"results": [dict(base, **fields)]}
                self.assertFalse(self.one("core", "--refresh")["ok"])
        self.get.assert_not_called()
        unsafe = [None, {}, "https://osf.io/paper", "https://api.core.ac.uk/path.pdf",
                  "https://api.figshare.com/paper.pdf", "https://bad.invalid/paper.pdf",
                  "http://zenodo.org/file.pdf", "https://user@osf.io/file.pdf"]
        row = dict(base, sourceFulltextUrls=unsafe, source_fulltext_urls=RUG,
                   urls=[None, LINK, {"type": "thumbnail", "url": LINK}, {"type": "fulltext", "url": {}}])
        self.meta.return_value = {"results": [row]}
        self.assertTrue(self.one("core")["ok"])
        self.get.assert_called_once_with(MIRROR, headers=None, accept="application/pdf")

    def test_core_original_failure_falls_back_without_replaying_key(self):
        self.meta.return_value = {"results": [dict(OUTPUT, downloadUrl=MIRROR, sourceFulltextUrls=[RUG])]}
        self.get.side_effect = [net.Failure("http_403", "denied"), PDF]
        self.assertTrue(self.one("core")["ok"])
        self.assertEqual([c.args[0] for c in self.get.call_args_list], [RUG, MIRROR])
        self.assertTrue(all(c.kwargs["headers"] is None for c in self.get.call_args_list))

    def test_core_original_rate_limit_stops_batch_and_mirror_fallback(self):
        self.meta.return_value = {"results": [dict(OUTPUT, downloadUrl=MIRROR, sourceFulltextUrls=[RUG])]}
        self.get.side_effect = net.Failure("http_429", "stop")
        out = self.run_cli(DOI, OTHER, "--source", "core")
        self.assertEqual((out["stopped"], out["not_attempted"]), ("http_429", 1))
        self.get.assert_called_once_with(RUG, headers=None, accept="application/pdf")

    def test_core_bad_repository_response_then_metered_api_only_once(self):
        self.meta.return_value = {"results": [OUTPUT, dict(OUTPUT, id=25)]}
        self.get.side_effect = [b"<html>PRIVATE_ERROR</html>", PDF]
        self.assertTrue(self.one("core")["ok"])
        self.assertEqual(self.get.call_count, 2)
        self.get.assert_called_with(aggregators.CORE + "outputs/24/download",
                                    headers={"Authorization": "Bearer FAKE_CORE"}, accept="application/pdf")

    def test_core_untrusted_link_is_never_followed_and_download_id_is_bounded(self):
        self.meta.return_value = {"results": [{"id": "42", "doi": DOI, "fulltext_status": "enabled",
                                               "download_url": "https://localhost/PRIVATE_TICKET"}]}
        self.assertTrue(self.one("core")["ok"])
        self.assertEqual(self.get.call_args.args[0], aggregators.CORE + "outputs/42/download")
        self.get.reset_mock()
        for row in [dict(OUTPUT, doi=OTHER), dict(OUTPUT, fulltextStatus="disabled"),
                    dict(OUTPUT, isOpenAccess=False), dict(OUTPUT, deleted=True), {"doi": DOI, "id": 7},
                    {"doi": DOI, "id": "../api", "fulltextStatus": "enabled"}]:
            self.meta.return_value = {"results": [row]}
            self.assertFalse(self.one("core", "--refresh")["ok"])
        self.get.assert_not_called()

    def test_no_token_or_wrong_format_and_id(self):
        self.cfg.pop("core")
        self.assertEqual(self.one("core")["attempts"][0]["code"], "not_configured")
        for name in aggregators.SOURCES:
            self.assertEqual(self.one(name, "--format", "xml")["code"], "unsupported_format")
            self.assertFalse(self.run_cli("PMC123", "--source", name)["ok"])
        self.get.assert_not_called()
        self.meta.assert_not_called()

    def test_semantic_doi_escape_and_credential_scope(self):
        self.meta.return_value = S2
        for token in ("FAKE_S2", ""):
            self.cfg["semanticscholar"] = token
            row = self.one("semanticscholar", "--refresh")
            self.assertEqual(row["edition"], "unverified")
            request = self.meta.call_args
            self.assertIn("/DOI:10.1234/AB%2BC?fields=", request.args[0])
            self.assertEqual(request.kwargs["headers"], {"x-api-key": token} if token else None)
            self.get.assert_called_with(LINK, headers=None, accept="application/pdf")

    def test_semantic_resolver_only_for_exact_acl_mapping(self):
        doi = "10.18653/v1/N19-0001"
        hit = dict(S2, externalIds={"DOI": doi, "ACL": "N19-0001", "ArXiv": "1905.00001v2"},
                   openAccessPdf={"url": "https://doi.org/" + doi.lower()})
        self.meta.return_value = hit
        args = [doi, "--source", "semanticscholar", "--refresh"]
        self.assertTrue(self.run_cli(*args)["ok"])
        self.assertEqual(self.get.call_args.args[0], "https://aclanthology.org/N19-0001.pdf")
        for other in ["N19-0002", "../N19-0001", "", None]:
            self.meta.return_value = dict(hit, externalIds=dict(hit["externalIds"], ACL=other))
            self.assertFalse(self.run_cli(*args)["ok"])
        self.get.assert_called_once()

    def test_semantic_acl_timeout_uses_one_keyless_arxiv_copy_and_cache(self):
        doi = "10.18653/v1/N19-0001"
        self.meta.return_value = dict(S2, externalIds={"DOI": doi, "ACL": "N19-0001", "ArXiv": "1905.00001v2"},
                                      openAccessPdf={"url": "https://doi.org/" + doi})
        self.get.side_effect = [net.Failure("timeout", "来源响应超时。"), PDF]
        for cached in (False, True):
            row = self.run_cli(doi, "--source", "semanticscholar")["results"][0]
            self.assertEqual((row["source"], row["edition"], row["cached"]), ("semanticscholar", "unverified", cached))
            self.assertEqual(Path(row["path"]).read_bytes(), PDF)
        self.meta.assert_called_once()
        self.assertEqual(self.meta.call_args.kwargs["headers"], {"x-api-key": "FAKE_S2"})
        calls = self.get.call_args_list
        self.assertEqual([c.args[0] for c in calls], ["https://aclanthology.org/N19-0001.pdf",
                                                      "https://arxiv.org/pdf/1905.00001v2"])
        self.assertTrue(all(c.kwargs == {"headers": None, "accept": "application/pdf"} for c in calls))

    def test_semantic_exact_aps_resolver_uses_only_independent_arxiv_link(self):
        doi = "10.1103/PhysRevExample.0.000001"
        ids = {"DOI": doi, "ArXiv": "1905.00001"}
        endpoint = "https://link.aps.org/pdf/" + doi
        for url in (endpoint + "2", endpoint + "?x", endpoint.replace(".org/", ".org.invalid/"), endpoint):
            self.meta.return_value = dict(S2, externalIds=ids, openAccessPdf={"url": url})
            result = self.run_cli(doi, "--source", "semanticscholar", "--refresh")
            self.assertEqual(result["ok"], url == endpoint)
        self.get.assert_called_once_with("https://arxiv.org/pdf/1905.00001", headers=None, accept="application/pdf")
        self.assertEqual(result["results"][0]["edition"], "unverified")

    def test_semantic_only_bare_arxiv_ids_and_no_same_site_retry(self):
        for value in (None, 123, [], {}, "arXiv:1905.00001", "https://arxiv.org/pdf/1905.00001",
                      "../1905.00001", "1905.00001?key=PRIVATE_", "1905.00001#page=1", "1905.00001.pdf",
                      "1905.00001v0", "1905.00001v01", "1905.00001v" + "1" * 70, "1905.00001\n",
                      "1900.00001", "1913.00001", "1905.00000", "1905.００００１", "hep-th/../9912999"):
            with self.subTest(value=value):
                self.meta.return_value = dict(S2, externalIds={"DOI": DOI, "ArXiv": value})
                self.assertEqual(aggregators._semantic(DOI, None), [(LINK, None)])
        for url in ("https://arxiv.org/pdf/1905.00001v2", "https://www.ARXIV.org:443/pdf/1905.00001.pdf#page=2"):
            self.get.reset_mock()
            self.meta.return_value = dict(S2_ARXIV, openAccessPdf={"url": url})
            self.get.side_effect = net.Failure("timeout", "超时。")
            failure = self.one("semanticscholar")["attempts"][0]
            self.assertIn("1/1", failure["message"])
            self.get.assert_called_once_with(url.split("#")[0], headers=None, accept="application/pdf")

    def test_semantic_arxiv_requires_matching_open_nonretracted_record_and_trusted_primary(self):
        for fields in ({"isOpenAccess": False}, {"isRetracted": True}, {"is_retracted": True},
                       {"externalIds": dict(S2_ARXIV["externalIds"], DOI=OTHER)}, {"openAccessPdf": None},
                       {"openAccessPdf": {"url": LINK, "status": " closed "}},
                       {"openAccessPdf": {"url": "https://zenodo.org.invalid/paper.pdf"}}):
            with self.subTest(fields=fields):
                self.meta.return_value = dict(S2_ARXIV, **fields)
                row = self.one("semanticscholar")
                self.assertFalse(row["ok"])
                if fields.get("isRetracted") or fields.get("is_retracted"):
                    self.assertEqual(row["code"], "retracted")
        self.get.assert_not_called()

    def test_semantic_distinguishes_api_timeout_from_exhausted_file_candidates(self):
        self.cfg["semanticscholar"] = ""
        self.meta.side_effect = net.Failure("timeout", "超时。")
        failure = self.one("semanticscholar")["attempts"][0]
        self.assertEqual(failure["code"], "timeout")
        self.assertIn("API", failure["message"])
        self.get.assert_not_called()
        self.meta.side_effect = None
        self.meta.return_value = dict(S2, externalIds={"DOI": DOI, "ArXiv": "hep-th/9912999v4"})
        self.get.side_effect = [net.Failure("http_404", "未找到。"), b"%PDF-PRIVATE_truncated"]
        failure = self.one("semanticscholar")["attempts"][0]
        self.assertEqual(failure["code"], "invalid_pdf")
        self.assertIn("文件", failure["message"])
        self.assertIn("2/2", failure["message"])
        self.assertEqual([c.args[0] for c in self.get.call_args_list], [LINK, "https://arxiv.org/pdf/hep-th/9912999v4"])
        self.assertFalse(list(self.root.iterdir()))

    def test_semantic_stops_before_arxiv_on_access_or_safety_failure(self):
        self.meta.return_value = S2_ARXIV
        for code in ("http_401", "http_403", "blocked_redirect", "retracted", "busy", "tls", "too_large"):
            with self.subTest(code=code):
                self.get.reset_mock()
                self.get.side_effect = net.Failure(code, "已停止。")
                failure = self.one("semanticscholar")["attempts"][0]
                self.assertEqual(failure["code"], code)
                self.assertIn("1/2", failure["message"])
                self.get.assert_called_once_with(LINK, headers=None, accept="application/pdf")

    def test_semantic_no_retry_on_html_or_core_challenge(self):
        self.meta.return_value = S2_ARXIV
        self.get.return_value = b"<html>PRIVATE_challenge</html>"
        failure = self.one("semanticscholar")["attempts"][0]
        self.assertEqual(failure["code"], "invalid_pdf")
        self.get.assert_called_once_with(LINK, headers=None, accept="application/pdf")
        self.get.reset_mock()
        self.meta.return_value = dict(S2_ARXIV, openAccessPdf={"url": MIRROR})
        self.get.side_effect = net.CoreFileChallenge("http_403", "浏览器验证。")
        with self.assertRaisesRegex(net.CoreFileChallenge, "1/2.*浏览器验证"):
            aggregators.pdf(DOI, "semanticscholar", None, paper.check_file)
        self.get.assert_called_once_with(MIRROR, headers=None, accept="application/pdf")

    def test_semantic_partial_pdf_then_arxiv_rate_limit_stops_batch(self):
        self.meta.return_value = S2_ARXIV
        self.get.side_effect = [b"%PDF-PRIVATE_partial", net.Failure("http_429", "稍后重试。")]
        result = self.run_cli(DOI, OTHER, "--source", "semanticscholar")
        self.assertEqual((result["stopped"], result["not_attempted"]), ("http_429", 1))
        self.assertIn("2/2", result["results"][0]["message"])
        self.meta.assert_called_once()
        self.assertEqual(self.get.call_count, 2)

    def test_only_upgrade_exact_legacy_cvf_host(self):
        url = "http://openaccess.thecvf.com/content/ABC/papers/example.pdf"
        self.meta.return_value = dict(S2, openAccessPdf={"url": url})
        self.assertTrue(self.one("semanticscholar")["ok"])
        self.assertEqual(self.get.call_args.args[0], "https:" + url[5:])
        self.meta.return_value = dict(S2, openAccessPdf={"url": url.replace(".com/", ".com.invalid/")})
        self.assertFalse(self.one("semanticscholar", "--refresh")["ok"])
        self.get.assert_called_once()

    def test_no_blind_pdf_fetch_or_non_oa_substitution(self):
        for item in [{}, dict(S2, externalIds={"DOI": OTHER}), dict(S2, openAccessPdf=None),
                     dict(S2, isOpenAccess="true"), dict(S2, openAccessPdf={"url": LINK, "status": "CLOSED"})]:
            self.meta.return_value = item
            self.assertFalse(self.one("semanticscholar")["ok"])
        for url in ["https://doi.org/" + DOI, "https://localhost/", "https://zenodo.org.evil.invalid/",
                    "http://arxiv.org/", "https://api.core.ac.uk/v3/outputs/1/download", "https://x@osf.io/"]:
            self.meta.return_value = dict(S2, openAccessPdf={"url": url})
            self.assertEqual(self.one("semanticscholar")["attempts"][0]["code"], "no_archive_pdf")
        self.get.assert_not_called()

    def test_automatic_routing_uses_configured_sources_only(self):
        self.mock("pmc.article", side_effect=net.Failure("no_pmcid", "no record"))
        self.cfg.update(core="", semanticscholar="")
        self.assertFalse(self.one("auto")["ok"])
        self.meta.assert_not_called()
        self.cfg.update(core="FAKE_CORE", semanticscholar="FAKE_S2")
        self.meta.side_effect = [dict(S2, openAccessPdf=None), {"results": [OUTPUT]}]
        self.assertEqual(self.one("oa")["source"], "core")
        self.assertEqual(self.meta.call_count, 2)

    def test_bad_refresh_preserves_cache(self):
        self.meta.return_value = S2
        path = Path(self.one("semanticscholar")["path"])
        self.get.return_value = b"<html>PRIVATE_ERROR</html>"
        self.assertFalse(self.one("semanticscholar", "--refresh")["ok"])
        self.assertEqual(path.read_bytes(), PDF)

    def test_no_fallback_on_limit_or_confirmed_retraction(self):
        self.meta.return_value = {"results": [OUTPUT, dict(OUTPUT, isRetracted=True)]}
        self.assertEqual(self.one("core")["code"], "retracted")
        self.get.assert_not_called()
        for source, record in [("core", {"results": [OUTPUT]}), ("semanticscholar", S2_ARXIV)]:
            for at_metadata in (False, True):
                self.get.reset_mock()
                self.meta.return_value = record
                limited = net.Failure("http_429", "stop")
                self.meta.side_effect = limited if at_metadata else None
                self.get.side_effect = limited
                result = self.run_cli(DOI, OTHER, "--source", source)
                self.assertEqual((result["stopped"], result["not_attempted"]), ("http_429", 1))
                self.assertEqual(self.get.call_count, int(not at_metadata))


class HeaderTests(unittest.TestCase):
    @patch("net._pace")
    @patch("http.client.HTTPSConnection")
    def test_rug_permits_only_the_exact_public_file_path(self, connection, pace):
        self.assertTrue(net.archive_link(RUG))
        for url in [RUG.replace("pure.", "other."), RUG.replace("pure.", "sub.pure."),
                    RUG.replace("/ws/files/", "/api/"), RUG.replace("/123/", "/../"),
                    RUG + "?token=PRIVATE_TICKET", RUG + ".html", RUG.replace("/123/", "/123/%2F")]:
            self.assertFalse(net.archive_link(url))
            with self.assertRaises(net.Failure):
                net.get(url)
        with self.assertRaises(net.Failure):
            net.get(RUG, headers={"Authorization": "FAKE_SECRET"})
        connection.assert_not_called()
        redirect = MagicMock(status=302)
        redirect.getheader.return_value = RUG.replace("/123/", "/456/")
        connection.return_value.getresponse.return_value = redirect
        with self.assertRaises(net.Failure) as caught:
            net.get(RUG)
        self.assertEqual(caught.exception.code, "blocked_redirect")
        connection.assert_called_once()

    @patch("net.metadata")
    @patch("net._pace")
    @patch("http.client.HTTPSConnection")
    def test_core_file_challenge_never_retries_same_mirror(self, connection, pace, meta):
        for via_api in (False, True):
            connection.reset_mock()
            meta.return_value = {"results": [dict(OUTPUT, downloadUrl="" if via_api else MIRROR)]}
            redirect, challenge = MagicMock(status=302), MagicMock(status=403)
            redirect.getheader.return_value = MIRROR
            challenge.getheader.side_effect = {"cf-mitigated": "challenge"}.get
            conn = connection.return_value
            conn.getresponse.side_effect = [redirect, challenge] if via_api else [challenge]
            with self.assertRaises(net.CoreFileChallenge) as exc:
                aggregators.pdf(DOI, "core", "FAKE_SECRET", paper.check_file)
            self.assertEqual(exc.exception.code, "http_403")
            self.assertIn("浏览器验证", exc.exception.hint)
            self.assertEqual(conn.request.call_count, 2 if via_api else 1)
            self.assertNotIn("Authorization", conn.request.call_args.kwargs["headers"])
            challenge.read.assert_not_called()

    @patch("net._pace")
    @patch("http.client.HTTPSConnection")
    def test_header_allowlist_and_no_authorization_replay(self, connection, pace):
        for url, key, location in [(aggregators.CORE + "outputs/1/download", "Authorization", "https://core.ac.uk/x"),
                                   (aggregators.S2 + DOI, "x-api-key", aggregators.S2 + OTHER)]:
            for other in (LINK, "https://api.elsevier.com/", "https://www.ebi.ac.uk/"):
                with self.assertRaisesRegex(net.Failure, "认证"):
                    net.get(other, headers={key: "FAKE_SECRET"})
            first, last = MagicMock(status=302), MagicMock(status=200, length=len(PDF))
            first.getheader.return_value = location
            last.read.return_value = PDF
            conn = connection.return_value
            conn.getresponse.side_effect = [first, last]
            self.assertEqual(net.get(url, headers={key: "FAKE_SECRET"}), PDF)
            self.assertIn(key, conn.request.call_args_list[-2].kwargs["headers"])
            self.assertNotIn("FAKE_SECRET", str(conn.request.call_args_list[-1]))
