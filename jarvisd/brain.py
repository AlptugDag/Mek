# -*- coding: utf-8 -*-
"""Mek Birleşik Beyin Koordinatörü — Çoklu-AI Orkestrasyonu, Ortak Hafıza ve İş Yükü Hazırlığı.

Bilgisayardaki tüm yapay zekâ motorlarını (Apple Foundation Models, Ollama, Alptuguide Studio/MLX/SceneAI,
Claude Code/Desktop, Antigravity/Gemini, Siri App Intents ve MCP istemcileri) tek bir canlı beyin
çatısı altında izler, ortak kalıcı hafızayı paylaşır ve ağır işler öncesi donanım/bellek açar.
"""
import collections
import json
import logging
import os
import re
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request

import psutil

import cleaner
import config
import context as ctx
import disk_health
import foundation_llm
import llm_ram

log = logging.getLogger("mek.brain")

HOME = os.path.expanduser("~")
DEFAULT_MEMORY_PATH = os.path.join(config.STATE_DIR, "brain_memory.json")
EMBED_MODEL_RE = re.compile(r"(embed|bge-|nomic-embed|mxbai-embed|all-minilm|snowflake-arctic-embed)", re.I)
CHAT_MODEL_PREF = (
    re.compile(r"qwen3", re.I),
    re.compile(r"qwen2\.5", re.I),
    re.compile(r"gemma3", re.I),
    re.compile(r"llama3", re.I),
    re.compile(r"mistral", re.I),
    re.compile(r"deepseek", re.I),
)


def _atomic_json_write(path, payload):
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".mek_brain_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _tcp_open(host, port, timeout=0.15):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _http_get_json(url, timeout=1.2):
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def ollama_catalog(base_url="http://127.0.0.1:11434", timeout=1.2):
    """Ollama içindeki kurulu (chat vs embed ayrımıyla) ve şu an VRAM'deki modelleri döner."""
    base = base_url.rstrip("/")
    tags = _http_get_json(f"{base}/api/tags", timeout=timeout)
    if not tags or not isinstance(tags.get("models"), list):
        return {"reachable": False, "all": [], "chat": [], "embed": [], "loaded": []}
    all_names = [str(m.get("name") or m.get("model") or "") for m in tags["models"] if m.get("name") or m.get("model")]
    embed = [n for n in all_names if EMBED_MODEL_RE.search(n)]
    chat = [n for n in all_names if not EMBED_MODEL_RE.search(n)]
    loaded = llm_ram.ollama_loaded_models(url=f"{base}/api/ps", timeout=timeout)
    return {
        "reachable": True,
        "all": all_names,
        "chat": chat,
        "embed": embed,
        "loaded": [m.get("name") or m.get("model") for m in loaded],
    }


def pick_ollama_chat_model(chat_models, preferred=""):
    models = [m for m in (chat_models or ()) if m]
    if not models:
        return ""
    if preferred:
        pref = preferred.lower().strip()
        for m in models:
            if m.lower() == pref or m.lower().startswith(pref):
                return m
    for rx in CHAT_MODEL_PREF:
        for m in models:
            if rx.search(m):
                return m
    return models[0]


def ollama_chat(system, prompt, model="", base_url="http://127.0.0.1:11434", json_mode=True, timeout=35):
    """Yerel Ollama sohbet modeli mevcutsa yapılandırılmış yanıt üretir."""
    cat = ollama_catalog(base_url=base_url, timeout=1.2)
    chosen = pick_ollama_chat_model(cat["chat"], preferred=model)
    if not chosen:
        return None
    body = {
        "model": chosen,
        "stream": False,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "options": {"temperature": 0.2},
    }
    if json_mode:
        body["format"] = "json"
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/chat",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
        return ((data.get("message") or {}).get("content") or "").strip() or None
    except Exception as e:
        log.debug("Ollama chat başarısız (%s): %s", chosen, e)
        return None


