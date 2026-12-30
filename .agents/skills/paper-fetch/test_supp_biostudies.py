"""Offline BioStudies fixtures: publication links, grouped files and record boundaries."""
import unittest
from unittest.mock import call, patch

import net
import supp_biostudies as bio

BASE = "https://www.ebi.ac.uk/biostudies"
STUDIES = BASE + "/api/v1/studies/"
DOI = "10.1234/test"
ACC = "S-EPMC123"
PUBLIC = {"isPublic": True}


def study(record=ACC, **fields):
    return {"accno": record, "type": "submission", "section": {"type": "Study", **fields}}


def publication(kind, value):
    return {"type": "Publication", "links": [{"url": value, "attributes": [{"name": "Type", "value": kind}]}]}


class BioStudiesTests(unittest.TestCase):
    def setUp(self):
        metadata = patch("net.metadata")
        self.metadata = metadata.start()
        self.addCleanup(metadata.stop)
        get = patch("net.get", side_effect=AssertionError("no downloads"))
        get.start()
        self.addCleanup(get.stop)

    def test_public_arrayexpress_nested_groups_literal_path(self):
        record = "E-MTAB-1"
        path = "data set/A+B.csv"
        row = {"type": "file", "path": path, "size": 72, "md5": "A" * 32, "url": "https://bad.invalid/key"}
        data = {"type": "Raw Data", "files": [[row, row]]}
        root = study(record, accno="different", subsections=[[{"type": "Assays and Data", "subsections": [data]}]])
        self.metadata.side_effect = [PUBLIC, root]
        files, warnings = bio.discover(record)
        self.assertEqual(files, [{"record": record, "file_id": path, "filename": "A+B.csv",
                                  "expected_bytes": 72, "md5": "a" * 32}])
        self.assertFalse(warnings)
        self.assertEqual(bio.file_url(record, path), BASE + "/files/E-MTAB-1/data%20set/A%2BB.csv")
        self.assertEqual(self.metadata.call_args_list, [call(STUDIES + record + "/info"), call(STUDIES + record)])

    def test_pmc_needs_publication_pmc_not_pmid_or_accession_alone(self):
        for kind, value, expected in [("PMC", "PMC123", 1), ("PMC", "PMC1234", 0), ("PMID", "PMC123", 0)]:
            with self.subTest(kind=kind, value=value):
                root = study(subsections=[publication(kind, value)], files=[{"path": "DataSheet1.PDF"}])
                self.metadata.side_effect = [PUBLIC, root]
                files, warnings = bio.discover("PMC123")
                self.assertEqual(len(files), expected)
                self.assertEqual(bool(warnings), not expected)
                self.metadata.assert_called_with(STUDIES + ACC)

    def test_doi_exact_publication_only_and_at_most_five_details(self):
        ids = ["S-BSST" + str(i) for i in range(1, 7)]
        hits = [{**PUBLIC, "accession": record, "title": DOI} for record in ids]
        nonpub = {"type": "References", "subsections": [publication("DOI", DOI)]}
        pub_attr = {"type": "Publication", "attributes": [{"name": "DOI", "value": DOI}]}
        relations = [nonpub, publication("DOI", DOI + "x"), {**pub_attr, "type": "Author"},
                     publication("DOI", DOI.upper()), pub_attr]
        roots = [study(record, links=publication("DOI", DOI)["links"], subsections=[[relation]],
                       files=[{"path": "table.xlsx"}]) for record, relation in zip(ids, relations)]
        self.metadata.side_effect = [{"hits": hits, "totalHits": 8}, *roots]
        files, warnings = bio.discover(DOI)
        self.assertEqual([f["record"] for f in files], ids[3:5])
        self.assertIn("records_truncated", warnings)
        self.assertIn("unverified_publication", warnings)
        self.assertEqual(self.metadata.call_args_list, [
            call(BASE + "/api/v1/search?query=%2210.1234%2Ftest%22&pageSize=5"),
            *[call(STUDIES + acc) for acc in ids[:5]]])

    def test_private_mismatched_and_unavailable_records(self):
        for replies in [[{"isPublic": False}], [PUBLIC, study("S-BSST123")],
                        [{**PUBLIC, "relPath": "S-EPMC/124/S-EPMC124"}],
                        [PUBLIC, {**study(), "isPublic": False}], [net.Failure("http_404", "缺失")]]:
            self.metadata.side_effect = replies
            files, warnings = bio.discover(ACC)
            self.assertFalse(files)
            self.assertTrue(warnings)
        self.metadata.side_effect = [{"totalHits": 2, "hits": [
            {"accession": ACC, "isPublic": False}, {"accession": "S-../1", **PUBLIC}]}]
        self.assertFalse(bio.discover(DOI)[0])

    def test_no_article_illustration_restricted_or_unsafe_files(self):
        rows = [{"path": x} for x in ("Fig1.pdf", "article.pdf", "main.docx", "unlabelled.pdf", "A.png",
                                        "text.nxml", "../x.csv", "https://bad.invalid/data.csv")]
        rows += [{"path": "private.csv", "access": "restricted"}, {"path": "bad.csv", "size": True},
                 {"path": "bad2.csv", "md5": "oops"}, {"path": "tables.zip", "type": "directory"}]
        sections = [{"type": role, "files": [{"path": role + ".csv"}]} for role in ("Publication", "Figure")]
        sections.append({"type": "Supplementary Material", "files": [{"path": "extra.pdf"}]})
        self.metadata.side_effect = [PUBLIC, study(files=rows, subsections=sections)]
        files, warnings = bio.discover(ACC)
        self.assertEqual([f["file_id"] for f in files], ["extra.pdf"])
        self.assertTrue({"invalid_file_metadata", "unsafe_path", "excluded_file"} <= set(warnings))

    def test_conflicting_publication_ids_and_restricted_duplicate(self):
        pub = publication("PMC", "PMC123")
        pub["attributes"] = [{"name": "PMCID", "value": "PMC124"}]
        self.metadata.side_effect = [PUBLIC, study(subsections=[pub], files=[{"path": "supp.pdf"}])]
        self.assertFalse(bio.discover("PMC123")[0])
        row = {"path": "data.csv"}
        private = {**row, "isRestricted": True}
        for rows in ([row, private], [private, row]):
            self.metadata.side_effect = [PUBLIC, study(files=rows)]
            self.assertEqual(bio.discover(ACC), ([], ["excluded_file"]))
        self.metadata.side_effect = [PUBLIC, study(files=[{**row, "size": s} for s in (1, 2)])]
        self.assertRaises(net.Failure, bio.discover, ACC)

    def test_validate_both_url_components_without_network(self):
        for record in (None, 42, "S-BSST1?key=x", "S-BSST1/../1", "e-mtab-1", "S-" + "A" * 50 + "1"):
            self.assertRaises(net.Failure, bio.file_url, record, "x.csv")
            self.assertRaises(net.Failure, bio.discover, record)
        for path in (None, 42, "a%20b.csv", "a%2fb.csv", "../x.csv", "COM1.csv", "x.csv?k=v", "a.exe"):
            self.assertRaises(net.Failure, bio.file_url, ACC, path)
        self.metadata.assert_not_called()

    def test_service_errors_and_malformed_results_fail_closed(self):
        hits = [{**PUBLIC, "accession": x} for x in (ACC, "S-BSST99")]
        for code in ("http_429", "http_503", "timeout"):
            self.metadata.side_effect = [{"hits": hits, "totalHits": 2}, net.Failure(code, "停止")]
            with self.assertRaises(net.Failure) as caught:
                bio.discover(DOI)
            self.assertEqual(caught.exception.code, code)
            self.metadata.assert_called_with(STUDIES + ACC)
        self.metadata.side_effect = [{}, {"isPublic": "true"}, PUBLIC, study(files=[None])]
        for identifier in (DOI, ACC, ACC):
            self.assertRaises(net.Failure, bio.discover, identifier)


if __name__ == "__main__":
    unittest.main()
