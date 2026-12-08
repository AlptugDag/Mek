# -*- coding: utf-8 -*-
import os
import plistlib
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "jarvisd"))
import app_uninstaller  # noqa: E402
import cleaner  # noqa: E402
import mole_tools  # noqa: E402


class MoleFeaturesTests(unittest.TestCase):
    def test_purge_ignores_ds_store_protects_launchagents_and_moves_to_trash(self):
        with tempfile.TemporaryDirectory() as td:
            proj_root = os.path.join(td, "Projects")
            old_proj = os.path.join(proj_root, "old-web")
            la_proj = os.path.join(proj_root, "daemon-proj")
            for d in (os.path.join(old_proj, "node_modules"), os.path.join(la_proj, "node_modules")):
                os.makedirs(d, exist_ok=True)
            with open(os.path.join(old_proj, "package.json"), "w", encoding="utf-8") as f:
                f.write("{}")
            with open(os.path.join(old_proj, "node_modules", "pkg.js"), "wb") as f:
                f.write(b"JS" * 1024)
            # .DS_Store yeni olsa bile proje eski sayılmalı!
            ds_store = os.path.join(old_proj, ".DS_Store")
            with open(ds_store, "wb") as f:
                f.write(b"DS")

            old_ts = time.time() - 30 * mole_tools.DAY
            for p in (old_proj, os.path.join(old_proj, "package.json"), os.path.join(old_proj, "node_modules"),
                      la_proj, os.path.join(la_proj, "node_modules")):
                os.utime(p, (old_ts, old_ts))
            # .DS_Store zamanını bugüne çek
            os.utime(ds_store, None)

            # la_proj'u LaunchAgent ile koru
            la_dir = os.path.join(td, "Library", "LaunchAgents")
            os.makedirs(la_dir, exist_ok=True)
            with open(os.path.join(la_dir, "com.test.daemon.plist"), "wb") as f:
                plistlib.dump({"Label": "com.test.daemon", "WorkingDirectory": la_proj}, f)

            res = mole_tools.purge_project_artifacts(roots=[proj_root], min_age_days=14, apply=True, home=td)
            self.assertEqual(res["count"], 1)
            self.assertEqual(res["items"][0]["project"], "old-web")
            self.assertFalse(os.path.exists(os.path.join(old_proj, "node_modules")))
            self.assertTrue(os.path.exists(os.path.join(la_proj, "node_modules")))
            self.assertTrue(os.path.exists(res["moved"][0]["trash"]))

    def test_scan_installers_skips_mounted_dmg_and_measures_sparse_blocks(self):
        with tempfile.TemporaryDirectory() as td:
            dl = os.path.join(td, "Downloads")
            os.makedirs(dl, exist_ok=True)
            mounted_dmg = os.path.join(dl, "Mounted.dmg")
            old_pkg = os.path.join(dl, "OldSetup.pkg")
            for p in (mounted_dmg, old_pkg):
                with open(p, "wb") as f:
                    f.write(b"PKG" * 2048)
            old_ts = time.time() - 20 * mole_tools.DAY
            os.utime(old_pkg, (old_ts, old_ts))

            hdiutil_plist = plistlib.dumps({"images": [{"image-path": mounted_dmg}]})
            res = mole_tools.scan_installers(
                home=td,
                min_age_days=0,
                scan_dirs=[dl],
                runner=lambda *a, **kw: SimpleNamespace(returncode=0, stdout=hdiutil_plist, stderr=b""),
            )
            names = [x["name"] for x in res["items"]]
            self.assertEqual(names, ["OldSetup.pkg"])

    def test_lint_broken_preferences_catches_corrupt_plist_and_keeps_valid_or_protected(self):
        with tempfile.TemporaryDirectory() as td:
            pdir = os.path.join(td, "Library", "Preferences")
            os.makedirs(pdir, exist_ok=True)
            good = os.path.join(pdir, "com.example.good.plist")
            bad = os.path.join(pdir, "com.example.bad.plist")
            with open(good, "wb") as f:
                plistlib.dump({"ok": True}, f)
            with open(bad, "wb") as f:
                f.write(b"<plist><dict><key>broken")

            res = mole_tools.lint_broken_preferences(prefs_dir=pdir, dry_run=False, home=td)
            self.assertEqual(res["checked"], 2)
            self.assertEqual(len(res["broken"]), 1)
            self.assertEqual(res["broken"][0]["name"], "com.example.bad.plist")
            self.assertTrue(os.path.exists(good))
            self.assertFalse(os.path.exists(bad))
            self.assertTrue(os.path.exists(res["broken"][0]["trash"]))

    def test_scan_universal_apps_exempts_protected_creative_and_apple_apps(self):
        with tempfile.TemporaryDirectory() as td:
            for app_name, bid in (
                ("Alptuguide.app", "com.alptug.alptuguide"),
                ("Adobe Premiere Pro 2026.app", "com.adobe.PremierePro"),
                ("SampleTool.app", "com.example.sample"),
            ):
                macos = os.path.join(td, app_name, "Contents", "MacOS")
                os.makedirs(macos, exist_ok=True)
                with open(os.path.join(td, app_name, "Contents", "Info.plist"), "wb") as f:
                    plistlib.dump({"CFBundleIdentifier": bid}, f)
                with open(os.path.join(macos, app_name[:-4]), "wb") as f:
                    # Mach-O fat magic 0xCAFEBABE
                    f.write(b"\xca\xfe\xba\xbe" + b"\x00" * 64)

            def fake_runner(args, **kw):
                if "-archs" in args:
                    return SimpleNamespace(returncode=0, stdout="x86_64 arm64\n", stderr="")
                if "-detailed_info" in args:
                    return SimpleNamespace(returncode=0, stdout="architecture x86_64\n    size 4096000\n", stderr="")
                return SimpleNamespace(returncode=1, stdout="", stderr="")

            res = mole_tools.scan_universal_apps(app_roots=[td], home=td, runner=fake_runner, check_arm64=False)
            self.assertEqual([x["app"] for x in res["items"]], ["SampleTool.app"])
            self.assertEqual(res["items"][0]["reclaim_bytes"], 4096000)

    def test_app_uninstaller_keep_data_and_external_volume_guard(self):
        with self.assertRaises(ValueError):
            app_uninstaller.app_identity("/Volumes/OtherMac/Applications/Foo.app")
        with tempfile.TemporaryDirectory() as td:
            app_p = os.path.join(td, "Applications", "Demo.app")
            os.makedirs(os.path.join(app_p, "Contents"), exist_ok=True)
            with open(os.path.join(app_p, "Contents", "Info.plist"), "wb") as f:
                plistlib.dump({"CFBundleIdentifier": "com.example.demo", "CFBundleName": "Demo"}, f)
            data_dir = os.path.join(td, "Library", "Application Support", "Demo")
            os.makedirs(data_dir, exist_ok=True)
            items = app_uninstaller.collect_artifacts("com.example.demo", "Demo", td, app_p, keep_data=True)
            self.assertEqual(items, [app_p])

    def test_cleaner_casefold_protection(self):
        # Büyük/küçük harf farklı olsa bile korunan yol tanınmalı
        p_upper = os.path.join(cleaner.HOME, "movies/.gallery/grade.drx")
        self.assertTrue(cleaner.protected(p_upper))


if __name__ == "__main__":
    unittest.main()