class BrainMemory:
    """Tüm kanallar (Siri, Terminal, Menü Çubuğu, MCP) arasında paylaşılan kalıcı beyin hafızası."""

    HISTORY_LIMIT = 12
    EPISODE_LIMIT = 40
    NOTE_LIMIT = 40
    HISTORY_TTL_S = 2 * 3600

    def __init__(self, path=None):
        self.path = path or DEFAULT_MEMORY_PATH
        self._lock = threading.Lock()
        self.data = self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                return {
                    "turns": list(raw.get("turns") or [])[-self.HISTORY_LIMIT:],
                    "notes": list(raw.get("notes") or [])[-self.NOTE_LIMIT:],
                    "episodes": list(raw.get("episodes") or [])[-self.EPISODE_LIMIT:],
                }
        except (OSError, ValueError):
            pass
        return {"turns": [], "notes": [], "episodes": []}

    def _save(self):
        try:
            _atomic_json_write(self.path, self.data)
        except OSError as e:
            log.debug("Beyin hafızası yazılamadı: %s", e)

    def add_turn(self, question, answer, channel="terminal", now=None):
        ts = float(time.time() if now is None else now)
        with self._lock:
            turns = self.data.setdefault("turns", [])
            turns.append({
                "ts": round(ts, 1),
                "channel": str(channel or "terminal")[:20],
                "q": str(question or "")[:500],
                "a": str(answer or "")[:600],
            })
            self.data["turns"] = turns[-self.HISTORY_LIMIT:]
            self._save()

    def recent_turns(self, limit=6, max_age_s=None, now=None):
        ts = float(time.time() if now is None else now)
        ttl = self.HISTORY_TTL_S if max_age_s is None else float(max_age_s)
        with self._lock:
            valid = [t for t in self.data.get("turns", []) if (ts - float(t.get("ts", 0))) <= ttl]
            if len(valid) != len(self.data.get("turns", [])):
                self.data["turns"] = valid
                self._save()
            return list(valid[-limit:])

    def clear_conversation(self):
        with self._lock:
            self.data["turns"] = []
            self._save()

    def add_note(self, text, now=None):
        clean = " ".join(str(text or "").split())[:280]
        if not clean:
            return False, "Boş not eklenemedi."
        ts = float(time.time() if now is None else now)
        with self._lock:
            notes = self.data.setdefault("notes", [])
            if any(n.get("text", "").casefold() == clean.casefold() for n in notes):
                return False, "Bu not zaten beyin hafızasında kayıtlı."
            notes.append({"ts": round(ts), "text": clean})
            self.data["notes"] = notes[-self.NOTE_LIMIT:]
            self._save()
        return True, f"Beyin hafızasına kaydedildi: {clean}"

    def remove_note(self, index_1based):
        with self._lock:
            notes = self.data.setdefault("notes", [])
            idx = int(index_1based) - 1
            if idx < 0 or idx >= len(notes):
                return False, "Geçersiz not numarası."
            removed = notes.pop(idx)
            self._save()
        return True, f"Not silindi: {removed.get('text', '')}"

    def list_notes(self):
        with self._lock:
            return [dict(n) for n in self.data.get("notes", [])]

    def add_episode(self, kind, text, now=None):
        clean = " ".join(str(text or "").split())[:260]
        if not clean:
            return
        ts = float(time.time() if now is None else now)
        with self._lock:
            eps = self.data.setdefault("episodes", [])
            eps.append({
                "ts": round(ts),
                "time": time.strftime("%H:%M", time.localtime(ts)),
                "kind": str(kind or "olay")[:30],
                "text": clean,
            })
            self.data["episodes"] = eps[-self.EPISODE_LIMIT:]
            self._save()

    def recent_episodes(self, limit=8):
        with self._lock:
            return [dict(e) for e in self.data.get("episodes", [])[-limit:]]

    def context_block(self, now=None):
        parts = []
        notes = self.list_notes()
        if notes:
            parts.append("Kalıcı kullanıcı notları: " + " | ".join(n["text"] for n in notes[-6:]))
        eps = self.recent_episodes(limit=4)
        if eps:
            parts.append("Son sistem olayları: " + "; ".join(f"[{e['time']}] {e['text']}" for e in eps))
        turns = self.recent_turns(limit=6, now=now)
        if turns:
            conv = "".join(f"[{t['channel']}] Kullanıcı: {t['q']}\nMek: {t['a'][:350]}\n" for t in turns)
            parts.append("Önceki konuşma (tüm kanallar, bağlamdır):\n" + conv.rstrip())
        return "\n".join(parts)


