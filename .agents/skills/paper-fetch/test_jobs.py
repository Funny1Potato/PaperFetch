"""Exercise the CLI without touching the network, subscriptions, or saved settings."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import jobs
import net
import paper
import vault

PDF = b"%PDF-1.6\n" + b"P" * 1300 + b"\n%%EOF\n"
DOI = "10.1016/fixture"
BODY = b"<body>" + b"Example paragraph. " * 12 + b"</body>"
JATS = b"<article>" + BODY + b"</article>"
ELS = b"<full-text-retrieval-response><originalText>" + BODY + b"</originalText></full-text-retrieval-response>"


class TestJobs(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cfg = {"output": str(self.root / "downloads"), "elsevier": "fake-key",
                    "unpaywall": "test@example.org", "wiley": "fake-token"}
        for mock in (patch.object(vault, "load", return_value=self.cfg),
                     patch.object(vault, "save", side_effect=AssertionError("unwanted settings change")),
                     patch.object(net, "metadata", side_effect=AssertionError("unwanted metadata request")),
                     patch.object(net, "get", return_value=PDF)):
            self.get = mock.start()
            self.addCleanup(mock.stop)

    def call(self, *ids, **options):
        values = dict(command="download", ids=list(ids), source="auto", format="auto", refresh=False)
        values.update(options)
        return paper.safe_call(paper.cli, argparse.Namespace(**values))

    def queue(self, contents, ext="txt"):
        path = self.root / ("测试队列." + ext)
        path.write_text(contents, encoding="utf-8-sig")
        return str(path)

    def test_unpaywall_limit_stops_first_candidate_and_next_paper(self):
        self.get.side_effect = [net.Failure("http_429", "wait"), net.Failure("http_404", "missing")]
        urls = [("https://zenodo.org/one", None), ("https://zenodo.org/two", None)]
        with patch.object(paper, "_repository", return_value=urls):
            batch = self.call(DOI, DOI + "2", source="unpaywall", format="pdf")
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(batch["results"][0]["attempts"][0]["code"], "http_429")
        self.assertEqual(batch["stopped"], "http_429")
        self.assertEqual(batch["not_attempted"], 1)

    def test_no_fallback_after_rate_limit_in_auto(self):
        with patch.object(paper.Fetch, "_download", side_effect=net.Failure("http_429", "wait")) as fetch:
            batch = self.call(DOI, DOI + "2")
        fetch.assert_called_once_with("pmc", "pdf")
        self.assertEqual(batch["results"][0]["code"], "http_429")
        self.assertFalse(batch["ok"])

    def test_distinguish_xml_and_keep_oa_requests_public(self):
        job = paper.Fetch(DOI, self.cfg)
        job.dest.mkdir()
        job._path("pmc", "xml").write_bytes(JATS)
        job._path("elsevier", "xml").write_bytes(ELS)
        self.assertEqual(self.call(DOI)["results"][0]["source"], "pmc")
        with patch.object(paper, "reading_copy", return_value={"ok": True, "edition": "reading"}) as convert:
            batch = self.call(DOI, reading_pdf=True)
            convert.assert_called_once_with(str(job._path("elsevier", "xml")), self.cfg, reuse=True)
            self.assertEqual(batch["results"][0]["download"]["source"], "elsevier")
            self.get.assert_not_called()
            with patch.object(paper.Fetch, "_download", side_effect=net.Failure("http_404", "missing")) as fetch:
                self.assertFalse(self.call(DOI, reading_pdf=True, source="oa")["ok"])
                self.assertTrue(all(c.args[1] == "pdf" and c.args[0] != "elsevier" for c in fetch.call_args_list))
            job._path("pmc", "pdf").write_bytes(PDF)
            self.assertEqual(self.call(DOI, reading_pdf=True)["results"][0]["source"], "pmc")
            convert.assert_called_once()

    def test_argument_conflicts_do_not_download(self):
        for options in [dict(format="pdf", reading_pdf=True), dict(format="xml", reading_pdf=True),
                        dict(resume=True), dict(input_file="sample.txt"), dict(name_style="citation")]:
            self.assertFalse(self.call(DOI, **options)["ok"])
        queue = self.queue(DOI)
        self.assertFalse(self.call(input_file=queue, resume=True, refresh=True)["ok"])
        self.assertFalse(self.call()["ok"])
        self.get.assert_not_called()

    def test_bom_txt_progress_no_secrets_and_directory_override(self):
        path = self.queue(" # citation list\n\nhttps://onlinelibrary.wiley.com/doi/abs/10.1002/test?secret=abc\ninvalid")
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            result = self.call(source="wiley", input_file=path, progress=True, output_dir=str(self.root))
        events = [json.loads(row) for row in stderr.getvalue().splitlines()]
        self.assertEqual([r["ok"] for r in events], [True, False])
        self.assertEqual(result["successes"], 1)
        # TEMP may use the Windows 8.3 alias while --output-dir resolves the long path.
        self.assertTrue(Path(result["results"][0]["path"]).parent.samefile(self.root))
        self.assertFalse(Path(self.cfg["output"]).exists())
        for secret in ("secret=abc", "fake-token", "fake-key", "test@example.org"):
            self.assertNotIn(secret, json.dumps(result) + stderr.getvalue())

    def test_csv_citation_sanitizes_and_never_clobbers(self):
        path = self.queue('DOI,author,year,title,journal\n10.1002/test,Li,2026,"A, B: ../?*<>|",A/B', "csv")
        def run():
            return self.call(source="wiley", input_file=path, name_style="citation")["results"][0]
        first = run()
        dest = Path(first["named_path"])
        self.assertEqual(dest.parent, Path(first["path"]).parent / "named")
        self.assertTrue(dest.name.startswith("2026 - Li - A B - A, B"))
        self.assertEqual(dest.read_bytes(), PDF)
        self.assertTrue(run()["cached"])
        dest.write_bytes(b"keep this")
        failed = run()
        self.assertEqual(failed["code"], "output_exists")
        self.assertTrue(failed["download"]["ok"])
        self.assertEqual(dest.read_bytes(), b"keep this")
        self.assertEqual(self.get.call_count, 1)

    def test_csv_skip_empty_rows_and_fallback(self):
        path = self.queue("id,title\n,\n10.1002/test,CON\n10.1002/test2,", "csv")
        batch = self.call(input_file=path, source="wiley", name_style="citation")
        self.assertEqual(batch["successes"], 2)
        self.assertTrue(Path(batch["results"][0]["named_path"]).name.startswith("_CON"))
        self.assertEqual(batch["results"][1]["naming_warning"], "missing_metadata")

    def test_invalid_and_oversized_queues(self):
        for text in ("id,doi\nA,B", "title\nA", "id,author\nA", 'id\n"oops', "id\n"):
            self.assertFalse(self.call(input_file=self.queue(text, "csv"))["ok"])
        for text in ("# no ids", "id\n" * 501, "x" * (jobs.MAX_INPUT + 1)):
            self.assertEqual(self.call(input_file=self.queue(text), resume=True)["code"], "batch_limit")
        self.get.assert_not_called()

    def test_resume_more_than_twenty_revalidates_and_retries(self):
        path = self.queue("\n".join(f"10.1002/demo{i}" for i in range(21)))
        def run():
            return self.call(input_file=path, source="wiley", resume=True)
        self.assertEqual(self.call(input_file=path)["code"], "batch_limit")
        self.get.side_effect = [net.Failure("http_403", "denied")] + [PDF] * 21
        batch = run()
        self.assertEqual((batch["stopped"], batch["successes"], batch["not_attempted"]), ("batch_limit", 19, 1))
        self.assertEqual(self.get.call_count, 20)
        state = Path(batch["checkpoint"])
        self.assertNotIn("demo", state.read_text(encoding="utf-8"))
        batch = run()
        self.assertTrue(batch["ok"])
        self.assertEqual(batch["resumed"], 19)
        self.assertTrue(self.get.call_args_list[20].args[0].endswith("demo20"))
        self.assertEqual([r["index"] for r in batch["results"]], list(range(1, 22)))
        self.assertEqual(run()["resumed"], 21)
        self.assertEqual(self.get.call_count, 22)
        Path(batch["results"][0]["path"]).write_bytes(b"truncated")
        self.get.side_effect = None
        self.assertEqual(run()["resumed"], 20)
        self.assertEqual(self.get.call_count, 23)
        state.write_text("{}", encoding="utf-8")
        self.assertEqual(run()["code"], "invalid_checkpoint")
        self.assertEqual(state.read_bytes(), b"{}")

    def test_resume_after_429_keeps_confirmed_suffix(self):
        path = self.queue("doi:10.1002/test.\n10.1002/limited\n10.1002/unseen")
        self.get.side_effect = [PDF, net.Failure("http_429", "wait"), PDF, PDF]
        first = self.call(input_file=path, source="wiley", resume=True)
        self.assertEqual(first["stopped"], "http_429")
        self.assertEqual(first["not_attempted"], 1)
        self.assertEqual(first["results"][0]["id"], "10.1002/test.")
        second = self.call(input_file=path, source="wiley", resume=True)
        self.assertTrue(second["ok"])
        self.assertEqual(second["resumed"], 1)
        self.assertEqual(self.get.call_count, 4)

    def test_checkpoint_write_failure_preserves_receipt(self):
        path = self.queue("10.1002/a\n10.1002/b")
        with patch.object(jobs.Checkpoint, "record", side_effect=PermissionError):
            batch = self.call(input_file=path, source="wiley", resume=True)
        self.assertEqual(batch["stopped"], "checkpoint_io")
        self.assertEqual(batch["not_attempted"], 1)
        self.assertEqual(batch["successes"], 1)
        self.get.assert_called_once()

    def test_checkpoint_failure_never_masks_rate_limit(self):
        self.get.side_effect = net.Failure("http_429", "wait")
        with patch.object(jobs.Checkpoint, "record", side_effect=PermissionError):
            batch = self.call(input_file=self.queue("10.1002/a\n10.1002/b"), source="wiley", resume=True)
        self.assertEqual(batch["stopped"], "http_429")
        self.assertEqual(batch["checkpoint_error"], "checkpoint_io")
        self.assertEqual(batch["not_attempted"], 1)
        self.get.assert_called_once()
