# -*- coding: utf-8 -*-
"""Uygulama izleyicisi: kurulan, güncellenen ve silinen uygulamaları kendiliğinden algılar.

  Yeni / güncellenen uygulama:
    - Info.plist kategorisi, paket kimliği ve içeriğiyle ne olduğunu anlar (kurgu, oyun, yapay zekâ,
      geliştirici, genel); kategori yoksa cihaz içi Apple modeline sorar.
    - kurgu/oyun/yapay zekâ profilindekiler performans profiline (P-çekirdek, Tier-0, bakım ertelemesi)
      otomatik girer: context.py `state/app_profiles.json` dosyasını okur.
    - Evrensel (arm64 + x86_64) ise boşta, güvenlik kapılarından geçerse Intel dilimini atar (lipo).
  Silinen uygulama:
    - 10 dk bekleme (taşıma / yeniden kurulum olabilir), sonra yalnızca o uygulamaya ait
      tercih, önbellek, kapsayıcı, kayıt ve başlangıç ajanlarını Çöp Sepeti'ne (geri alınabilir) taşır.
Hiçbir adım soru sormaz; sonuç yalnızca bildirilir.
"""
import glob
import json
import logging
import os
import plistlib
import re
import shutil
import subprocess
import time

import config

log = logging.getLogger("mek.apps")

HOME = os.path.expanduser("~")
H = lambda p: os.path.join(HOME, p)  # noqa: E731
INVENTORY = os.path.join(config.STATE_DIR, "app_inventory.json")
PROFILES = os.path.join(config.STATE_DIR, "app_profiles.json")
APP_GLOBS = ("/Applications/*.app", "/Applications/*/*.app", H("Applications/*.app"), H("Applications/*/*.app"))

REMOVAL_GRACE_S = 600
PERF_PROFILES = ("kurgu", "oyun", "yapay_zeka")

CATEGORY_MAP = {
    "public.app-category.video": "kurgu",
    "public.app-category.photography": "kurgu",
    "public.app-category.graphics-design": "kurgu",
    "public.app-category.music": "kurgu",
    "public.app-category.games": "oyun",
    "public.app-category.developer-tools": "gelistirici",
}
NAME_HINTS = (
    (re.compile(r"crossover|whisky|wine|steam|heroic|epic games|battle\.net|gog galaxy|minecraft|"
                r"porting ?kit|game|oyun|parallels", re.I), "oyun"),
    (re.compile(r"premiere|after effects|media encoder|resolve|final cut|motion|compressor|topaz|"
                r"cinema 4d|blender|houdini|nuke|fusion|capture one|lightroom|photoshop|illustrator|"
                r"audition|logic|ableton|pro tools|handbrake|ffmpeg|alptuguide", re.I), "kurgu"),
    (re.compile(r"ollama|lm ?studio|llama|comfy|diffusion|draw ?things|jan\b|msty|gpt4all", re.I), "yapay_zeka"),
    (re.compile(r"xcode|visual studio|code|cursor|antigravity|jetbrains|pycharm|webstorm|docker|terminal|iterm", re.I),
     "gelistirici"),
)
LLM_LABELS = {"kurgu", "oyun", "yapay_zeka", "gelistirici", "genel"}

# Otomatik lipo inceltme kapıları: imzası yenilenince bozulabilecek uygulamalar inceltilmez.
SLIM_RISKY_ENTITLEMENTS = re.compile(
    r"keychain-access-groups|application-groups|com\.apple\.developer\.|icloud|networking\.networkextension|"
    r"system-extension|endpoint-security|driverkit", re.I)
SELF_UPDATER_MARKERS = ("Frameworks/Sparkle.framework", "Frameworks/Squirrel.framework",
                        "Library/LaunchServices", "Library/SystemExtensions", "Contents/Library/LoginItems")


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _save(path, data):
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except OSError as e:
        log.warning("%s yazılamadı: %s", path, e)


