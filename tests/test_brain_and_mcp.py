# -*- coding: utf-8 -*-
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "jarvisd"))
import brain  # noqa: E402
import mcp_server  # noqa: E402


class BrainAndMcpTests(unittest.TestCase):
    def test_brain_memory_cross_channel_notes_and_episodes(self):
        with tempfile.TemporaryDirectory() as td:
            mpath = os.path.join(td, "brain_memory.json")
            mem = brain.BrainMemory(path=mpath)
            mem.add_turn("Alptuguide ne kadar?", "91 GB kullanıyor.", channel="siri", now=1000.0)
            mem.add_turn("Temizle", "Önbellek temizlendi.", channel="terminal", now=1010.0)
            ok, _ = mem.add_note("Render öncesi Ollama modellerini indir")
            self.assertTrue(ok)
            mem.add_episode("temizlik", "2.9 GB boşaldı", now=1020.0)

            reloaded = brain.BrainMemory(path=mpath)
            turns = reloaded.recent_turns(limit=5, now=1050.0)
            self.assertEqual(len(turns), 2)
            self.assertEqual(turns[0]["channel"], "siri")
            self.assertEqual(len(reloaded.list_notes()), 1)
            ctx_blk = reloaded.context_block(now=1050.0)
            self.assertIn("Render öncesi Ollama modellerini indir", ctx_blk)
            self.assertIn("[siri]", ctx_blk)
            self.assertIn("2.9 GB boşaldı", ctx_blk)

            ok_rm, _ = reloaded.remove_note(1)
            self.assertTrue(ok_rm)
            self.assertEqual(reloaded.list_notes(), [])

    def test_ollama_catalog_separates_embed_and_chat_models(self):
        fake_tags = {"models": [{"name": "bge-m3:latest"}, {"name": "qwen3:14b"}]}
        with patch.object(brain, "_http_get_json", return_value=fake_tags), \
             patch.object(brain.llm_ram, "ollama_loaded_models", return_value=[{"name": "bge-m3:latest"}]):
            cat = brain.ollama_catalog()
            self.assertTrue(cat["reachable"])
            self.assertEqual(cat["embed"], ["bge-m3:latest"])
            self.assertEqual(cat["chat"], ["qwen3:14b"])
            self.assertEqual(brain.pick_ollama_chat_model(cat["chat"]), "qwen3:14b")

    def test_mcp_jsonrpc_initialize_list_and_call(self):
        init_resp = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init_resp["result"]["protocolVersion"], "2024-11-05")

        list_resp = mcp_server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in list_resp["result"]["tools"]}
        self.assertTrue({"mek_brain_status", "mek_storage_report", "mek_prepare_workload", "mek_memory_notes"}.issubset(names))

        def fake_sock(cmd, timeout=30):
            if cmd == "status_json":
                return json.dumps({"profile": "normal", "cpu": 12.0})
            if cmd == "brain_json":
                return json.dumps({"engines": {"active_count": 3}})
            if cmd.startswith("hazırla "):
                return "alptuguide için sistem hazır"
            return "ok"

        call_resp = mcp_server.handle_request(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "mek_prepare_workload", "arguments": {"workload": "alptuguide", "need_gb": 20}}},
            sock_caller=fake_sock,
        )
        text = call_resp["result"]["content"][0]["text"]
        self.assertIn("alptuguide için sistem hazır", text)

    def test_install_mcp_config_preserves_existing_keys(self):
        with tempfile.TemporaryDirectory() as td:
            cpath = os.path.join(td, "claude.json")
            with open(cpath, "w", encoding="utf-8") as f:
                json.dump({"numStartups": 42, "mcpServers": {"other": {"command": "x"}}}, f)
            ok, _ = brain.install_mcp_config(claude_json_path=cpath, mcp_bin="/tmp/mek-mcp")
            self.assertTrue(ok)
            updated = json.load(open(cpath, encoding="utf-8"))
            self.assertEqual(updated["numStartups"], 42)
            self.assertIn("other", updated["mcpServers"])
            self.assertEqual(updated["mcpServers"]["mek"]["command"], "/tmp/mek-mcp")


if __name__ == "__main__":
    unittest.main()
