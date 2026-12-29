"""Synthetic Elsevier XML only; no paper files, vault access or HTTP requests."""
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

from net import Failure
from supp_elsevier import discover, discover_objects


DOI = "10.1016/S1234-5678(00)00001-X"
API = "https://api.elsevier.com/content/object/doi/10.1016/S1234-5678%2800%2900001-X/ref/"


def record(objects="", body="", doi=DOI, info=""):
    return ET.fromstring(
        '<full-text-retrieval-response xmlns="urn:api" xmlns:p="urn:prism" xmlns:c="urn:common" '
        f'xmlns:x="urn:xlink"><coredata><p:doi>{doi}</p:doi></coredata>{objects}'
        f"<originalText><doc><article><c:item-info>{info}</c:item-info><body>{body}</body>"
        "</article></doc></originalText></full-text-retrieval-response>")


class TestElsevierSupplements(unittest.TestCase):
    def test_api_objects_join_by_locator_not_component_id(self):
        root = record(
            '<objects><object ref="gr1" category="high" type="IMAGE-HIGH-RES"/>'
            '<object ref="am" category="attachment" type="AUTHOR-MANUSCRIPT" filename="am.pdf"/>'
            '<object ref="mmc10" category="attachment" type="MULTIMEDIA" mime-type="application/zip" '
            'filename="mmc10.zip" size="110">https://invalid.example/secret</object>'
            '<object ref="mmc2" category="attachment" type="MULTIMEDIA" mime-type="text/csv" '
            'filename="1-s2.0-S123-mmc2.csv" size="8"/></objects>',
            '<c:figure><c:link locator="gr1"/></c:figure><c:e-component id="ec0010">'
            '<c:caption>Private text</c:caption><c:link locator="MMC2" x:href="https://bad.example/"/>'
            '</c:e-component><c:e-component id="ec0015"><c:link locator="mmc2"/></c:e-component>'
            '<c:e-component><c:link locator="mmc10"/></c:e-component>',
            info=f"<c:doi>{DOI.lower()}</c:doi>")
        original = ET.tostring(root)
        with patch("net.get") as get, patch("vault.load") as load:
            result = discover(root)
            get.assert_not_called()
            load.assert_not_called()
        self.assertEqual(ET.tostring(root), original)
        self.assertEqual(result["source"], "elsevier")
        self.assertEqual(result["doi"], DOI)
        self.assertIsNone(result["pmcid"])
        self.assertIsNone(result["version"])
        self.assertEqual(result["warnings"], [])
        self.assertEqual([item["ref"] for item in result["items"]], ["mmc2", "mmc10"])
        self.assertEqual(result["items"][0], dict(ref="mmc2", filename="1-s2.0-S123-mmc2.csv",
                                                 mime="text/csv", expected_bytes=8, url=API + "mmc2", entry=None))
        self.assertNotIn("example", str(result))
        self.assertNotIn("Private", str(result))

    def test_object_only_case_namespaces_and_attachment_attributes(self):
        root = ET.fromstring(
            f'<FULL-TEXT-RETRIEVAL-RESPONSE xmlns:m="urn:m"><CoreData><DOI>{DOI}</DOI></CoreData>'
            '<m:OBJECT m:REF="MMC1" CATEGORY="ATTACHMENT" m:FILE-NAME="mmc1.csv" '
            'MIMETYPE="TEXT/CSV" FILE-SIZE="42"/><object ref="mmc1" category="attachment"/>'
            '<object ref="mmc3" category="attachment" attachment-filename="data.zip" '
            'content-type="application/zip" size="400"/></FULL-TEXT-RETRIEVAL-RESPONSE>')
        items = discover(root)["items"]
        self.assertEqual([(i["ref"], i["filename"], i["mime"], i["expected_bytes"]) for i in items],
                         [("mmc1", "mmc1.csv", "text/csv", 42), ("mmc3", "data.zip", "application/zip", 400)])

    def test_object_text_is_a_bare_matching_filename_not_a_link_or_caption(self):
        root = ET.fromstring(
            '<objects><object ref="mmc1" category="attachment" type="application/pdf">'
            ' 1-s2.0-S10001-mmc1.pdf </object><object ref="mmc2" category="attachment" '
            'multimedia-type="application/zip">MMC2.zip</object>'
            '<object ref="mmc3" category="attachment">https://private.invalid/mmc3.pdf</object>'
            '<object ref="mmc4" category="attachment">Private caption mmc4.docx</object>'
            '<object ref="mmc5" category="attachment">mmc9.docx</object>'
            '<object ref="mmc6" category="attachment"><title>Private-mmc6.pdf</title></object></objects>')
        result = discover_objects(root, DOI)
        self.assertEqual([(i["filename"], i["mime"]) for i in result["items"]],
                         [("1-s2.0-S10001-mmc1.pdf", "application/pdf"), ("MMC2.zip", "application/zip"),
                          ("mmc3", None), ("mmc4", None), ("mmc6", None)])
        self.assertNotIn("private", str(result).lower())
        self.assertIn("conflicting_attachment", result["warnings"])

    def test_component_only_does_not_invent_formats_or_skip_numbers(self):
        result = discover(record(body='<c:e-component><c:link locator="mmc7"/><c:link locator="mmc99"/>'
                                      '</c:e-component><c:e-component id="MMc3"/><c:link locator="mmc7"/>'))
        self.assertEqual([x["ref"] for x in result["items"]], ["mmc3", "mmc7", "mmc99"])
        for item in result["items"]:
            self.assertEqual(item["url"], API + item["ref"])
            self.assertEqual(item["filename"], item["ref"])
            self.assertIsNone(item["mime"])
            self.assertIsNone(item["expected_bytes"])
        self.assertIn("unconfirmed_filename", result["warnings"])

    def test_independent_object_list_uses_supplied_identity(self):
        for tag in ("objects", "object-retrieval-response"):
            root = ET.fromstring(f'<m:{tag} xmlns:m="urn:objects"><m:object ref="mmc7" category="attachment" '
                                 f'filename="mmc7.pdf" size="101"/></m:{tag}>')
            result = discover_objects(root, DOI)
            self.assertEqual(result["doi"], DOI)
            self.assertEqual(result["items"][0]["url"], API + "mmc7")
        for root in (ET.fromstring("<html/>"), ET.fromstring("<objects doi='10.1016/other'/>"),
                     ET.fromstring("<objects><object ref='mmc1' doi='10.1016/other'/></objects>"),
                     ET.fromstring("<objects><identifier>DOI:10.1016/other</identifier></objects>"),
                     ET.fromstring("<object-retrieval-response><coredata><doi>10.1016/other</doi>"
                                   "</coredata></object-retrieval-response>")):
            with self.assertRaises(Failure):
                discover_objects(root, DOI)
        with self.assertRaises(Failure):
            discover_objects(ET.fromstring("<objects/>"), "10.1016/../bad")

    def test_attachment_metadata_response_inventory_checks_core_doi(self):
        root = ET.fromstring(
            '<attachment-metadata-response xmlns="urn:api" xmlns:p="urn:prism">'
            f"<coredata><p:doi>{DOI}</p:doi><eid>1-s2.0-S123</eid></coredata>"
            '<attachment><ref>gr1</ref><type>IMAGE-HIGH-RES</type></attachment>'
            '<attachment><p:url>https://private.invalid/</p:url><eid>1-s2.0-S123-mmc5.docx</eid>'
            '<ref>mmc5</ref><filename>1-s2.0-S123-mmc5.docx</filename>'
            '<mimetype>application/word</mimetype><size>789</size><type>APPLICATION</type>'
            '</attachment></attachment-metadata-response>')
        item, = discover_objects(root, DOI)["items"]
        self.assertEqual((item["ref"], item["expected_bytes"], item["url"]), ("mmc5", 789, API + "mmc5"))
        with self.assertRaises(Failure) as error:
            discover_objects(root, "10.1016/different")
        self.assertEqual(error.exception.code, "wrong_article")

    def test_object_retrieval_meta_child_fields_and_image_mmc(self):
        root = ET.fromstring(f'<object-retrieval-response xmlns="urn:api"><doi>{DOI}</doi><attachments>'
                              '<attachment><ref>mmc7</ref><filename>mmc7.xls</filename><size>236</size>'
                              '<type>APPLICATION</type><mimetype>application/excel</mimetype></attachment>'
                              '<attachment><ref>mmc8</ref><type>IMAGE-MMC-THUMBNAIL</type></attachment>'
                              '<attachment><ref>mmc8</ref><type>IMAGE-MMC</type><filename>mmc8.png</filename>'
                              '<mimetype>image/png</mimetype></attachment></attachments></object-retrieval-response>')
        a, b = discover_objects(root, DOI)["items"]
        self.assertEqual((a["ref"], a["mime"], a["expected_bytes"]), ("mmc7", "application/excel", 236))
        self.assertEqual((b["ref"], b["filename"]), ("mmc8", "mmc8.png"))

    def test_standard_application_eid_matches_component_without_replaying_url(self):
        root = record(
            '<object ref="mmc2" category="standard" type="APPLICATION" mimetype="application/excel" '
            'size="321">https://api.elsevier.com/content/object/eid/1-s2.0-S123-mmc2.xlsx?ignored=private</object>',
            '<c:e-component id="ec5"><c:link locator="mmc2"/></c:e-component>')
        ET.SubElement(root[0], "eid").text = "1-s2.0-S123"
        result = discover(root)
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["items"], [dict(ref="mmc2", filename="1-s2.0-S123-mmc2.xlsx",
                                                mime="application/excel", expected_bytes=321,
                                                url=API + "mmc2", entry=None)])

    def test_object_identifiers_must_agree_with_ref_and_coredata(self):
        root = record(
            '<object ref="mmc1" category="standard" type="APPLICATION">'
            'https://api.elsevier.com/content/object/eid/1-s2.0-S999-mmc1.docx</object>'
            '<object ref="mmc2" category="standard" type="APPLICATION">'
            'https://api.elsevier.com/content/object/eid/1-s2.0-S123-mmc7.docx</object>'
            '<object ref="mmc3" category="standard" type="IMAGE" filename="mmc3.jpg"/>'
            '<object ref="mmc4" category="standard" type="APPLICATION">'
            'https://private.invalid/content/object/eid/1-s2.0-S123-mmc4.docx</object>')
        ET.SubElement(root[0], "eid").text = "1-s2.0-S123"
        result = discover(root)
        self.assertEqual([i["filename"] for i in result["items"]], ["mmc4"])
        self.assertIn("conflicting_attachment", result["warnings"])
        self.assertNotIn("private", str(result))

    def test_previews_and_manuscripts_are_not_independent_supplements(self):
        result = discover(record(
            '<object ref="mmc1" category="thumbnail" filename="preview.jpg"/>'
            '<object ref="mmc1" category="attachment" filename="data.zip"/>'
            '<object ref="mmc2" category="standard" filename="embedded.jpg"/>'
            '<object ref="mmc3" category="attachment" type="ACCEPTED-MANUSCRIPT"/>',
            '<c:e-component><c:link locator="mmc2"/><c:link locator="mmc3"/></c:e-component>'))
        self.assertEqual([x["filename"] for x in result["items"]], ["data.zip"])
        self.assertIn("non_attachment_object", result["warnings"])

    def test_wrong_missing_or_unsafe_doi(self):
        for root in (ET.fromstring("<article/>"), record(doi=""), record(doi="10.1016/../private"),
                     record(doi="10.1016/a?token=private"), record(info="<c:doi>10.1016/private</c:doi>"),
                     record(doi=DOI + "</p:doi><p:doi>10.1016/private")):
            with self.subTest(root=root), self.assertRaises(Failure) as err:
                discover(root)
            self.assertNotIn("private", str(err.exception))

    def test_malformed_metadata_and_hrefs_are_not_fetch_targets(self):
        result = discover(record(
            '<object category="attachment" ref="mmc1/../../secret"/>'
            '<object category="attachment" ref="mmc4" filename="..\\secret.cmd"/>'
            '<object category="attachment" ref="mmc5" filename="evil&amp;secret.csv"/>'
            '<object category="attachment" ref="mmc6" filename="NUL.csv"/>',
            '<c:e-component><c:link x:href="https://private.invalid/mmc1.pdf?secret"/></c:e-component>'
            '<c:e-component id="ec0005"><c:link locator="mmc1?secret"/></c:e-component>'))
        self.assertEqual(result["items"], [])
        self.assertTrue(result["warnings"])
        self.assertNotIn("secret", str(result))

    def test_conflicts_do_not_hide_valid_neighbors_or_fall_back_to_component(self):
        result = discover(record(
            '<object ref="mmc1" category="attachment" filename="mmc1.csv" size="34"/>'
            '<object ref="mmc1" category="attachment" filename="mmc1.csv" size="8"/>'
            '<object ref="mmc2" category="attachment" filename="mmc8.pdf"/>'
            '<object ref="mmc3" category="attachment" filename="mmc3.csv" size="8"/>',
            '<c:e-component><c:link locator="mmc1"/></c:e-component>'))
        self.assertEqual([i["ref"] for i in result["items"]], ["mmc3"])
        self.assertIn("conflicting_attachment", result["warnings"])

    def test_metadata_only_or_unresolved_are_not_a_claim_of_absence(self):
        for root in (ET.fromstring(f"<full-text-retrieval-response><coredata><doi>{DOI}</doi>"
                                   "</coredata></full-text-retrieval-response>"),
                     record(body='<c:e-component id="ec0001"/>'),
                     record(objects='<object category="attachment" filename="supplement.zip"/>')):
            with self.subTest(root=root):
                result = discover(root)
                self.assertEqual(result["items"], [])
                self.assertTrue(result["warnings"])


if __name__ == "__main__":
    unittest.main()
