"""Offline fixtures only: explicit PMC XML sources and cache validation."""
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import manuscripts as ms
import net
import pmc

DOI = "10.1234/ABC+1"
PMC = "PMC234"
AM = "pmcmanuscript"
HIT = {"doi": DOI.lower(), "pmcid": PMC, "isOpenAccess": "N"}
RESULT = {"resultList": {"result": [HIT]}}
FLAG = b"<custom-meta><meta-name>pmc-prop-manuscript</meta-name><meta-value>yes</meta-value></custom-meta>"
VERSION = b'<article-id pub-id-type="pmcid-ver">PMC234.1</article-id>'
ARTICLE = (b'<article xmlns="urn:jats"><front><article-meta><article-id pub-id-type="pmcid">PMC234</article-id>'
           b'<article-id pub-id-type="pmcaid">234</article-id><article-id pub-id-type="pmcaiid">567</article-id>'
           b'<article-id pub-id-type="manuscript-id">PRIVATE_ID</article-id>' + VERSION +
           f'<article-id pub-id-type="doi">{DOI}</article-id>'.encode() + b"<custom-meta-group>" + FLAG +
           b"</custom-meta-group></article-meta></front><body><sec><p>" + b"PRIVATE_TEXT" * 18 +
           b"</p></sec></body></article>")
URL = "s3://pmc-oa-opendata/PMC234.1/PMC234.1.xml?md5=" + pmc.checksum(ARTICLE)
RECORD = dict(HIT, version=1, is_retracted=False, is_manuscript=True, is_pmc_openaccess=False,
              license_code="TDM", xml_url=URL)


def listing(n=1):
    names = "".join(f"<CommonPrefixes><Prefix>PMC234.{v}/</Prefix></CommonPrefixes>" for v in range(1, n + 1))
    return f"<ListBucketResult>{names}</ListBucketResult>".encode()


def wrap(data):
    return b"<pmc-articleset>" + data + b"</pmc-articleset>"


