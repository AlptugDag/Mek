# -*- coding: utf-8 -*-
"""Ultra-Scratch RAM-Disk — EMEKLİYE AYRILDI.

Mek artık RAM-Disk (`/Volumes/MekUltraScratch`) oluşturmaz. Adobe önbellekleri (Peak Files,
Analyzer Cache Files, Media Cache, PTX), Alptuguide ve Mek geçici klasörleri doğrudan dahili
SSD'de kalır; RAM, ihtiyaç duyan uygulamalara (Premiere, Resolve, yerel LLM'ler) bırakılır.

Bu modül eski kurulumları kendiliğinden ve veri kaybetmeden geri taşır:
  1. RAM-Disk bağlıysa içindeki önbellekleri SSD aynasına yazar,
  2. sembolik bağları kaldırıp gerçek klasörleri SSD'ye geri koyar,
  3. RAM-Diski ayırır (detach) ve belleği iade eder.
Diğer modüller aynı API'yi (ensure_mounted, status_dict, used_bytes, tick ...) çağırmaya devam
edebilir; hepsi zararsız no-op'tur.
"""
import logging
import os
import plistlib
import shutil
import subprocess
import threading

log = logging.getLogger("mek.ultra_scratch")

HOME = os.path.expanduser("~")
VOL_NAME = "MekUltraScratch"
MOUNT_POINT = f"/Volumes/{VOL_NAME}"
ADOBE_COMMON = os.path.join(HOME, "Library", "Application Support", "Adobe", "Common")
SSD_MIRROR_ROOT = os.path.join(ADOBE_COMMON, ".mek_ssd_backing")
SCRATCH_DIRS = ("Peak Files", "Analyzer Cache Files", "Media Cache", "PTX")


def _run(cmd, timeout=600):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        log.warning("Komut çalıştırılamadı %s: %s", cmd[:2], e)
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def _points_into_ramdisk(path):
    try:
        return os.path.islink(path) and os.readlink(path).startswith(MOUNT_POINT)
    except OSError:
        return False


def _restore_link(link_path, *sources):
    """RAM-Diske bakan sembolik bağı gerçek bir SSD klasörüyle değiştirir; içeriği kaynaklardan kopyalar."""
    if not _points_into_ramdisk(link_path):
        return False
    try:
        os.unlink(link_path)
        os.makedirs(link_path, exist_ok=True)
    except OSError as e:
        log.warning("Bağ geri alınamadı %s: %s", link_path, e)
        return False
    for src in sources:
        if src and os.path.isdir(src):
            _run(["/usr/bin/rsync", "-a", "-u", f"{src}/", f"{link_path}/"])
    try:
        os.remove(os.path.join(link_path, ".metadata_never_index"))
    except OSError:
        pass
    return True


class UltraScratchManager:
    """Geriye dönük uyumlu, devre dışı yönetici. İlk çağrıda eski RAM-Disk kurulumunu söker."""

    size_gb = 0
    mount_point = MOUNT_POINT

    def __init__(self, *_, **__):
        self._lock = threading.Lock()
        self._retired = False

    # ---------------------------------------------------------------- söküm
    def retire(self):
        with self._lock:
            if self._retired:
                return
            self._retired = True
            mounted = os.path.ismount(MOUNT_POINT)
            ram_adobe = os.path.join(MOUNT_POINT, "AdobeCommon")
            restored = 0
            for sub in SCRATCH_DIRS:
                if _restore_link(os.path.join(ADOBE_COMMON, sub),
                                 os.path.join(SSD_MIRROR_ROOT, sub),
                                 os.path.join(ram_adobe, sub) if mounted else None):
                    restored += 1
            extra = [(os.path.join(HOME, ".jarvis", "scratch"), "MekScratch")]
            ag = os.path.join(HOME, "Library", "Application Support", "Alptuguide")
            if os.path.isdir(ag):
                extra.append((os.path.join(os.path.realpath(ag), "scratch_ram"), "AlptuguideScratch"))
            for link, sub in extra:
                if _restore_link(link, os.path.join(MOUNT_POINT, sub) if mounted else None):
                    restored += 1
            # Kopyalar SSD'de olduğu için ayna artık gereksiz.
            if restored or not mounted:
                shutil.rmtree(SSD_MIRROR_ROOT, ignore_errors=True)
            if mounted:
                dev = self._device()
                r = _run(["/usr/bin/hdiutil", "detach", "-force", dev or MOUNT_POINT], timeout=60)
                if r.returncode == 0:
                    log.info("Ultra-Scratch RAM-Disk kaldırıldı; önbellekler SSD'ye geri taşındı (%d bağ).", restored)
                else:
                    log.warning("RAM-Disk ayrılamadı: %s", (r.stderr or "").strip())
            elif restored:
                log.info("Eski Ultra-Scratch bağları SSD klasörlerine çevrildi (%d).", restored)

    @staticmethod
    def _device():
        r = _run(["/usr/sbin/diskutil", "info", "-plist", MOUNT_POINT], timeout=20)
        if r.returncode != 0:
            return None
        try:
            data = plistlib.loads(r.stdout.encode("utf-8"))
            # APFS birimi (disk5s1) -> fiziksel RAM aygıtı (disk4) ayrılınca konteyner de gider
            stores = data.get("APFSPhysicalStores") or []
            phys = stores[0].get("APFSPhysicalStore") if stores else data.get("ParentWholeDisk")
            return f"/dev/{phys}" if phys else None
        except Exception:  # noqa: BLE001
            return None

    # ---------------------------------------------------------------- eski API (no-op)
    def is_mounted(self):
        return False

    def ensure_mounted(self):
        self.retire()
        return False

    def symlinks_healthy(self):
        return True

    def sync_to_ssd(self, *_, **__):
        return False

    def trim_if_pressured(self, *_, **__):
        return 0

    def used_bytes(self):
        return 0

    def tick(self, *_, **__):
        if not self._retired:
            self.retire()

    def status_dict(self):
        return {"mounted": False, "mount_point": MOUNT_POINT, "size_gb": 0, "used_mb": 0.0,
                "used_pct": 0.0, "symlinks_ok": True, "retired": True}

    def report(self):
        return "Ultra-Scratch RAM-Disk devre dışı; önbellekler dahili SSD'de tutuluyor."
