# -*- coding: utf-8 -*-
"""Mole v1.76.0 esinli güvenli Mac derin temizlik ve bakım araçları.

Modüller:
  - Proje Derleme Artıkları (purge): .DS_Store yoksayılarak gerçek proje pasiflik yaşı ölçülür,
    LaunchAgent referansları / bulut klasörleri / Alptuguide & .jarvis korunur, seçilenler
    Çöp Sepeti'ne taşınır.
  - Kurulum Dosyaları (installer): 12 konumda .dmg/.pkg/.iso/.xip/.ipsw taraması, bağlı DMG
    koruması ve seyrek (sparse) kalıplar için gerçek tahsis edilen blok boyutu.
  - Apple Silicon İnceltme (slim): APFS klonu üzerinde doğrulanmış x86_64 dilimi temizliği
    (Apple, App Store, çalışan ve DRM/yaratıcı uygulamalar muaf).
  - Bozuk Tercih (.plist) Denetimi: /usr/bin/plutil ile salt okunur doğrulama; okunamayanlar
    ASLA silinmez, yalnızca kesin bozuk dosyalar Çöp Sepeti'ne taşınır.
  - Touch ID sudo durumu: /etc/pam.d/sudo_local ve sudo denetimi.
"""
import datetime as dt
import glob
import os
import plistlib
import re
import shutil
import struct
import subprocess
import tempfile
import time

import cleaner

HOME = os.path.expanduser("~")
DAY = 86400

DEFAULT_PURGE_ROOTS = ("Projects", "Code", "Developer", "Workspace", "Repos", ".gemini/antigravity/scratch")
CLOUD_SYNC_DIRS = {"mobile documents", "creative cloud files", "dropbox", "onedrive", "google drive", "icloud drive"}
ARTIFACT_NAMES = {
    "node_modules", ".next", ".nuxt", ".turbo", ".gradle", ".parcel-cache",
    ".svelte-kit", ".pytest_cache", ".mypy_cache", ".ruff_cache", "DerivedData",
}
INSTALLER_EXTS = (".dmg", ".pkg", ".mpkg", ".iso", ".xip", ".ipsw")
SLIM_EXEMPT_RE = re.compile(
    r"(Adobe|Premiere|After Effects|Media Encoder|Photoshop|Audition|Illustrator|"
    r"DaVinci|Blackmagic|Topaz|Maxon|Red Giant|Boris|Dehancer|FxFactory|"
    r"Final Cut|Logic Pro|Compressor|Motion|Cinema 4D|Steam|Mek\.app|Alptuguide\.app)",
    re.I,
)


def _trash_move(path, bucket_name, home=None):
    home = home or HOME
    date_tag = time.strftime("%Y-%m-%d")
    parent_tag = os.path.basename(os.path.dirname(path)) or "root"
    dest_root = os.path.join(home, ".Trash", f"{bucket_name}-{date_tag}", parent_tag)
    os.makedirs(dest_root, exist_ok=True)
    dest = os.path.join(dest_root, os.path.basename(path))
    if os.path.lexists(dest):
        dest += f".{int(time.time())}"
    try:
        shutil.move(path, dest)
    except PermissionError:
        # Tam Disk Erişimi yoksa ~/.Trash yazılamaz: Finder üzerinden geri alınabilir taşı.
        import app_watch
        if not app_watch.trash(path):
            raise
        return "Çöp Sepeti (Finder)"
    return dest


def _launch_agent_refs(home=None):
    """~/Library/LaunchAgents/*.plist içinde referans verilen program/çalışma dizinlerini toplar."""
    home = home or HOME
    refs = set()
    la_dir = os.path.join(home, "Library", "LaunchAgents")
    if not os.path.isdir(la_dir):
        return refs
    for path in glob.glob(os.path.join(la_dir, "*.plist")):
        try:
            with open(path, "rb") as fh:
                pl = plistlib.load(fh)
        except Exception:
            continue
        if not isinstance(pl, dict):
            continue
        candidates = []
        if isinstance(pl.get("Program"), str):
            candidates.append(pl["Program"])
        if isinstance(pl.get("WorkingDirectory"), str):
            candidates.append(pl["WorkingDirectory"])
        for item in pl.get("ProgramArguments") or ():
            if isinstance(item, str) and item.startswith("/"):
                candidates.append(item)
        for c in candidates:
            refs.add(os.path.realpath(c).casefold())
    return refs


