#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mek MCP Sunucusu (JSON-RPC 2.0 over stdio — protocolVersion 2024-11-05).

Claude Code, Antigravity ve diğer MCP uyumlu AI ajanlarının Mek'in donanım, depolama,
Alptuguide koordinasyonu ve ortak beyin hafızası yeteneklerine doğrudan erişmesini sağlar.
"""
import json
import os
import socket
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import brain  # noqa: E402
import cleaner  # noqa: E402
import config  # noqa: E402
import disk_health  # noqa: E402
import mole_tools  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "mek-system-brain-mcp", "version": "0.3.0"}

TOOLS = [
    {
        "name": "mek_brain_status",
        "description": "Mac donanım (CPU/GPU/RAM/Takas, sıcaklık, fan RPM, NVMe SMART/TBW) ve tüm AI motorlarının (Apple FM, Ollama, Alptuguide slots, Claude, Gemini, Siri) canlı durumunu döner.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "mek_storage_report",
        "description": "Boş disk alanı, Alptuguide 91 GB + CEP kırılımı, yaratıcı uygulama önbellekleri, NVMe aşınma/TBW ve kazanılabilir temizlik alanını raporlar.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "mek_storage_clean",
        "description": "Güvenli önbellek temizliği veya kuru tarama (dry-run) çalıştırır; Alptuguide modelleri, kütüphane, stil, hafıza ve aktif projeler korunur.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tier": {"type": "string", "enum": ["gunluk", "haftalik"], "default": "gunluk"},
                "dry_run": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "mek_prepare_workload",
        "description": "Alptuguide, Premiere, Resolve veya yerel LLM işi başlatmadan önce boştaki Ollama modellerini indirip P-core Tier-0, Ultra-Scratch ve belleği hazırlar.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workload": {"type": "string", "enum": ["alptuguide", "premiere", "resolve", "llm"], "default": "alptuguide"},
                "need_gb": {"type": "number", "default": 16},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "mek_performance_optimize",
        "description": "Tek adımlı sistem performans optimizasyonu uygular ve isteğe bağlı fan kipini ayarlar.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "fan_mode": {"type": "string", "enum": ["sessiz", "otomatik", "performans"]},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "mek_memory_notes",
        "description": "Tüm AI kanalları (Siri, terminal, menü, MCP) arasında paylaşılan Mek beyin hafızası notlarını listeler, ekler veya siler.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "add", "remove"], "default": "list"},
                "note": {"type": "string"},
                "index": {"type": "integer"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "mek_ask",
        "description": "Mek'in doğal dil asistan beynine doğrudan Türkçe soru veya komut iletir.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string"},
            },
            "required": ["question"],
            "additionalProperties": False,
        },
    },
    {
        "name": "mek_mole_audit",
        "description": "Mole v1.76.0 denetimleri: pasif proje artıkları (projects), kurulum dosyaları (installers), evrensel uygulamalar (universal_slim), bozuk tercih plistleri (broken_plists) veya Touch ID sudo durumu (touchid).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["projects", "installers", "universal_slim", "broken_plists", "touchid"]},
            },
            "required": ["mode"],
            "additionalProperties": False,
        },
    },
    {
        "name": "mek_mole_clean",
        "description": "Pasif proje artıklarını (projects), eski kurulum dosyalarını (installers) veya bozuk plistleri (broken_plists) güvenle Çöp Sepeti'ne taşır.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "enum": ["projects", "installers", "broken_plists"]},
                "dry_run": {"type": "boolean", "default": True},
            },
            "required": ["target"],
            "additionalProperties": False,
        },
    },
]


def _query_daemon(cmd, timeout=90):
    sock_path = config.SOCKET_PATH
    if not os.path.exists(sock_path):
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(sock_path)
            s.sendall((cmd.strip() + "\n").encode("utf-8"))
            s.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                buf = s.recv(4096)
                if not buf:
                    break
                chunks.append(buf)
        return b"".join(chunks).decode("utf-8", "ignore").strip()
    except OSError:
        return None


def execute_tool(name, args=None, sock_caller=None):
    args = args if isinstance(args, dict) else {}
    call = sock_caller or _query_daemon

    if name == "mek_brain_status":
        status_raw = call("status_json", timeout=15)
        brain_raw = call("brain_json", timeout=15)
        if status_raw and brain_raw:
            try:
                return {"status": json.loads(status_raw), "brain": json.loads(brain_raw)}
            except ValueError:
                pass
        return {
            "daemon_online": False,
            "brain": brain.MekBrain().status(check_ports=True),
            "disk": disk_health.apfs_headroom(),
            "nvme": disk_health.nvme_wear_stats(),
        }

    if name == "mek_storage_report":
        raw = call("depolama_json", timeout=120)
        if raw:
            try:
                return json.loads(raw)
            except ValueError:
                pass
        return cleaner.storage_report()

    if name == "mek_storage_clean":
        tier = args.get("tier", "gunluk")
        if tier not in ("gunluk", "haftalik"):
            tier = "gunluk"
        if args.get("dry_run"):
            c = cleaner.Cleaner(dry=True, tier=tier)
            c.kurgu()
            c.yapay_zeka()
            c.ai_ajanlar()
            c.uygulamalar()
            if tier == "haftalik":
                c.klonla()
                c.gelistirici()
                c.kalintilar()
            return {"dry_run": True, "tier": tier, "freed_bytes": c.freed, "total_gb": round(sum(c.freed.values()) / 1e9, 2)}
        cmd = "temizle derin" if tier == "haftalik" else "temizle"
        res = call(cmd, timeout=30)
        return {"ok": bool(res), "message": res or "Mek servisi şu an çevrimdışı; temizlik başlatılamadı."}

    if name == "mek_prepare_workload":
        wl = str(args.get("workload", "alptuguide")).lower()
        need_gb = float(args.get("need_gb", 16) or 16)
        res = call(f"hazırla {wl} {need_gb:g}", timeout=45)
        if res:
            return {"ok": True, "message": res}
        return {"ok": False, "message": "Mek servisi şu an çevrimdışı; doğrudan hazırlık yapılamadı."}

    if name == "mek_performance_optimize":
        out = []
        res = call("performans", timeout=30)
        if res:
            out.append(res)
        fan = args.get("fan_mode")
        if fan in ("sessiz", "otomatik", "performans"):
            fres = call(f"fan {fan}", timeout=15)
            if fres:
                out.append(fres)
        return {"ok": bool(out), "message": " ".join(out) if out else "Mek servisi çevrimdışı."}

    if name == "mek_memory_notes":
        action = str(args.get("action", "list")).lower()
        mem = brain.BrainMemory()
        if action == "add":
            ok, msg = mem.add_note(args.get("note", ""))
            return {"ok": ok, "message": msg}
        if action == "remove":
            ok, msg = mem.remove_note(args.get("index", 0))
            return {"ok": ok, "message": msg}
        return {"notes": mem.list_notes(), "episodes": mem.recent_episodes(limit=10)}

    if name == "mek_ask":
        q = str(args.get("question", "")).strip()
        if not q:
            return {"ok": False, "error": "Soru boş olamaz."}
        res = call(f"sor [mcp] {q}", timeout=120)
        return {"ok": bool(res), "reply": res or "Mek servisi çevrimdışı."}

    if name == "mek_mole_audit":
        mode = str(args.get("mode", "")).lower()
        if mode == "projects":
            return mole_tools.scan_project_artifacts()
        if mode == "installers":
            return mole_tools.scan_installers()
        if mode == "universal_slim":
            return mole_tools.scan_universal_apps()
        if mode == "broken_plists":
            return mole_tools.lint_broken_preferences(dry_run=True)
        if mode == "touchid":
            return mole_tools.touchid_status()
        raise KeyError(f"Geçersiz audit modu: {mode}")

    if name == "mek_mole_clean":
        target = str(args.get("target", "")).lower()
        dry = bool(args.get("dry_run", True))
        if target == "projects":
            return mole_tools.purge_project_artifacts(apply=not dry)
        if target == "installers":
            return mole_tools.clean_installers(min_age_days=14, apply=not dry)
        if target == "broken_plists":
            return mole_tools.lint_broken_preferences(dry_run=dry)
        raise KeyError(f"Geçersiz temizlik hedefi: {target}")

    raise KeyError(f"Bilinmeyen araç: {name}")


def handle_request(req, sock_caller=None):
    if not isinstance(req, dict):
        return None
    rid = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tname = params.get("name")
        targs = params.get("arguments") or {}
        try:
            payload = execute_tool(tname, targs, sock_caller=sock_caller)
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "isError": False,
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                },
            }
        except KeyError as e:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": str(e)}}
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": str(e)}],
                },
            }
    if rid is not None:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return None


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        resp = handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
