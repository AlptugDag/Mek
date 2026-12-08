# -*- coding: utf-8 -*-
import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "jarvisd"))
import cleaner  # noqa: E402


class AlptuguideStorageTests(unittest.TestCase):
    def _build_fake_home(self, td):
        app_data = os.path.join(td, "Applications", "Alptuguide.app", "Contents", "Resources", "Data")
        app_support = os.path.join(td, "Library", "Application Support")
        os.makedirs(app_support, exist_ok=True)
        for sub in (
            "models/qwen", "ext/scene_ai/model", "ext/scene_ai/runs/old_run",
            "library/sfx", "style", "memory", "envs/tts/__pycache__",
            "cache/matte", "cache/preview", "cache/remotion-bundle", "studio/job1",
            "previews", "captions", "run",
        ):
            os.makedirs(os.path.join(app_data, sub), exist_ok=True)
        data_link = os.path.join(app_support, "Alptuguide")
        os.symlink(app_data, data_link)

        cep_dir = os.path.join(app_support, "Adobe", "CEP", "extensions", "com.alptug.alptuguide")
        os.makedirs(os.path.join(cep_dir, "personal"), exist_ok=True)
        os.makedirs(os.path.join(cep_dir, "engine", "__pycache__"), exist_ok=True)
        return app_data, data_link, cep_dir

    def test_symlinked_alptuguide_assets_protected_while_caches_cleaned(self):
        with tempfile.TemporaryDirectory() as td:
            app_data, data_link, cep_dir = self._build_fake_home(td)

            # Korunan varlıklar (çok eski tarihli bile olsalar ASLA silinmemeli):
            old_ts = time.time() - 90 * cleaner.DAY
            protected_files = [
                os.path.join(app_data, "models", "qwen", "weights.safetensors"),
                os.path.join(app_data, "ext", "scene_ai", "model", "model.bin"),
                os.path.join(app_data, "library", "sfx", "whoosh.wav"),
                os.path.join(app_data, "style", "imza.json"),
                os.path.join(app_data, "memory", "prefs.json"),
                os.path.join(app_data, "cache", "sfx_waveforms.json"),
                os.path.join(cep_dir, "personal", "user.json"),
            ]
            for fp in protected_files:
                with open(fp, "wb") as f:
                    f.write(b"KEEP" * 100)
                os.utime(fp, (old_ts, old_ts))

            # Temizlenebilir geçici dosyalar:
            temp_files = [
                os.path.join(app_data, "cache", "matte", "m1.png"),
                os.path.join(app_data, "cache", "preview", "p1.jpg"),
                os.path.join(app_data, "studio", "job1", "copy.mp4"),
                os.path.join(app_data, "ext", "scene_ai", "runs", "old_run", "out.mp4"),
                os.path.join(app_data, "models", "qwen", "half.part"),
            ]
            for fp in temp_files:
                with open(fp, "wb") as f:
                    f.write(b"TMP" * 2048)
                os.utime(fp, (old_ts, old_ts))

            # Yetim ve gerçek Claude proje oturumları:
            claude_proj = os.path.join(td, ".claude", "projects")
            orphan_dir = os.path.join(claude_proj, "-private-var-folders-gt-abc-T-alptuguide-claude-12345")
            real_dir = os.path.join(claude_proj, "-Users-alptug-Desktop-RealProject")
            os.makedirs(orphan_dir, exist_ok=True)
            os.makedirs(real_dir, exist_ok=True)
            orphan_file = os.path.join(orphan_dir, "sess.jsonl")
            real_file = os.path.join(real_dir, "real.jsonl")
            for fp in (orphan_file, real_file):
                with open(fp, "wb") as f:
                    f.write(b"{}" * 500)
                os.utime(fp, (old_ts, old_ts))
            os.utime(orphan_dir, (old_ts, old_ts))
            os.utime(real_dir, (old_ts, old_ts))

            orig_home = cleaner.HOME
            orig_protect = list(cleaner.PROTECT)
            orig_protect_real = list(cleaner._PROTECT_REAL)
            try:
                cleaner.HOME = td
                cleaner.H = lambda p: os.path.join(td, p)
                cleaner.PROTECT = cleaner._build_protect_paths(td)
                cleaner._PROTECT_REAL = [os.path.realpath(x) for x in cleaner.PROTECT]

                with patch.object(cleaner, "alptuguide_active_jobs", return_value={"busy": False, "slots": [], "processes": []}):
                    c = cleaner.Cleaner(dry=False, tier="haftalik")
                    c.yapay_zeka()
                    c.ai_ajanlar()

                # Korunanlar yerinde durmalı
                for fp in protected_files:
                    self.assertTrue(os.path.exists(fp), f"Korunan dosya silindi: {fp}")
                self.assertTrue(os.path.exists(real_file))

                # Geçici Alptuguide artıkları ve yetim Claude oturumu silinmeli
                for fp in temp_files:
                    self.assertFalse(os.path.exists(fp), f"Geçici dosya temizlenmedi: {fp}")
                self.assertFalse(os.path.exists(orphan_dir))

                # Symlink arkasındaki breakdown sıfırdan büyük olmalı
                bd = cleaner.alptuguide_breakdown(td)
                self.assertGreater(bd["toplam_bayt"], 0)
            finally:
                cleaner.HOME = orig_home
                cleaner.H = lambda p: os.path.join(orig_home, p)
                cleaner.PROTECT = orig_protect
                cleaner._PROTECT_REAL = orig_protect_real

    def test_active_alptuguide_slots_skip_temp_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            app_data, _, _ = self._build_fake_home(td)
            old_ts = time.time() - 30 * cleaner.DAY
            matte = os.path.join(app_data, "cache", "matte", "active.png")
            with open(matte, "wb") as f:
                f.write(b"ACTIVE" * 100)
            os.utime(matte, (old_ts, old_ts))

            # Mevcut test sürecinin PID'sini slots.json'a yazarak aktif iş simüle et
            slots_p = os.path.join(app_data, "run", "slots.json")
            with open(slots_p, "w", encoding="utf-8") as f:
                json.dump([{"pid": os.getpid(), "worker": "scene_ai", "op": "gen", "mem_gib": 34.0}], f)

            orig_home = cleaner.HOME
            orig_protect = list(cleaner.PROTECT)
            orig_protect_real = list(cleaner._PROTECT_REAL)
            try:
                cleaner.HOME = td
                cleaner.H = lambda p: os.path.join(td, p)
                cleaner.PROTECT = cleaner._build_protect_paths(td)
                cleaner._PROTECT_REAL = [os.path.realpath(x) for x in cleaner.PROTECT]

                c = cleaner.Cleaner(dry=False, tier="haftalik")
                c.yapay_zeka()
                self.assertTrue(os.path.exists(matte))
            finally:
                cleaner.HOME = orig_home
                cleaner.H = lambda p: os.path.join(orig_home, p)
                cleaner.PROTECT = orig_protect
                cleaner._PROTECT_REAL = orig_protect_real

    def test_apfs_clonefile_deduplicates_identical_files_without_deletion(self):
        with tempfile.TemporaryDirectory() as td:
            d1 = os.path.join(td, "a")
            d2 = os.path.join(td, "b")
            os.makedirs(d1)
            os.makedirs(d2)
            payload = b"ALPTUGUIDE_NODE_BINARY_" * 4096  # ~94 KB (> 64 KB eşiği)
            f1 = os.path.join(d1, "lib.node")
            f2 = os.path.join(d2, "lib.node")
            with open(f1, "wb") as fh:
                fh.write(payload)
            with open(f2, "wb") as fh:
                fh.write(payload)

            state_p = os.path.join(td, "klon.json")
            c = cleaner.Cleaner(dry=False, tier="haftalik")
            c.klonla(roots=[d1, d2], state_path=state_p)

            self.assertTrue(os.path.exists(f1))
            self.assertTrue(os.path.exists(f2))
            with open(f1, "rb") as fh1, open(f2, "rb") as fh2:
                self.assertEqual(fh1.read(), fh2.read())
            self.assertGreater(c.freed.get("Kopya dosyalar APFS klonuyla birleştirildi", 0), 0)


if __name__ == "__main__":
    unittest.main()