def _is_launch_protected(path, refs):
    rp = os.path.realpath(path).casefold()
    for ref in refs:
        if ref == rp or ref.startswith(rp + "/") or rp.startswith(ref + "/"):
            return True
    return False


def _project_last_active(project_dir):
    """Proje klasöründeki son gerçek değişiklik zamanı (.DS_Store yoksayılır)."""
    latest = 0.0
    try:
        st_root = os.lstat(project_dir)
        latest = st_root.st_mtime
    except OSError:
        return time.time()
    try:
        for entry in os.scandir(project_dir):
            if entry.name == ".DS_Store" or entry.name in ARTIFACT_NAMES or entry.name == "target":
                continue
            try:
                latest = max(latest, entry.stat(follow_symlinks=False).st_mtime)
            except OSError:
                continue
    except OSError:
        pass
    return latest


def scan_project_artifacts(roots=None, min_age_days=14, home=None, max_depth=4):
    """Pasif projelerdeki yeniden oluşturulabilen derleme artıklarını güvenli sınırlarla tarar."""
    home = home or HOME
    scan_roots = roots or [os.path.join(home, r) for r in DEFAULT_PURGE_ROOTS]
    launch_refs = _launch_agent_refs(home)
    cutoff = time.time() - max(0, float(min_age_days)) * DAY
    items = []
    seen_real = set()

    for raw_root in scan_roots:
        root = os.path.abspath(os.path.expanduser(raw_root))
        if not os.path.isdir(root) or os.path.islink(root):
            continue
        root_depth = root.rstrip("/").count("/")
        for dp, dn, fn in os.walk(root, followlinks=False):
            # Gizli dizinlere girme (ancak .gemini gibi kök kendi içinde olabilir), bulut & korumalıları atla
            kept_dirs = []
            for d in dn:
                full_d = os.path.join(dp, d)
                if os.path.islink(full_d):
                    continue
                if d.casefold() in CLOUD_SYNC_DIRS or cleaner.protected(full_d) or _is_launch_protected(full_d, launch_refs):
                    continue
                is_target_cargo_or_maven = (d == "target" and ("Cargo.toml" in fn or "pom.xml" in fn))
                if d in ARTIFACT_NAMES or is_target_cargo_or_maven:
                    real_d = os.path.realpath(full_d)
                    if real_d in seen_real:
                        continue
                    last_act = _project_last_active(dp)
                    if last_act <= cutoff:
                        seen_real.add(real_d)
                        sz = cleaner.du(full_d)
                        items.append({
                            "path": full_d,
                            "project": os.path.basename(dp),
                            "artifact": d,
                            "bytes": sz,
                            "age_days": round((time.time() - last_act) / DAY, 1),
                        })
                    continue
                if dp.rstrip("/").count("/") - root_depth < max_depth and not d.startswith("."):
                    kept_dirs.append(d)
            dn[:] = kept_dirs

    items.sort(key=lambda x: -x["bytes"])
    return {
        "items": items,
        "count": len(items),
        "total_bytes": sum(x["bytes"] for x in items),
        "min_age_days": min_age_days,
    }


def purge_project_artifacts(roots=None, min_age_days=14, apply=False, home=None):
    home = home or HOME
    res = scan_project_artifacts(roots=roots, min_age_days=min_age_days, home=home)
    moved = []
    errors = 0
    if apply:
        for item in res["items"]:
            try:
                dest = _trash_move(item["path"], "Mek-ProjeArtıkları", home=home)
                moved.append({"path": item["path"], "trash": dest, "bytes": item["bytes"]})
            except OSError:
                errors += 1
    res["applied"] = bool(apply)
    res["moved"] = moved
    res["errors"] = errors
    return res


