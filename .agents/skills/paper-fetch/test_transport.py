"""Transport tests use no network, live credentials or real article content."""
from contextlib import nullcontext
import ctypes as c
import ssl
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import net
import paper
import win_transport

EBI = "https://www.ebi.ac.uk/europepmc/webservices/rest/"
LOOKUP = EBI + "search?query=PMCID%3APMC123"
FILE = EBI + "PMC123/fullTextXML"
ACL = "https://aclanthology.org/N19-0001.pdf"


def reply(status=200, body=b"data", **headers):
    result = MagicMock(status=status, length=len(body))
    result.getheader.side_effect = headers.get
    result.read.return_value = body
    return result


class TransportTests(unittest.TestCase):
    def setUp(self):
        def mock(name, **kw):
            context = patch(name, **kw)
            self.addCleanup(context.stop)
            return context.start()

        mock("net._pace")
        mock("net.sys", platform="win32")
        self.client = mock("net.http.client.HTTPSConnection")
        self.conn = self.client.return_value
        self.native = mock("win_transport.response", return_value=nullcontext(reply()))

    def test_only_retry_interrupted_public_handshake(self):
        for url in (LOOKUP, FILE, ACL, "https://www.ebi.ac.uk/biostudies/api/v1/studies/S-BSST1"):
            for err in (ssl.SSLEOFError(), TimeoutError(), ConnectionResetError()):
                with self.subTest(url=url, err=err):
                    self.native.reset_mock()
                    self.conn.connect.side_effect = err
                    self.assertEqual(net.get(url), b"data")
                    self.native.assert_called_once()
                    self.assertEqual(self.native.call_args.args[-1], 60 if url == FILE else 22)
                    self.conn.request.assert_not_called()
                    self.conn.close.assert_called()

    def test_no_fallback_on_certificate_or_protocol_error(self):
        for err in (ssl.SSLCertVerificationError(), ssl.SSLError()):
            self.conn.connect.side_effect = err
            with self.assertRaises(net.Failure) as exc:
                net.get(LOOKUP)
            self.assertEqual(exc.exception.code, "tls")
        self.native.assert_not_called()

    def test_no_fallback_for_auth_other_origins_or_after_request(self):
        self.conn.request.side_effect = TimeoutError
        for url, headers in ((LOOKUP, None), ("https://api.core.ac.uk/v3/outputs/1", {"Authorization": "fake"}),
                             ("https://www.ebi.ac.uk/other/", None), (ACL + "?query", None)):
            with self.assertRaises(net.Failure) as exc:
                net.get(url, headers=headers)
            self.assertEqual(exc.exception.code, "timeout")
        self.conn.connect.assert_called_once()
        with self.assertRaisesRegex(net.Failure, "格式字段"):
            net.get(LOOKUP, accept="text/xml\r\nX-Private: invalid")
        self.native.assert_not_called()

    def test_native_response_must_pass_the_same_redirect_size_and_mime_checks(self):
        self.conn.connect.side_effect = TimeoutError
        short = reply()
        short.length = 6
        for response, code in ((reply(302, Location="https://example.invalid/x"), "blocked_redirect"),
                               (reply(429), "http_429"), (reply(403), "http_403"),
                               (reply(200, b"large"), "too_large"), (short, "truncated"),
                               (reply(**{"Content-Type": "text/html"}), "error_response")):
            self.native.reset_mock()
            self.native.return_value = nullcontext(response)
            with self.assertRaises(net.Failure) as exc:
                net.get(EBI + "PMC123/supplementaryFiles", supplement=True, limit=6 if response is short else 4)
            self.assertEqual(exc.exception.code, code)
            self.native.assert_called_once()
            self.assertEqual(self.native.call_args.args[-1], 90)

    @patch("net.PAUSED", {})
    def test_challenge_is_not_html_success_or_retryable_server_error(self):
        for status in (200, 503):
            response = reply(status, **{"cf-mitigated": "challenge"})
            self.conn.getresponse.return_value = response
            with self.assertRaises(net.Failure) as err:
                net.get("https://www.medrxiv.org/content/example")
            self.assertEqual(err.exception.code, "browser_challenge")
            response.read.assert_not_called()
        self.native.assert_not_called()

    @patch("net.PAUSED", {})
    def test_no_redelivery_or_untrusted_retry_text(self):
        for host, expected in (("www.medrxiv.org", "medRxiv 全文"), ("www.biorxiv.org", "bioRxiv 全文"),
                               ("api.biorxiv.org", "版本接口"), ("api.figshare.com", "Figshare 记录"),
                               ("ndownloader.figshare.com", "Figshare 文件")):
            for status, value in ((429, "120"), (429, "PRIVATE"), (403, "PRIVATE")):
                self.conn.reset_mock()
                self.conn.getresponse.return_value = reply(status, **{"Retry-After": value, "cf-mitigated": "challenge"})
                with self.assertRaises(net.Failure) as exc:
                    net.get("https://" + host + "/sample")
                self.assertEqual(exc.exception.code, "http_" + str(status))
                message = exc.exception.hint
                self.assertIn(expected, message)
                self.assertNotIn("PRIVATE", message)
                if status == 403:
                    self.assertIn("浏览器验证", message)
                else:
                    self.assertEqual("120 秒" in message, value == "120")
                self.conn.request.assert_called_once()
        self.native.assert_not_called()

    @patch("net.time.time", return_value=0)
    def test_retry_after_date_and_untrusted_values(self, now):
        self.assertIn("120 秒", net._retry_hint("Thu, 01 Jan 1970 00:02:00 GMT"))
        for value in ("0", "-12", "PRIVATE GMT", "4" * 1000, "Wed, 31 Dec 1969 23:00:00 GMT", None):
            self.assertEqual(net._retry_hint(value), "请稍后再试。")

    def test_bundle_failure_is_not_reported_as_missing_files(self):
        self.conn.getresponse.return_value = reply(500)
        with self.assertRaises(net.Failure) as exc:
            net.get(EBI + "PMC123/supplementaryFiles", supplement=True)
        self.assertEqual(exc.exception.code, "http_500")
        self.assertIn("资料包接口", exc.exception.hint)
        self.native.assert_not_called()

    @patch("vault.load", return_value={})
    @patch("net.PAUSED", {})
    def test_figshare_denial_is_not_an_empty_inventory(self, vault):
        self.conn.getresponse.return_value = reply(403)
        with tempfile.TemporaryDirectory() as tmp:
            args = paper.parse_args(["download", "figshare:123", "--source", "figshare",
                                     "--discover-supplements", "--output-dir", tmp])
            result = paper.cli(args)["results"][0]
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "http_403")
        self.assertIn("清单查询", result["message"])
        self.conn.request.assert_called_once()

    @patch("vault.load", return_value={})
    @patch("net.PAUSED", {})
    def test_api_throttle_stops_queue_with_wait_hint(self, vault):
        self.conn.getresponse.return_value = reply(429, **{"Retry-After": "60"})
        with tempfile.TemporaryDirectory() as tmp:
            args = paper.parse_args(["download", "10.1101/123456", "10.1101/654321", "--source",
                                     "medrxiv", "--output-dir", tmp])
            batch = paper.cli(args)
        self.assertEqual((batch["stopped"], batch["not_attempted"]), ("http_429", 1))
        self.assertIn("60 秒", batch["results"][0]["message"])
        self.conn.request.assert_called_once()


