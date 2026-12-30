"""Offline Zenodo records API fixtures, without papers or file contents."""
import unittest
from unittest.mock import call, patch
from urllib.parse import parse_qs, urlsplit

import net
import supp_zenodo as zenodo

API = "https://zenodo.org/api/records"
DOI = "10.1234/Paper.1"


def data(record=123):
    doi = f"10.5281/zenodo.{record}"
    return {"id": record, "recid": str(record), "status": "published", "state": "done", "submitted": True,
            "doi": doi, "conceptrecid": "120", "conceptdoi": "10.5281/zenodo.120",
            "metadata": {"doi": doi, "access_right": "open", "resource_type": {"type": "dataset"},
                         "relations": {"version": [{"is_last": True}]},
                         "related_identifiers": [{"identifier": DOI, "scheme": "doi", "relation": "isSupplementTo"}]},
            "files": [{"key": "表 1+2.csv", "size": 100, "checksum": "md5:" + "A" * 32,
                       "links": {"self": "https://example.invalid/?token=PRIVATE"}}]}


def results(*ids):
    return {"hits": {"hits": [{"id": record} for record in ids], "total": len(ids)}}


class TestZenodo(unittest.TestCase):
    def setUp(self):
        block = patch.object(net, "get", side_effect=AssertionError("unexpected network request"))
        block.start()
        self.addCleanup(block.stop)
        mock = patch.object(net, "metadata", side_effect=AssertionError("unexpected metadata request"))
        self.metadata = mock.start()
        self.addCleanup(mock.stop)

    def test_direct_version_and_concept_pin_the_concrete_record(self):
        for key in ("zenodo:123", "10.5281/zenodo.123", "10.5281/zenodo.120", "zenodo:120"):
            with self.subTest(key=key):
                row = data()
                row["metadata"]["relations"]["version"][0]["is_last"] = key.endswith("120")
                self.metadata.side_effect = [row]
                items, warnings = zenodo.discover(key)
                self.metadata.assert_called_with(API + "/" + key[-3:])
                self.assertEqual(warnings, [])
                self.assertEqual(items, [{"record": "123", "record_doi": "10.5281/zenodo.123",
                                          "file_id": "表 1+2.csv", "filename": "表 1+2.csv",
                                          "expected_bytes": 100, "md5": "a" * 32}])
                self.assertEqual(zenodo.file_url(items[0]["record"], items[0]["file_id"]),
                                 API + "/123/files/%E8%A1%A8%201%2B2.csv/content")

    def test_direct_identity_must_agree(self):
        old = data()
        old["metadata"]["relations"]["version"][0]["is_last"] = False
        self.metadata.side_effect = [results(123), old]
        self.assertEqual(zenodo.discover(DOI), ([], ["stale_version"]))
        for key, row in (("zenodo:124", data()), ("zenodo:120", old),
                         ("10.5281/zenodo.120", dict(data(), conceptdoi="10.5281/zenodo.100")),
                         ("10.5281/zenodo.123", dict(data(), doi="10.1234/no")),
                         ("zenodo:123", dict(data(), recid="other"))):
            self.metadata.side_effect = [row]
            with self.subTest(key=key), self.assertRaises(net.Failure):
                zenodo.discover(key)

    def test_exact_relation_in_detail_not_search_or_citation(self):
        for edit in ({"identifier": DOI + "a"}, {"scheme": "url"}, {"relation": "isSupplementedBy"},
                     {"relation": "isCitedBy"}, {"relation": "references"}, {"relation": "isReferencedBy"}):
            row = data()
            row["metadata"]["title"] = DOI
            row["metadata"]["related_identifiers"][0].update(edit)
            self.metadata.side_effect = [{"hits": {"hits": [data()]}}, row]
            with self.subTest(edit=edit):
                self.assertEqual(zenodo.discover(DOI), ([], ["unverified_relation"]))
        row = data()
        row["metadata"]["related_identifiers"][0]["identifier"] = "https://doi.org/" + DOI.lower()
        self.metadata.side_effect = [results(123), row]
        items, warnings = zenodo.discover(DOI)
        self.assertEqual((len(items), warnings), (1, []))
        query = urlsplit(self.metadata.call_args_list[-2].args[0])
        self.assertEqual((query.scheme, query.netloc, query.path), ("https", "zenodo.org", "/api/records"))
        params = parse_qs(query.query)
        self.assertEqual(params["all_versions"], ["false"])
        self.assertIn(f'metadata.related_identifiers.identifier:"{DOI.lower()}"', params["q"][0])

    def test_external_dataset_doi_differs_from_zenodo_record_number(self):
        row = data()
        row["metadata"]["doi"] = row["doi"] = "10.1234/data"
        row["metadata"]["related_identifiers"] = []
        self.metadata.side_effect = [results(123), row]
        items, warnings = zenodo.discover("10.1234/data")
        self.assertEqual((items[0]["record"], warnings), ("123", []))

    def test_only_public_data_or_declared_supplement(self):
        for edit in ({"access_right": "restricted"}, {"access_right": "embargoed"}, {"access_right": None},
                     {"resource_type": {"type": "publication", "subtype": "article"}},
                     {"resource_type": {"type": "other"}, "related_identifiers": []}):
            row = data()
            row["metadata"].update(edit)
            self.metadata.side_effect = [row]
            items, warnings = zenodo.discover("zenodo:123")
            self.assertFalse(items)
            self.assertTrue(warnings)
        for flag in ({"submitted": False}, {"status": "draft"}, {"state": "inprogress"}):
            self.metadata.side_effect = [dict(data(), **flag)]
            self.assertEqual(zenodo.discover("zenodo:123"), ([], ["not_public"]))

    def test_invalid_files_are_omitted_without_exposing_metadata(self):
        row = data()
        row["files"] = [{"key": "../PRIVATE.csv"}, {"key": "manuscript.pdf"}, {"key": "full.docx"},
                        {"key": "two.csv", "size": True}, {"key": "one.zip", "checksum": "md5:PRIVATE"},
                        {"key": "Supplementary 1.pdf"}]
        self.metadata.side_effect = [row]
        items, warnings = zenodo.discover("zenodo:123")
        self.assertEqual([item["filename"] for item in items], ["Supplementary 1.pdf"])
        self.assertEqual(set(warnings), {"ambiguous_document", "invalid_metadata", "unsafe_path"})
        self.assertNotIn("PRIVATE", str(items))

    def test_ids_and_keys_cannot_inject_urls_or_query_syntax(self):
        for value in (True, None, "zenodo:0", "zenodo:01", "10.5281/zenodo.0", '10.1234/test" OR *'):
            with self.subTest(value=value), self.assertRaises(net.Failure):
                zenodo.discover(value)
        self.metadata.assert_not_called()
        for value in (True, 123, "01", "-1", "..", "123?token=PRIVATE", "１２３"):
            with self.subTest(value=value), self.assertRaises(net.Failure):
                zenodo.file_url(value, "one.csv")
        for key in (None, "../x.csv", "%2Fother.csv", "NUL.zip", "x.csv?token=PRIVATE", "x.exe", "dir/x.zip"):
            with self.subTest(key=key), self.assertRaises(net.Failure):
                zenodo.file_url("123", key)

    def test_bounded_details_and_immediate_stop(self):
        self.metadata.side_effect = [results(*range(1, 7)), *[data(i) for i in range(1, 6)]]
        items, warnings = zenodo.discover(DOI)
        self.assertEqual((len(items), warnings), (5, ["records_truncated"]))
        self.assertEqual(self.metadata.call_args_list[1:], [call(f"{API}/{i}") for i in range(1, 6)])
        self.metadata.reset_mock()
        limited = net.Failure("http_429", "已限流。")
        self.metadata.side_effect = [results(1, 2, 3), data(1), limited, data(3)]
        with self.assertRaises(net.Failure) as exc:
            zenodo.discover(DOI)
        self.assertIs(exc.exception, limited)
        self.assertEqual(self.metadata.call_count, 3)

    def test_invalid_service_responses_are_not_empty_success(self):
        for response in ([{}], [results(123), {}], [results(123), dict(data(), files={})]):
            self.metadata.side_effect = response
            with self.assertRaises(net.Failure):
                zenodo.discover(DOI)
        self.metadata.side_effect = [results()]
        self.assertEqual(zenodo.discover(DOI), ([], []))


if __name__ == "__main__":
    unittest.main()