def mcp_status(claude_json_path=None, mcp_bin=None):
    cpath = claude_json_path or os.path.join(HOME, ".claude.json")
    bin_path = mcp_bin or os.path.join(HOME, ".local", "bin", "mek-mcp")
    installed_bin = os.access(bin_path, os.X_OK)
    clients = []
    if os.path.isfile(cpath):
        try:
            with open(cpath, encoding="utf-8") as fh:
                d = json.load(fh)
            if isinstance(d.get("mcpServers"), dict) and "mek" in d["mcpServers"]:
                clients.append("Claude Code (~/.claude.json)")
        except (OSError, ValueError):
            pass
    antigravity_mcp = os.path.join(HOME, ".gemini", "antigravity", "mcp_config.json")
    if os.path.isfile(antigravity_mcp):
        try:
            with open(antigravity_mcp, encoding="utf-8") as fh:
                d = json.load(fh)
            if isinstance(d.get("mcpServers"), dict) and "mek" in d["mcpServers"]:
                clients.append("Antigravity (~/.gemini/antigravity/mcp_config.json)")
        except (OSError, ValueError):
            pass
    return {"binary_ready": installed_bin, "bin_path": bin_path, "registered_clients": clients}


def install_mcp_config(claude_json_path=None, mcp_bin=None):
    """Mevcut ~/.claude.json ayarlarını koruyarak `mek` MCP sunucusunu güvenle ekler."""
    cpath = claude_json_path or os.path.join(HOME, ".claude.json")
    bin_path = mcp_bin or os.path.join(HOME, ".local", "bin", "mek-mcp")
    if not os.path.isfile(cpath):
        data = {}
    else:
        try:
            with open(cpath, encoding="utf-8") as fh:
                raw = fh.read()
            data = json.loads(raw) if raw.strip() else {}
            if not isinstance(data, dict):
                return False, "~/.claude.json beklenmeyen biçimde; değişiklik yapılmadı."
            with open(cpath + ".mek-bak", "w", encoding="utf-8") as bak:
                bak.write(raw)
        except (OSError, ValueError) as e:
            return False, f"~/.claude.json okunamadı: {e}"

    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        return False, "~/.claude.json içindeki mcpServers sözlük değil; dokunulmadı."
    servers["mek"] = {"command": bin_path, "args": []}
    _atomic_json_write(cpath, data)
    return True, f"Mek MCP sunucusu kaydedildi ({cpath} -> {bin_path})."


def discover_ai_engines(snap=None, cfg=None, check_ports=True, home=None):
    """Mac'teki tüm yapay zekâ motorlarının canlı envanteri ve durum haritası."""
    home = home or HOME
    cfg = cfg or {}
    procs = getattr(snap, "procs", None)
    if procs is None:
        procs = []
        for p in psutil.process_iter(["pid", "name", "exe", "cpu_percent", "memory_info"]):
            try:
                inf = p.info
                mi = inf.get("memory_info")
                procs.append((inf["pid"], inf.get("name") or "", inf.get("exe") or "", inf.get("cpu_percent") or 0.0, mi.rss if mi else 0))
            except (psutil.Error, OSError):
                pass

    # 1. Apple Foundation Models
    fm = foundation_llm.status()

    # 2. Ollama
    ol = ollama_catalog() if check_ports else {"reachable": False, "all": [], "chat": [], "embed": [], "loaded": []}

    # 3. Alptuguide AI Yığını
    ag_paths = cleaner.alptuguide_paths(home)
    slots_path = os.path.join(ag_paths["data_real"], "run", "slots.json")
    ag_ops, ag_mem_gb = ctx.alptuguide_slots(slots_path)
    studio_up = _tcp_open("127.0.0.1", 7878) if check_ports else False
    mlx_up = _tcp_open("127.0.0.1", 11435) if check_ports else False

    # 4. Claude Code & Desktop + Antigravity / Gemini
    claude_procs = [r for r in procs if re.search(r"(?:^|/)(?:claude|Claude)(?:\b|$)", (r[2] or r[1] or ""))]
    agy_procs = [r for r in procs if re.search(r"Antigravity|agy", (r[2] or r[1] or ""), re.I)]
    claude_ram_gb = round(sum(r[4] for r in claude_procs) / (1024 ** 3), 2)
    agy_ram_gb = round(sum(r[4] for r in agy_procs) / (1024 ** 3), 2)
    gemini_ready = bool(cfg.get("gemini_api_key") or config.secret("gemini_api_key"))

    # 5. Siri & App Intents + MCP
    siri_app = os.path.isdir("/Applications/Mek.app")
    mcp = mcp_status(
        claude_json_path=os.path.join(home, ".claude.json"),
        mcp_bin=os.path.join(home, ".local", "bin", "mek-mcp"),
    )

    active_count = sum([
        1 if fm.get("available") else 0,
        1 if ol.get("reachable") else 0,
        1 if (ag_ops or studio_up or mlx_up) else 0,
        1 if claude_procs else 0,
        1 if agy_procs else 0,
        1 if siri_app else 0,
    ])

    return {
        "active_count": active_count,
        "apple_fm": fm,
        "ollama": ol,
        "alptuguide": {
            "installed": os.path.isdir(ag_paths["data_real"]),
            "cep_installed": os.path.isdir(ag_paths["cep_dir"]),
            "studio_server": studio_up,
            "mlx_brain_server": mlx_up,
            "active_slots": ag_ops,
            "reserved_gb": ag_mem_gb,
        },
        "claude": {
            "cli_installed": os.path.isfile(os.path.join(home, ".local", "bin", "claude")),
            "running_procs": len(claude_procs),
            "ram_gb": claude_ram_gb,
        },
        "antigravity_gemini": {
            "cli_installed": os.path.isfile(os.path.join(home, ".local", "bin", "agy")),
            "running_procs": len(agy_procs),
            "ram_gb": agy_ram_gb,
            "gemini_byok_ready": gemini_ready,
        },
        "siri": {"mek_app": siri_app, "socket_ready": os.path.exists(config.SOCKET_PATH)},
        "mcp": mcp,
    }


