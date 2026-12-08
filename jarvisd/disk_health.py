"""Read-only macOS disk health & SSD longevity checks; this module never repairs or changes a disk."""
import json
import os
import plistlib
import shutil
import subprocess
import tempfile
import time


DEFAULT_WEAR_STATE = os.path.expanduser("~/.jarvis/state/nvme_wear_history.json")


def inspect_disk(runner=None):
    runner = runner or subprocess.run
    try:
        result = runner(["diskutil", "info", "-plist", "/"], capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"device": None, "volume": None, "smart": "Unavailable",
                "warning": f"Disk bilgisi okunamadı: {exc}"}
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip() if isinstance(result.stderr, bytes) else str(result.stderr or "")
        return {"device": None, "volume": None, "smart": "Unavailable",
                "warning": f"diskutil başarısız oldu: {detail[:300]}"}
    try:
        info = plistlib.loads(result.stdout)
    except (plistlib.InvalidFileException, TypeError, ValueError) as exc:
        return {"device": None, "volume": None, "smart": "Unavailable",
                "warning": f"Disk bilgisi çözümlenemedi: {exc}"}

    smart = str(info.get("SMARTStatus", "Not Supported"))
    warning = "Disk SMART durumu arıza bildiriyor." if smart.casefold() in {"failing", "failed"} else None
    return {"device": info.get("DeviceIdentifier"),
            "volume": info.get("VolumeName") or info.get("MountPoint") or "/",
            "smart": smart,
            "warning": warning}


def _u128(d, prefix):
    lo = d.get(f"{prefix}_0")
    hi = d.get(f"{prefix}_1") or 0
    if lo is None:
        return None
    return (int(hi) << 64) + int(lo)