class Manuscripts(unittest.TestCase):
    def setUp(self):
        self.get = self.enter_mock("net.get")
        self.meta = self.enter_mock("net.metadata")

    def enter_mock(self, target):
        p = patch(target)
        self.addCleanup(p.stop)
        return p.start()

    def test_selects_by_type_not_order_and_preserves_strict_oa(self):
        self.meta.side_effect = [RESULT, dict(RECORD, version=2, is_manuscript=False), RECORD]
        self.get.side_effect = [listing(2), ARTICLE]
        data, info = ms.download(DOI, AM, "xml")
        self.assertEqual(info, {"pmcid": PMC, "edition": "author_manuscript", "article_version": 1, "license": "TDM"})
        self.assertEqual(self.get.call_args.args, (pmc.PMC + "PMC234.1/PMC234.1.xml",))
        self.assertEqual(ms.validate(data, DOI, AM, "xml"), {k: v for k, v in info.items() if k != "license"})
        with self.assertRaises(net.Failure) as ctx:
            pmc._check(RECORD, DOI)
        self.assertEqual(ctx.exception.code, "not_oa")

    def test_cc_manuscript_id_and_exact_remote_checksum(self):
        self.meta.return_value = dict(RECORD, is_pmc_openaccess=True, license_code="CC BY",
                                      xml_url=URL + "&x=PRIVATE_TOKEN")
        self.get.side_effect = [listing(), ARTICLE, listing(), ARTICLE + b" "]
        self.assertEqual(ms.download(PMC, AM, "xml")[1]["license"], "CC BY")
        self.assertNotIn("PRIVATE", self.get.call_args.args[0])
        with self.assertRaises(net.Failure) as ctx:
            ms.download(PMC, AM, "xml")
        self.assertEqual(ctx.exception.code, "checksum_mismatch")

    def test_fail_closed_before_cloud_body(self):
        for override in [{"pmcid": "PMC999"}, {"doi": "10.9999/other"}, {"version": None}, {"version": 2},
                         {"is_retracted": True}, {"is_retracted": None}, {"is_manuscript": "yes"},
                         {"is_manuscript": False}, {"license_code": "PRIVATE_TOKEN"}, {"license_code": "CC BY"},
                         {"is_pmc_openaccess": True}, {"xml_url": URL.split("?")[0]},
                         {"xml_url": URL.replace("PMC234.1", "PMC234.2")}, {"xml_url": "https://example.org/"}]:
            self.meta.side_effect = [RESULT, dict(RECORD, **override)]
            self.get.side_effect = [listing()]
            with self.assertRaises(net.Failure) as ctx:
                ms.download(DOI, AM, "xml")
            self.assertNotIn("PRIVATE", ctx.exception.hint)
        self.get.side_effect = [listing(2), listing(9)]
        self.meta.side_effect = [dict(RECORD, version=2), RECORD]
        for _ in range(2):
            with self.assertRaises(net.Failure) as ctx:
                ms.download(PMC, AM, "xml")
            self.assertEqual(ctx.exception.code, "ambiguous_record")

    def test_efetch_numeric_id_and_offline_wrapper(self):
        self.meta.return_value = RESULT
        self.get.return_value = wrap(ARTICLE)
        for identifier in (DOI, PMC):
            data, info = ms.download(identifier, "efetch", "xml")
            self.assertEqual(data, wrap(ARTICLE))
            self.assertEqual(info["pmcid"], PMC)
            url = self.get.call_args.args[0]
            self.assertEqual(url.split("?")[0], ms.EFETCH)
            params = parse_qs(urlsplit(url).query)
            self.assertEqual([params[k] for k in ("db", "id", "retmode")], [["pmc"], ["234"], ["xml"]])
            self.assertEqual(ms.validate(data, identifier, "efetch", "xml")["edition"], "author_manuscript")
        self.assertEqual((self.get.call_count, self.meta.call_count), (2, 2))

    def test_generic_id_or_absent_version_cannot_prove_cloud_manuscript(self):
        ordinary = ARTICLE.replace(FLAG, b"")
        for data in (ordinary, ARTICLE.replace(b"yes", b"no"), ordinary.replace(VERSION, b"")):
            self.assertEqual(ms.validate(data, DOI, "efetch", "xml")["edition"], "unverified")
        for data in (ordinary, ARTICLE.replace(VERSION, b""), wrap(ARTICLE)):
            with self.assertRaises(net.Failure):
                ms.validate(data, PMC, AM, "xml")
        self.meta.assert_not_called()
        self.get.assert_not_called()

    def test_invalid_xml_cache_identity_flags_retraction_and_abstracts(self):
        retraction = b'<related-article related-article-type="retraction-forward"/></article-meta>'
        for data in [wrap(ARTICLE + ARTICLE), wrap(ARTICLE + b"<ERROR/>"), b"<html/>",
                     b'<!DOCTYPE article [<!ENTITY x "PRIVATE">]>' + ARTICLE,
                     ARTICLE.replace(b"PMC234.1", b"PMC999.1"), ARTICLE.replace(b">234<", b">999<"),
                     ARTICLE.replace(b"PMC234.1", b"PMC234"), ARTICLE.replace(b'<sec>', b'<sec sec-type="abstract">'),
                     ARTICLE.replace(b"PMC234.1", b"PMC234.100000000"),
                     ARTICLE.replace(DOI.encode(), b"10.1234/different"),
                     ARTICLE.replace(VERSION, VERSION + VERSION.replace(b".1", b".2")),
                     ARTICLE.replace(FLAG, FLAG + FLAG.replace(b"yes", b"no")),
                     ARTICLE.replace(b"manuscript</", b"retracted</"),
                     ARTICLE.replace(b"pmc-prop-manuscript", b"pmc-status-embargo"),
                     ARTICLE.replace(b"<article ", b'<article article-type="retracted-article" '),
                     ARTICLE.replace(b"</article-meta>", retraction),
                     ARTICLE.replace(b"body", b"abstract"), ARTICLE.replace(b"PRIVATE_TEXT", b""),
                     ARTICLE.replace(b"sec>", b"abstract>")]:
            with self.assertRaises(net.Failure):
                ms.validate(data, DOI, "efetch", "xml")
        self.get.assert_not_called()
        self.meta.assert_not_called()

    def test_wrong_input_retracted_or_ambiguous_lookup(self):
        for source in (AM, "efetch"):
            for identifier, fmt in [("arXiv:2201.00001", "xml"), ("PMC12/../34", "xml"), (DOI, "pdf")]:
                with self.assertRaises(net.Failure):
                    ms.download(identifier, source, fmt)
        self.meta.assert_not_called()
        for hits in ([dict(HIT, isRetracted="Y")], [HIT, dict(HIT, pmcid="PMC999")]):
            self.meta.return_value = {"resultList": {"result": hits}}
            for source in (AM, "efetch"):
                with self.assertRaises(net.Failure):
                    ms.download(DOI, source, "xml")
        self.get.assert_not_called()

    def test_429_propagates_without_retries(self):
        pause = net.Failure("http_429", "已限流。")
        for source, meta, gets in [(AM, [pause], []), (AM, [RESULT], [pause]), (AM, [RESULT, pause], [listing()]),
                                   (AM, [RESULT, RECORD], [listing(), pause]), ("efetch", [RESULT], [pause])]:
            self.meta.side_effect, self.get.side_effect = meta, gets
            with self.assertRaises(net.Failure) as ctx:
                ms.download(DOI, source, "xml")
            self.assertIs(ctx.exception, pause)
