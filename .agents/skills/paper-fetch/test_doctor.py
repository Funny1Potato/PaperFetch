"""Isolated doctor and panel tests: no real vault, shell associations or network."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import doctor
import net
import vault


class IsolatedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="pf-doctor-")
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.cfg = vault.validate({"output": tmp.name, "elsevier": "demo-test-only", "unpaywall": "test@example.org"})
        self.load = self.replace(vault, "load", return_value=self.cfg)
        self.replace(vault, "user_dir", return_value=self.folder / "vault")
        network = self.replace(net, "get", side_effect=AssertionError("unexpected request"))
        self.addCleanup(network.assert_not_called)

    def replace(self, obj, attr, **kwargs):
        change = patch.object(obj, attr, **kwargs)
        result = change.start()
        self.addCleanup(change.stop)
        return result


class DoctorTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {k: str(self.folder) for k in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")})
        env.start()
        self.addCleanup(env.stop)
        self.exe = self.folder / "Microsoft/Edge/Application/msedge.exe"
        self.exe.parent.mkdir(parents=True)
        self.exe.touch()
        self.modules = self.replace(doctor, "import_module")
        self.versions = {"lxml": "5.2.0", "Pillow": "10.3.0", "pypdf": "6.21.4"}
        self.replace(doctor.metadata, "version", side_effect=self.versions.__getitem__)

    def test_redacted_json_and_browser_detection(self):
        self.assertEqual(doctor.browser(), self.exe)
        result = doctor.run()
        self.assertTrue(result["ok"] and result["reading_ready"] and result["tk"] and result["browser"])
        self.assertEqual(result["configured"], vault.status(self.cfg)["configured"])
        self.assertEqual(result["packages"], dict.fromkeys(self.versions, True))
        for value in (self.cfg["elsevier"], self.cfg["unpaywall"], self.folder.name):
            self.assertNotIn(value, json.dumps(result))

    def test_no_optional_components_or_keys_do_not_block_base(self):
        self.exe.unlink()
        self.modules.side_effect = ImportError("broken extension")
        self.load.return_value = vault.validate({"output": str(self.folder)})
        result = doctor.run()
        self.assertTrue(result["ok"])
        self.assertFalse(result["reading_ready"] or result["tk"] or result["browser"])
        self.assertFalse(any(result["packages"].values()) or any(result["configured"].values()))
        self.assertIn("requirements-reading.txt", " ".join(result["suggestions"]))

    def test_wrong_package_versions_or_import_failure(self):
        self.versions.update({"lxml": "5.1.9", "pypdf": "7.0.0"})
        result = doctor.run()
        self.assertEqual(result["packages"], {"lxml": False, "Pillow": True, "pypdf": False})
        self.assertTrue(result["ok"])
        self.assertFalse(result["reading_ready"])
        self.modules.side_effect = OSError("cannot load native extension")
        self.assertFalse(any(doctor.run()["packages"].values()))

    def test_bad_settings_are_not_disclosed_or_required_for_offline_printing(self):
        self.load.side_effect = vault.SettingsError("demo-test-only")
        result = doctor.run()
        self.assertFalse(result["ok"])
        self.assertTrue(result["reading_ready"])
        self.assertFalse(any(result["configured"].values()))
        self.assertNotIn("demo-test-only", json.dumps(result))

    def test_cli_checks_run_before_loading_settings(self):
        import argparse
        import paper
        result = paper.cli(argparse.Namespace(command="doctor"))
        self.load.assert_called_once_with()
        self.assertEqual(result["version"], paper.VERSION)
        self.assertTrue(result["reading_ready"])


class PanelTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("Tk unavailable")
        import settings
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk desktop unavailable")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.panel = settings.Panel(self.root)
        self.panel.show(2)
        self.load.reset_mock()
        self.open = self.replace(os, "startfile", create=True)
        self.error = self.replace(settings.messagebox, "showerror")
        self.info = self.replace(settings.messagebox, "showinfo")
        self.reading = self.replace(settings.paper, "reading_copy")
        self.xml = self.folder / "测试 文档.xml"
        self.xml.write_text("<test/>", encoding="utf-8")
        self.panel.xml_file.set(str(self.xml))

    def wait_for_task(self):
        panel = self.panel
        self.assertTrue(panel.busy)
        buttons = (panel.start_btn, panel.convert_btn, panel.check_btn)
        self.assertTrue(all(btn["state"] == "disabled" for btn in buttons))

        def check():
            if panel.busy:
                self.root.after(25, check)
            else:
                self.root.quit()

        timer = self.root.after(5000, self.root.quit)
        self.root.after(120, check)
        self.root.mainloop()
        self.root.after_cancel(timer)
        self.assertFalse(panel.busy)
        self.assertTrue(all(btn["state"] == "normal" for btn in buttons))

    def test_offline_worker_and_open_result(self):
        panel = self.panel
        result = self.xml.with_suffix(".pdf")
        result.touch()
        workers = []

        def convert(*args):
            workers.append(threading.current_thread())
            return {"ok": True, "edition": "reading", "path": str(result), "counts": {"pages": 3}}

        self.reading.side_effect = convert
        panel.convert()
        panel.convert()  # A second click cannot enqueue another job.
        panel.show(1)
        self.wait_for_task()
        self.load.assert_not_called()
        self.reading.assert_called_once_with(str(self.xml), {}, None, True, False)
        self.assertIsNot(workers[0], threading.current_thread())
        self.assertIn("3 页", panel.conversion.get("1.0", "end"))
        self.assertNotIn(str(result), panel.report.get("1.0", "end"))
        panel.open_reading.invoke()
        self.open.assert_called_once_with(str(result))
        result.unlink()
        panel.open_reading.invoke()
        self.error.assert_called_once()
        self.open.assert_called_once()
        panel.xml_file.set(str(self.folder / "other.xml"))
        self.assertIsNone(panel.reading_path)
        self.assertEqual(panel.open_reading["state"], "disabled")

    def test_saved_configuration_and_no_overwrite(self):
        panel = self.panel
        panel.offline.set(False)
        panel.output_dir.set(str(self.folder))
        panel.fields["elsevier"].insert(0, "not-saved")
        panel.convert()
        self.assertFalse(panel.busy)
        self.reading.assert_not_called()
        panel.sync()
        self.reading.side_effect = net.Failure("output_exists", "existing output")
        panel.convert()
        self.wait_for_task()
        self.load.assert_called_once_with()
        self.reading.assert_called_once_with(str(self.xml), self.cfg, str(self.folder), False, False)
        self.assertIn("未覆盖", panel.conversion.get("1.0", "end"))
        self.assertEqual(panel.open_reading["state"], "disabled")

    def test_reject_empty_remote_and_wrong_files(self):
        for path in ("", "//invalid/share/file.xml", str(self.xml.with_suffix(".txt"))):
            self.panel.xml_file.set(path)
            self.panel.convert()
            self.assertFalse(self.panel.busy)
        self.reading.assert_not_called()
        self.load.assert_not_called()

    def test_download_open_and_diagnostics(self):
        panel = self.panel
        panel.finish_download({"ok": True, "format": "xml", "source": "elsevier",
                               "path": str(self.xml), "bytes": 7})
        panel.open_download.invoke()
        self.open.assert_called_once_with(str(self.xml))
        with patch.object(doctor, "browser", return_value=None), patch.object(doctor, "_available", return_value=False):
            panel.diagnose()
            self.wait_for_task()
        self.assertIn("requirements-reading.txt", self.info.call_args.args[1])
        self.assertNotIn(self.cfg["elsevier"], self.info.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
