#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mek depolama temizliği — kapsamlı, katmanlı, kendi kendine çalışan.

Katmanlar
  gunluk    yaşa göre önbellek/kayıt/geçici dosya temizliği (kullanıcı alanı)
  haftalik  günlük + paket yöneticileri, geliştirici araçları, sistem alanı (yönetici yardımcısıyla)
  acil      disk dolmak üzereyken: yaş eşikleri düşer, Time Machine yerel anlık görüntüleri inceltilir

Kural: yalnızca YENİDEN OLUŞTURULABİLEN veriler silinir (önbellek, kayıt, geçici, çökme raporu,
indirilebilir güncelleme). Projeler, medya, renk stilleri (.gallery), proje yedekleri, otomatik
kayıtların son 30 günü, yapay zekâ modelleri, Fotoğraflar/Mail/Mesajlar verisi ASLA silinmez.
Kişisel dosyalar (eski kurulum dosyaları, aylardır açılmamış büyük dosyalar) yalnızca raporlanır.

Kullanım:  cleaner.py --tier gunluk|haftalik|acil [--dry-run]   (sonuç JSON olarak stdout'a)
"""
import argparse
import glob
import json
import os
import plistlib
import re
import shutil
import subprocess
import time
import proc


HOME = os.path.expanduser("~")
H = lambda p: os.path.join(HOME, p)  # noqa: E731
DAY = 86400
PRIV = "/usr/local/libexec/mek-priv"


def alptuguide_paths(home=None):
    """Alptuguide'ın sembolik bağ arkasındaki gerçek Data dizini ve Premiere CEP eklenti yolunu çözer."""
    home = home or HOME
    data_link = os.path.join(home, "Library/Application Support/Alptuguide")
    candidates = []
    if os.path.lexists(data_link):
        candidates.append(os.path.realpath(data_link))
    candidates.extend([
        os.path.join(home, "Applications/Alptuguide.app/Contents/Resources/Data"),
        "/Applications/Alptuguide.app/Contents/Resources/Data",
    ])
    data_real = next((c for c in candidates if c and os.path.isdir(c)), None)
    if not data_real:
        data_real = os.path.realpath(data_link) if os.path.lexists(data_link) else data_link
    cep_dir = os.path.join(home, "Library/Application Support/Adobe/CEP/extensions/com.alptug.alptuguide")
    return {"data_link": data_link, "data_real": data_real, "cep_dir": cep_dir}


def _build_protect_paths(home=None):
    home = home or HOME
    hp = lambda p: os.path.join(home, p)  # noqa: E731
    ag = alptuguide_paths(home)
    items = [
        hp("Movies/.gallery"), hp("Movies/Resolve Project Backups"), hp(".jarvis"),
        hp(".cache/huggingface/hub"), hp(".cache/torch"), hp(".cache/alptugdub-vc"), hp(".cache/whisper"),
        hp(".ollama"), hp(".lmstudio"),
        hp("Library/Application Support/Topaz Labs LLC/Topaz Video/models"),
        hp("Library/Application Support/Adobe/Common/PTX"),
        hp("Library/Application Support/Adobe/Common/.mek_ssd_backing"),
        hp("Pictures"), hp("Library/Mail"), hp("Library/Messages"), hp("Library/Mobile Documents"),
        hp("Library/Application Support/MobileSync"), hp("Library/Keychains"),
        hp("Library/Application Support/Blackmagic Design/DaVinci Resolve/Resolve Disk Database"),
    ]
    ag_protected_subpaths = (
        "models", "ext/scene_ai/model", "library", "style", "memory", "brand",
        "catalog", "asset_catalog.json", "caption_pool.json", "references",
        "avatar", "credentials.enc", ".datakey", "panel_token", "roots.json",
        "sfx_cache", "cache/sfx_waveforms.json", "knowledge/user",
    )
    for root in (ag["data_link"], ag["data_real"]):
        if root:
            for sub in ag_protected_subpaths:
                items.append(os.path.join(root, sub))
    if ag["cep_dir"]:
        for sub in ("personal", "vendor/memory_vault", "vendor/subtle", "settings.json",
                    "settings.local.json", "core", "assets", "skills", "docs"):
            items.append(os.path.join(ag["cep_dir"], sub))
    return items


# Asla dokunulmayacak yollar (alt yolları dahil; kanonik ve APFS case-fold uyumlu)
PROTECT = _build_protect_paths()
_PROTECT_REAL = [os.path.realpath(x) for x in PROTECT]
_PROTECT_CF = [x.casefold() for x in PROTECT]
_PROTECT_REAL_CF = [x.casefold() for x in _PROTECT_REAL]
# Sistemin ya da açık indirmelerin ihtiyaç duyduğu önbellekler
SKIP_CACHE = re.compile(r"^(com\.apple\.(nsurlsessiond|bird|akd|CloudKit|cloudd|HomeKit|appstore|"
                        r"SoftwareUpdate|containermanagerd|ap\.adprivacyd|Spotlight)|CloudKit|"
                        r"com\.apple\.icloud|Homebrew/downloads/.*incomplete|"
                        r"DeepFilterNet)")   # DeepFilterNet keeps its model here: a model, not a cache


# Kalıntı taramasında daima korunacak sistem/üretici dizin adları
SYSTEM_WHITELIST = {
    "apple", "system", "preferences", "crashreporter", "dock", "dvd player",
    "icdd", "syncservices", "cloudkit", "addressbook", "fileprovider", "knowledge",
    "quick look", "callhistorydb", "callhistorytransactions", "coreparsec",
    "mobilemediaplayer", "containermanagerd", "diskimages", "cefac", "cef",
    "antigravity", "jarvis", "mek", "steam", "google", "microsoft", "discord",
    "spotify", "obs-studio", "jdownloader 2", "pro sound effects", "farrago 2",
    "alptuguide", "alptug", "claude", "whisper", "huggingface", "torch", "ollama",
    "lmstudio", "native instruments", "gse saves", "elgato", "izotope",
    "borisfx", "adobe", "blackmagic design", "maxon", "red giant", "redgiant",
    "dehancer", "topaz labs llc", "soundq", "ultimate vocal remover", "daisydisk",
    "animoji", "clouddocs", "differentialprivacy", "familycircled",
    "networkserviceproxy", "askpermissiond", "creative cloud", "csxs", "airobin",
    "whatsapp", "net.whatsapp", "homebrew", "keychains", "mobilesync", "tipsnext",
    "diagnostics", "locationaccessstored", "homeenergyd", "appplaceholdersyncd",
    "tipsd", "identityservicesd", "privatecloudcomputed", "contactsd", "stickersd",
    "intelligenceflow", "summary-events", "node", "swift-frontend",
    "displaylink", "nikon", "parallels", "epicgames", "aescripts", "productioncrate",
    "crumplepop", "unomi", "pixel sorter", "omata", "logi", "logitech", "rode",
    "røde", "zoom", "baskl", "bskl", "playwright", "clickup", "fxfactory",
    "python", "pip", "brew", "cask"
}

APPLE_SYSTEM_DIRS = {
    "app store", "automator", "facetime", "music", "motion", "controlcenter",
    "icloud", "askpermission", "categories", "ilifemediabrowser", "logs",
    "addressbook", "callhistorydb", "callhistorytransactions", "clouddocs",
    "differentialprivacy", "diskimages", "dock", "fileprovider", "knowledge",
    "syncservices", "byhost", "no_backup", "databases", "webpush", "quick look",
    "coreparsec", "mobilemediaplayer", "containermanagerd", "identityservicesd",
    "locationaccessstored", "homeenergyd", "appplaceholdersyncd", "tipsd",
    "privatecloudcomputed", "contactsd", "stickersd", "intelligenceflow",
    "summary-events", "icloudmailagent", "storedownloadd", "crashreporter",
    "default.store", "default.store-shm", "default.store-wal"
}


def protected(p):
    if not p:
        return False
    p_cf = p.casefold()
    rp_cf = os.path.realpath(p).casefold()
    for orig_cf, real_cf in zip(_PROTECT_CF, _PROTECT_REAL_CF):
        if p_cf == orig_cf or p_cf.startswith(orig_cf + "/") or rp_cf == real_cf or rp_cf.startswith(real_cf + "/"):
            return True
    return False


_CASE_CACHE = {}


def exact_case(path):
    """APFS büyük/küçük harf duyarsızdır: glob('…/Cache') 'cache' klasörünü de döndürür.
    Yolun her bileşeni diskte birebir aynı yazılıyorsa True (dizin listesi önbellekli)."""
    parts = path.rstrip("/").split("/")
    cur = "/"
    for part in parts[1:]:
        entries = _CASE_CACHE.get(cur)
        if entries is None:
            try:
                entries = set(os.listdir(cur))
            except OSError:
                return False
            _CASE_CACHE[cur] = entries
        if part not in entries:
            return False
        cur = os.path.join(cur, part)
    return True


def _pid_alive(pid):
    try:
        pid = int(pid)
        if pid <= 0:
            return False
        os.kill(pid, 0)
    except (ValueError, TypeError, ProcessLookupError):
        return False
    except PermissionError:
        return True
    try:
        r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=3)
        st = (r.stdout or "").strip()
        return bool(st) and not st.startswith("Z")
    except Exception:
        return True


