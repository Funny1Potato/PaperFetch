"""End-to-end attachment CLI tests with synthetic, untrusted repository data."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import net
import paper
import pmc
import test_supp_biostudies as bio
import test_supp_figshare as fig
import test_supp_zenodo as zen

CSV = b"column,sample\n1,2\n"
DIGEST = pmc.checksum(CSV)
ZEN = "zenodo:123"
FG = "figshare:123"
ONLINE = "--discover-supplements"
FETCH = "--supplements"
LOCAL = "--list-supplements"


def zen_record(*names):
    row = zen.data()
    row["files"] = [{"key": name, "checksum": "md5:" + DIGEST, "size": len(CSV)} for name in names]
    return row


class RepositoryCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = {"output": tmp.name, "elsevier": "PRIVATE_KEY"}
        self.mock("vault.load", return_value=cfg)
        self.meta = self.mock("net.metadata", return_value=zen_record("data.csv"))
        self.get = self.mock("net.get", return_value=CSV)
        self.addCleanup(self.mock("paper.Fetch.run", side_effect=AssertionError("article")).assert_not_called)

    def mock(self, name, **kwargs):
        task = patch(name, **kwargs)
        self.addCleanup(task.stop)
        return task.start()

    def cli(self, *args):
        out = paper.safe_call(paper.cli, paper.parse_args(["download", *map(str, args)]))
        self.assertNotRegex(json.dumps(out), "PRIVATE|unexpected|https://")
        return out

    def one(self, *args):
        row, = self.cli(*args)["results"]
        self.assertEqual(row["article"]["status"], "not_requested")
        return row

    def test_cross_repository_lookup_retains_evidence_of_partial_failure(self):
        self.meta.side_effect = [zen.results(123), zen_record("data.csv"), net.Failure("http_403", "denied")]
        row = self.one(zen.DOI, ONLINE)
        self.assertFalse(row["ok"])
        self.assertTrue(row["inventory_incomplete"])
        self.assertEqual(row["status"], "partial")
        self.assertEqual([c["source"] for c in row["repositories"]], ["zenodo", "biostudies"])
        self.assertEqual([c["status"] for c in row["repositories"]], ["listed", "inventory_error"])
        self.assertEqual(row["repositories"][1]["code"], "http_403")
        self.assertEqual(row["supplements"][0]["source"], "zenodo")
        self.assertEqual(row["attachment_successes"], 0)
        self.get.assert_not_called()
        self.assertFalse(list(self.root.rglob("*.csv")))

    def test_stop_across_repositories_and_rows(self):
        self.meta.side_effect = net.Failure("http_429", "wait")
        out = self.cli(zen.DOI, fig.DOI, ONLINE)
        self.assertEqual((out["not_attempted"], out["stopped"]), (1, "http_429"))
        self.assertEqual(out["results"][0]["repositories_not_attempted"], ["biostudies"])
        self.get.assert_not_called()

    def test_direct_accession_no_fanout_and_cache_without_network(self):
        self.meta.side_effect = [bio.PUBLIC, bio.study(files=[{"path": "folder/a.csv", "size": len(CSV)}])]
        result = self.one(bio.ACC, ONLINE)
        self.assertEqual((result["source"], self.meta.call_count), ("biostudies", 2))
        self.get.assert_not_called()
        listing = self.one(bio.ACC, LOCAL, "--source", "biostudies")
        self.assertEqual(listing["supplements"], result["supplements"])
        self.assertEqual(self.meta.call_count, 2)

    @patch("net.PAUSED", {})
    def test_pinned_figshare_file_and_credentials_never_used(self):
        file = dict(fig.FILE, computed_md5=DIGEST, size=len(CSV))
        self.meta.return_value = dict(fig.RECORD, files=[file])
        item, = self.one(FG, FETCH, "--source", "figshare")["supplements"]
        self.assertTrue(item["ok"])
        self.assertEqual(item["record"], "123.v2")
        self.get.assert_called_once_with("https://ndownloader.figshare.com/files/42", supplement=True)
        self.assertEqual(Path(item["path"]).read_bytes(), CSV)
        self.meta.return_value["version"] = 3
        self.meta.return_value["doi"] = fig.NATIVE + ".v3"
        row = self.one(FG, FETCH, "--source", "figshare", "--ref", item["ref"])
        self.assertEqual(row["code"], "ambiguous_attachment")
        self.assertEqual(self.get.call_count, 1)

    def test_offline_snapshot_tampering_never_becomes_a_download_target(self):
        manifest = Path(self.one(ZEN, ONLINE)["inventory"])
        data = json.loads(manifest.read_bytes())
        data["files"][0].update(url="https://evil.invalid/PRIVATE", file_id="../other.csv")
        manifest.write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(self.one(ZEN, LOCAL, "--source", "zenodo")["ok"])
        self.assertTrue(self.one(ZEN, FETCH, "--source", "zenodo")["ok"])
        self.get.assert_called_once_with(zen.API + "/123/files/data.csv/content", supplement=True)
        self.assertEqual(self.meta.call_count, 2)

    def test_local_import_verifies_checksums_and_cache_reuse(self):
        args = [ZEN, "--source", "zenodo"]
        self.assertEqual(self.one(*args, LOCAL)["code"], "no_inventory")
        found = self.one(*args, ONLINE)
        ref = found["supplements"][0]["ref"]
        original = self.root / "data.csv"
        original.write_bytes(CSV.replace(b"1,2", b"1,3"))
        bad = self.one(*args, "--import-supplement", original)
        self.assertEqual(bad["supplements"][0]["code"], "checksum_mismatch")
        original.write_bytes(CSV)
        good = self.one(*args, "--import-supplement", original, "--ref", ref)
        self.assertEqual(good["supplements"][0]["status"], "imported")
        self.assertTrue(self.one(*args, LOCAL)["supplements"][0]["cached"])
        self.assertEqual(self.meta.call_count, 1)
        self.assertTrue(self.one(*args, FETCH)["cached"])
        self.get.assert_not_called()

    def test_resume_partial_then_verify_locally(self):
        queue = self.root / "papers.txt"
        queue.write_text(ZEN + "\nzenodo:456\n", encoding="utf-8")
        args = ["--input-file", queue, "--source", "zenodo", FETCH, "--resume"]
        row = zen_record("1.csv", "2.csv", "3.csv")
        other = zen.data(456)
        other["files"] = row["files"][:1]
        self.meta.side_effect = [row, other, row]
        self.get.side_effect = [CSV, net.Failure("http_429", "wait"), CSV, CSV, CSV]
        first = self.cli(*args)
        self.assertEqual((first["stopped"], first["not_attempted"]), ("http_429", 1))
        self.assertEqual(first["results"][0]["attachment_not_attempted"], 1)
        self.assertTrue(self.cli(*args)["ok"])
        self.assertEqual(self.cli(*args)["resumed"], 2)
        self.assertEqual((self.meta.call_count, self.get.call_count), (3, 5))

    def test_do_not_download_unverified_format_or_size(self):
        row = zen_record("1.csv", "2.dat", "3.zip")
        row["files"][2]["size"] = net.MAX_FILE + 1
        self.meta.return_value = row
        self.get.return_value = CSV.replace(b"1,2", b"1,3")
        out = self.one(ZEN, "--source", "zenodo", FETCH)
        self.assertEqual([i["code"] for i in out["supplements"]],
                         ["checksum_mismatch", "unsupported_format", "too_large"])
        self.get.assert_called_once()
        self.assertFalse(out["ok"])

    @patch("net.PAUSED", {})
    def test_figshare_denial_preserves_error_but_rechecks_local_files(self):
        self.meta.return_value = dict(fig.RECORD, files=[dict(fig.FILE, computed_md5=DIGEST, size=len(CSV))])
        args = [FG, "--source", "figshare"]
        first = self.one(*args, FETCH)["supplements"][0]
        self.meta.side_effect = net.Failure("http_403", "denied")
        denied = self.one(*args, FETCH, "--ref", first["ref"])
        self.assertFalse(denied["ok"])
        self.assertEqual((denied["code"], denied["supplements"]), ("http_403", []))
        self.assertTrue(denied["inventory_incomplete"])
        restored, = denied["local_snapshot"]["supplements"]
        self.assertTrue(restored["cached"])
        self.assertEqual(restored["sha256"], first["sha256"])
        Path(first["path"]).write_bytes(CSV + b"bad")
        self.assertEqual(self.one(*args, ONLINE)["local_snapshot"]["supplements"], [])
        self.meta.side_effect = net.Failure("http_429", "stop")
        self.assertNotIn("local_snapshot", self.one(*args, ONLINE))
        self.get.assert_called_once()

    @patch("net.PAUSED", {})
    def test_figshare_stops_on_file_challenge_and_allows_checked_manual_import(self):
        files = [dict(fig.FILE, id=i, name=f"data{i}.csv", computed_md5=DIGEST, size=len(CSV)) for i in (1, 2)]
        self.meta.return_value = dict(fig.RECORD, files=files)
        args = [FG, "--source", "figshare"]
        for code in ("http_403", "browser_challenge"):
            self.get.reset_mock()
            self.get.side_effect = net.Failure(code, "denied")
            fail = self.one(*args, FETCH)
            self.assertEqual((fail["code"], fail["attachment_not_attempted"]), (code, 1))
            self.assertEqual(fail["supplements"][1]["status"], "not_attempted")
            self.get.assert_called_once()
            listed = self.one(*args, LOCAL)["supplements"][0]
            self.assertIn("--import-supplement", listed["message"])
        original = self.root / "data1.csv"
        original.write_bytes(CSV)
        self.meta.reset_mock()
        imported = self.one(*args, "--import-supplement", original, "--ref", listed["ref"])
        self.assertEqual(imported["supplements"][0]["status"], "imported")
        self.meta.assert_not_called()
        self.get.assert_called_once()

    @patch("pmc.media")
    def test_pmcmedia_only_selected_verified_supplement_not_article_or_figures(self, media):
        media.return_value = ("PMC123", 1, fig.DOI, {"article.pdf": DIGEST, "fig1.jpg": DIGEST,
                              "PMC123.1.pdf": DIGEST, "item_MOESM1_ESM.csv": DIGEST,
                              "../supp.txt": DIGEST, "s1.csv": None, "s2.exe": DIGEST})
        args = ["PMC123", "--source", "pmcmedia"]
        self.assertEqual(self.cli(*args, FETCH)["code"], "selection_required")
        media.assert_not_called()
        found = self.one(*args, ONLINE)
        self.assertTrue(found["inventory_incomplete"])
        f, = found["supplements"]
        self.assertEqual(f["record"], "PMC123.1")
        self.get.assert_not_called()
        self.assertFalse(self.one(*args, FETCH, "--ref", "article.pdf")["ok"])
        item, = self.one(*args, FETCH, "--ref", f["ref"])["supplements"]
        self.assertTrue(item["ok"])
        self.get.assert_called_once_with(pmc.PMC + "PMC123.1/item_MOESM1_ESM.csv", supplement=True)
        media.reset_mock()
        self.assertTrue(self.one(*args, LOCAL)["supplements"][0]["cached"])
        media.assert_not_called()
        manifest = Path(found["inventory"])
        saved = json.loads(manifest.read_text(encoding="utf8"))
        saved["files"][0]["record"] = "PMC321.1"
        manifest.write_text(json.dumps(saved), encoding="utf8")
        self.assertEqual(self.one(*args, LOCAL)["code"], "invalid_inventory")
        self.get.assert_called_once()

    @patch("pmc.media")
    def test_pmcmedia_checksum_and_version_revalidation(self, media):
        args = ["PMC123", "--source", "pmcmedia"]
        media.return_value = ("PMC123", 1, None, {"supp.csv": DIGEST})
        ref = self.one(*args, ONLINE)["supplements"][0]["ref"]
        self.get.return_value = CSV.replace(b"1,2", b"1,3")
        item, = self.one(*args, FETCH, "--ref", ref)["supplements"]
        self.assertEqual(item["code"], "checksum_mismatch")
        media.return_value = ("PMC123", 2, None, {"supp.csv": DIGEST})
        self.assertEqual(self.one(*args, FETCH, "--ref", ref)["code"], "ambiguous_attachment")
        self.get.assert_called_once()
        self.assertFalse(list(self.root.rglob("*.csv")))

    def test_invalid_combinations_offline(self):
        for flags in ((ONLINE, "--source", "pmc"), (ONLINE, "--ref", "all"), (ONLINE, "--pmc-file", "a.csv"),
                      (ONLINE, "--format", "pdf"), (ONLINE, "--refresh"), ("--source", "zenodo"),
                      (FETCH, "--source", "figshare"), (ONLINE, "--source", "biostudies")):
            self.assertFalse(self.cli(ZEN, *flags)["ok"])
        self.meta.assert_not_called()
        self.get.assert_not_called()


class Redirects(unittest.TestCase):
    def test_public_epmc_ftp_redirect_binds_file_record_and_shard(self):
        path = "/biostudies/files/S-EPMC8497572/supp.pdf"
        target = "/pub/databases/biostudies/S-EPMC/572/S-EPMC8497572/Files/supp.pdf"
        def allowed(dest, host="ftp.ebi.ac.uk", si=True):
            return net._redirect("www.ebi.ac.uk", path, host, dest, si)
        self.assertTrue(allowed(target))
        self.assertFalse(allowed(target, si=False))
        self.assertFalse(allowed(target, "ftp.ebi.ac.uk.invalid"))
        for bad in (target.replace("/572/", "/573/"), target.replace("8497572", "1234572"),
                    target.replace("supp.pdf", "paper.pdf"), target + "?x", target + "/../x"):
            self.assertFalse(allowed(bad))

    @patch("net._pace")
    @patch("http.client.HTTPSConnection")
    @patch("net.PAUSED", {})
    def test_preserve_repository_version_path_and_file_id(self, connection, pace):
        host = "https://" + "a" * 32 + ".r2.cloudflarestorage.com"
        for origin, allowed, blocked in [
            ("https://www.ebi.ac.uk/biostudies/files/S-BSST1/data.csv",
             "https://ftp.ebi.ac.uk/biostudies/fire/S-BSST/001/S-BSST1/Files/data.csv",
             "https://ftp.ebi.ac.uk/biostudies/fire/S-BSST/002/S-BSST2/Files/data.csv"),
            ("https://ndownloader.figshare.com/files/42", host + "/figshare-com-storage/42/file.csv?signature=TEMP",
             host + "/figshare-com-storage/99/file.csv")]:
            first = MagicMock(status=302)
            last = MagicMock(status=200, length=len(CSV))
            last.getheader.return_value = "text/csv"
            last.read.return_value = CSV
            first.getheader.return_value = allowed
            connection.return_value.getresponse.side_effect = [first, last]
            self.assertEqual(net.get(origin, supplement=True), CSV)
            for redirect in (blocked, "https://zenodo.org/records/1", "https://www.ebi.ac.uk/other"):
                first.getheader.return_value = redirect
                connection.return_value.getresponse.side_effect = [first]
                with self.assertRaises(net.Failure) as error:
                    net.get(origin, supplement=True)
                self.assertEqual(error.exception.code, "blocked_redirect")
        self.assertFalse(net._redirect("zenodo.org", "/api/records/3/files/x/content", "zenodo.org",
                                       "/api/records/4/files/x/content", True))
        self.assertTrue(net._redirect("zenodo.org", "/api/records/3", "zenodo.org", "/api/records/4", False))
