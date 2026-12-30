"""Synthetic API responses and JATS only. No keys or real requests."""
import unittest
from unittest.mock import patch

import net
import preprints

DOI = "10.1101/2099.02.01.123456"
HIT = {"doi": DOI, "date": "2099-02-03", "server": "bioRxiv", "version": "2", "type": "new results",
       "license": "cc_by_nc_nd", "published": "10.1234/demo.1",
       "jatsxml": "https://www.biorxiv.org/content/early/2099/02/03/2099.02.01.123456.source.xml"}
ARTICLE = ('<article xmlns="urn:jats" xmlns:xlink="http://www.w3.org/1999/xlink"><front>'
           '<journal-meta><journal-id>bioRxiv</journal-id></journal-meta><article-meta>'
           f'<article-id pub-id-type="doi">{DOI}</article-id><article-version>2</article-version>'
           '<permissions><license xlink:href="https://creativecommons.org/licenses/by-nc-nd/4.0/"/>'
           '</permissions></article-meta></front><body><sec><p>' + "text " * 30 + "</p></sec></body></article>").encode()


def response(*rows):
    return {"messages": [{"status": "ok"}], "collection": list(rows)}


class TestPreprints(unittest.TestCase):
    def setUp(self):
        for name, value in (("metadata", response(HIT)), ("get", ARTICLE)):
            mock = patch.object(net, name, return_value=value)
            self.addCleanup(mock.stop)
            setattr(self, name, mock.start())

    def download(self, doi=DOI, source="biorxiv", fmt="xml"):
        return preprints.download(doi, source, fmt)

    def test_latest_numeric_version_and_published_doi_not_followed(self):
        self.metadata.return_value = response(dict(HIT, version="10"), dict(HIT, version="9", license="cc_no"))
        self.get.return_value = ARTICLE.replace(b">2<", b">v10<")
        data, info = self.download()
        self.assertEqual(info, {"edition": "preprint", "preprint_version": 10, "license": "cc_by_nc_nd",
                                "published_doi": HIT["published"]})
        self.assertEqual(preprints.validate(data, DOI, "biorxiv", "xml"),
                         {k: v for k, v in info.items() if k != "published_doi"})
        self.metadata.assert_called_once_with(f"https://api.biorxiv.org/details/biorxiv/{DOI}/na/json")
        self.get.assert_called_once_with(HIT["jatsxml"], accept="application/xml")

    def test_medrxiv_cc0_and_optional_metadata(self):
        doi = DOI.replace("1101", "64898")
        url = HIT["jatsxml"].replace("biorxiv", "medrxiv")
        self.metadata.return_value = response(dict(HIT, server="medRxiv", doi=doi, jatsxml=url, license="cc0",
                                                   type="PUBLISHAHEADOFPRINT", published="https://invalid/?secret"))
        self.get.return_value = ARTICLE.replace(b"bioRxiv", b"medRxiv").replace(DOI.encode(), doi.encode()).replace(
            b"<article-version>2</article-version>", b"").replace(b"licenses/by-nc-nd/4.0", b"publicdomain/zero/1.0")
        data, info = self.download(doi, "medrxiv")
        self.assertEqual(info, {"edition": "preprint", "preprint_version": 2, "license": "cc0"})
        self.assertEqual(preprints.validate(data, doi, "medrxiv", "xml"), {"edition": "preprint", "license": "cc0"})
        self.metadata.assert_called_once_with(f"https://api.biorxiv.org/details/medrxiv/{doi}/na/json")
        self.get.assert_called_once_with(url, accept="application/xml")

    def test_reject_non_preprints_injected_paths_and_pdf_before_request(self):
        for args in [("10.1101/gr.123",), ("10.1234/demo.1",), (DOI + "?query",), (DOI + "/../",),
                     (DOI, "other"), (DOI, "medrxiv", "pdf")]:
            with self.assertRaises(net.Failure):
                self.download(*args)
        self.metadata.assert_not_called()
        self.get.assert_not_called()

    def test_bad_record_or_latest_license_never_falls_back(self):
        for record in [{}, response(), response(None), dict(response(HIT), messages=[{"status": "error"}]),
                       response(HIT, HIT), response(dict(HIT, doi="10.1101/123456")), response(dict(HIT, server="medRxiv")),
                       *(response(HIT, dict(HIT, version=v)) for v in (True, "3.0", None, "1/2", "0")),
                       *(response(HIT, dict(HIT, version=3, license=v)) for v in ("cc_no", "unknown", [], None))]:
            self.metadata.return_value = record
            with self.assertRaises(net.Failure):
                self.download()
        self.get.assert_not_called()

    def test_require_exact_origin_date_and_object(self):
        url = HIT["jatsxml"]
        for bad in [url.replace("https:", "http:"), url.replace(".org", ".org.invalid"), url.replace("bio", "med"),
                    url.replace("www.", "secret@www."), url.replace("/03/", "/04/"), url.replace("123456", "123457"),
                    url + "?secret", url + "#secret", url.replace("/early/", "/early/../"), None]:
            self.metadata.return_value = response(dict(HIT, jatsxml=bad))
            with self.assertRaises(net.Failure) as exc:
                self.download()
            self.assertNotIn("secret", str(exc.exception))
        self.get.assert_not_called()

    def test_withdrawn_records_stop_before_get(self):
        for field in [{"type": "WITHDRAWN"}, {"retracted": True}, {"title": "[Withdrawn] Demo"},
                      {"status": "RETRACTED"}, {"abstract": "The authors have withdrawn their manuscript."}]:
            self.metadata.return_value = response(HIT, dict(HIT, version=3, **field))
            with self.assertRaises(net.Failure) as exc:
                self.download()
            self.assertEqual(exc.exception.code, "retracted")
        self.get.assert_not_called()

    def test_validate_rejects_wrong_article_unsafe_or_metadata_only_offline(self):
        for bad in [b"<html/>", b'<!DOCTYPE article [<!ENTITY x "bad">]>' + ARTICLE,
                    ARTICLE.replace(b"bioRxiv", b"medRxiv"), ARTICLE.replace(DOI.encode(), b"10.1101/123456"),
                    ARTICLE.replace(b"body", b"abstract"), ARTICLE.replace(b"<sec>", b'<sec sec-type="abstract">'),
                    ARTICLE.replace(b"<sec>", b"<sec><title>Abstract</title>"),
                    ARTICLE.replace(b"text " * 30, b"short"), ARTICLE.replace(b"<article ", b'<article article-type="retraction" '),
                    ARTICLE.replace(b"</article-meta>", b"<abstract>This paper has been withdrawn.</abstract></article-meta>"),
                    ARTICLE.replace(b"creativecommons.org", b"creativecommons.org.invalid"),
                    ARTICLE.replace(b">2<", b">bad<")]:
            with self.assertRaises(net.Failure):
                preprints.validate(bad, DOI, "biorxiv", "xml")
        self.metadata.assert_not_called()
        self.get.assert_not_called()

    def test_rate_limit_at_either_stage(self):
        for stage in (self.metadata, self.get):
            stage.side_effect = net.Failure("http_429", "暂停")
            with self.assertRaises(net.Failure) as exc:
                self.download()
            self.assertIs(exc.exception, stage.side_effect)
            stage.side_effect = None
        self.assertEqual(self.metadata.call_count, 2)
        self.get.assert_called_once()


class TestSameOrigin(unittest.TestCase):
    @patch("net._pace")
    @patch("net.http.client.HTTPSConnection")
    @patch("net.PAUSED", {})
    def test_no_cross_origin_redirects_even_to_other_archives(self, connection, pace):
        redirect = connection.return_value.getresponse.return_value
        redirect.status = 302
        redirect.getheader.return_value = "https://zenodo.org/file"
        for host in ("api.biorxiv.org", "www.biorxiv.org", "www.medrxiv.org"):
            connection.reset_mock()
            with self.assertRaises(net.Failure) as exc:
                net.get(f"https://{host}/test")
            self.assertEqual(exc.exception.code, "blocked_redirect")
            connection.assert_called_once()
