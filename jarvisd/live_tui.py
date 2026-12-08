#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mek Canlı Kontrol Merkezi (Terminal TUI — harici paket gerektirmez).

2 saniyede bir Mek Unix soketinden canlı telemetri çeker; CPU, GPU, RAM, SMC sıcaklıkları,
fan devirleri, NVMe aşınma/TBW, anlık disk G/Ç süreçleri, Alptuguide işçi yuvaları ve tüm
AI motorlarını canlı gösterir. Tek tuşla anında komut çalıştırır.
"""
import json
import os
import select
import socket
import sys
import termios
import time
import tty

SOCK = os.path.expanduser("~/.jarvis/jarvis.sock")


def query(cmd, timeout=5.0):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(SOCK)
            s.sendall((cmd.strip() + "\n").encode("utf-8"))
            s.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                b = s.recv(4096)
                if not b:
                    break
                chunks.append(b)
        return b"".join(chunks).decode("utf-8", "ignore").strip()
    except OSError:
        return None


def bar(pct, width=16):
    pct = max(0.0, min(100.0, float(pct or 0.0)))
    filled = int(round(pct / 100.0 * width))
    return "█" * filled + "░" * (width - filled)


def render(st, br, msg=""):
    out = ["\033[H\033[J"]
    if not st:
        out.append("\033[1;31mMek servisi şu an çevrimdışı.\033[0m  (Kontrol: launchctl list | grep com.alptug.jarvis)")
        out.append("\nÇıkmak için 'q' tuşuna basın.")
        sys.stdout.write("\n".join(out) + "\n")
        sys.stdout.flush()
        return

    prof = st.get("profile", "normal")
    prof_col = "\033[1;33m" if prof == "performance" else ("\033[1;32m" if prof == "ready" else "\033[1;36m")
    out.append(f"\033[1;35mMEK CANLI BEYİN & DONANIM PANELİ\033[0m   Saat: {time.strftime('%H:%M:%S')}   Profil: {prof_col}{prof.upper()}\033[0m   Önde: {st.get('front') or '—'}")
    out.append("─" * 84)

    cpu = float(st.get("cpu") or 0.0)
    gpu = st.get("gpu")
    mem = float(st.get("mem_pct") or 0.0)
    swap = float(st.get("swap_gb") or 0.0)
    out.append(f"  CPU  [{bar(cpu)}] {cpu:5.1f}%   |   GPU  [{bar(gpu or 0)}] {('%3d%%' % gpu) if gpu is not None else '  — '}")
    out.append(f"  RAM  [{bar(mem)}] {mem:5.1f}%   |   Takas: {swap:.1f} GB   |   Yerel LLM: {float(st.get('llm_gb') or 0.0):.2f} GB")

    c_t = st.get("cpu_c")
    g_t = st.get("gpu_c")
    s_t = st.get("ssd_c")
    p_t = st.get("psu_c")
    f0 = st.get("fan0_rpm")
    f1 = st.get("fan1_rpm")
    out.append(
        f"  Isı  CPU {c_t if c_t is not None else '—'}°C · GPU {g_t if g_t is not None else '—'}°C · "
        f"NVMe {s_t if s_t is not None else '—'}°C · PSU {p_t if p_t is not None else '—'}°C   |   "
        f"Fanlar: {f0 or '—'}/{f1 or '—'} RPM ({st.get('fan_mode', 'auto_silent')})"
    )

    nvme_used = st.get("nvme_pct_used")
    nvme_tbw = st.get("nvme_tbw")
    nvme_str = f" | Aşınma %{nvme_used}, {nvme_tbw} TBW" if nvme_used is not None else ""
    out.append(
        f"  Disk Boş: {st.get('disk_free_gb', 0):.1f} GB{nvme_str}   |   "
        f"Anlık G/Ç: Yazma {st.get('disk_write_mbps', 0):.1f} MB/s · Okuma {st.get('disk_read_mbps', 0):.1f} MB/s"
    )
    out.append(
        f"  Ultra-Scratch RAM-Disk: {st.get('scratch_used_mb', 0):.1f} MB / {st.get('scratch_size_gb', 12)} GB "
        f"({'Aktif' if st.get('scratch_mounted') else 'Kapalı'})"
    )
    out.append("─" * 84)

    if br and isinstance(br.get("engines"), dict):
        e = br["engines"]
        fm = e.get("apple_fm", {})
        ol = e.get("ollama", {})
        ag = e.get("alptuguide", {})
        cl = e.get("claude", {})
        agv = e.get("antigravity_gemini", {})
        out.append(f"\033[1mAI MOTORLARI AĞI ({e.get('active_count', 0)} aktif)\033[0m")
        out.append(f"  Apple FM    : {'Hazır (cihaz içi)' if fm.get('available') else 'Kapalı'}   |   Siri App Intents: {'Hazır' if e.get('siri', {}).get('mek_app') else 'Yok'}")
        out.append(f"  Ollama      : {'Aktif' if ol.get('reachable') else 'Kapalı'}   Modeller: {', '.join(ol.get('all') or []) or 'yok'}   VRAM: {', '.join(ol.get('loaded') or []) or 'boş'}")
        out.append(f"  Alptuguide  : {len(ag.get('active_slots') or [])} aktif slot ({ag.get('reserved_gb', 0):.1f} GB)   Studio:7878={'Açık' if ag.get('studio_server') else 'Uykuda'}   MLX:11435={'Açık' if ag.get('mlx_brain_server') else 'Uykuda'}")
        out.append(f"  Claude/Agy  : Claude {cl.get('running_procs', 0)} süreç ({cl.get('ram_gb', 0):.1f} GB) | Antigravity {agv.get('running_procs', 0)} süreç ({agv.get('ram_gb', 0):.1f} GB)")
        eps = br.get("recent_episodes") or []
        if eps:
            out.append("  Son Olaylar : " + "  |  ".join(f"[{ep['time']}] {ep['text'][:48]}" for ep in eps[-2:]))

    out.append("─" * 84)
    out.append("\033[2mTuşlar: [o] Optimize  [a] Alptuguide Hazırla  [t] Temizle  [d] Derin Temizlik  [f] Fan Kipi  [z] AI Analiz  [q] Çık\033[0m")
    if msg:
        out.append(f"\n\033[1;36m› {msg}\033[0m")
    sys.stdout.write("\n".join(out) + "\n")
    sys.stdout.flush()


def main():
    if not sys.stdin.isatty():
        st_raw = query("status_json")
        print(st_raw or "Mek çevrimdışı.")
        return
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    fan_cycle = ["sessiz", "otomatik", "performans"]
    fan_idx = 0
    msg = ""
    try:
        tty.setcbreak(fd)
        while True:
            st_raw = query("status_json", timeout=3.0)
            br_raw = query("brain_json", timeout=3.0)
            st = json.loads(st_raw) if st_raw and st_raw.startswith("{") else None
            br = json.loads(br_raw) if br_raw and br_raw.startswith("{") else None
            render(st, br, msg=msg)

            r, _, _ = select.select([sys.stdin], [], [], 2.0)
            if not r:
                continue
            ch = sys.stdin.read(1).lower()
            if ch == "q":
                break
            elif ch == "o":
                msg = query("performans", timeout=30.0) or "Yanıt yok."
            elif ch == "a":
                msg = query("alptuguide hazırla", timeout=30.0) or "Yanıt yok."
            elif ch == "t":
                msg = query("temizle", timeout=30.0) or "Yanıt yok."
            elif ch == "d":
                msg = query("temizle derin", timeout=30.0) or "Yanıt yok."
            elif ch == "f":
                fan_idx = (fan_idx + 1) % len(fan_cycle)
                msg = query(f"fan {fan_cycle[fan_idx]}", timeout=15.0) or "Yanıt yok."
            elif ch == "z":
                msg = "Apple Foundation Models analiz ediyor..."
                render(st, br, msg=msg)
                msg = query("analiz", timeout=45.0) or "Yanıt yok."
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        sys.stdout.write("\033[0m\n")


if __name__ == "__main__":
    main()