def prepare_workload(mek, target="alptuguide", need_gb=16.0):
    """Ağır bir AI/kurgu iş yükü başlatılmadan önce RAM, P-core, Scratch ve fanları hazırlar."""
    target_l = str(target or "alptuguide").lower().strip()
    actions = []
    snap = getattr(mek, "snap", None)

    # 1. Hedef LLM değilse boştaki Ollama modellerini indir
    if target_l != "llm" and getattr(mek, "llm_ram", None):
        info = mek.llm_ram.inspect_snapshot(snap, check_ollama=True)
        if info.get("ollama_cpu", 0.0) < 8.0 and info.get("ollama_models"):
            unloaded = []
            for m in info["ollama_models"]:
                mname = m.get("name") or m.get("model")
                if mname and llm_ram.ollama_unload(mname):
                    unloaded.append(mname)
            if unloaded:
                actions.append(f"boştaki Ollama indirildi ({', '.join(unloaded)})")

    # 2. P-core Tier-0 + Ultra-Scratch hazırlığı
    if hasattr(mek, "services") and mek.services:
        mek.services.force_focus_mode(snap)
        actions.append("Tier-0 P-core ve arka plan yalıtımı açıldı")
        us = getattr(mek.services, "ultra_scratch", None)
        if us and us.ensure_mounted():
            st = us.status_dict()
            if st.get("used_mb", 0.0) >= 512.0 or (snap and getattr(snap, "pressure", 1) >= 2):
                freed = us.trim_if_pressured(pressure=2, mem_pct=getattr(snap, "mem_pct", 0.0) if snap else 0.0)
                if freed:
                    actions.append(f"Ultra-Scratch'tan {freed / (1024 ** 2):.0f} MB açıldı")
            actions.append("Ultra-Scratch RAM-Disk hazır")
        tf = getattr(mek.services, "thermal_fan", None)
        if tf:
            tel = tf.telemetry()
            if (tel.get("peak_c") or 0) >= 66.0 or (tel.get("ssd_c") or 0) >= 58.0:
                tf.set_mode("performans")
                actions.append("fan ön-soğutma etkinleştirildi")

    # 3. Bellek bütçesini güncelle
    if snap is not None and getattr(snap, "exes", None) and getattr(mek, "memory_budget", None):
        extra = round(max(float(need_gb or 0.0), float(getattr(snap, "alptuguide_mem_gb", 0.0) or 0.0)), 2)
        mek.memory_budget.tick(snap.exes, extra_reserve_gb=extra)
        actions.append(f"bellek rezervi güncellendi (+{extra:.0f} GB)")

    vm = psutil.virtual_memory()
    avail_gb = round(vm.available / (1024 ** 3), 1)
    pressure = ctx.memory_pressure()
    if getattr(mek, "brain", None):
        mek.brain.memory.add_episode("hazirlik", f"{target_l} için hazırlandı (boş RAM ~{avail_gb:.1f} GB)")
    return {
        "target": target_l,
        "available_gb": avail_gb,
        "pressure": pressure,
        "actions": actions,
        "summary": f"{target_l} için sistem hazır: {', '.join(actions)}. Kullanılabilir birleşik bellek ~{avail_gb:.1f} GB (baskı seviyesi {pressure}).",
    }