def trash(path, bucket="Mek-Kalıntılar"):
    """Geri alınabilir silme. Tam Disk Erişimi yoksa Finder üzerinden Çöp Sepeti'ne taşır."""
    if not os.path.lexists(path):
        return None
    dest_root = H(f".Trash/{bucket}-{time.strftime('%Y-%m-%d')}/{os.path.basename(os.path.dirname(path))}")
    try:
        os.makedirs(dest_root, exist_ok=True)
        dest = os.path.join(dest_root, os.path.basename(path))
        if os.path.lexists(dest):
            dest += f".{int(time.time())}"
        shutil.move(path, dest)
        return dest
    except PermissionError:
        r = subprocess.run(["/usr/bin/osascript", "-e",
                            f'tell application "Finder" to delete (POSIX file {json.dumps(path)})'],
                           capture_output=True, text=True, timeout=60)
        return "Çöp Sepeti (Finder)" if r.returncode == 0 else None
    except OSError as e:
        log.warning("Çöp Sepeti'ne taşınamadı %s: %s", path, e)
        return None


def _bundle_size(path):
    total = 0
    for dp, _, fn in os.walk(path):
        for f in fn:
            try:
                total += os.lstat(os.path.join(dp, f)).st_blocks * 512
            except OSError:
                pass
    return total


def read_app(path):
    try:
        with open(os.path.join(path, "Contents", "Info.plist"), "rb") as fh:
            pl = plistlib.load(fh)
    except Exception:
        return None
    bid = str(pl.get("CFBundleIdentifier") or "")
    if not bid:
        return None
    return {
        "path": path,
        "bid": bid,
        "name": str(pl.get("CFBundleDisplayName") or pl.get("CFBundleName") or os.path.basename(path)[:-4]),
        "version": str(pl.get("CFBundleShortVersionString") or pl.get("CFBundleVersion") or ""),
        "category": str(pl.get("LSApplicationCategoryType") or ""),
        "exe": str(pl.get("CFBundleExecutable") or ""),
        "mas": os.path.exists(os.path.join(path, "Contents", "_MASReceipt")),
        "mtime": os.stat(path).st_mtime,
    }


def _ask_model(info):
    try:
        import foundation_llm
        out = foundation_llm.generate_text(
            f"Uygulama adı: {info['name']}\nPaket kimliği: {info['bid']}",
            instructions=("Bir macOS uygulamasını sınıflandır. Yalnızca şu etiketlerden birini yaz: "
                          "kurgu (video/foto/ses/3D/tasarım), oyun (oyun veya Windows oyun katmanı), "
                          "yapay_zeka (yerel model çalıştırıcı), gelistirici, genel."),
            timeout=20)
    except Exception:
        return None
    label = (out or "").strip().lower().split()[0:1]
    label = label[0].strip(".,:;") if label else ""
    return label if label in LLM_LABELS else None


def classify(info, use_model=True):
    if info["bid"].startswith("com.apple.") and info["category"] not in CATEGORY_MAP:
        return "genel", "Apple"
    cat = info["category"]
    if cat in CATEGORY_MAP:
        return CATEGORY_MAP[cat], "kategori"
    if cat.endswith("-games"):
        return "oyun", "kategori"
    hay = f"{info['name']} {info['bid']} {info['path']}"
    for rx, label in NAME_HINTS:
        if rx.search(hay):
            return label, "ad"
    if cat:
        return "genel", "kategori"
    label = _ask_model(info) if use_model else None
    return (label, "Apple Intelligence") if label else ("genel", "varsayılan")


def slim_gate(info):
    """Otomatik lipo için güvenli mi? (sebep, None=güvenli)"""
    import mole_tools
    path = info["path"]
    if info["mas"] or info["bid"].startswith("com.apple.") or mole_tools.SLIM_EXEMPT_RE.search(path):
        return "muaf"
    if os.path.realpath(path).startswith(("/System/", "/Library/")):
        return "sistem"
    if not os.access(path, os.W_OK):
        return "yazma izni yok"
    for marker in SELF_UPDATER_MARKERS:
        if glob.glob(os.path.join(path, "Contents", marker)):
            return "kendi güncelleyicisi/uzantısı var"
    try:
        r = subprocess.run(["/usr/bin/codesign", "-d", "--entitlements", "-", "--xml", path],
                           capture_output=True, text=True, timeout=30)
        if SLIM_RISKY_ENTITLEMENTS.search(r.stdout or ""):
            return "hassas yetkiler (anahtar zinciri/iCloud/uzantı)"
    except Exception:
        return "imza okunamadı"
    return None