class NativeTests(unittest.TestCase):
    @patch("win_transport.sys")
    @patch("win_transport._api")
    def test_native_handles_close_and_security_options_precede_send(self, get_api, system):
        api = get_api.return_value
        api.WinHttpOpen.return_value = 1
        api.WinHttpConnect.return_value = 2
        api.WinHttpOpenRequest.return_value = 3
        system.getwindowsversion.return_value.build = 22621
        flags = []
        def options(handle, key, value, size):
            flags.append((handle, key, c.cast(value, c.POINTER(c.c_uint32))[0]))
            return True
        api.WinHttpSetOption.side_effect = options
        api.WinHttpSendRequest.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            with win_transport.response("www.ebi.ac.uk", "/example", "test", "application/json", 22):
                self.fail("failed request must not yield a response")
        self.assertEqual(flags, [(1, 84, 0x2800), (3, 63, 7)])
        self.assertEqual([call.args[0] for call in api.WinHttpCloseHandle.call_args_list], [3, 2, 1])
        self.assertEqual(api.WinHttpOpenRequest.call_args.args[1], "GET")
        self.assertTrue(api.WinHttpOpenRequest.call_args.args[-1] & 0x800000)

    def test_native_stream_never_reads_past_limit(self):
        api = MagicMock()
        def read(handle, buf, length, ptr):
            buf[:length] = b"x" * length
            c.cast(ptr, c.POINTER(c.c_uint32))[0] = length
            return True
        api.WinHttpReadData.side_effect = read
        with patch.object(win_transport._Response, "getheader", return_value="200"):
            r = win_transport._Response(api, 1)
        self.assertEqual(r.read(65540), b"x" * 65540)
        self.assertEqual([args.args[2] for args in api.WinHttpReadData.call_args_list], [65536, 4])