def mounted_dmg_images(runner=subprocess.run):
    """Şu an bağlı disk kalıplarının gerçek dosya yollarını döner (asla dokunulmaz)."""
    mounted = set()
    try:
        r = runner(["/usr/bin/hdiutil", "info", "-plist"], capture_output=True, timeout=10)
        if r.returncode == 0 and r.stdout:
            data = plistlib.loads(r.stdout)
            for img in data.get("images") or ():
                ip = img.get("image-path")
                if isinstance(ip, str) and ip:
                    mounted.add(os.path.realpath(ip).casefold())
    except Exception:
        pass
    return mounted


def scan_installers(home=None, min_age_days=0, max_depth=2, scan_dirs=None, runner=subprocess.run):
    """Mole v1.76.0: 12 kurulum konumunu tarar, bağlı DMG'leri atlar ve seyrek (sparse) blok boyutunu ölçer."""
    home = home or HOME
    roots = scan_dirs or [
        os.path.join(home, "Downloads"),
        os.path.join(home, "Desktop"),
        os.path.join(home, "Documents"),
        os.path.join(home, "Public"),
        os.path.join(home, "Library/Downloads"),
        "/Users/Shared",
        "/Users/Shared/Downloads",
        os.path.join(home, "Library/Caches/Homebrew"),
        os.path.join(home, "Library/Mobile Documents/com~apple~CloudDocs/Downloads"),
        os.path.join(home, "Library/Containers/com.apple.mail/Data/Library/Mail Downloads"),
        os.path.join(home, "Library/Application Support/Telegram Desktop"),
        os.path.join(home, "Downloads/Telegram Desktop"),
    ]
    mounted = mounted_dmg_images(runner=runner)
    now = time.time()
    cutoff = now - max(0, float(min_age_days)) * DAY
    seen = set()
    items = []

    for root in roots:
        if not os.path.isdir(root):
            continue
        root_depth = root.rstrip("/").count("/")
        for dp, dn, fn in os.walk(root, followlinks=False):
            if dp.rstrip("/").count("/") - root_depth >= max_depth:
                dn[:] = []
            else:
                dn[:] = [d for d in dn if not d.startswith(".") and not os.path.islink(os.path.join(dp, d))]
            for f in fn:
                if not f.lower().endswith(INSTALLER_EXTS):
                    continue
                p = os.path.join(dp, f)
                if os.path.islink(p) or cleaner.protected(p):
                    continue
                rp = os.path.realpath(p)
                if rp.casefold() in mounted or rp in seen:
                    continue
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if not os.path.isfile(p) or st.st_mtime > cutoff:
                    continue
                seen.add(rp)
                alloc_bytes = st.st_blocks * 512
                size_bytes = min(st.st_size, alloc_bytes) if alloc_bytes > 0 else st.st_size
                items.append({
                    "path": p,
                    "name": f,
                    "bytes": size_bytes,
                    "age_days": round((now - st.st_mtime) / DAY, 1),
                })

    items.sort(key=lambda x: -x["bytes"])
    return {"items": items, "count": len(items), "total_bytes": sum(x["bytes"] for x in items)}


def clean_installers(min_age_days=14, apply=False, home=None, scan_dirs=None, runner=subprocess.run):
    home = home or HOME
    res = scan_installers(home=home, min_age_days=min_age_days, scan_dirs=scan_dirs, runner=runner)
    moved = []
    errors = 0
    if apply:
        for item in res["items"]:
            try:
                dest = _trash_move(item["path"], "Mek-Kurulumlar", home=home)
                moved.append({"path": item["path"], "trash": dest, "bytes": item["bytes"]})
            except OSError:
                errors += 1
    res["applied"] = bool(apply)
    res["moved"] = moved
    res["errors"] = errors
    return res


def _is_fat_universal_macho(path):
    """Fat Mach-O magic (0xCAFEBABE) kontrolü + lipo doğrulaması için hızlı ön tarama."""
    try:
        with open(path, "rb") as fh:
            hdr = fh.read(4)
        if len(hdr) < 4:
            return False
        magic = struct.unpack(">I", hdr)[0]
        return magic in (0xCAFEBABE, 0xCAFEBABF)
    except OSError:
        return False