def alptuguide_active_jobs(data_real=None, running_cmds=None):
    """Alptuguide bellek defterini (slots.json) ve aktif işçi süreçlerini kontrol eder."""
    data_real = data_real or alptuguide_paths()["data_real"]
    slots_path = os.path.join(data_real, "run", "slots.json")
    active_slots = []
    if os.path.isfile(slots_path):
        try:
            with open(slots_path, encoding="utf-8") as sf:
                items = json.loads(sf.read() or "[]")
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and _pid_alive(item.get("pid")):
                        active_slots.append(item)
        except (OSError, ValueError):
            pass

    if running_cmds is None:
        try:
            out = subprocess.run(["ps", "-eo", "pid,command"], capture_output=True, text=True, timeout=4).stdout
            running_cmds = out.splitlines()
        except Exception:
            running_cmds = []

    ag_rx = re.compile(r"(?:studio_server\.js|Alptuguide\.app|com\.alptug\.alptuguide/(?:engine|tools)|brain_server\.py|scene_ai/engine)", re.I)
    active_procs = [line.strip() for line in running_cmds if ag_rx.search(line)]
    return {
        "busy": bool(active_slots or active_procs),
        "slots": active_slots,
        "processes": active_procs[:8],
    }


# Electron/Chromium genel desenlerinden muaf tutulan kendi uygulamaları (kendi kuralları var)
ELECTRON_EXEMPT = ("Alptuguide", "Claude", "Topaz Labs LLC", "Blackmagic Design")
AI_TRASH_LABEL = "Mek-Kalıntılar"


def running_bundles():
    try:
        out = subprocess.run(["lsappinfo", "list"], capture_output=True, text=True).stdout
        return set(re.findall(r'bundleID="([^"]+)"', out)) | {
            n.lower() for n in re.findall(r'^\s*\d+\) "([^"]+)"', out, re.M)}
    except Exception:
        return set()


