"""Offline discovery regressions; no user settings, network or article files."""
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import net
import vault
from discovery import normalize, search


class TestDiscovery(unittest.TestCase):
    def setUp(self):
        for mock in (patch.object(net, "get", side_effect=AssertionError("unexpected download")),
                     patch.object(vault, "user_dir", side_effect=AssertionError("unexpected settings access"))):
            mock.start()
            self.addCleanup(mock.stop)
        metadata = patch.object(net, "metadata")
        self.metadata = metadata.start()
        self.addCleanup(metadata.stop)

    def test_identifiers(self):
        for raw, expected in (
            (" 10.1234/AbC/DEF.3 ", "10.1234/AbC/DEF.3"),
            ("DOI: 10.1234/AbC(1)", "10.1234/AbC(1)"),
            ("pmc999999999999", "PMC999999999999"),
            ("9912.99999v3", "arXiv:9912.99999v3"),
            ("arXiv:hep-th/9912999v4", "arXiv:hep-th/9912999v4"),
            ("10.48550/arXiv.9912.9999", "arXiv:9912.9999"),
            ("https://doi.org/10.48550/arXiv.math.GT%2F9912999", "arXiv:math.GT/9912999"),
            ("http://DX.DOI.ORG/10.1234%2FA%23B%3FC+Z?x=1#y", "10.1234/A#B?C+Z"),
            ("https://www.doi.org:443/10.1234/A%252FB", "10.1234/A%2FB"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize(raw), expected)
        self.metadata.assert_not_called()

    def test_wiley_urls_extract_the_entire_doi(self):
        for host in ("onlinelibrary.wiley.com", "chemistry-europe.onlinelibrary.wiley.com"):
            for mode in ("", "full/", "abs/", "pdf/", "epdf/"):
                url = f"https://{host}/doi/{mode}10.1002%2Fdemo(1)/sub.pdf?tracking=test#section"
                with self.subTest(url=url):
                    self.assertEqual(normalize(url), "10.1002/demo(1)/sub.pdf")
        self.metadata.assert_not_called()

    def test_arxiv_urls_identify_legacy_versions_and_pdf_extension(self):
        for identifier in ("9912.9999", "9912.99999v12", "math.GT/9912999v2", "hep-th/9912999"):
            for path in ("abs/{}", "pdf/{}", "pdf/{}.pdf"):
                with self.subTest(identifier=identifier, path=path):
                    url = "https://arxiv.org/" + path.format(identifier) + "?download=1#page=4"
                    self.assertEqual(normalize(url), "arXiv:" + identifier)
        self.metadata.assert_not_called()

    def test_ambiguous_punctuation_requires_confirmation_not_truncation(self):
        self.assertEqual(normalize("10.1234/test(1)"), "10.1234/test(1)")
        for suffix in (".", ",", ";", ")", "]", "。", "，", "；", "）"):
            doi = "10.1234/sample" + suffix
            for raw in (doi, "https://doi.org/" + doi):
                with self.subTest(raw=raw), self.assertRaisesRegex(net.Failure, "确认.*doi:"):
                    normalize(raw)
            self.assertEqual(normalize("doi:" + doi), doi)
        self.metadata.assert_not_called()

    def test_malformed_or_unsupported_inputs(self):
        for raw in (
            "", None, "pmc0", "10.123/demo", "10.1234/", "10.1234/abc def", "10.1234/abc\nx",
            "10.1234/" + "x" * 293, "10.1234/../x", "doi:10.1234/a//b", "doi:10.1234/x/./a",
            "arXiv:9912.99999v0", "arXiv:9912.99999.pdf", "10.48550/arxiv.9912.99999v0",
            "ftp://doi.org/10.1234/sample", "https://doi.org.example/10.1234/sample",
            "https://arxiv.org.example/pdf/9912.99999", "https://arxiv.org/abs/9912.99999.pdf",
            "https://arxiv.org/pdf/9912.99999.pdf.pdf", "https://arxiv.org/abs/10.1234/sample",
            "https://doi.org/PMC999", "https://doi.org/9912.99999", "https://doi.org//10.1234/sample",
            "https://doi.org/10.1234/%2E%2e/x", "https://doi.org/10.1234/x%0d",
            "https://doi.org/10.1234/x%FF", "https://doi.org/10.1234/x%QZ",
            "https://doi.org/10.1234/x%5cy", "https://do\ti.org/10.1234/sample",
            "https://user@doi.org/10.1234/sample", "https://doi.org:8443/10.1234/sample",
            "https://[broken/10.1234/sample", "https://fakeonlinelibrary.wiley.com/doi/10.1002/demo",
            "https://onlinelibrary.wiley.com.example/doi/10.1002/demo",
            "https://onlinelibrary.wiley.com/other/10.1002/demo",
            "https://onlinelibrary.wiley.com/doi/supp/10.1002/demo",
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(net.Failure) as error:
                    normalize(raw)
                self.assertEqual(error.exception.code, "invalid_id")
        self.metadata.assert_not_called()

    def test_crossref_resolves_only_the_exact_doi(self):
        for query, doi, path in (
            ("10.1234/Example", "10.1234/example", "10.1234/Example"),
            ("DOI: 10.1234/V1.", "10.1234/v1.", "10.1234/V1."),
            ("https://doi.org/10.1234%2FA%23B%3FC+D/E?ref=ignored#x",
             "10.1234/a#b?c+d/e", "10.1234/A%23B%3FC%2BD%2FE"),
            ("http://dx.doi.org/10.1234/A%252FB", "10.1234/A%2FB", "10.1234/A%252FB"),
            ("10.48550/arXiv.9912.9999", "10.48550/arxiv.9912.9999", "10.48550/arXiv.9912.9999"),
        ):
            with self.subTest(query=query):
                self.metadata.reset_mock()
                self.metadata.return_value = {"status": "ok", "message-type": "work", "message": {
                    "DOI": doi, "title": ["Registered title"], "published": {"date-parts": [[2024]]}}}
                result = search(query, 20)
                self.metadata.assert_called_once_with("https://api.crossref.org/works/" + path)
                self.assertEqual(result, {"ok": True, "source": "crossref", "warnings": [], "results": [{
                    "doi": doi, "title": "Registered title", "year": 2024, "type": None,
                    "publisher": None, "journal": None}]})

    def test_crossref_ambiguous_or_unsafe_identifiers_do_not_become_queries(self):
        for query in ("10.1234/demo.", "https://doi.org/10.1234/example)", "doi:10.1234/x/../other",
                      "10.1234/./x", "10.1234/a//b", "https://doi.org/10.1234/%2e%2e/x",
                      "https://doi.org/10.1234/a%5cb", "https://doi.org.evil.example/10.1234/x",
                      "https://user@doi.org/10.1234/x", "10.1234/title with spaces"):
            with self.subTest(query=query), self.assertRaises(net.Failure) as error:
                search(query)
            self.assertEqual(error.exception.code, "invalid_id")
        self.metadata.assert_not_called()

    def test_crossref_bad_exact_record_and_http_failure_never_fall_back(self):
        for response, code in (
            ({"message": {"DOI": "10.1234/demo2"}}, "wrong_article"),
            ({"message": {"title": ["Demo"]}}, "invalid_response"),
            ({"message": {"DOI": ["10.1234/demo"]}}, "invalid_response"),
            ({"status": "error", "message": {"DOI": "10.1234/demo"}}, "invalid_response"),
            ({"message": {"items": [{"DOI": "10.1234/demo"}]}}, "invalid_response"),
            (net.Failure("http_404", "not found"), "http_404"),
            (net.Failure("http_429", "stop"), "http_429"),
        ):
            self.metadata.reset_mock()
            self.metadata.side_effect = [response]
            with self.subTest(code=code), self.assertRaises(net.Failure) as error:
                search("10.1234/demo")
            self.assertEqual(error.exception.code, code)
            self.metadata.assert_called_once_with("https://api.crossref.org/works/10.1234/demo")

    def test_titles_recover_late_exact_match_and_disambiguate_versions(self):
        query = "Measuring long-term changes in coastal waters"
        formatted = "MEASURING long–term changes in <i>coastal</i> waters."

        def item(title, doi, kind="journal-article"):
            return {"title": [title], "DOI": "10.1234/" + doi, "type": kind, "published": {"date-parts": [[2024]]}}

        items = [item("Comment on: " + query, "comment"), item(query, "peer", "peer-review"),
                 item("Author correction: " + query, "correction"), item(query, "draft", "posted-content"),
                 item(query + " of the Arctic", "arctic"), item(query + " in summer", "summer"),
                 item(formatted, "original"), item(query, "ORIGINAL")]
        self.metadata.return_value = {"status": "ok", "message": {"items": items}}
        result = search(query, 5)
        self.metadata.assert_called_once()
        url = urlsplit(self.metadata.call_args.args[0])
        params = parse_qs(url.query)
        self.assertEqual((url.hostname, url.path), ("api.crossref.org", "/works"))
        self.assertEqual(params["query.title"], [query])
        self.assertGreaterEqual(int(params["rows"][0]), len(items))
        self.assertLessEqual(int(params["rows"][0]), 50)
        self.assertEqual(len(result["results"]), 5)
        self.assertEqual(result["results"][0]["title"], formatted)
        self.assertEqual([hit["doi"] for hit in result["results"][:4]],
                         ["10.1234/original", "10.1234/draft", "10.1234/summer", "10.1234/arctic"])
        self.assertEqual([w["code"] for w in result["warnings"]], ["ambiguous_title"])
        self.assertEqual(result["warnings"][0]["index"], 1)
        self.assertEqual(search(query, 1)["warnings"], result["warnings"])

    def test_incomplete_warning_follows_ranked_result_without_duplicate_warning(self):
        query = "A map of the northern sky"
        self.metadata.return_value = {"message": {"items": [
            {"DOI": "10.1234/unrelated", "title": ["Other"]},
            {"DOI": "10.1234/sky", "title": [query]},
            {"DOI": "10.1234/SKY", "title": [query]},
        ]}}
        result = search(query, 1)
        self.assertEqual([hit["doi"] for hit in result["results"]], ["10.1234/sky"])
        self.assertEqual([(w["index"], w["code"]) for w in result["warnings"]], [(1, "incomplete_record")])

    def test_title_candidates_and_output_are_bounded(self):
        query = "Water quality in coastal environments"
        items = [{"DOI": f"10.1234/{i}", "title": [f"{query} {i}"]} for i in range(60)]
        items.append({"DOI": "10.1234/beyond", "title": [query]})
        self.metadata.return_value = {"message": {"items": items}}
        result = search(query, 20)
        params = parse_qs(urlsplit(self.metadata.call_args.args[0]).query)
        self.assertLessEqual(int(params["rows"][0]), 50)
        self.assertEqual([hit["doi"] for hit in result["results"]], [f"10.1234/{i}" for i in range(20)])
        self.assertEqual([w["index"] for w in result["warnings"]], list(range(1, 21)))

    def test_keywords_and_europepmc_keep_their_original_query(self):
        self.metadata.return_value = {"message": {"items": []}, "resultList": {"result": []}}
        for query in ("coastal water quality", "海洋与气候变化"):
            search(query, 3)
            params = parse_qs(urlsplit(self.metadata.call_args.args[0]).query)
            self.assertEqual(params["query.bibliographic"], [query])
            self.assertEqual(params["rows"], ["3"])
        search("10.1234/demo", 3, "europepmc")
        url = urlsplit(self.metadata.call_args.args[0])
        self.assertEqual(url.hostname, "www.ebi.ac.uk")
        self.assertEqual(parse_qs(url.query)["query"], ["10.1234/demo"])

    def test_crossref_missing_dates_and_malformed_rows(self):
        dates = [None, {}, {"date-parts": []}, {"date-parts": [[]]}, {"date-parts": [None]}]
        data = [{"DOI": "10.1234/demo", "title": ["Undated"], "published": date} for date in dates]
        data.extend([None, {"title": [None], "DOI": "10.1234/other", "container-title": 2},
                     {"title": ["Valid"], "DOI": "10.1234/end", "published": {"date-parts": [[2020, 4]]},
                      "container-title": ["Journal"], "type": "article", "publisher": "Example"}])
        self.metadata.return_value = {"status": "ok", "message": {"items": data}}
        query = "A & B = 示例"
        result = search(query, 10)
        self.assertTrue(result["ok"])
        self.assertEqual(result["source"], "crossref")
        self.assertEqual([x["year"] for x in result["results"]], [None] * 6 + [2020])
        self.assertEqual(result["results"][-1], {"title": "Valid", "year": 2020, "journal": "Journal",
                         "doi": "10.1234/end", "type": "article", "publisher": "Example"})
        self.assertEqual([w["index"] for w in result["warnings"]], list(range(1, 8)))
        self.assertEqual(result["warnings"][5]["code"], "invalid_record")
        url = urlsplit(self.metadata.call_args.args[0])
        self.assertEqual(url.hostname, "api.crossref.org")
        self.assertEqual(parse_qs(url.query)["query.bibliographic"], [query])
        self.assertEqual(parse_qs(url.query)["rows"], ["10"])

    def test_europepmc_partial_rows_and_limit(self):
        self.metadata.return_value = {"resultList": {"result": [
            {"title": None, "pmcid": "PMC999999999999"}, {}, {"title": "Partial"},
            {"title": "x" * 600, "pubYear": "2021", "doi": "10.1234/end", "isOpenAccess": "Y"},
            {"title": "Beyond limit"}]}}
        result = search("X+Y", 4, "europepmc")
        self.assertEqual(result["source"], "europepmc")
        self.assertEqual([x["title"] for x in result["results"]], ["", "Partial", "x" * 500])
        self.assertEqual(result["results"][-1], {"title": "x" * 500, "year": "2021", "journal": None,
                         "doi": "10.1234/end", "open": "Y", "pmcid": None})
        self.assertEqual([w["index"] for w in result["warnings"]], [1, 2, 3])
        url = urlsplit(self.metadata.call_args.args[0])
        self.assertEqual(url.hostname, "www.ebi.ac.uk")
        self.assertEqual(parse_qs(url.query), {"query": ["X+Y"], "pageSize": ["4"], "format": ["json"]})

    def test_bad_unicode_in_one_row_cannot_break_utf8_output(self):
        self.metadata.return_value = {"resultList": {"result": [
            {"title": "invalid\ud800", "doi": "10.1234/demo"}, {"title": "Valid"}]}}
        result = search("demo", db="europepmc")
        self.assertEqual([x["title"] for x in result["results"]], ["", "Valid"])
        json.dumps(result, ensure_ascii=False).encode("utf-8")

    def test_reject_bad_queries_before_network(self):
        for query, limit, db in ((" ", 1, "crossref"), ("x" * 401, 1, "europepmc"), ("x", 21, "crossref"),
                                 ("x", 0, "crossref"), ("x", 1.5, "crossref"), ("x", 5, "other")):
            with self.subTest(limit=limit, db=db), self.assertRaises(net.Failure) as error:
                search(query, limit, db)
            self.assertEqual(error.exception.code, "invalid_query")
        self.metadata.assert_not_called()

    def test_broken_responses_are_not_empty_successes(self):
        for db, group, key in (("crossref", "message", "items"), ("europepmc", "resultList", "result")):
            empty = {group: {key: []}}
            self.metadata.return_value = empty
            self.assertEqual(search("x", db=db), {"ok": True, "source": db, "results": [], "warnings": []})
            for data in (None, {}, {group: {}}, {group: {key: None}}, {group: {key: "invalid"}},
                         {group: {key: [None, {}, 123]}}, {**empty, "status": "error"}, {**empty, "errCode": 400}):
                self.metadata.return_value = data
                with self.subTest(data=data), self.assertRaises(net.Failure) as error:
                    search("x", db=db)
                self.assertEqual(error.exception.code, "invalid_response")

    def test_network_failures_propagate_without_retry(self):
        for code in ("http_429", "timeout", "invalid_json"):
            self.metadata.reset_mock()
            self.metadata.side_effect = net.Failure(code, "synthetic failure")
            with self.assertRaises(net.Failure) as error:
                search("demo")
            self.assertEqual(error.exception.code, code)
            self.metadata.assert_called_once()


if __name__ == "__main__":
    unittest.main()