def record_tbw_sample(tbw, state_path=None, now=None):
    """TBW değerini geçmişe kaydeder (en az 6 saat arayla) ve günlük yazma hızını (GB/gün) hesaplar."""
    if tbw is None:
        return {"daily_write_gb": None, "samples": 0}
    path = state_path or DEFAULT_WEAR_STATE
    ts = float(time.time() if now is None else now)
    try:
        with open(path, encoding="utf-8") as fh:
            history = json.load(fh)
        if not isinstance(history, list):
            history = []
    except (OSError, ValueError):
        history = []

    if not history or (ts - float(history[-1].get("ts", 0))) >= 6 * 3600:
        history.append({"ts": round(ts), "tbw": float(tbw)})
        history = history[-90:]
        parent = os.path.dirname(path) or "."
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".mek_wear_", suffix=".tmp", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(history, fh)
            os.replace(tmp, path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    daily_gb = None
    if len(history) >= 2:
        # En az ~6 saatlik fark olan en eski uygun noktayı baz al (tercihen son 7 gün)
        week_ago = ts - 7 * 86400
        ref = next((h for h in history if h.get("ts", 0) >= week_ago and (ts - h.get("ts", 0)) >= 6 * 3600), None)
        if ref is None and (ts - history[0].get("ts", 0)) >= 6 * 3600:
            ref = history[0]
        if ref is not None:
            days = (ts - float(ref["ts"])) / 86400.0
            delta_tb = float(tbw) - float(ref["tbw"])
            if days > 0 and delta_tb >= 0:
                daily_gb = round((delta_tb * 1000.0) / days, 1)
    return {"daily_write_gb": daily_gb, "samples": len(history)}


def nvme_wear_stats(runner=None, state_path=None):
    """Önce yerleşik `diskutil info -plist /System/Volumes/Data` (sudo/smartctl gerektirmez),
    yoksa `smartctl` üzerinden NVMe SSD aşınma, TBW, çalışma saati ve günlük yazma hızını okur."""
    runner = runner or subprocess.run
    # 1. Yerleşik Apple NVMe SMART sözlüğü
    try:
        r = runner(["diskutil", "info", "-plist", "/System/Volumes/Data"], capture_output=True, timeout=15)
        if r.returncode == 0 and r.stdout:
            info = plistlib.loads(r.stdout)
            smart = info.get("SMARTDeviceSpecificKeysMayVaryNotGuaranteed")
            if isinstance(smart, dict) and smart:
                units_written = _u128(smart, "DATA_UNITS_WRITTEN")
                units_read = _u128(smart, "DATA_UNITS_READ")
                tbw = round((units_written * 512000) / (1000 ** 4), 2) if units_written is not None else None
                tbr = round((units_read * 512000) / (1000 ** 4), 2) if units_read is not None else None
                raw_temp = smart.get("TEMPERATURE")
                temp_c = None
                if raw_temp is not None:
                    val = float(raw_temp)
                    temp_c = round(val - 273.15, 1) if val > 200 else round(val, 1)
                wear_hist = record_tbw_sample(tbw, state_path=state_path)
                return {
                    "source": "diskutil",
                    "percentage_used": smart.get("PERCENTAGE_USED"),
                    "available_spare": smart.get("AVAILABLE_SPARE"),
                    "tbw": tbw,
                    "tbr": tbr,
                    "power_on_hours": _u128(smart, "POWER_ON_HOURS"),
                    "power_cycles": _u128(smart, "POWER_CYCLES"),
                    "unsafe_shutdowns": _u128(smart, "UNSAFE_SHUTDOWNS"),
                    "media_errors": _u128(smart, "MEDIA_ERRORS"),
                    "temperature_c": temp_c,
                    "daily_write_gb": wear_hist.get("daily_write_gb"),
                }
    except Exception:
        pass

    # 2. Harici smartctl yedeği
    if not shutil.which("smartctl"):
        return None
    try:
        r = runner(["smartctl", "-j", "-a", "disk0"], capture_output=True, text=True, timeout=15)
        if not r.stdout:
            return None
        data = json.loads(r.stdout)
        nvme = data.get("nvme_smart_health_information_log") or {}
        if not nvme:
            return None
        units_written = nvme.get("data_units_written")
        tbw = round((units_written * 512000) / (1000 ** 4), 2) if units_written is not None else None
        wear_hist = record_tbw_sample(tbw, state_path=state_path)
        return {
            "source": "smartctl",
            "percentage_used": nvme.get("percentage_used"),
            "available_spare": nvme.get("available_spare"),
            "tbw": tbw,
            "power_on_hours": nvme.get("power_on_hours"),
            "temperature_c": nvme.get("temperature"),
            "daily_write_gb": wear_hist.get("daily_write_gb"),
        }
    except Exception:
        return None


def apfs_headroom():
    """APFS ve NVMe aşınma dengelemesi (wear-leveling) için boş alan oranını ölçer."""
    try:
        st = os.statvfs("/System/Volumes/Data")
        total = st.f_blocks * st.f_frsize
        avail = st.f_bavail * st.f_frsize
        free_pct = (avail / total * 100.0) if total > 0 else 0.0
        return {
            "total_gb": round(total / (1024 ** 3), 1),
            "free_gb": round(avail / (1024 ** 3), 1),
            "free_pct": round(free_pct, 1),
            "healthy_headroom": free_pct >= 15.0,
        }
    except OSError:
        return {"total_gb": 0.0, "free_gb": 0.0, "free_pct": 0.0, "healthy_headroom": True}


def verify_volume(runner=None):
    """Run macOS's non-repairing filesystem verification on the startup volume."""
    runner = runner or subprocess.run
    try:
        result = runner(["diskutil", "verifyVolume", "/"], capture_output=True, text=True, timeout=1800)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "message": f"Dosya sistemi doğrulanamadı: {exc}"}
    detail = (result.stdout or result.stderr or "").strip()
    if result.returncode:
        return {"ok": False, "message": f"Dosya sistemi denetimi hata bildirdi: {detail[-800:]}"}
    return {"ok": True, "message": detail[-800:] or "Başlangıç birimi doğrulandı."}