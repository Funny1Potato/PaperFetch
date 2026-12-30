"""Release policy: dormant adapters must never result in an online request."""
from contextlib import nullcontext, redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import net
import paper
import supp_repositories
import test_supp_figshare as fig
import test_supp_repositories as fixtures


class PausedSources(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for method, value in (("vault.load", {"output": temp.name}), ("net._pace", None), ("net._response", None)):
            mock = patch(method, return_value=value)
            self.addCleanup(mock.stop)
            setattr(self, method.split(".")[-1], mock.start())

    def one(self, *args):
        opts = paper.parse_args(["download", *map(str, args)])
        row, = paper.cli(opts)["results"]
        return row

    def test_only_live_sources_advertised(self):
        sources = {"figshare", "biorxiv", "medrxiv"}
        self.assertEqual(set(paper.cli(paper.parse_args(["doctor"]))["disabled_online_sources"]), sources)
        self.assertTrue(sources.isdisjoint(paper.SOURCES))
        buf = io.StringIO()
        with redirect_stdout(buf), self.assertRaises(SystemExit) as exc:
            paper.parse_args(["download", "--help"])
        self.assertEqual(exc.exception.code, 0)
        for name in sources:
            self.assertNotIn(name, buf.getvalue().lower())
        self._response.assert_not_called()

    @patch("preprints.download")
    @patch("supp_figshare.discover")
    def test_explicit_native_and_refresh_fail_before_lookup(self, discover, download):
        for source in ("biorxiv", "medrxiv"):
            for flags in ((), ("--refresh",)):
                row = self.one("10.1101/123456", "--source", source, *flags)
                self.assertFalse(row["ok"])
                self.assertEqual(row["code"], "source_disabled")
                self.assertIn("import-preprint", row["message"])
        for args in ((fixtures.FG,), (fig.NATIVE + ".v2",), (fig.DOI, "--source", "figshare")):
            row = self.one(*args, fixtures.ONLINE)
            self.assertFalse(row["ok"])
            self.assertEqual(row["code"], "source_disabled")
        self.assertEqual(self.one(fixtures.FG, "--source", "figshare", fixtures.FETCH)["code"], "source_disabled")
        with self.assertRaises(net.Failure) as err:
            supp_repositories.obtain({"source": "figshare"})
        self.assertEqual(err.exception.code, "source_disabled")
        discover.assert_not_called()
        download.assert_not_called()
        self._pace.assert_not_called()
        self._response.assert_not_called()

    def test_default_discovery_only_checks_enabled_repositories(self):
        with patch("supp_zenodo.discover", return_value=([], [])), \
             patch("supp_biostudies.discover", return_value=([], [])):
            result = self.one(fig.DOI, fixtures.ONLINE)
        self.assertTrue(result["ok"])
        self.assertEqual([item["source"] for item in result["repositories"]], ["zenodo", "biostudies"])
        self.assertEqual(result["repositories_not_attempted"], [])
        self._response.assert_not_called()

    def test_existing_figshare_inventory_stays_usable_offline(self):
        item = dict(fig.FILE, computed_md5=fixtures.DIGEST, size=len(fixtures.CSV))
        args = [fixtures.FG, "--source", "figshare"]
        with patch("net.PAUSED", {}), patch("net.metadata", return_value=dict(fig.RECORD, files=[item])):
            ref = self.one(*args, fixtures.ONLINE)["supplements"][0]["ref"]
        path = self.root / item["name"]
        path.write_bytes(fixtures.CSV)
        entry, = self.one(*args, "--import-supplement", path, "--ref", ref)["supplements"]
        self.assertEqual(entry["status"], "imported")
        self.assertTrue(self.one(*args, fixtures.LOCAL)["supplements"][0]["cached"])
        self.assertEqual(self.one(*args, fixtures.FETCH)["code"], "source_disabled")
        self._response.assert_not_called()

    def test_no_requests_or_aggregator_links_to_disabled_domains(self):
        for host in ("api.biorxiv.org", "BIORXIV.org", "www.medrxiv.org", "medrxiv.org.",
                     "api.figshare.com", "ndownloader.figshare.com", "institution.figshare.com"):
            url = f"https://{host}/example.pdf"
            self.assertFalse(net.archive_link(url))
            with self.assertRaises(net.Failure) as err:
                net.get(url)
            self.assertEqual(err.exception.code, "source_disabled")
        self._pace.assert_not_called()
        self._response.assert_not_called()

    def test_redirect_stops_before_second_request(self):
        redirect = MagicMock(status=302)
        redirect.getheader.side_effect = {"Location": "https://www.biorxiv.org/example.pdf"}.get
        self._response.return_value = nullcontext(redirect)
        with self.assertRaises(net.Failure) as err:
            net.get("https://osf.io/example.pdf")
        self.assertEqual(err.exception.code, "source_disabled")
        self._response.assert_called_once()
        self.assertEqual(self._response.call_args.args[0], "osf.io")