class MekBrain:
    """Mek'in merkezi orkestrasyon beyni."""

    def __init__(self, mek=None, memory_path=None):
        self.mek = mek
        self.memory = BrainMemory(path=memory_path)

    def status(self, snap=None, check_ports=True):
        s = snap if snap is not None else (getattr(self.mek, "snap", None) if self.mek else None)
        cfg = getattr(self.mek, "cfg", {}) if self.mek else config.load()
        engines = discover_ai_engines(snap=s, cfg=cfg, check_ports=check_ports)
        return {
            "engines": engines,
            "notes_count": len(self.memory.list_notes()),
            "recent_episodes": self.memory.recent_episodes(limit=6),
            "recent_turns": len(self.memory.recent_turns()),
        }

    def format_status(self, snap=None):
        st = self.status(snap=snap, check_ports=True)
        e = st["engines"]
        fm = e["apple_fm"]
        ol = e["ollama"]
        ag = e["alptuguide"]
        cl = e["claude"]
        agv = e["antigravity_gemini"]
        mcp = e["mcp"]

        lines = [
            f"Mek Birleşik Beyin ({e['active_count']} aktif motor/köprü):",
            f"• Apple Foundation Models: {'Hazır (cihaz içi, 0 ek RAM)' if fm['available'] else 'Kapalı (' + fm.get('reason', '') + ')'}",
        ]
        if ol["reachable"]:
            loaded_txt = f", VRAM'de: {', '.join(ol['loaded'])}" if ol["loaded"] else ", VRAM boş"
            chat_txt = ", ".join(ol["chat"]) if ol["chat"] else "yok"
            emb_txt = ", ".join(ol["embed"]) if ol["embed"] else "yok"
            lines.append(f"• Ollama (11434): Aktif | Sohbet: {chat_txt} | Embed: {emb_txt}{loaded_txt}")
        else:
            lines.append("• Ollama (11434): Kapalı")

        slots_txt = (
            f"{len(ag['active_slots'])} aktif işçi ({ag['reserved_gb']:.1f} GB)"
            if ag["active_slots"] else "boşta (0 işçi)"
        )
        srv_txt = []
        if ag["studio_server"]:
            srv_txt.append("Studio:7878")
        if ag["mlx_brain_server"]:
            srv_txt.append("MLX:11435")
        lines.append(
            f"• Alptuguide AI: {'Kurulu' if ag['installed'] else 'Yok'} | Yuvalar: {slots_txt} | "
            f"Sunucular: {', '.join(srv_txt) if srv_txt else 'uykuda'}"
        )
        lines.append(
            f"• Claude Code/App: {cl['running_procs']} süreç ({cl['ram_gb']:.1f} GB) | "
            f"Antigravity/Gemini: {agv['running_procs']} süreç ({agv['ram_gb']:.1f} GB), "
            f"BYOK {'hazır' if agv['gemini_byok_ready'] else 'yok'}"
        )
        clients = ", ".join(mcp["registered_clients"]) if mcp["registered_clients"] else "henüz kayıtlı istemci yok (`mek mcp kur`)"
        lines.append(
            f"• Siri App Intents: {'Hazır' if e['siri']['mek_app'] else 'Eksik'} | "
            f"MCP Sunucusu: {'Hazır' if mcp['binary_ready'] else 'Eksik'} ({clients})"
        )
        notes = self.memory.list_notes()
        if notes:
            lines.append("• Hafıza Notları: " + " | ".join(f"{i + 1}) {n['text']}" for i, n in enumerate(notes[-4:])))
        if st["recent_episodes"]:
            eps = " | ".join(f"[{ep['time']}] {ep['text']}" for ep in st["recent_episodes"][-3:])
            lines.append("• Son Olaylar: " + eps)
        return "\n".join(lines)
