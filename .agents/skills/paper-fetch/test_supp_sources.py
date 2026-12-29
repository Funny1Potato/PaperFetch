"""Synthetic XML and explicit metadata only; no article text, credentials or network."""
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

import net
import supp_pmc as pmc
import supp_wiley as wiley

DOI = "10.1002/Demo.1"
HOST = "https://onlinelibrary.wiley.com"
PATH = f"/doi/suppl/{DOI}/supinfo/one.pdf"
ACTION = "/action/downloadSupplement?doi=10.1002%2FDemo.1&file=one.pdf"
IDS = (f'<article-id pub-id-type="doi">{DOI}</article-id>'
       '<article-id pub-id-type="pmcid">PMC12345.2</article-id>'
       '<article-id pub-id-type="pmc-uid">12345</article-id>')


def article(body="", ids=IDS):
    return ET.fromstring('<article xmlns="urn:jats" xmlns:xlink="http://www.w3.org/1999/xlink">'
                         f"<front><article-meta>{ids}</article-meta></front><body>{body}</body></article>")


class TestSources(unittest.TestCase):
    def setUp(self):
        for fn in ("get", "metadata"):
            mock = patch.object(net, fn, side_effect=AssertionError("unexpected network request"))
            mock.start()
            self.addCleanup(mock.stop)

    def test_pmc_deep_media_and_inline_are_local_only(self):
        result = pmc.discover(article(
            '<fig><graphic xlink:href="figure.tif"/></fig><media href="body.mp4"/>'
            '<supplementary-material id="s1"><alternatives><media xlink:href="sup/part%201.pdf" '
            'mimetype="application" mime-subtype="pdf"/></alternatives></supplementary-material>'
            '<inline-supplementary-material href="sup/part 1.pdf"/>'
            '<inline-supplementary-material xlink:href="inline.csv"/>'
            '<sec sec-type="supplementary-material"><media filename="other.zip"/></sec>'
            '<sub-article><supplementary-material href="wrong.pdf"/></sub-article>'
            '<ref-list><article-id pub-id-type="doi">10.1002/other</article-id></ref-list>'))
        self.assertEqual((result["doi"], result["pmcid"], result["version"]), (DOI, "PMC12345", 2))
        first, second, third = result["items"]
        self.assertEqual((first["ref"], first["filename"], first["mime"]), ("s1", "part 1.pdf", "application/pdf"))
        self.assertEqual(first["relative"], "sup/part 1.pdf")
        self.assertEqual((second["filename"], third["filename"]), ("inline.csv", "other.zip"))
        self.assertTrue(all(i["url"] is None for i in result["items"]))
        self.assertFalse(result["warnings"])

    def test_pmc_metadata_must_agree(self):
        for extra in ('<article-id pub-id-type="doi">10.1002/other</article-id>',
                      '<article-id pub-id-type="pmc">888</article-id>',
                      '<article-id pub-id-type="pmc-ver">3</article-id>',
                      '<article-id pub-id-type="pmc">PMC0</article-id>',
                      '<article-version article-version-type="pmc">99</article-version>'):
            with self.subTest(extra=extra), self.assertRaises(net.Failure):
                pmc.discover(article(ids=IDS + extra))
        ids = '<article-id pub-id-type="pmc">12345</article-id><article-version>8</article-version>'
        self.assertIsNone(pmc.discover(article(ids=ids))["version"])
        identified = article(ids=ids + '<article-id pub-id-type="pmc-ver">3</article-id>')
        self.assertEqual(pmc.discover(identified)["version"], 3)
        with self.assertRaises(net.Failure):
            pmc.discover(article(ids=""))

    def test_pmc_unsafe_links_are_not_exposed(self):
        result = pmc.discover(article(
            '<supplementary-material href="https://example.test/file.pdf?secret=PRIVATE"/>'
            '<supplementary-material href="..%2Ffile.pdf"/>'
            '<supplementary-material href="one.pdf" filename="other.pdf"/>'))
        self.assertEqual(result["items"], [])
        self.assertEqual(set(result["warnings"]), {"external_link", "unsafe_path", "filename_mismatch"})
        self.assertNotIn("PRIVATE", str(result))

    def test_pmc_relative_object_names(self):
        self.assertEqual(pmc.relative_path("files/%E8%A1%A8%201+2.csv"), "files/表 1+2.csv")
        for raw in (None, True, "", "one.html", "two.BAT", "../x.pdf", "x/%2e%2E/file.pdf", "//server/x.pdf",
                    "x/./file.pdf", "C:/file.pdf", "a//b.csv", "/file.pdf", "a%5Cfile.pdf", "a%2Ffile.pdf",
                    "a%252ffile.pdf", "a%00file.pdf", "a%0Afile.pdf", "data:abc.pdf", "a|b.pdf", "a&del.pdf",
                    "a%FF.csv", "NUL.txt", "Lpt1.txt", "a./x.pdf", "x.pdf?token=PRIVATE", "x.pdf#PRIVATE"):
            with self.subTest(raw=raw), self.assertRaises(net.Failure) as error:
                pmc.relative_path(raw)
            self.assertEqual(error.exception.code, "unsafe_path")
            self.assertNotIn("PRIVATE", str(error.exception))

    def test_wiley_manual_never_invents_a_download(self):
        for url in (None, HOST + "/doi/full/" + DOI):
            result = wiley.from_entry(DOI, "one.pdf", url, "s1", "application/pdf", 5000)
            item, = result["items"]
            self.assertIsNone(item["url"])
            self.assertEqual(item["entry"], url or HOST + "/doi/" + DOI)
            self.assertEqual((item["ref"], item["mime"], item["expected_bytes"]), ("s1", "application/pdf", 5000))

    def test_wiley_only_canonical_direct_links(self):
        subdomain = "https://journal.onlinelibrary.wiley.com"
        spaced = HOST + PATH.replace("one.pdf", "one%201.pdf")
        for url, expected in ((subdomain + PATH.replace(DOI, "10.1002%2Fdemo.1"), HOST + PATH),
                              (HOST + ACTION, HOST + ACTION), (spaced, spaced)):
            filename = "one 1.pdf" if "%20" in url else "one.pdf"
            item, = wiley.from_entry(DOI, filename, url)["items"]
            self.assertEqual(item["url"], expected)

    def test_wiley_reject_untrusted_even_with_same_file(self):
        for url in (HOST + PATH + "?token=PRIVATE", HOST + PATH + "#PRIVATE", HOST + ACTION + "&s=PRIVATE",
                    HOST + ACTION + "&file=one.pdf", HOST + PATH.replace(DOI, "10.1002/wrong"),
                    HOST + ACTION.replace("Demo.1", "wrong"), HOST + "/doi/10.1002/wrong",
                    HOST + PATH.replace("one.pdf", "two.pdf"), HOST + PATH.replace("one.pdf", "%2e%2e/one.pdf"),
                    HOST + PATH.replace("one.pdf", "%FF.pdf"), HOST + "/doi/pdf/" + DOI,
                    HOST + ".example.org" + PATH, HOST + "@localhost" + PATH, HOST + ":8123" + PATH,
                    HOST.replace("https:", "http:") + PATH, "https://example.org" + PATH,
                    "https://api.wiley.com" + PATH, "https://[broken", PATH, "", 404):
            with self.subTest(url=url), self.assertRaises(net.Failure) as error:
                wiley.from_entry(DOI, "one.pdf", url)
            self.assertNotIn("PRIVATE", str(error.exception))

    def test_wiley_reject_unsafe_metadata(self):
        for kwargs in ({"mime": "text/plain\nsecret"}, {"expected_bytes": -1}, {"expected_bytes": True},
                       {"ref": "bad&echo"}, {"filename": "../one.csv"}, {"doi": "10.1002/../bad"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(net.Failure):
                wiley.from_entry(**({"doi": DOI, "filename": "one.csv"} | kwargs))

    def test_wileyml_article_not_issue_or_reference(self):
        root = ET.fromstring(
            '<component xmlns="urn:wiley"><header><publicationMeta level="part"><doi>10.1002/issue</doi>'
            f'</publicationMeta><publicationMeta level="unit"><doi>{DOI}</doi></publicationMeta></header>'
            '<body><mediaResource href="body.jpg"/><supportingInfoGroup><supportingInfo xml:id="si1">'
            '<fileName>one.pdf</fileName><mediaResourceGroup>'
            f'<mediaResource href="{PATH}" mimeType="application/pdf"/></mediaResourceGroup></supportingInfo>'
            '<supportingInfo fileName="manual.xlsx"/></supportingInfoGroup></body></component>')
        result = wiley.discover(root)
        self.assertEqual(result["doi"], DOI)
        direct, manual = result["items"]
        self.assertEqual((direct["ref"], direct["url"], direct["mime"]), ("si1", HOST + PATH, "application/pdf"))
        self.assertIsNone(manual["url"])
        self.assertEqual(manual["filename"], "manual.xlsx")

    def test_wiley_entry_only_keeps_official_landing_page(self):
        page = HOST + "/doi/suppl/" + DOI
        xml = article(f'<supplementary-material href="{page}"/>')
        result = wiley.discover(xml)
        self.assertEqual((result["entry"], result["items"]), (page, []))
        self.assertEqual(result["warnings"], ["entry_only"])

    def test_wiley_jats_bad_links_never_become_guessed_files(self):
        xml = article(
            f'<supplementary-material xlink:href="{HOST}{ACTION.replace("&", "&amp;")}"/>'
            f'<supplementary-material href="{HOST}/doi/{DOI}"/>'
            '<supplementary-material href="https://evil.test/PRIVATE.pdf"/>'
            '<supplementary-material href="../x.pdf"/>'
            '<supplementary-material href="manual.zip"/>')
        result = wiley.discover(xml)
        self.assertEqual([it["url"] for it in result["items"]], [HOST + ACTION, None])
        self.assertEqual(set(result["warnings"]), {"unsafe_url", "entry_only", "unsafe_path"})
        self.assertNotIn("PRIVATE", str(result))


if __name__ == "__main__":
    unittest.main()