class Cleaner:
    def __init__(self, dry=False, scale=1.0, tier="gunluk"):
        self.dry, self.scale, self.tier = dry, scale, tier
        self.is_deep = (tier in ("haftalik", "acil"))
        self.freed = {}                        # kategori -> bayt
        self.running = running_bundles()
        self.errors = 0

    def _add(self, cat, n):
        self.freed[cat] = self.freed.get(cat, 0) + n

    def _rm_file(self, p, cat):
        try:
            st = os.lstat(p)
            if not self.dry:
                os.remove(p)
            self._add(cat, st.st_blocks * 512)
        except OSError:
            self.errors += 1

    def _rm_tree(self, p, cat):
        """Bir klasör ağacındaki tüm dosyaları ölçüp siler; ardından klasörü kaldırır."""
        try:
            for dp, dn, fn in os.walk(p, topdown=False):
                if protected(dp):
                    continue
                for f in fn:
                    self._rm_file(os.path.join(dp, f), cat)
                if not self.dry:
                    try:
                        os.rmdir(dp)
                    except OSError:
                        pass
            if not self.dry and os.path.exists(p) and not protected(p):
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            self.errors += 1

    def age(self, cat, path, days, keep=(".metadata_never_index",)):
        """path (glob olabilir) altında days günden eski dosyaları siler, boş klasörleri toplar."""
        limit = time.time() if days <= 0 else (time.time() - max(0.5, days * self.scale) * DAY)
        for root in glob.glob(path, recursive=True):
            if protected(root) or not os.path.isdir(root):
                continue
            for dp, dn, fn in os.walk(root, topdown=False):
                if protected(dp):
                    continue
                for f in fn:
                    if f in keep:
                        continue
                    p = os.path.join(dp, f)
                    try:
                        st = os.lstat(p)
                    except OSError:
                        continue
                    if st.st_mtime < limit:
                        self._rm_file(p, cat)
                if dp != root and not self.dry:
                    try:
                        os.rmdir(dp)  # yalnızca boşsa
                    except OSError:
                        pass

    def trash_age(self, days):
        """Çöp Sepeti'ni, öğenin SEPETE ATILDIĞI zamana göre boşaltır (taşıma ctime'ı günceller).
        Böylece eski tarihli bir dosya sepete atıldığı gün silinmez; her öğe en az `days` gün geri alınabilir."""
        root = H(".Trash")
        limit = time.time() - days * DAY
        try:
            entries = list(os.scandir(root))
        except OSError:
            return  # Tam Disk Erişimi yok
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if max(st.st_ctime, st.st_mtime) >= limit:
                continue
            if e.is_dir(follow_symlinks=False):
                self._rm_tree(e.path, "Çöp Sepeti")
            else:
                self._rm_file(e.path, "Çöp Sepeti")

    def wipe(self, cat, path, unless_running=()):
        """Klasörün içeriğini tamamen boşaltır (klasörün kendisi kalır). Uygulama açıksa atlar."""
        if any(r.lower() in self.running for r in unless_running):
            return
        for root in glob.glob(path):
            if protected(root) or not os.path.isdir(root):
                continue
            for e in os.listdir(root):
                if e == ".metadata_never_index":
                    continue
                p = os.path.join(root, e)
                if os.path.isdir(p) and not os.path.islink(p):
                    self.age(cat, p, 0)
                    if not self.dry:
                        shutil.rmtree(p, ignore_errors=True)
                else:
                    self._rm_file(p, cat)

    def cmd(self, cat, args, measure=None):
        """Bir aracın kendi temizlik komutu; measure verilirse boyuta göre ölçeklenen zaman aşımı ve önce/sonra farkı."""
        if not shutil.which(args[0]) and not os.path.exists(args[0]):
            return
        before = du(measure) if measure else 0
        # Mole v1.76.0: büyük önbelleklerde erken zaman aşımını önlemek için ~30 MB/sn tabanlı ölçekleme (45-300 sn)
        timeout_s = max(45, min(300, int(before / (30 * 1024 * 1024)) + 30)) if before else 120
        if not self.dry:
            try:
                subprocess.run(args, capture_output=True, timeout=timeout_s)
            except (subprocess.SubprocessError, OSError):
                self.errors += 1
        if measure:
            self._add(cat, max(0, before - du(measure)))

    # ------------------------------------------------------------------ kullanıcı alanı
    def kurgu(self):
        A = H("Library/Application Support/Adobe/Common")
        adobe_running = any(
            any(k in x for k in ("premiere", "after effects", "aftereffects", "media encoder", "ame.application", "audition", "photoshop"))
            for x in self.running
        )
        # Aktif ve yakın tarihli projelerin ses dalga formu (Peak Files) ve indeks (Media Cache)
        # önbellekleri 60 gün korunur; Adobe açıkken aktif önbelleklere hiç dokunulmaz, PTX ASLA silinmez!
        if not adobe_running:
            for sub in ("Media Cache Files", "Media Cache", "Peak Files", "Analyzer Cache Files"):
                self.age("Adobe önbellekleri", os.path.join(A, sub), 60)
            for sub in ("Cache", "Team Projects Cache", "Team Projects Local Hub"):
                self.age("Adobe önbellekleri", os.path.join(A, sub), 14)
            self.age("Adobe önbellekleri", H("Documents/Adobe/Premiere Pro/*/Profile-*/Media Cache*"), 60)
            self.age("Adobe önbellekleri", H("Library/Application Support/Adobe/**/Disk Cache"), 30)
            self.age("Adobe önbellekleri", H("Library/Caches/Adobe"), 7)
            self.age("Adobe önbellekleri", H("Library/Caches/com.adobe.*"), 7)
        self.age("Adobe önbellekleri", H("Library/Caches/Adobe Camera Raw"), 14)
        self.age("Adobe önbellekleri", H("Library/Application Support/Adobe/CameraRaw/Cache"), 14)
        self.age("Adobe önbellekleri", H("Library/Application Support/Adobe Substance*/cache"), 14)
        self.age("Adobe önbellekleri", H("Library/Application Support/com.adobe.dunamis/cache"), 3)
        self.age("Adobe önbellekleri", H("Library/Application Support/Adobe/UPI/*/cache"), 7)
        self.age("Adobe kayıtları", H("Library/Logs/Adobe"), 7)
        self.age("Adobe kayıtları", H("Library/Application Support/Adobe/OOBE/Logs"), 7)
        self.age("Adobe kayıtları", H("Library/Application Support/Adobe/**/CrashReports"), 7)
        if not adobe_running:
            self.age("Adobe telemetri/önbellek", H("Library/Application Support/com.adobe.dunamis"), 0 if self.is_deep else 3)
        # Otomatik kayıtlar: yalnızca 30 günden eskiler
        for d in glob.glob(H("Library/Application Support/Adobe/**/Auto*"), recursive=True):
            if os.path.basename(d) in ("AutoRecover", "Autosave", "Auto-Save"):
                self.age("Eski otomatik kayıtlar", d, 30)
        self.age("Eski otomatik kayıtlar", H("Documents/Adobe/Premiere Pro/*/Adobe Premiere Pro Auto-Save"), 30)
        self.age("Lightroom önbelleği", H("Library/Caches/com.adobe.LightroomClassicCC7"), 14)
        R = H("Library/Application Support/Blackmagic Design/DaVinci Resolve")
        davinci_running = any("davinci" in x or "resolve" in x for x in self.running)
        if not davinci_running:
            self.age("DaVinci önbellekleri", H("Movies/CacheClip"), 14 if not self.is_deep else 7)
            self.age("DaVinci önbellekleri", os.path.join(R, ".BGRender"), 3 if not self.is_deep else 1)
        self.age("DaVinci önbellekleri", os.path.join(R, ".BGTranscribe"), 7)
        self.age("DaVinci önbellekleri", os.path.join(R, "Cache"), 7)
        self.age("DaVinci kayıtları", os.path.join(R, "logs"), 7 if not self.is_deep else 2)
        T = H("Documents/Topaz Video Projects/Default")
        topaz_running = any("topaz" in x for x in self.running)
        if not topaz_running:
            self.age("Topaz önbellekleri", os.path.join(T, "previews"), 7)
            self.age("Topaz önbellekleri", os.path.join(T, "thumbnails"), 14)
            self.age("Topaz önbellekleri", os.path.join(T, "cpe"), 7)
        self.age("Topaz kayıtları", H("Library/Application Support/Topaz Labs LLC/Topaz Video/logs"), 7)
        self.age("Capture One önbelleği", H("Library/Caches/com.captureone*"), 14)
        self.age("Maxon/Red Giant önbelleği", H("Library/Caches/net.maxon*"), 14)
        self.age("Maxon/Red Giant önbelleği", H("Library/Application Support/Maxon/*/cache"), 14)

    def _trim_log_tail(self, path, cat, max_bytes=10 * 1024 * 1024, keep_lines=2000):
        """Çok büyüyen log/jsonl dosyasının son keep_lines satırını koruyarak başını budar."""
        if protected(path) or not os.path.isfile(path):
            return
        try:
            st = os.lstat(path)
        except OSError:
            return
        if st.st_size <= max_bytes:
            return
        try:
            with open(path, "rb") as fh:
                lines = fh.readlines()
            tail = b"".join(lines[-keep_lines:])
            saved = max(0, st.st_size - len(tail))
            if saved <= 0:
                return
            if not self.dry:
                tmp = path + ".mek-trim"
                with open(tmp, "wb") as out:
                    out.write(tail)
                os.replace(tmp, path)
            self._add(cat, saved)
        except OSError:
            self.errors += 1

    def yapay_zeka(self):
        """Alptuguide yerel yapay zekâ yığınının YENİDEN OLUŞTURULABİLEN artıkları.
        Modeller (models/, ext/scene_ai/model, ~/.cache/huggingface/hub, ~/.ollama),
        ortamlar (envs/, venv/), öğrenilenler (style/, memory/, personal/), kütüphane (library/)
        ve kullanıcı ayarları ASLA silinmez; aktif iş varken geçici klasörlere dokunulmaz."""
        ag = alptuguide_paths(HOME)
        A = ag["data_real"]
        CEP = ag["cep_dir"]
        cat = "Alptuguide & AI önbellekleri"
        ag_busy = alptuguide_active_jobs(A)["busy"]

        # 1. Yarım kalmış indirmeler (3 günden eski): hem Data/models, hem scene_ai/model hem huggingface
        stale = time.time() - 3 * DAY
        for pat in (
            os.path.join(A, "models", "**", "*.part"),
            os.path.join(A, "models", "**", "*.incomplete"),
            os.path.join(A, "models", "**", ".cache", "huggingface", "download", "*.incomplete"),
            os.path.join(A, "ext", "scene_ai", "model", "**", "*.part"),
            os.path.join(A, "ext", "scene_ai", "model", "**", "*.incomplete"),
            H(".cache/huggingface/hub/**/*.incomplete"),
        ):
            for p in glob.glob(pat, recursive=True):
                try:
                    if os.path.isfile(p) and os.lstat(p).st_mtime < stale:
                        self._rm_file(p, cat)
                except OSError:
                    pass

        # 2. HuggingFace Xet / geçici render video önbellekleri (modeller korunur)
        xet = H(".cache/huggingface/xet")
        limit = time.time() - (0 if self.is_deep else 7 * DAY)
        for dp, dn, fn in os.walk(xet):
            for f in fn:
                p = os.path.join(dp, f)
                try:
                    if os.lstat(p).st_mtime < limit:
                        self._rm_file(p, cat)
                except OSError:
                    pass
        for extra_cache in (H(".cache/hyperframes"), H(".cache/givemotion")):
            self.age(cat, extra_cache, 3 if self.is_deep else 14)

        # 3. Alptuguide Data içindeki yeniden üretilebilir önbellek ve tamamlanmış iş artıkları
        if os.path.isdir(A) and not ag_busy:
            self.age(cat, os.path.join(A, "cache", "matte"), 2 if self.is_deep else 7)
            self.age(cat, os.path.join(A, "cache", "preview"), 1 if self.is_deep else 7)
            self.age(cat, os.path.join(A, "cache", "remotion-bundle"), 3 if self.is_deep else 14)
            self.age(cat, os.path.join(A, "cache", "analysis"), 14 if self.is_deep else 30)
            self.age(cat, os.path.join(A, "previews"), 3 if self.is_deep else 14)
            self.age(cat, os.path.join(A, "captions"), 7 if self.is_deep else 21)
            for sub in ("clean", "generated", "analyze"):
                self.age(cat, os.path.join(A, sub), 2 if self.is_deep else 7)
            self.age(cat, os.path.join(A, "envs", "logs"), 3 if self.is_deep else 14)
            self.age(cat, os.path.join(A, "logs"), 3 if self.is_deep else 14)
            self.age(cat, os.path.join(A, "downloads"), 2 if self.is_deep else 7)
            self.age(cat, os.path.join(A, "knowledge", "web"), 45 if self.is_deep else 90)
            self.age(cat, os.path.join(A, "legacy_extension_files"), 14 if self.is_deep else 30)
            self.age(cat, os.path.join(A, "run", "premiere_ops"), 1 if self.is_deep else 3)
            self.age(cat, os.path.join(A, "ext", "scene_ai", "runs"), 3 if self.is_deep else 14)

            # Bayat kilit ve büyümüş log dosyaları
            lock_p = os.path.join(A, "run", "ext_updates.lock")
            try:
                if os.path.isfile(lock_p) and os.lstat(lock_p).st_mtime < time.time() - DAY:
                    self._rm_file(lock_p, cat)
            except OSError:
                pass
            self._trim_log_tail(os.path.join(A, "run", "slot_waits.jsonl"), cat)
            self._trim_log_tail(os.path.join(A, "run", "studio_server.log"), cat)

            # Tamamlanmış Alptuguide Studio yükleme kopyaları (studio/<job_id>)
            studio_dir = os.path.join(A, "studio")
            if os.path.isdir(studio_dir):
                studio_limit = time.time() - (7 if self.is_deep else 14) * DAY
                try:
                    for entry in os.scandir(studio_dir):
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        file_latest = None
                        for dp, _, fn in os.walk(entry.path):
                            for f in fn:
                                if f == ".DS_Store":
                                    continue
                                try:
                                    mt = os.lstat(os.path.join(dp, f)).st_mtime
                                    file_latest = mt if file_latest is None else max(file_latest, mt)
                                except OSError:
                                    pass
                        latest = file_latest if file_latest is not None else entry.stat(follow_symlinks=False).st_mtime
                        if latest < studio_limit:
                            self._rm_tree(entry.path, cat)
                except OSError:
                    pass

        # 4. Python __pycache__ (kendini yeniden üretir)
        if os.path.isdir(CEP):
            for d in glob.glob(os.path.join(CEP, "**", "__pycache__"), recursive=True):
                self.age(cat, d, 14 if self.is_deep else 30)
        if self.is_deep and os.path.isdir(A):
            for root in ("envs", "venv", "ext"):
                for d in glob.glob(os.path.join(A, root, "**", "__pycache__"), recursive=True):
                    self.age(cat, d, 30)

    def uygulamalar(self):
        # Genel kullanıcı önbellekleri: her uygulama klasörü ayrı; açık uygulamalar ve sistemin ihtiyaç duyduğu
        # klasörler korunur. Derin temizlikte (haftalık/acil) kapalı uygulamaların önbellekleri tamamen silinir (0 gün).
        for d in glob.glob(H("Library/Caches/*")):
            name = os.path.basename(d)
            if SKIP_CACHE.match(name):
                continue
            is_running = name in self.running or name.lower() in self.running
            days = (7 if self.is_deep else 14) if is_running else (0 if self.is_deep else 7)
            self.age("Uygulama önbellekleri", d, days)
        # Sandbox'lı uygulamaların önbellekleri (eski betiklerin kaçırdığı büyük alan)
        for d in glob.glob(H("Library/Containers/*/Data/Library/Caches")):
            bid = d.split("/Containers/")[1].split("/")[0]
            if SKIP_CACHE.match(bid):
                continue
            is_running = bid in self.running or bid.lower() in self.running
            days = (7 if self.is_deep else 14) if is_running else (0 if self.is_deep else 7)
            self.age("Uygulama önbellekleri", d, days)
        for d in glob.glob(H("Library/Group Containers/*/Library/Caches")):
            self.age("Uygulama önbellekleri", d, 7 if self.is_deep else 14)
        # Electron/Chromium tabanlı tüm uygulamalar (Discord, Slack, Spotify, VS Code, Figma, Notion...)
        electron_days = 0 if self.is_deep else 7
        electron_pats = (
            "Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache",
            "GraphiteDawnCache", "DawnWebGPUCache", "GrShaderCache",
            "Service Worker/CacheStorage", "Service Worker/ScriptCache",
            "Crashpad/completed", "Crashpad/pending", "logs", "CachedData",
            "CachedExtensionVSIXs", "ShaderCache", "Shared Dictionary/cache",
            "component_crx_cache", "VideoDecodeStats", "Extensions Update Cache",
        )
        for pat in electron_pats:
            for g in (H(f"Library/Application Support/*/{pat}"), H(f"Library/Application Support/*/*/{pat}")):
                for d in glob.glob(g):
                    app = d.split("/Application Support/", 1)[1].split("/", 1)[0]
                    if app in ELECTRON_EXEMPT or not exact_case(d):
                        continue
                    self.age("Uygulama önbellekleri", d, electron_days)
        # Claude ve Antigravity kapalıyken yalnızca güvenli önbellek alt klasörleri (oturum/ayar/veritabanı korunur)
        for app_name, bid_hint in (("Claude", "com.anthropic.claudefordesktop"), ("Antigravity", "antigravity")):
            if app_name.lower() in self.running or bid_hint in self.running:
                continue
            app_root = H(f"Library/Application Support/{app_name}")
            if os.path.isdir(app_root):
                for sub in ("Cache", "Code Cache", "GPUCache", "DawnGraphiteCache", "GraphiteDawnCache",
                            "DawnWebGPUCache", "Crashpad/completed", "Shared Dictionary/cache",
                            "VideoDecodeStats", "Extensions Update Cache"):
                    self.age("Uygulama önbellekleri", os.path.join(app_root, sub), electron_days)
        # Discord eski app-* sürümlerini temizle (en yenisi kalır)
        if "discord" not in self.running and "com.hnc.discord" not in self.running:
            disc_apps = sorted(
                glob.glob(H("Library/Application Support/discord/app-*")),
                key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0,
                reverse=True,
            )
            for old_app in disc_apps[1:]:
                if os.path.isdir(old_app):
                    self._rm_tree(old_app, "Uygulama önbellekleri")
        self.age("Mesajlaşma önbellekleri", H("Library/Group Containers/*.ru.keepcoder.Telegram/account-*/postbox/media"), 14 if self.is_deep else 30)
        self.age("Mesajlaşma önbellekleri", H("Library/Application Support/Spotify/PersistentCache"), 3 if self.is_deep else 14)
        self.age("Mesajlaşma önbellekleri", H("Library/Application Support/zoom.us/Logs"), 1 if self.is_deep else 3)
        self.age("Mesajlaşma önbellekleri", H("Library/Application Support/Microsoft/Teams/blob_storage"), 3 if self.is_deep else 14)
        # Tarayıcılar (tüm profiller)
        browser_days = 0 if self.is_deep else 7
        self.age("Tarayıcı önbellekleri", H("Library/Caches/com.apple.Safari"), browser_days)
        self.age("Tarayıcı önbellekleri", H("Library/Containers/com.apple.Safari/Data/Library/Caches"), browser_days)
        for b in ("Google/Chrome", "Microsoft Edge", "BraveSoftware/Brave-Browser", "Company/Arc", "Vivaldi", "Opera"):
            self.age("Tarayıcı önbellekleri", H(f"Library/Caches/{b}/*/Cache"), browser_days)
            self.age("Tarayıcı önbellekleri", H(f"Library/Caches/{b}/*/Code Cache"), browser_days)
            self.age("Tarayıcı önbellekleri", H(f"Library/Application Support/{b}/*/Service Worker/CacheStorage"), 3 if self.is_deep else 14)
            self.age("Tarayıcı önbellekleri", H(f"Library/Application Support/{b}/*/GPUCache"), browser_days)
        self.age("Tarayıcı önbellekleri", H("Library/Caches/Firefox/Profiles/*/cache2"), browser_days)
        # Kayıtlar, çökme raporları, geçici dosyalar, uygulama durumları
        self.age("Kayıt ve çökme raporları", H("Library/Logs"), 1 if self.is_deep else 7)
        self.age("Kayıt ve çökme raporları", H("Library/Logs/DiagnosticReports"), 1 if self.is_deep else 7)
        self.age("Eski uygulama durumları", H("Library/Saved Application State"), 7 if self.is_deep else 30)
        for var, days in (("DARWIN_USER_TEMP_DIR", 0 if self.is_deep else 3), ("DARWIN_USER_CACHE_DIR", 0 if self.is_deep else 7)):
            d = subprocess.run(["getconf", var], capture_output=True, text=True).stdout.strip()
            if d:
                self.age("Geçici dosyalar", d.rstrip("/"), days)
        self.age("Mail ekleri önbelleği", H("Library/Containers/com.apple.mail/Data/Library/Mail Downloads"), 14 if self.is_deep else 30)
        self.wipe("Eski iOS güncelleme dosyaları", H("Library/iTunes/*Software Updates"))
        self.trash_age(7)
        # ~/.cache: model önbellekleri korunur, gerisi derin temizlikte 7 gün
        for d in glob.glob(H(".cache/*")):
            self.age("Araç önbellekleri", d, 7 if self.is_deep else 30)
        # Mole v1.76.0: Chromium/Electron code_sign_clone kopyaları, tarayıcı MCP & micromamba önbellekleri
        self.browser_code_sign_clones()
        for pat in (
            "Library/Caches/ms-playwright-mcp*",
            ".cache/ms-playwright-mcp*",
            "Library/Caches/agent-browser-chrome*",
            ".cache/agent-browser-chrome*",
            "Library/Caches/mamba",
            ".cache/mamba",
            ".cache/ruff",
            ".cache/mypy",
            ".cache/pytest",
        ):
            self.age("Araç & MCP önbellekleri", H(pat), 3 if self.is_deep else 14)
        # Hiçbir JetBrains IDE açık değilken yalnızca önbellek (Application Support içindeki LocalHistory korunur)
        jb_running = any(k in x for x in self.running for k in (
            "jetbrains", "intellij", "pycharm", "webstorm", "clion", "goland", "rider", "datagrip", "phpstorm", "rubymine"
        ))
        if not jb_running:
            self.age("Geliştirici IDE önbellekleri", H("Library/Caches/JetBrains/*"), 7 if self.is_deep else 21)
        if not self.dry:
            subprocess.run(["qlmanage", "-r", "cache"], capture_output=True)
            if self.is_deep:
                subprocess.run(["dscacheutil", "-flushcache"], capture_output=True)
                subprocess.run(["killall", "-HUP", "mDNSResponder"], capture_output=True)

    def browser_code_sign_clones(self):
        """Mole v1.76.0: Çalışmayan Chromium tarayıcıların DARWIN_USER_CACHE_DIR içinde bıraktığı
        eski *.code_sign_clone kopyalarını (genellikle 1-2 GB) güvenle temizler."""
        cache_dir = subprocess.run(["getconf", "DARWIN_USER_CACHE_DIR"], capture_output=True, text=True).stdout.strip()
        if not cache_dir or not os.path.isdir(cache_dir):
            return
        clone_map = (
            ("com.google.Chrome", ("google chrome", "com.google.chrome")),
            ("org.chromium.Chromium", ("chromium", "org.chromium.chromium")),
            ("net.imput.helium", ("helium", "net.imput.helium")),
            ("com.brave.Browser", ("brave", "com.brave.browser")),
            ("com.microsoft.edgemac", ("microsoft edge", "com.microsoft.edgemac")),
        )
        cat = "Tarayıcı kod-imza kopyaları"
        for entry in glob.glob(os.path.join(cache_dir.rstrip("/"), "*.code_sign_clone")):
            name = os.path.basename(entry)
            if any(name.startswith(prefix) and any(tok in r for tok in tokens for r in self.running)
                   for prefix, tokens in clone_map):
                continue
            for clone_item in glob.glob(os.path.join(entry, "code_sign_clone.*")):
                if os.path.isdir(clone_item) and not os.path.islink(clone_item):
                    self._rm_tree(clone_item, cat)

    def _installed_apps(self):
        names = set()
        bids = set()
        app_patterns = (
            "/Applications/*.app", "/Applications/*/*.app",
            "/System/Applications/*.app", "/System/Applications/*/*.app",
            H("Applications/*.app"), H("Applications/*/*.app")
        )
        for pattern in app_patterns:
            for app_path in glob.glob(pattern):
                base = os.path.basename(app_path)[:-4].casefold()
                names.add(base)
                p = os.path.join(app_path, "Contents", "Info.plist")
                if os.path.exists(p):
                    try:
                        with open(p, "rb") as f:
                            pl = plistlib.load(f)
                            bid = pl.get("CFBundleIdentifier")
                            if bid and isinstance(bid, str):
                                bids.add(bid.casefold())
                            for k in ("CFBundleName", "CFBundleDisplayName"):
                                v = pl.get(k)
                                if v and isinstance(v, str):
                                    names.add(v.casefold())
                    except Exception:
                        pass
                for ext in glob.glob(os.path.join(app_path, "Contents", "PlugIns", "*.appex")):
                    ext_p = os.path.join(ext, "Contents", "Info.plist")
                    if os.path.exists(ext_p):
                        try:
                            with open(ext_p, "rb") as f:
                                pl = plistlib.load(f)
                                bid = pl.get("CFBundleIdentifier")
                                if bid and isinstance(bid, str):
                                    bids.add(bid.casefold())
                        except Exception:
                            pass
        for pdir in ("/Library/Audio/Plug-Ins/VST3", "/Library/Audio/Plug-Ins/Components",
                     "/Library/Audio/Plug-Ins/VST", "/Library/OFX/Plugins",
                     "/Library/Plug-ins/FxPlug", "/Library/Application Support/Adobe/Common/Plug-ins"):
            if os.path.exists(pdir):
                for dp, _, fn in os.walk(pdir):
                    for item in fn:
                        base = re.sub(r"\.(vst3|component|vst|ofx\.bundle|bundle|fxplug|plugin)$", "", item, flags=re.I).casefold()
                        names.add(base)
        return names, bids

    def kalintilar(self):
        """Kaldırılmış uygulamaların sistemde bıraktığı artık klasör ve dosyaları temizler."""
        installed_names, installed_bids = self._installed_apps()

        system_vendors = set()
        for sroot in ("/Library/Application Support", "/System/Library/Application Support"):
            if os.path.isdir(sroot):
                try:
                    for e in os.scandir(sroot):
                        if e.is_dir() and not e.name.startswith("."):
                            system_vendors.add(e.name.casefold())
                            system_vendors.add(e.name.casefold().replace(" ", ""))
                except OSError:
                    pass

        def is_kept(name):
            low = name.casefold()
            clean = re.sub(r"\.(savedstate|plist|binarycookies)$", "", low)
            if clean in APPLE_SYSTEM_DIRS or low in APPLE_SYSTEM_DIRS:
                return True
            if any(k in clean for k in ("alptug", "apple", "google", "adobe", "blackmagic", "microsoft")):
                return True
            for w in SYSTEM_WHITELIST:
                w_clean = w.replace(" ", "")
                if w in clean or w_clean in clean or clean.startswith(w) or clean.startswith("com." + w_clean):
                    return True
            if clean in system_vendors or clean.replace(" ", "") in system_vendors:
                return True
            if clean.startswith("com.apple.") or clean.startswith("group.com.apple."):
                return True
            if clean in installed_names or clean in installed_bids or low in installed_names or low in installed_bids:
                return True
            if any(clean == bid or clean.startswith(bid + ".") for bid in installed_bids):
                return True
            return False

        targets = [
            H("Library/Application Support"),
            H("Library/Containers"),
            H("Library/Saved Application State"),
            H("Library/HTTPStorages"),
            H("Library/WebKit"),
        ]
        cat = "Kaldırılan uygulama kalıntıları"
        for root in targets:
            if not os.path.isdir(root):
                continue
            try:
                entries = list(os.scandir(root))
            except OSError:
                continue
            for entry in entries:
                name = entry.name
                if name.startswith(".") or re.match(r"^[0-9A-Fa-f-]{36}$", name):
                    continue
                if is_kept(name):
                    continue
                p = entry.path
                if protected(p):
                    continue
                self._to_trash(p, cat)

    def _to_trash(self, p, cat):
        """Geri alınabilir taşıma: ~/.Trash/Mek-Kalıntılar-<tarih>/<kaynak klasör>/<ad>."""
        size = du(p) if os.path.isdir(p) else (os.lstat(p).st_blocks * 512 if os.path.lexists(p) else 0)
        dest_root = H(f".Trash/{AI_TRASH_LABEL}-{time.strftime('%Y-%m-%d')}/{os.path.basename(os.path.dirname(p))}")
        if not self.dry:
            try:
                os.makedirs(dest_root, exist_ok=True)
                dest = os.path.join(dest_root, os.path.basename(p))
                if os.path.lexists(dest):
                    dest += f".{int(time.time())}"
                try:
                    shutil.move(p, dest)
                except PermissionError:
                    import app_watch
                    if not app_watch.trash(p):
                        raise
                    dest = "Çöp Sepeti (Finder)"
                with open(H(".jarvis/state/kalinti_tasinan.log"), "a") as f:
                    f.write(f"{time.strftime('%F %T')}\t{p}\t{dest}\n")
            except OSError:
                self.errors += 1
                return
        self._add(cat + " (Çöp Sepeti'nde)", size)

    def ai_ajanlar(self):
        """AI ajan uygulamalarının (Claude Code, Antigravity/agy, Codex, Gemini, npx) yeniden oluşturulabilen artıkları.
        Konuşma geçmişi, oturumlar, beyin/hafıza, ayarlar ve modeller ASLA silinmez."""
        cat = "AI ajan artıkları"
        old = time.time() - 2 * DAY
        # Kendini güncelleyen CLI'ların bıraktığı eski ikili kopyalar (agy.*.old vb.), çalışan sürüm kalır
        for p in glob.glob(H(".local/bin/*.old")) + glob.glob(H(".local/bin/*.bak")):
            try:
                st = os.lstat(p)
                if os.path.isfile(p) and st.st_mtime < old and os.path.exists(p.rsplit(".", 2)[0] if p.endswith(".old") else p[:-4]):
                    self._rm_file(p, cat)
            except OSError:
                pass
        # Claude Code yerel sürümleri: kullanılan + en yeni bir sürüm kalır
        vdir = H(".local/share/claude/versions")
        if os.path.isdir(vdir):
            try:
                current = os.path.realpath(H(".local/bin/claude"))
                vers = sorted((os.path.join(vdir, v) for v in os.listdir(vdir)), key=os.path.getmtime, reverse=True)
                keep = {current, *vers[:2]}
                for v in vers:
                    if v not in keep and os.path.getmtime(v) < old:
                        (self._rm_tree if os.path.isdir(v) else self._rm_file)(v, cat)
            except OSError:
                pass
        # Kayıtlar ve indirme/derleme önbellekleri
        for path, days in ((".gemini/antigravity-cli/log", 14), (".gemini/antigravity-cli/cache", 7),
                           (".gemini/antigravity/log", 14), (".gemini/tmp", 7),
                           (".codex/log", 14), (".codex/.tmp", 3), (".claude/debug", 14),
                           (".claude/shell-snapshots", 7), (".claude/statsig", 30),
                           (".npm/_npx", 30), (".npm/_logs", 7), (".cache/node-gyp", 60),
                           ("Library/Caches/claude-cli-nodejs", 14), ("Library/Logs/Claude", 14)):
            self.age(cat, H(path), max(1, days // 2) if self.is_deep else days)
        # Alptuguide alt süreçlerinin ~/.claude/projects/ içinde bıraktığı yetim geçici oturum klasörleri
        # (-private-var-folders-...-T-alptuguide-claude-*): gerçek kullanıcı projelerine ASLA dokunulmaz.
        claude_proj_dir = H(".claude/projects")
        ag_busy = alptuguide_active_jobs()["busy"]
        if os.path.isdir(claude_proj_dir) and not ag_busy:
            orphan_cutoff = time.time() - (1 if self.is_deep else 3) * DAY
            try:
                for entry in os.scandir(claude_proj_dir):
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    nm = entry.name
                    if not (
                        (nm.startswith("-private-var-folders-") and "alptuguide-claude-" in nm)
                        or (nm.startswith("-private-tmp") and "alptuguide" in nm)
                    ):
                        continue
                    try:
                        if entry.stat(follow_symlinks=False).st_mtime < orphan_cutoff:
                            self._rm_tree(entry.path, "AI ajan artıkları (Alptuguide geçici oturumlar)")
                    except OSError:
                        pass
            except OSError:
                pass
        # Alptuguide Python ortamlarındaki derlenmiş bayt kodu (kendini yeniden üretir) — yalnızca derin katmanda
        if self.is_deep:
            A = alptuguide_paths(HOME)["data_real"]
            for root in ("envs", "venv", "ext"):
                for d in glob.glob(os.path.join(A, root, "**", "__pycache__"), recursive=True):
                    self.age(cat, d, 45)

    def klonla(self, roots=None, state_path=None):
        """Kopya dosyaları APFS klonuna çevirir: içerik birebir aynıysa diskte tek kopya kalır,
        dosyalar yerinde ve aynı içerikle durur (hiçbir şey silinmez). Yalnızca derin katman."""
        ag = alptuguide_paths(HOME)
        raw_roots = roots or [
            ag["data_real"], ag["cep_dir"], H("Library/Application Support/Claude"),
            H(".cache"), H(".local/share"), H(".local/bin"), H(".gemini"),
            H(".npm"), H(".bun"), H(".ollama"),
        ]
        # Gerçek yollara indirge ve ebeveyn-alt klasör tekrarlarını önle
        norm_roots = []
        for r in sorted({os.path.realpath(x) for x in raw_roots if x and os.path.exists(x)}, key=len):
            if not any(r == prev or r.startswith(prev + "/") for prev in norm_roots):
                norm_roots.append(r)

        state_p = state_path or H(".jarvis/state/klon_durum.json")
        try:
            with open(state_p, encoding="utf-8") as sf:
                done = json.load(sf)
        except (OSError, ValueError):
            done = {}
        import ctypes, hashlib, collections
        libc = ctypes.CDLL("/usr/lib/libSystem.dylib", use_errno=True)
        skip_ext = (".db", ".sqlite", ".sqlite3", ".wal", ".shm", ".lock", ".enc", ".sock", ".pid")
        by = collections.defaultdict(list)
        for r in norm_roots:
            for dp, dn, fn in os.walk(r):
                dn[:] = [d for d in dn if d not in (".git", "__pycache__")]
                for f in fn:
                    if f.lower().endswith(skip_ext):
                        continue
                    p = os.path.join(dp, f)
                    try:
                        st = os.lstat(p)
                    except OSError:
                        continue
                    if not os.path.isfile(p) or os.path.islink(p) or st.st_size < 64 * 1024 or st.st_nlink > 1:
                        continue
                    by[(st.st_dev, st.st_size)].append((p, st))

        def quick_sig(p, size):
            m = hashlib.blake2b(digest_size=12)
            with open(p, "rb") as fh:
                m.update(fh.read(4096))
                if size > 8192:
                    fh.seek(size - 4096)
                    m.update(fh.read(4096))
            return m.hexdigest()

        def digest(p):
            m = hashlib.blake2b(digest_size=20)
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 22), b""):
                    m.update(chunk)
            return m.hexdigest()

        cat = "Kopya dosyalar APFS klonuyla birleştirildi"
        new_done = {}
        for (dev, size), items in by.items():
            if len(items) < 2:
                continue
            pre_groups = collections.defaultdict(list)
            for p, st in items:
                sig = f"{size}:{st.st_mtime_ns}"
                prev = done.get(p)
                if prev and prev[0] == sig:
                    pre_groups[("full", prev[1])].append((p, st, sig, prev))
                else:
                    try:
                        pre_groups[("q", quick_sig(p, size))].append((p, st, sig, prev))
                    except OSError:
                        continue

            groups = collections.defaultdict(list)
            for gk, gitems in pre_groups.items():
                if len(gitems) < 2 and gk[0] == "q":
                    continue
                for p, st, sig, prev in gitems:
                    try:
                        h = prev[1] if prev and prev[0] == sig else digest(p)
                    except OSError:
                        continue
                    # [imza, özet, klon_kaynağı_özeti] — üçüncü alan: bu dosya bu özetle zaten klonlandı
                    new_done[p] = [sig, h, prev[2] if prev and prev[0] == sig and len(prev) > 2 else None]
                    groups[h].append((p, st))
            for h, ps in groups.items():
                if len(ps) < 2:
                    continue
                src = ps[0][0]
                for p, st in ps[1:]:
                    if new_done[p][2] == h:
                        continue          # önceki koşuda klonlandı
                    if self.dry:
                        self._add(cat, size)
                        continue
                    tmp = p + ".mek-klon"
                    try:
                        if libc.clonefile(src.encode(), tmp.encode(), 0) != 0:
                            continue
                        if digest(tmp) != h:
                            os.remove(tmp)
                            continue
                        os.chmod(tmp, st.st_mode & 0o7777)
                        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
                        os.replace(tmp, p)
                        nst = os.lstat(p)
                        new_done[p] = [f"{size}:{nst.st_mtime_ns}", h, h]
                        self._add(cat, size)
                    except OSError:
                        self.errors += 1
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
        if not self.dry:
            os.makedirs(os.path.dirname(state_p), exist_ok=True)
            with open(state_p + ".tmp", "w") as f:
                json.dump(new_done, f)
            os.replace(state_p + ".tmp", state_p)

    def gelistirici(self):
        derived_days = 0 if self.is_deep else 7
        self.age("Geliştirici önbellekleri", H("Library/Developer/Xcode/DerivedData"), derived_days)
        self.wipe("Geliştirici önbellekleri", H("Library/Developer/CoreSimulator/Caches"))
        self.age("Geliştirici önbellekleri", H("Library/Developer/Xcode/*DeviceSupport"), 90)
        self.age("Geliştirici önbellekleri", H("Library/Developer/Xcode/DocumentationCache"), 30)
        # Mole v1.76.0: Xcode ilk kurulumu bitmemişse xcrun simctl çalıştırma (admin istemini önler)
        if not self.dry and shutil.which("xcodebuild"):
            chk = subprocess.run(["/usr/bin/xcodebuild", "-checkFirstLaunchStatus"], capture_output=True, timeout=15)
            if chk.returncode == 0:
                subprocess.run(["xcrun", "simctl", "delete", "unavailable"], capture_output=True, timeout=30)
        # Instruments kaydedilmemiş eski izleri (yalnızca Instruments kapalıyken ve 1+ günlük)
        if "instruments" not in self.running and "com.apple.dt.instruments" not in self.running:
            tmp_dir = subprocess.run(["getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True).stdout.strip()
            if tmp_dir and os.path.isdir(tmp_dir):
                for ktr in glob.glob(os.path.join(tmp_dir.rstrip("/"), "instruments*.ktrace")):
                    try:
                        if os.path.isfile(ktr) and not os.path.islink(ktr) and os.lstat(ktr).st_mtime < time.time() - DAY:
                            self._rm_file(ktr, "Geliştirici önbellekleri")
                    except OSError:
                        pass
        brew_prune = "--prune=all" if self.is_deep else "--prune=7"
        self.cmd("Paket yöneticisi önbellekleri", ["brew", "cleanup", "-s", brew_prune],
                 measure=subprocess.run(["brew", "--cache"], capture_output=True, text=True).stdout.strip()
                 if shutil.which("brew") else None)
        self.cmd("Paket yöneticisi önbellekleri", ["npm", "cache", "clean", "--force"], measure=H(".npm/_cacache"))
        self.cmd("Paket yöneticisi önbellekleri", ["pip3", "cache", "purge"], measure=H("Library/Caches/pip"))
        self.cmd("Paket yöneticisi önbellekleri", ["uv", "cache", "prune"], measure=H(".cache/uv"))
        self.cmd("Paket yöneticisi önbellekleri", ["yarn", "cache", "clean"], measure=H("Library/Caches/Yarn"))
        self.cmd("Paket yöneticisi önbellekleri", ["pnpm", "store", "prune"], measure=H("Library/pnpm/store"))
        # Coursier JDK / sbt bağımlılıkları korunur; aktif rust/cargo çalışmıyorken yalnızca indirme önbelleği
        rust_running = any(k in x for x in self.running for k in ("cargo", "rustc", "rustup"))
        dev_ages = [
            (".gradle/caches", 30), ("Library/Caches/go-build", 30),
            ("Library/Caches/CocoaPods", 30), ("Library/Caches/org.swift.swiftpm", 30),
            ("Library/Caches/ms-playwright", 60), ("Library/Caches/Cypress", 60),
            (".android/cache", 30), (".bun/install/cache", 7 if self.is_deep else 30),
        ]
        if not rust_running:
            dev_ages.append((".cargo/registry/cache", 30))
        for p, d in dev_ages:
            self.age("Paket yöneticisi önbellekleri", H(p), d)
        if proc.have("docker") and proc.ok(["docker", "info"], timeout=15):
            self.cmd("Docker", ["docker", "builder", "prune", "-f", "--filter", "until=720h"])
            self.cmd("Docker", ["docker", "image", "prune", "-f", "--filter", "until=720h"])

    # ------------------------------------------------------------------ sistem alanı (yönetici)
    def sistem(self, emergency=False):
        if not os.path.exists(PRIV):
            return
        before = free_bytes()
        args = ["sudo", "-n", PRIV, "clean-system"] + (["--snapshots"] if emergency else [])
        if not self.dry:
            subprocess.run(args, capture_output=True, timeout=1800)
            self._add("Sistem önbellekleri ve kayıtları", max(0, free_bytes() - before))

    # ------------------------------------------------------------------ yalnızca rapor
    def rapor(self):
        """Silinmez; size söylenir: eski kurulum dosyaları ve uzun süredir açılmamış büyük dosyalar."""
        out = {}
        inst = [p for p in glob.glob(H("Downloads/**/*"), recursive=True)
                if p.lower().endswith((".dmg", ".pkg", ".iso", ".xip", ".ipsw"))
                and time.time() - os.path.getmtime(p) > 30 * DAY]
        out["eski_kurulum_dosyalari"] = {"adet": len(inst), "bayt": sum(os.path.getsize(p) for p in inst)}
        big, total = [], 0
        for root in (H("Downloads"), H("Desktop"), H("Movies")):
            for dp, dn, fn in os.walk(root):
                dn[:] = [d for d in dn if not d.startswith(".") and not protected(os.path.join(dp, d))]
                for f in fn:
                    p = os.path.join(dp, f)
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    if st.st_size > 2 * 1024 ** 3 and time.time() - max(st.st_atime, st.st_mtime) > 180 * DAY:
                        big.append(p)
                        total += st.st_size
        out["acilmamis_buyuk_dosyalar"] = {"adet": len(big), "bayt": total, "ornek": big[:5]}
        return out


def alptuguide_breakdown(home=None):
    """Alptuguide yığınının gerçek (symlink çözümlü) disk kullanımını alt kategorilere göre ölçer."""
    ag = alptuguide_paths(home)
    A = ag["data_real"]
    CEP = ag["cep_dir"]
    bolumler = {
        "sahne_ai_model": du(os.path.join(A, "ext", "scene_ai", "model")),
        "modeller": du(os.path.join(A, "models")),
        "kutuphane": du(os.path.join(A, "library")),
        "ortamlar": du(os.path.join(A, "envs")) + du(os.path.join(A, "venv")),
        "eklentiler_diger": max(0, du(os.path.join(A, "ext")) - du(os.path.join(A, "ext", "scene_ai", "model"))),
        "stil_hafiza": du(os.path.join(A, "style")) + du(os.path.join(A, "memory")) + du(os.path.join(A, "knowledge")),
        "onbellek_gecici": (du(os.path.join(A, "cache")) + du(os.path.join(A, "previews"))
                            + du(os.path.join(A, "captions")) + du(os.path.join(A, "studio"))
                            + du(os.path.join(A, "downloads")) + du(os.path.join(A, "run"))
                            + du(os.path.join(A, "logs"))),
        "cep_motor": du(CEP),
        "claude_gecici_oturum": sum(
            du(p) for p in glob.glob(os.path.join(home or HOME, ".claude/projects/*alptuguide*"))
        ),
    }
    toplam = du(A) + bolumler["cep_motor"] + bolumler["claude_gecici_oturum"]
    return {
        "data_real": A,
        "cep_dir": CEP,
        "toplam_bayt": toplam,
        "bolumler": bolumler,
        "aktif_isler": alptuguide_active_jobs(A),
    }


AI_REPORT_DIRS = [
    ("Alptuguide modelleri", "Library/Application Support/Alptuguide/models"),
    ("Alptuguide sahne AI modeli", "Library/Application Support/Alptuguide/ext/scene_ai/model"),
    ("Alptuguide kütüphane (paketler/SFX)", "Library/Application Support/Alptuguide/library"),
    ("Alptuguide Python ortamları", "Library/Application Support/Alptuguide/envs"),
    ("Alptuguide eklentiler (ext, sahne modeli dahil)", "Library/Application Support/Alptuguide/ext"),
    ("Alptuguide CEP kurgu motoru", "Library/Application Support/Adobe/CEP/extensions/com.alptug.alptuguide"),
    ("Claude uygulaması", "Library/Application Support/Claude"),
    ("Claude Code (~/.claude)", ".claude"),
    ("Claude Code sürümleri", ".local/share/claude"),
    ("Antigravity / Gemini", ".gemini"),
    ("CLI ikilileri (~/.local/bin)", ".local/bin"),
    ("Codex", ".codex"),
    ("Ollama modelleri", ".ollama"),
    ("Araç önbellekleri (~/.cache)", ".cache"),
    ("npm", ".npm"),
    ("Mek", ".jarvis"),
]


def ai_report():
    rows = [(ad, du(H(p))) for ad, p in AI_REPORT_DIRS]
    rows = [(a, b) for a, b in rows if b > 0]
    c = Cleaner(dry=True, tier="haftalik")
    c.kurgu()
    c.yapay_zeka()
    c.ai_ajanlar()
    c.uygulamalar()
    c.klonla()
    ag_info = alptuguide_breakdown(HOME)
    creative = {
        "Adobe": du(H("Library/Application Support/Adobe")),
        "Adobe Dunamis": du(H("Library/Application Support/com.adobe.dunamis")),
        "BorisFX": du(H("Library/Application Support/BorisFX")),
        "DaVinci Resolve": du(H("Library/Application Support/Blackmagic Design")) + du(H("Movies/CacheClip")),
        "Topaz Labs": du(H("Library/Application Support/Topaz Labs LLC")),
    }
    sys_caches = {
        "Kullanıcı önbellekleri": du(H("Library/Caches")),
        "Çöp Sepeti": du(H(".Trash")),
        "Discord": du(H("Library/Application Support/discord")),
        "Antigravity": du(H("Library/Application Support/Antigravity")),
    }
    try:
        import disk_health
        nvme = disk_health.nvme_wear_stats()
    except Exception:
        nvme = None
    return {
        "bos_gb": round(free_bytes() / 1e9, 1),
        "klasorler": sorted(rows, key=lambda r: -r[1]),
        "kazanilabilir": c.freed,
        "alptuguide": ag_info,
        "yaratici_uygulamalar": creative,
        "sistem_onbellekleri": sys_caches,
        "nvme": nvme,
    }


def storage_report():
    return ai_report()


def du(path):
    if not path or not os.path.lexists(path):
        return 0
    target = os.path.realpath(path) if os.path.islink(path) else path
    if not os.path.exists(target):
        return 0
    r = proc.run(["du", "-sk", target], capture_output=True, text=True, timeout=60)
    try:
        return int(r.stdout.split()[0]) * 1024
    except (ValueError, IndexError):
        return 0


def free_bytes():
    st = os.statvfs("/System/Volumes/Data")
    return st.f_bavail * st.f_frsize


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tier", default="gunluk", choices=["gunluk", "haftalik", "acil"])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--ai-rapor", action="store_true", help="AI ajan depolama raporu (silmez)")
    a = ap.parse_args()
    if a.ai_rapor:
        print(json.dumps(ai_report(), ensure_ascii=False))
        return
    start_free = free_bytes()
    c = Cleaner(dry=a.dry_run, scale=0.35 if a.tier == "acil" else 1.0, tier=a.tier)
    c.kurgu()
    c.yapay_zeka()
    c.ai_ajanlar()
    c.uygulamalar()
    if a.tier in ("haftalik", "acil"):
        c.klonla()
        c.gelistirici()
        c.kalintilar()
        try:
            import mole_tools
            pl_res = mole_tools.lint_broken_preferences(dry_run=a.dry_run)
            if pl_res.get("freed_bytes"):
                c._add("Bozuk tercih (.plist) dosyaları (Çöp Sepeti'nde)", pl_res["freed_bytes"])
        except Exception:
            pass
        c.sistem(emergency=(a.tier == "acil"))
    result = {"tier": a.tier, "dry": a.dry_run, "kategoriler": c.freed,
              "toplam": sum(c.freed.values()),
              "gercek_bosalan": max(0, free_bytes() - start_free) if not a.dry_run else None,
              "rapor": c.rapor() if a.tier != "gunluk" else None}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
