"""Offline 429 handling with real per-origin pace files in a private directory."""
from contextlib import nullcontext
from email.utils import formatdate
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import net
import paper


NOW = 1_700_000_000
API = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=example"
FILE = "https://zenodo.org/records/123/files/example.pdf"


def reply(status, retry=None, location=None):
    response = MagicMock(status=status, length=2)
    response.getheader.side_effect = {"Retry-After": retry, "Location": location}.get
    response.read.return_value = b"ok"
    return nullcontext(response)


class TestCooldown(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pace = self.root / "pace"
        self.deadline = self.pace / "www.ebi.ac.uk.429"

        def start(mock):
            self.addCleanup(mock.stop)
            return mock.start()

        if sys.platform != "win32":
            start(patch.dict(sys.modules, msvcrt=MagicMock()))
        self.user_dir = start(patch("net.vault.user_dir", return_value=self.root))
        start(patch("net.vault.load", return_value={}))
        self.clock = start(patch("net.time"))
        self.clock.time.return_value = NOW
        self.request = start(patch("net._response"))

    def limited(self, url=API):
        with self.assertRaises(net.Failure) as exc:
            net.get(url)
        self.assertEqual(exc.exception.code, "http_429")
        return exc.exception.hint

    def test_persist_and_stop_next_batch_before_any_request_or_wait(self):
        first = reply(429, "120")
        self.request.side_effect = [first, reply(200)]
        self.assertIn("120 秒", self.limited())
        first.enter_result.read.assert_not_called()
        self.assertEqual(float(self.deadline.read_bytes()), NOW + 120)
        stamp = self.pace / "www.ebi.ac.uk"
        self.assertEqual(float(stamp.read_bytes()), NOW)
        self.clock.time.return_value = NOW + 19.7
        args = paper.parse_args(["download", "10.1101/123456", "10.1101/654321", "--source",
                                 "europepmc", "--output-dir", str(self.root / "out")])
        batch = paper.cli(args)
        self.assertEqual((batch["stopped"], batch["not_attempted"]), ("http_429", 1))
        message = batch["results"][0]["message"]
        self.assertIn("101 秒", message)
        self.assertIn("已限流", message)
        self.request.assert_called_once()
        self.assertEqual(float(stamp.read_bytes()), NOW)
        self.clock.time.return_value = NOW + 120
        self.assertEqual(net.get(API), b"ok")
        self.clock.sleep.assert_not_called()

    def test_http_date_expires_exactly_and_only_for_the_public_file_origin(self):
        self.clock.time.return_value = NOW + 0.75
        self.request.side_effect = [reply(429, formatdate(NOW + 30, usegmt=True)), reply(200), reply(200)]
        self.assertIn("30 秒", self.limited(FILE))
        self.assertEqual(net.get(API), b"ok")
        self.assertFalse(self.deadline.exists())
        self.clock.time.return_value = NOW + 29.8
        self.assertIn("1 秒", self.limited(FILE))
        self.clock.time.return_value = NOW + 30
        self.assertEqual(net.get(FILE), b"ok")
        self.assertEqual(self.request.call_count, 3)
        self.clock.sleep.assert_not_called()

    def test_invalid_or_missing_retry_after_has_bounded_fallback(self):
        unreadable = reply(429)
        unreadable.enter_result.getheader.side_effect = OSError("PRIVATE")
        for response in (reply(429), reply(429, "-1"), reply(429, "0"), reply(429, "4" * 1000),
                         reply(429, "PRIVATE GMT"), reply(429, formatdate(NOW - 1, usegmt=True)), unreadable):
            self.request.return_value = response
            self.request.reset_mock()
            message = self.limited()
            self.assertNotIn("PRIVATE", message)
            self.assertIn("60 秒", message)
            self.clock.time.return_value += 35
            self.assertIn("25 秒", self.limited())
            self.request.assert_called_once()
            self.clock.time.return_value += 25
        self.clock.sleep.assert_not_called()

    def test_cap_only_the_local_deadline_not_the_servers_advice(self):
        for header in ("86401", formatdate(NOW + 2 * 86400 + 1, usegmt=True), "9" * 32):
            self.request.return_value = reply(429, header)
            hint = self.limited()
            self.assertIn("服务端要求", hint)
            if header != "9" * 32:
                self.assertIn("86401 秒", hint)
            self.assertNotIn("9" * 32, hint)
            self.clock.time.return_value += 86400
            self.assertEqual(float(self.deadline.read_bytes()), self.clock.time.return_value)

    def test_corrupt_or_expired_deadlines_do_not_block_or_break_pacing(self):
        self.pace.mkdir()
        self.request.return_value = reply(200)
        for data in (b"", b"\xff", b"nan", b"inf", b"1e999", b"123", b"1700000100" + b" " * 40,
                     str(NOW + 2 * 86400).encode()):
            self.deadline.write_bytes(data)
            self.assertEqual(net.get(API), b"ok")
            self.clock.time.return_value += 2
        self.clock.sleep.assert_not_called()

    def test_ordinary_requests_and_untrusted_subdomains_never_create_sidecars(self):
        self.request.side_effect = [reply(200), reply(429, "30"), reply(200)]
        self.assertEqual(net.get(API), b"ok")
        self.limited("https://untrusted.hal.science/example.pdf")
        self.clock.time.return_value += 2
        self.assertEqual(net.get("https://other.hal.science/sample.pdf"), b"ok")
        self.assertEqual({p.name for p in self.pace.iterdir()}, {"www.ebi.ac.uk", "archive"})

    def test_redirect_charges_only_the_original_trusted_source(self):
        self.request.side_effect = [reply(302, location="https://cdn.cloudfront.net/x?PRIVATE"), reply(429, "9")]
        url = "https://api.elsevier.com/content/article/example"
        self.limited(url)
        self.assertIn("9 秒", self.limited(url))
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual({p.name for p in self.pace.iterdir()}, {"api.elsevier.com", "api.elsevier.com.429"})

    def test_failed_atomic_replace_preserves_429_and_cleans_staging(self):
        self.request.return_value = reply(429, "90")
        with patch("net.os.replace", side_effect=PermissionError("PRIVATE")) as replace:
            self.assertIn("90 秒", self.limited())
        replace.assert_called_once()
        self.assertEqual(list(self.pace.iterdir()), [self.pace / "www.ebi.ac.uk"])

    def test_inflight_throttle_during_ordinary_pacing_wins(self):
        record = net._pace("www.ebi.ac.uk")
        self.clock.sleep.side_effect = lambda _: record(NOW + 100)
        self.assertIn("100 秒", self.limited())
        self.clock.sleep.assert_called_once()
        self.request.assert_not_called()
        record(NOW + 10)
        self.assertIn("100 秒", self.limited())
        self.clock.sleep.assert_called_once()

    def test_mocked_pacing_never_uses_user_storage(self):
        self.request.return_value = reply(429, "42")
        with patch("net._pace"):
            self.assertIn("42 秒", self.limited())
        self.user_dir.assert_not_called()
        self.assertFalse(self.pace.exists())