class AppWatcher:
    def __init__(self, notify, events=None):
        self.notify = notify
        self.events = events
        self.inv = _load(INVENTORY, {})            # path -> info (+profile, slim)
        self.pending_removal = {}                   # path -> ilk kayboluş zamanı
        self.slim_queue = []
        self.first_run = not self.inv
        self._next_scan = 0.0
        self._fda_checked = False

    # ---------------------------------------------------------------- envanter
    def _current(self):
        out = {}
        for pattern in APP_GLOBS:
            for p in glob.glob(pattern):
                if os.path.islink(p) or "/.mek_slim_" in p:
                    continue
                # Uygulama paketlerinin içindeki yardımcı .app'leri saymamak için 2 düzeyle sınırlıdır.
                try:
                    out[p] = os.stat(p).st_mtime
                except OSError:
                    pass
        return out

    def _write_profiles(self):
        prof = {}
        for info in self.inv.values():
            if info.get("profile") in PERF_PROFILES and info.get("exe"):
                prof[os.path.join(info["path"], "Contents", "MacOS", info["exe"])] = info["profile"]
        _save(PROFILES, prof)
        try:
            import context
            context._slow.pop("dyn_creative_apps", None)
        except Exception:
            pass

    def tick(self, idle=False, busy=False):
        now = time.time()
        if now < self._next_scan:
            return
        self._next_scan = now + (300 if busy else 90)
        self._check_fda()
        current = self._current()
        changed = False
        installed, updated = [], []

        for path, mtime in current.items():
            self.pending_removal.pop(path, None)
            old = self.inv.get(path)
            if old and abs(old.get("mtime", 0) - mtime) < 1:
                continue
            info = read_app(path)
            if not info:
                continue
            if old and old.get("bid") == info["bid"]:
                info["profile"], info["why"] = old.get("profile", "genel"), old.get("why", "")
                if old.get("version") != info["version"]:
                    updated.append(info)
                    info["slim"] = None
                else:
                    info["slim"] = old.get("slim")
            else:
                info["profile"], info["why"] = classify(info, use_model=not self.first_run)
                info["slim"] = None
                if not self.first_run:
                    installed.append(info)
            self.inv[path] = info
            if info["slim"] is None and path not in self.slim_queue:
                self.slim_queue.append(path)
            changed = True

        for path in list(self.inv):
            if path in current:
                continue
            first = self.pending_removal.setdefault(path, now)
            if now - first >= REMOVAL_GRACE_S:
                info = self.inv.pop(path)
                self.pending_removal.pop(path, None)
                changed = True
                if not any(i["bid"] == info["bid"] for i in self.inv.values()):
                    self._on_removed(info)

        if changed:
            _save(INVENTORY, self.inv)
            self._write_profiles()
        for info in installed:
            self._on_installed(info)
        for info in updated:
            log.info("Uygulama güncellendi: %s %s", info["name"], info["version"])
        if self.first_run:
            log.info("Uygulama envanteri oluşturuldu: %d uygulama, performans profilinde %d.",
                     len(self.inv), sum(1 for i in self.inv.values() if i.get("profile") in PERF_PROFILES))
            self.first_run = False
        if idle and not busy:
            self._slim_next()

    def _check_fda(self):
        if self._fda_checked:
            return
        self._fda_checked = True
        try:
            os.listdir(H(".Trash"))
        except PermissionError:
            log.warning("Tam Disk Erişimi yok: Çöp Sepeti ve korumalı önbellekler temizlenemiyor.")
            if self.events:
                self.events.publish("permissions.full_disk_access_missing")

    # ---------------------------------------------------------------- olaylar
    def _on_installed(self, info):
        label = {"kurgu": "kurgu/yaratıcı", "oyun": "oyun", "yapay_zeka": "yapay zekâ",
                 "gelistirici": "geliştirici", "genel": "genel"}.get(info["profile"], info["profile"])
        extra = " Performans profiline eklendi." if info["profile"] in PERF_PROFILES else ""
        log.info("Yeni uygulama: %s (%s, %s; kaynak: %s)", info["name"], info["bid"], info["profile"], info["why"])
        if self.events:
            self.events.publish("app.installed", app=info)
        self.notify(f"Yeni uygulama algılandı: {info['name']} ({label}).{extra}", title="Uygulamalar")

    def _on_removed(self, info):
        moved, freed = self.remove_leftovers(info)
        log.info("Uygulama silindi: %s; %d kalıntı (%.1f MB) Çöp Sepeti'ne taşındı.",
                 info["name"], len(moved), freed / 1e6)
        if self.events:
            self.events.publish("app.removed", app=info, leftovers=moved)
        if moved:
            self.notify(f"{info['name']} silinmiş; geride kalan {len(moved)} kalıntı ({freed / 1e6:.0f} MB) "
                        "Çöp Sepeti'ne taşındı.", title="Uygulamalar")

    def remove_leftovers(self, info):
        import cleaner
        bid, name = info["bid"], info["name"]
        if len(bid) < 5 or bid.startswith("com.apple.") or len(name) < 3:
            return [], 0
        names = {name, info["exe"], os.path.basename(info["path"])[:-4]} - {""}
        others_low = {i["name"].lower() for i in self.inv.values()} | {i["exe"].lower() for i in self.inv.values()}
        others_bid = [i["bid"] for i in self.inv.values()]
        cands = [
            H(f"Library/Caches/{bid}"), H(f"Library/Containers/{bid}"), H(f"Library/Preferences/{bid}.plist"),
            H(f"Library/Saved Application State/{bid}.savedState"), H(f"Library/HTTPStorages/{bid}"),
            H(f"Library/HTTPStorages/{bid}.binarycookies"), H(f"Library/WebKit/{bid}"),
            H(f"Library/Application Support/{bid}"), H(f"Library/Logs/{bid}"),
            H(f"Library/Application Scripts/{bid}"),
        ]
        for n in names:
            if n.lower() in others_low or len(n) < 3:
                continue
            cands += [H(f"Library/Application Support/{n}"), H(f"Library/Caches/{n}"), H(f"Library/Logs/{n}")]
        # Silinen uygulamanın kullanıcı başlangıç ajanları (programı artık yoksa)
        for plist in glob.glob(H(f"Library/LaunchAgents/{bid}*.plist")):
            try:
                with open(plist, "rb") as fh:
                    pl = plistlib.load(fh)
                prog = pl.get("Program") or (pl.get("ProgramArguments") or [""])[0]
            except Exception:
                continue
            if prog and not os.path.exists(prog):
                subprocess.run(["/bin/launchctl", "bootout", f"gui/{os.getuid()}", plist], capture_output=True)
                cands.append(plist)
        moved, freed = [], 0
        for p in dict.fromkeys(cands):
            if not os.path.lexists(p) or cleaner.protected(p):
                continue
            base = os.path.basename(p)
            if any(b != bid and (base == b or base.startswith(b + ".")) for b in others_bid):
                continue
            size = cleaner.du(p) if os.path.isdir(p) else os.lstat(p).st_blocks * 512
            if trash(p):
                moved.append(p)
                freed += size
        return moved, freed

    # ---------------------------------------------------------------- lipo
    def _slim_next(self):
        import cleaner
        import mole_tools
        running = cleaner.running_bundles()
        while self.slim_queue:
            path = self.slim_queue.pop(0)
            info = self.inv.get(path)
            if not info or info.get("slim") is not None:
                continue
            if info["bid"].lower() in running or info["name"].lower() in running:
                self.slim_queue.append(path)  # açık; sonra tekrar dene
                return
            reason = slim_gate(info)
            if reason:
                info["slim"] = "atlandı: " + reason
            else:
                res = mole_tools.slim_app(path, dry_run=False)
                info["slim"] = "inceltildi" if res.get("ok") else "yok: " + res.get("message", "")[:120]
                if res.get("ok"):
                    log.info("Lipo: %s", res["message"])
                    if res.get("saved_bytes", 0) > 50e6:
                        self.notify(res["message"], title="Uygulamalar")
                    try:
                        new = read_app(path)
                        if new:
                            info["mtime"] = new["mtime"]
                    except Exception:
                        pass
            _save(INVENTORY, self.inv)
            return  # her boşta turda tek uygulama