def _lipo_archs(path, runner=subprocess.run):
    try:
        r = runner(["/usr/bin/lipo", "-archs", path], capture_output=True, text=True, timeout=5)
        if r.returncode != 0:
            return set()
        return set(r.stdout.strip().split())
    except Exception:
        return set()


def _x86_slice_bytes(path, runner=subprocess.run):
    try:
        r = runner(["/usr/bin/lipo", "-detailed_info", path], capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            m = re.search(r"architecture\s+x86_64.*?size\s+(\d+)", r.stdout, re.S)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    try:
        return os.lstat(path).st_size // 2
    except OSError:
        return 0


def host_is_arm64(runner=subprocess.run):
    try:
        r = runner(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True, timeout=3)
        return r.returncode == 0 and r.stdout.strip() == "1"
    except Exception:
        return False


def scan_universal_apps(app_roots=None, home=None, runner=subprocess.run, check_arm64=True):
    """Apple Silicon'da x86_64 + arm64 içeren kullanıcı uygulamalarını tarar (Apple/App Store/Adobe/Mek/Alptuguide muaf)."""
    if check_arm64 and not host_is_arm64(runner=runner):
        return {"supported": False, "items": [], "count": 0, "total_bytes": 0}
    home = home or HOME
    roots = app_roots or ["/Applications", os.path.join(home, "Applications")]
    running = cleaner.running_bundles()
    items = []

    for root in roots:
        if not os.path.isdir(root):
            continue
        for app_path in sorted(glob.glob(os.path.join(root, "*.app"))):
            if os.path.islink(app_path):
                continue
            name = os.path.basename(app_path)
            if SLIM_EXEMPT_RE.search(app_path):
                continue
            # App Store uygulamalarının imzası ince-ayara kapatılmıştır
            if os.path.exists(os.path.join(app_path, "Contents", "_MASReceipt")):
                continue
            info_p = os.path.join(app_path, "Contents", "Info.plist")
            bid = ""
            try:
                with open(info_p, "rb") as fh:
                    pl = plistlib.load(fh)
                bid = str(pl.get("CFBundleIdentifier") or "")
            except Exception:
                continue
            if not bid or bid.startswith("com.apple."):
                continue
            if bid in running or bid.lower() in running or name[:-4].lower() in running:
                continue

            reclaim = 0
            fat_bins = 0
            for sub in ("MacOS", "Frameworks"):
                sdir = os.path.join(app_path, "Contents", sub)
                if not os.path.isdir(sdir):
                    continue
                for dp, _, fn in os.walk(sdir, followlinks=False):
                    for f in fn:
                        fp = os.path.join(dp, f)
                        if os.path.islink(fp) or not os.path.isfile(fp) or not _is_fat_universal_macho(fp):
                            continue
                        archs = _lipo_archs(fp, runner=runner)
                        if "arm64" in archs and ("x86_64" in archs or "x86_64h" in archs):
                            fat_bins += 1
                            reclaim += _x86_slice_bytes(fp, runner=runner)
            if fat_bins > 0 and reclaim > 0:
                items.append({
                    "app": name,
                    "path": app_path,
                    "bundle_id": bid,
                    "fat_binaries": fat_bins,
                    "reclaim_bytes": reclaim,
                })

    items.sort(key=lambda x: -x["reclaim_bytes"])
    return {
        "supported": True,
        "items": items,
        "count": len(items),
        "total_bytes": sum(x["reclaim_bytes"] for x in items),
    }


def slim_app(app_path, dry_run=True, home=None, runner=subprocess.run):
    """Belirtilen .app paketini APFS klonu üzerinde x86_64'ten arındırır, imzalar ve doğrular."""
    home = home or HOME
    app_path = os.path.abspath(os.path.expanduser(app_path))
    if os.path.islink(app_path) or not os.path.isdir(app_path) or not app_path.endswith(".app"):
        return {"ok": False, "message": "Geçerli bir .app paketi belirtin."}
    if SLIM_EXEMPT_RE.search(app_path) or os.path.exists(os.path.join(app_path, "Contents", "_MASReceipt")):
        return {"ok": False, "message": "Bu uygulama (sistem, App Store veya yaratıcı/korumalı paket) inceltmeden muaftır."}
    if os.path.realpath(app_path).startswith(("/System/", "/Library/")):
        return {"ok": False, "message": "Sistem konumundaki uygulamalar inceltilemez."}

    before = cleaner.du(app_path)
    if dry_run:
        scan = scan_universal_apps(app_roots=[os.path.dirname(app_path)], home=home, runner=runner, check_arm64=False)
        hit = next((x for x in scan["items"] if x["path"] == app_path), None)
        if not hit:
            return {"ok": False, "message": f"{os.path.basename(app_path)} içinde temizlenebilir Intel (x86_64) dilimi bulunamadı."}
        return {
            "ok": True,
            "dry_run": True,
            "reclaim_bytes": hit["reclaim_bytes"],
            "message": f"[Önizleme] {hit['app']}: {hit['fat_binaries']} evrensel ikiliden ~{hit['reclaim_bytes'] / 1e6:.1f} MB Intel kodu temizlenebilir.",
        }

    parent = os.path.dirname(app_path)
    work_dir = tempfile.mkdtemp(prefix=".mek_slim_", dir=parent)
    clone_app = os.path.join(work_dir, os.path.basename(app_path))
    try:
        cp = runner(["/bin/cp", "-cR", app_path, clone_app], capture_output=True, text=True, timeout=180)
        if cp.returncode != 0:
            return {"ok": False, "message": f"APFS klonu oluşturulamadı: {cp.stderr.strip()}"}
        stripped = 0
        for sub in ("MacOS", "Frameworks"):
            sdir = os.path.join(clone_app, "Contents", sub)
            if not os.path.isdir(sdir):
                continue
            for dp, _, fn in os.walk(sdir, followlinks=False):
                for f in fn:
                    fp = os.path.join(dp, f)
                    if os.path.islink(fp) or not os.path.isfile(fp) or not _is_fat_universal_macho(fp):
                        continue
                    archs = _lipo_archs(fp, runner=runner)
                    if "arm64" in archs and "x86_64" in archs:
                        tmp_bin = fp + ".arm64"
                        lr = runner(["/usr/bin/lipo", fp, "-remove", "x86_64", "-output", tmp_bin],
                                    capture_output=True, text=True, timeout=60)
                        if lr.returncode == 0 and os.path.isfile(tmp_bin):
                            os.replace(tmp_bin, fp)
                            stripped += 1
                        elif os.path.exists(tmp_bin):
                            os.unlink(tmp_bin)
        if stripped == 0:
            return {"ok": False, "message": "İnceltilecek Intel dilimi bulunamadı; orijinal uygulama korundu."}

        # Yetkiler (kamera/mikrofon/ağ), bayraklar ve hardened runtime korunarak yeniden imzalanır.
        sign = runner(["/usr/bin/codesign", "--force", "--deep", "--sign", "-",
                       "--preserve-metadata=entitlements,flags,runtime", clone_app],
                      capture_output=True, text=True, timeout=180)
        if sign.returncode != 0:
            return {"ok": False, "message": f"İmzalama başarısız (orijinal korundu): {sign.stderr.strip()}"}
        ver = runner(["/usr/bin/codesign", "--verify", "--deep", "--strict", clone_app],
                     capture_output=True, text=True, timeout=60)
        if ver.returncode != 0:
            return {"ok": False, "message": f"İmza doğrulaması başarısız (orijinal korundu): {ver.stderr.strip()}"}

        trash_dest = _trash_move(app_path, "Mek-Slim", home=home)
        shutil.move(clone_app, app_path)
        after = cleaner.du(app_path)
        saved = max(0, before - after)
        return {
            "ok": True,
            "stripped": stripped,
            "saved_bytes": saved,
            "trash": trash_dest,
            "message": f"{os.path.basename(app_path)} inceltildi ({stripped} ikili, {saved / 1e6:.1f} MB kazanıldı; eski kopya Çöp Sepeti'nde).",
        }
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def lint_broken_preferences(prefs_dir=None, dry_run=True, home=None, runner=subprocess.run):
    """Mole v1.76.0: ~/Library/Preferences/*.plist dosyalarını sistem /usr/bin/plutil ile doğrular.
    Okunamayan dosyalar bilinmeyen sayılır ve ASLA silinmez; yalnızca kesin bozuk dosyalar taşınır."""
    home = home or HOME
    pdir = prefs_dir or os.path.join(home, "Library", "Preferences")
    if not os.path.isdir(pdir):
        return {"checked": 0, "broken": [], "skipped": 0, "freed_bytes": 0}
    running = cleaner.running_bundles()
    broken = []
    skipped = 0
    checked = 0
    freed = 0

    try:
        entries = list(os.scandir(pdir))
    except OSError:
        return {"checked": 0, "broken": [], "skipped": 0, "freed_bytes": 0}

    for entry in entries:
        if not entry.name.endswith(".plist"):
            continue
        p = entry.path
        if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
            skipped += 1
            continue
        if cleaner.protected(p) or entry.name.startswith(("com.apple.", ".GlobalPreferences", "pbs.")):
            skipped += 1
            continue
        stem = entry.name[:-6].casefold()
        if any(stem == r or stem.startswith(r + ".") for r in running if isinstance(r, str)):
            skipped += 1
            continue
        try:
            st = entry.stat(follow_symlinks=False)
            if st.st_size == 0 or not os.access(p, os.R_OK):
                skipped += 1
                continue
        except OSError:
            skipped += 1
            continue

        checked += 1
        try:
            res = runner(["/usr/bin/plutil", "-lint", "-s", p], capture_output=True, text=True, timeout=5)
        except Exception:
            skipped += 1
            continue
        if res.returncode != 0:
            err_txt = ((res.stdout or "") + " " + (res.stderr or "")).strip()
            if "permission" in err_txt.lower() or "couldn't be opened" in err_txt.lower():
                skipped += 1
                continue
            item = {"path": p, "name": entry.name, "bytes": st.st_size, "error": err_txt[:160]}
            if not dry_run:
                try:
                    item["trash"] = _trash_move(p, "Mek-BozukPlist", home=home)
                    freed += st.st_size
                except OSError:
                    skipped += 1
                    continue
            else:
                freed += st.st_size
            broken.append(item)

    return {"checked": checked, "broken": broken, "skipped": skipped, "freed_bytes": freed}


def touchid_status():
    """sudo için Touch ID (/etc/pam.d/sudo_local ve sudo) yapılandırmasını kontrol eder."""
    for path in ("/etc/pam.d/sudo_local", "/etc/pam.d/sudo"):
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8", errors="ignore") as fh:
                    for line in fh:
                        stripped = line.strip()
                        if stripped and not stripped.startswith("#") and "pam_tid.so" in stripped:
                            return {"enabled": True, "source": path, "message": f"Touch ID sudo etkin ({path})."}
            except OSError:
                pass
    return {
        "enabled": False,
        "source": None,
        "message": (
            "Touch ID sudo etkin değil. macOS güncellemelerinde korunması için tek seferlik:\n"
            "  sudo sh -c 'printf \"auth       sufficient     pam_tid.so\\n\" > /etc/pam.d/sudo_local'"
        ),
    }


def system_maintenance(dry_run=False, home=None):
    """Mole tarzı güvenli bakım: bozuk plist denetimi + QuickLook önbellek yenileme + DNS tazeleme.
    (LaunchServices veritabanı ASLA sıfırlanmaz: VPN Network Extension'ları korur.)"""
    pl = lint_broken_preferences(dry_run=dry_run, home=home)
    if not dry_run:
        subprocess.run(["qlmanage", "-r", "cache"], capture_output=True, timeout=15)
        subprocess.run(["dscacheutil", "-flushcache"], capture_output=True, timeout=10)
    return {
        "dry_run": bool(dry_run),
        "broken_plists": pl,
        "message": (
            f"Bakım tamamlandı: {pl['checked']} tercih (.plist) dosyası denetlendi, "
            f"{len(pl['broken'])} bozuk dosya {'bulundu (önizleme)' if dry_run else 'Çöp Sepeti’ne taşındı'} "
            f"({pl['skipped']} korunan/okunamayan atlandı); QuickLook ve DNS önbelleği tazelendi."
        ),
    }
