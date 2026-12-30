"""Synthetic Figshare metadata only. Neither endpoint may reach the network."""
import json
import unittest
from unittest.mock import patch

import net
import supp_figshare as fig

API = "https://api.figshare.com/v2/articles"
DOI = "10.1234/demo.a"
NATIVE = "10.6084/m9.figshare.123"
FILE = {"id": 42, "name": "Data 1.csv", "size": 80, "is_link_only": False, "computed_md5": "A" * 32,
        "download_url": "https://other.invalid/file?key=PRIVATE"}
RECORD = {"id": 123, "version": 2, "doi": NATIVE + ".v2", "is_public": True, "is_embargoed": False,
          "is_confidential": False, "is_metadata_record": False, "defined_type": 3, "files": [FILE]}


class TestFigshare(unittest.TestCase):
    def setUp(self):
        for name in ("get", "metadata"):
            mock = patch.object(net, name)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.get.return_value = b'[ {"id": 123} ]'
        self.metadata.return_value = RECORD

    def test_direct_and_versioned_native_doi(self):
        for ident, path in (("figshare:123", "/123"), (NATIVE, "/123"), (NATIVE + ".V2", "/123/versions/2")):
            items, warnings = fig.discover(ident)
            self.metadata.assert_called_with(API + path)
            self.assertFalse(warnings)
            self.assertEqual(items, [{"record": "123.v2", "record_doi": NATIVE + ".v2", "file_id": "42",
                                      "filename": "Data 1.csv", "expected_bytes": 80, "md5": "a" * 32}])
            self.assertEqual(fig.file_url(items[0]["record"], items[0]["file_id"]),
                             "https://ndownloader.figshare.com/files/42")
        self.get.assert_not_called()

    def test_invalid_identifiers_never_requested(self):
        for value in (None, True, "figshare:01", "figshare:3/4", "figshare:０", NATIVE + ".v0", NATIVE + ".v2/x"):
            with self.subTest(value=value), self.assertRaises(net.Failure):
                fig.discover(value)
        for value in (None, 42, "0", "１２", "01", "../1", "1%2F2", "42?x", "3.v1/6", "1.v0", "1\n", "9" * 15):
            with self.subTest(value=value), self.assertRaises(net.Failure):
                fig.file_url(value, "42")
            with self.subTest(value=value), self.assertRaises(net.Failure):
                fig.file_url("123.v2", value)
        self.get.assert_not_called()
        self.metadata.assert_not_called()

    def test_direct_identity_and_access(self):
        for change in ({"id": 124}, {"id": True}, {"doi": NATIVE + ".v1"}, {"doi": DOI}, {"doi": None},
                       {"version": 1}, {"is_public": False}, {"is_public": 1}, {"status": "draft"},
                       {"is_embargoed": True}, {"is_embargoed": None}, {"is_metadata_record": True},
                       {"is_active": False}, {"is_confidential": True}, {"defined_type": 6},
                       {"defined_type_name": "preprint"}, {"files": None}):
            with self.subTest(change=change):
                self.metadata.return_value = RECORD | change
                files, warnings = fig.discover(NATIVE + ".v2")
                self.assertFalse(files)
                self.assertTrue(warnings)
        self.metadata.return_value = RECORD | {"id": 124}
        self.assertFalse(fig.discover("figshare:123")[0])

    def test_resource_doi_or_exact_directed_relation_only(self):
        relation = {"identifier_type": "DOI", "identifier": DOI, "relation": "IsSupplementTo"}
        self.get.return_value = json.dumps([{"id": 123, "resource_doi": DOI}]).encode()
        for data in ({"resource_doi": "https://doi.org/" + DOI.upper()}, {"related_materials": [relation]}):
            self.metadata.return_value = RECORD | data
            self.assertEqual(len(fig.discover(DOI)[0]), 1)
        self.get.assert_called_with(API + "?resource_doi=10.1234%2Fdemo.a&page_size=6",
                                    limit=1024 * 1024, accept="application/json")
        for diff in ({"relation": "References"}, {"relation": "IsSupplementedBy"},
                     {"identifier_type": "URL"}, {"identifier": DOI + "1"}):
            self.metadata.return_value = RECORD | {"title": DOI, "references": [DOI], "resource_doi": DOI + "1",
                                                    "related_materials": [relation | diff]}
            self.assertEqual(fig.discover(DOI), ([], ["record_mismatch"]))
        self.metadata.return_value = RECORD | {"resource_doi": DOI,
                                                "related_materials": [relation | {"relation": "References"}]}
        self.assertFalse(fig.discover(DOI)[0])

    def test_publisher_assigned_dataset_doi_must_match(self):
        self.get.side_effect = [b"[]", b'[{"id":123}]'] * 2
        self.assertFalse(fig.discover(DOI)[0])
        self.metadata.return_value = RECORD | {"doi": DOI}
        self.assertEqual(len(fig.discover(DOI)[0]), 1)
        self.assertEqual(self.get.call_args.args[0], API + "?doi=10.1234%2Fdemo.a&page_size=6")

    def test_untrusted_files(self):
        bad = [{"id": "2/3"}, {"id": True}, {"is_link_only": True}, {"is_link_only": None}, {"size": -2},
               {"size": True}, {"name": "../x.csv"}, {"name": "cmd.bat"}, {"computed_md5": "PRIVATE"},
               {"supplied_md5": "b" * 32}]
        okay = FILE | {"computed_md5": None, "supplied_md5": "B" * 32}
        self.metadata.return_value = RECORD | {"files": [FILE | f for f in bad] + [okay]}
        items, warnings = fig.discover("figshare:123")
        self.assertEqual([f["md5"] for f in items], ["b" * 32])
        self.assertEqual(warnings, ["invalid_file"])
        self.assertNotIn("PRIVATE", str(items))

    def test_ambiguous_documents_and_duplicate_ids(self):
        files = [FILE | {"id": i, "name": name} for i, name in enumerate(
            ["paper.pdf", "manuscript.docx", "paper.s001.pdf", "Supplementary Data.doc"], 1)]
        self.metadata.return_value = RECORD | {"files": files}
        items, warnings = fig.discover("figshare:123")
        self.assertEqual([f["file_id"] for f in items], ["3", "4"])
        self.assertEqual(warnings, ["ambiguous_document"])
        self.metadata.return_value = RECORD | {"files": [FILE, FILE | {"size": 81}]}
        with self.assertRaises(net.Failure):
            fig.discover("figshare:123")

    def test_response_errors_and_empty_lists(self):
        self.get.return_value = b"[]"
        self.assertEqual(fig.discover(DOI), ([], []))
        self.metadata.assert_not_called()
        for invalid in ({"error": "PRIVATE"}, RECORD | {"files": {}}):
            self.metadata.return_value = invalid
            with self.assertRaises(net.Failure) as error:
                fig.discover("figshare:123")
            self.assertEqual(error.exception.code, "invalid_response")
            self.assertNotIn("PRIVATE", str(error.exception))

    def test_bounded_candidates_and_no_untrusted_query_urls(self):
        self.get.return_value = json.dumps([{"id": i} for i in range(1, 9)]).encode()
        self.assertIn("records_truncated", fig.discover(DOI)[1])
        self.assertEqual(self.metadata.call_count, 5)
        self.get.return_value = b'[{"id": "../1"}, {"id": 0}, {"id": true}]'
        self.assertEqual(fig.discover(DOI), ([], ["invalid_record"]))
        self.assertEqual(self.metadata.call_count, 5)

    def test_failed_requests_are_not_empty_matches(self):
        for raw in (b"PRIVATE", b"{}", b"null"):
            self.get.return_value = raw
            with self.assertRaises(net.Failure) as error:
                fig.discover(DOI)
            self.assertNotIn("PRIVATE", str(error.exception))
        self.get.return_value = b'[{"id": 1}, {"id": 2}]'
        self.metadata.side_effect = net.Failure("http_429", "已限流。")
        with self.assertRaises(net.Failure) as error:
            fig.discover(DOI)
        self.assertEqual(error.exception.code, "http_429")
        self.metadata.assert_called_once_with(API + "/1")


if __name__ == "__main__":
    unittest.main()
