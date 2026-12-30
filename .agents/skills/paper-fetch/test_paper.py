"""Offline regression tests. Only temporary files and dummy credentials are used."""
import argparse
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

import net
import paper
import settings
import vault

PDF = b"%PDF-1.6\n" + b"0" * 1200 + b"\n%%EOF\n"
XML = (b'<full-text-retrieval-response xmlns:x="http://example.org"><originalText>'
       b"<x:doc><x:body>" + b"paper text " * 40 + b"</x:body></x:doc></originalText></full-text-retrieval-response>")
WILEY = "10.1002/example.article"
ELS = "10.1016/example.article"


class TestFetch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="paperfetch-unit-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        here = patch.object(vault, "user_dir", return_value=self.root / "vault")
        here.start()
        self.addCleanup(here.stop)
        output = patch.object(vault, "DEFAULT_OUTPUT", self.root / "downloads")
        output.start()
        self.addCleanup(output.stop)
        self.cfg = vault.validate({"output": str(self.root / "查阅 PDF"), "elsevier": "demo-key-51",
                                   "insttoken": "demo-institution-38", "wiley": "demo-token-84"})

    def test_encrypted_roundtrip_no_plaintext(self):
        self.assertFalse(any(vault.status(vault.load())["configured"].values()))
        cfg = dict(self.cfg, unpaywall="reader@example.org", openalex="demo-metered",
                   core="demo-core-52", semanticscholar="demo-scholar-85")
        vault.save(cfg)
        self.assertEqual(cfg, vault.load())
        data = (vault.user_dir() / "settings.dpapi").read_bytes()
        status = json.dumps(vault.status(vault.load()))
        for key in vault.FIELDS:
            self.assertNotIn(cfg[key].encode(), data)
            self.assertNotIn(cfg[key], status)
        updated = settings.merge_changes(vault.load(), {"wiley": "", "elsevier": "new-value"}, ["insttoken"], self.cfg["output"])
        self.assertEqual(updated["wiley"], self.cfg["wiley"])
        self.assertEqual(updated["insttoken"], "")
        vault.save(updated)
        self.assertEqual(vault.load()["elsevier"], "new-value")

    def test_legacy_vault_add_and_remove_repository_keys(self):
        old = {k: self.cfg[k] for k in ("elsevier", "insttoken", "wiley", "output")}
        old.update(unpaywall="reader@example.org", openalex="demo-metered")
        path = vault.user_dir() / "settings.dpapi"
        path.parent.mkdir()
        # Encode the old schema directly: save() would already add both new fields.
        original = vault._protect(json.dumps(old).encode("utf-8"))
        path.write_bytes(original)
        loaded = vault.load()
        self.assertEqual(loaded, dict(old, core="", semanticscholar=""))
        self.assertEqual(path.read_bytes(), original)
        edits = {"core": "demo-core", "semanticscholar": "demo-scholar"}
        vault.save(settings.merge_changes(loaded, edits, [], old["output"]))
        self.assertEqual(vault.load(), {**old, **edits})
        vault.save(settings.merge_changes(vault.load(), {"core": " "}, ["semanticscholar"], old["output"]))
        self.assertEqual(vault.load(), dict(old, core="demo-core", semanticscholar=""))

    def test_invalid_settings(self):
        for row in [{"unpaywall": "not-an-email"}, {"elsevier": "a\nb"}, {"insttoken": "x"}, {"output": "relative"}]:
            with self.assertRaises(vault.SettingsError):
                vault.validate(row)
        for key in ("core", "semanticscholar"):
            with self.assertRaises(vault.SettingsError) as err:
                vault.validate({key: "demo-invalid\nvalue"})
            self.assertNotIn("demo-invalid", str(err.exception))

    def test_identifiers(self):
        self.assertEqual(paper.normalize("https://doi.org/10.1002%2Fexample.article?x=y"), WILEY)
        self.assertEqual(paper.normalize("10.48550/arXiv.9912.99999"), "arXiv:9912.99999")
        self.assertEqual(paper.normalize("pmc999999999999"), "PMC999999999999")
        for value in ("10.1016/../file", "10.1002/abc\nx", "10.1002/", "https://bad.example/10.1002/a"):
            with self.assertRaises(net.Failure):
                paper.normalize(value)

    def test_routing(self):
        self.assertEqual(paper.routes(WILEY, "auto")[-1], "wiley")
        self.assertNotIn("wiley", paper.routes(WILEY, "oa"))
        self.assertEqual(paper.routes(ELS, "auto")[-1], "elsevier")
        self.assertEqual(paper.routes("10.1111/test", "auto")[-1], "wiley")
        self.assertNotIn("elsevier", paper.routes("10.1234/other", "auto"))

    @patch("net.get")
    def test_els_pdf_to_xml(self, get):
        get.side_effect = [net.Failure("http_403", "invalid format"), XML]
        result = paper.Fetch(ELS, self.cfg, "elsevier").run()
        self.assertEqual(result["format"], "xml")
        self.assertEqual(Path(result["path"]).read_bytes(), XML)
        self.assertEqual(get.call_args_list[0].kwargs["accept"], "application/pdf")
        self.assertEqual(get.call_args.kwargs["accept"], "text/xml")
        self.assertEqual(get.call_args.kwargs["headers"]["X-ELS-Insttoken"], self.cfg["insttoken"])
        self.assertIn("?view=FULL", get.call_args.args[0])
        self.assertNotIn("demo-", json.dumps(result))
        self.assertTrue(paper.Fetch(ELS, self.cfg).run()["cached"])
        self.assertEqual(get.call_count, 2)

    @patch("net.get")
    def test_els_first_page_is_not_fulltext(self, get):
        preview = PDF.replace(b"0000", b"<</Type/Pages/Count 1>><</Type /Page>>", 1)
        get.side_effect = [preview, XML]
        result = paper.Fetch(ELS, self.cfg, "elsevier").run()
        self.assertEqual(result["format"], "xml")
        self.assertEqual(result["attempts"][0]["code"], "single_page_pdf")
        self.assertFalse(list(self.root.rglob("*.pdf")))
        job = paper.Fetch(ELS, self.cfg, "elsevier")
        job._path("elsevier", "pdf").write_bytes(preview)
        self.assertEqual(job.run()["format"], "xml")
        self.assertEqual(get.call_count, 2)

    @patch("net.get")
    def test_els_preview_with_detached_page_tree(self, get):
        preview = PDF.replace(b"0000", b"<</Type/Pages/Count 1>><</Type/Page>>"
                                       b"<</Type/Pages/Count 2>><</Type/Page>><</Type/Page>>", 1)
        get.side_effect = [preview, XML]
        result = paper.Fetch(ELS, self.cfg, "elsevier").run()
        self.assertEqual(result["format"], "xml")
        self.assertIn(result["attempts"][0]["code"], ("single_page_pdf", "unverified_pdf"))
        self.assertFalse(list(self.root.rglob("*.pdf")))

    @patch("net.get")
    def test_els_pdf_only_checks_page_count(self, get):
        get.return_value = PDF.replace(b"0000", b"<</Linearized 1/N 1>>", 1)
        result = paper.Fetch(ELS, self.cfg, "elsevier", "pdf").run()
        self.assertFalse(result["ok"])
        self.assertEqual(get.call_count, 1)
        get.return_value = PDF.replace(b"0000", b"<</Type/Pages/Count 2>><</Type/Page>><</Type/Page>>", 1)
        self.assertTrue(paper.Fetch(ELS, self.cfg, "elsevier", "pdf").run()["ok"])

    def test_metadata_like_body_and_wrong_doi(self):
        for doc in [XML.replace(b"<originalText>", b"<coredata>").replace(b"</originalText>", b"</coredata>"),
                    XML.replace(b"<originalText>", b"<coredata><doi>10.1016/wrong</doi></coredata><originalText>")]:
            with self.assertRaises(net.Failure):
                paper.check_file(doc, "xml", ELS)

    @patch("net.get")
    def test_pdf_only_and_cache(self, get):
        get.return_value = PDF
        result = paper.Fetch(WILEY, self.cfg, "wiley", "pdf").run()
        self.assertTrue(result["ok"])
        self.assertTrue(paper.Fetch(WILEY, self.cfg, "wiley").run()["cached"])
        self.assertEqual(get.call_count, 1)
        self.assertTrue(get.call_args.args[0].endswith("10.1002%2Fexample.article"))
        self.assertEqual(get.call_args.kwargs["headers"], {"Wiley-TDM-Client-Token": self.cfg["wiley"]})
        get.return_value = b"<html>login</html>"
        self.assertFalse(paper.Fetch(WILEY, self.cfg, "wiley", refresh=True).run()["ok"])
        self.assertEqual(Path(result["path"]).read_bytes(), PDF)
        self.assertFalse(list(self.root.rglob("*.part")))
        self.assertFalse(paper.Fetch(ELS, self.cfg, "elsevier", "pdf").run()["ok"])
        self.assertEqual(get.call_count, 3)

    def test_invalid_files(self):
        for data, fmt in [(PDF[:-7], "pdf"), (b"<html>403</html>", "pdf"), (b"<html>403</html>", "xml"),
                          (b"<full-text-retrieval-response><coredata>" + b"A" * 500 + b"</coredata></full-text-retrieval-response>", "xml"),
                          (b'<!DOCTYPE doc [<!ENTITY x "hi">]><doc><body>&x;</body></doc>', "xml")]:
            with self.assertRaises(net.Failure):
                paper.check_file(data, fmt)

    @patch("net.get")
    def test_missing_keys_no_network(self, get):
        result = paper.Fetch(WILEY, vault.load(), "wiley").run()
        self.assertEqual(result["attempts"][0]["code"], "not_configured")
        get.assert_not_called()

    @patch("net._pace")
    @patch("http.client.HTTPSConnection")
    def test_no_token_on_redirect(self, connection, pace):
        a, b = MagicMock(), MagicMock()
        a.status, b.status, b.length = 302, 200, len(PDF)
        a.getheader.return_value = "https://download.wiley.com/article.pdf"
        b.read.return_value = PDF
        mock = connection.return_value
        mock.getresponse.side_effect = [a, b]
        self.assertTrue(paper.Fetch(WILEY, self.cfg, "wiley").run()["ok"])
        self.assertIn("Wiley-TDM-Client-Token", mock.request.call_args_list[0].kwargs["headers"])
        self.assertNotIn("Wiley-TDM-Client-Token", mock.request.call_args_list[1].kwargs["headers"])
        self.assertNotIn(self.cfg["wiley"], str(mock.request.call_args_list[1]))

    @patch("net._pace")
    @patch("http.client.HTTPSConnection")
    def test_deny_untrusted_url(self, connection, pace):
        for url in ["http://arxiv.org/pdf/1", "https://arxiv.org.invalid/pdf", "https://127.0.0.1/",
                    "https://user@arxiv.org/x", "https://zenodo.org:3000/pdf"]:
            with self.assertRaises(net.Failure):
                net.get(url)
        with self.assertRaises(net.Failure):
            net.get("https://arxiv.org/pdf/1", headers={"X-ELS-APIKey": "x"})
        connection.assert_not_called()
        r = connection.return_value.getresponse.return_value
        r.status, r.getheader.return_value = 302, "https://localhost/internal"
        self.assertEqual(paper.Fetch(WILEY, self.cfg, "wiley").run()["attempts"][0]["code"], "blocked_redirect")
        self.assertEqual(connection.call_count, 1)

    @patch("net.get")
    def test_429_stops_batch(self, get):
        vault.save(self.cfg)
        get.side_effect = net.Failure("http_429", "wait")
        options = argparse.Namespace(command="download", ids=[ELS, ELS], source="elsevier", format="auto", refresh=False)
        result = paper.cli(options)
        self.assertEqual(result["not_attempted"], 1)
        self.assertEqual(get.call_count, 1)

    @patch("net.metadata")
    @patch("net.get")
    def test_openalex(self, get, metadata):
        cfg = dict(self.cfg, openalex="demo-metered")
        metadata.return_value = {"id": "https://openalex.org/W123", "doi": "https://doi.org/" + ELS,
                                 "has_content": {"pdf": True}, "open_access": {"is_oa": True}}
        get.return_value = PDF
        result = paper.Fetch(ELS, cfg, "openalex").run()
        self.assertTrue(result["ok"])
        self.assertNotIn(cfg["openalex"], json.dumps(result))
        self.assertTrue(get.call_args.args[0].startswith("https://content.openalex.org/works/W123.pdf?"))

    @patch("net.metadata")
    @patch("net.get")
    def test_unpaywall(self, get, metadata):
        cfg = dict(self.cfg, unpaywall="reader@example.org")
        metadata.return_value = {"doi": ELS, "is_oa": True, "oa_locations": [
            {"url_for_pdf": "https://localhost/file"}, {"url_for_pdf": "https://zenodo.org/file.pdf"}]}
        get.return_value = PDF
        result = paper.Fetch(ELS, cfg, "unpaywall").run()
        self.assertTrue(result["ok"])
        self.assertNotIn(cfg["unpaywall"], json.dumps(result))
        get.assert_called_once_with("https://zenodo.org/file.pdf")

    @patch("net.metadata")
    @patch("net.get")
    def test_check_pmc_version_and_retraction(self, get, metadata):
        get.return_value = b"<R><CommonPrefixes><Prefix>PMC12.1/</Prefix></CommonPrefixes><CommonPrefixes><Prefix>PMC12.2/</Prefix></CommonPrefixes></R>"
        metadata.side_effect = [{"resultList": {"result": [{"doi": ELS, "pmcid": "PMC12"}]}},
                               {"pmcid": "PMC12", "doi": ELS, "is_retracted": True}]
        result = paper.Fetch(ELS, self.cfg).run()
        self.assertEqual(result["code"], "retracted")
        self.assertTrue(metadata.call_args.args[0].endswith("PMC12.2/PMC12.2.json"))
        self.assertEqual(get.call_count, 1)

    def test_panel_constructs_without_showing_keys(self):
        import tkinter as tk
        vault.save(dict(self.cfg, core="demo-core", semanticscholar="demo-scholar"))
        root = tk.Tk()
        root.withdraw()
        try:
            root.winfo_screenwidth = lambda: 1366
            root.winfo_screenheight = lambda: 768
            root.winfo_fpixels = lambda unit: 144
            panel = settings.Panel(root)
            self.assertFalse(panel.dirty())
            self.assertEqual(set(panel.fields), set(vault.FIELDS))
            for key in ("wiley", "core", "semanticscholar"):
                self.assertEqual(panel.chips[key]["text"], "已保存")
            self.assertTrue(all(field["show"] for field in panel.fields.values()))
            self.assertTrue(all(not field.get() for field in panel.fields.values()))
            width, height = root.minsize()
            self.assertLessEqual(width, 1366 - 60)
            self.assertLessEqual(height, 768 - 100)
            for i in range(len(panel.pages)):
                panel.show(i)
                root.update_idletasks()
                self.assertLessEqual(root.winfo_reqwidth(), width)
                self.assertLessEqual(root.winfo_reqheight(), height)
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
