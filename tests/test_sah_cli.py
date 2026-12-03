import importlib.machinery
import importlib.util
import inspect
import io
import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path


def _load_sah():
    path = Path(__file__).resolve().parents[1] / "sah" / "sah"
    loader = importlib.machinery.SourceFileLoader("sah_cli", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module   # inspect finds a class's source through it
    loader.exec_module(module)
    return module


class SahCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sah = _load_sah()

    def test_hub_tools_says_who_is_wired_to_the_mcp_server(self):
        # The Integrations page tells people whether an agent has the tools.
        for item in self.sah.INTEGRATIONS:
            source = "".join(inspect.getsource(c) for c in type(item).__mro__
                             if c not in (object, self.sah.Integration))
            self.assertEqual(item.hub_tools, "mcp_url()" in source, item.name)

    def test_opencode_modalities_for_qwen_multimodal_model(self):
        self.assertEqual(
            self.sah._opencode_input_modalities_for("unsloth/Qwen3.6-27B-NVFP4"),
            ["text", "image", "video", "pdf"],
        )

    def test_opencode_modalities_for_text_model(self):
        self.assertEqual(
            self.sah._opencode_input_modalities_for("meta-llama/Llama-3.3-70B"),
            ["text"],
        )

    def test_codex_modalities_for_qwen_multimodal_model(self):
        self.assertEqual(
            self.sah._codex_input_modalities_for("unsloth/Qwen3.6-27B-NVFP4"),
            ["text", "image"],
        )

    def test_model_efforts_reach_codex_droid_and_opencode(self):
        model = self.sah.Model({"id": "q", "reasoning": {
            "efforts": ["none", "low", "medium", "xhigh"], "default": "xhigh"}})
        self.assertEqual([lvl["effort"] for lvl in self.sah.codex_levels(model)],
                         ["none", "low", "medium", "xhigh"])
        self.assertEqual(model.default_effort_in(self.sah.CODEX_EFFORTS), "xhigh")
        # Droid has no xhigh: its nearest word.
        self.assertEqual(model.default_effort_in(self.sah.DROID_EFFORTS), "high")
        self.assertEqual(self.sah.OpenCode.entry(model)["variants"]["low"], {"reasoningEffort": "low"})

    def test_a_model_without_efforts_offers_none(self):
        model = self.sah.Model({"id": "m"})
        self.assertEqual(self.sah.codex_levels(model), [])
        self.assertIsNone(model.default_effort_in(self.sah.DROID_EFFORTS))
        self.assertNotIn("variants", self.sah.OpenCode.entry(model))

    def test_split_codex_exec_prompt_keeps_options(self):
        exec_args, prompt = self.sah._split_codex_exec_prompt(
            [
                "--skip-git-repo-check",
                "--sandbox",
                "read-only",
                "--image",
                "/tmp/test.png",
                "Read this image",
            ]
        )

        self.assertEqual(prompt, "Read this image")
        self.assertEqual(
            exec_args,
            [
                "--skip-git-repo-check",
                "--sandbox",
                "read-only",
                "--image",
                "/tmp/test.png",
            ],
        )

    def test_normalize_passthrough_strips_separator_only(self):
        self.assertEqual(self.sah._normalize_passthrough(["--", "--help"]), ["--help"])
        self.assertEqual(self.sah._normalize_passthrough(["run", "hello"]), ["run", "hello"])

    def test_claude_desktop_requires_explicit_lifecycle_action(self):
        class Args:
            install = False
            restore = False
            status = False
            no_restart = True

        with mock.patch.object(self.sah, "_cd_paths", return_value={}):
            with self.assertRaises(SystemExit) as ctx:
                self.sah.cmd_claude_desktop(Args())

        self.assertIn("--install", str(ctx.exception))

    def test_integrations_lists_lifecycle_commands(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", new=out):
            self.sah.cmd_integrations(None)

        text = out.getvalue()
        self.assertIn("Integration", text)
        self.assertIn("Mode", text)
        self.assertIn("sah qwen --install", text)
        self.assertIn("sah claude-desktop --restore", text)
        self.assertRegex(text, r"hermes\s+CLI\s+.*persistent\s+sah hermes\s+sah hermes --install")
        self.assertRegex(text, r"pi\s+CLI\s+.*persistent\s+sah pi\s+sah pi --install")

    def test_hermes_install_rewrites_only_the_model_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            cfg = home / ".hermes" / "config.yaml"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(
                "model:\n  default: anthropic/claude-opus-4.6\n  provider: auto\n"
                "toolsets:\n- hermes-cli\n"
            )

            old_config_dir = self.sah.CONFIG_DIR
            self.sah.CONFIG_DIR = Path(tmp) / "config" / "sah"
            try:
                with mock.patch.object(self.sah.Path, "home", return_value=home):
                    with mock.patch.object(self.sah, "api_base", return_value="http://hub/v1"):
                        with mock.patch("sys.stdout", new=io.StringIO()):
                            self.sah._install_hermes_global("Qwen/Qwen3.6-27B-FP8")

                            text = cfg.read_text()
                            self.assertIn("default: Qwen/Qwen3.6-27B-FP8", text)
                            self.assertIn("base_url: http://hub/v1", text)
                            self.assertIn("toolsets:\n- hermes-cli", text)

                            self.sah._restore_client_file("hermes", cfg)
                        self.assertIn("anthropic/claude-opus-4.6", cfg.read_text())
            finally:
                self.sah.CONFIG_DIR = old_config_dir

    def test_toml_validation_rejects_invalid_config(self):
        with self.assertRaises(SystemExit) as ctx:
            self.sah._validate_toml_text('model = "ok"\n[broken\n', Path("/tmp/config.toml"))

        self.assertIn("invalid TOML", str(ctx.exception))

    def test_codex_profile_merge_preserves_existing_toml(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = home / ".codex" / "config.toml"
            cfg.parent.mkdir(parents=True)
            cfg.write_text('model = "existing"\n\n[profiles.work]\nmodel = "other"\n')

            with mock.patch.object(self.sah.Path, "home", return_value=home):
                with mock.patch.object(self.sah, "api_base", return_value="http://hub/v1"):
                    self.sah._ensure_codex_profile()

            text = cfg.read_text()
            parsed = self.sah.tomllib.loads(text)
            self.assertEqual(parsed["model"], "existing")
            self.assertEqual(parsed["profiles"]["work"]["model"], "other")
            self.assertEqual(parsed["profiles"]["sah"]["model_provider"], "sah")
            self.assertEqual(parsed["model_providers"]["sah"]["base_url"], "http://hub/v1/")

    def test_codex_pdf_prompt_augmentation(self):
        with mock.patch.object(
            self.sah,
            "_pdf_attachments_for_text",
            return_value=["[Extracted PDF text]\nPDF SECRET CODE: ORBIT-531"],
        ):
            out = self.sah._augment_codex_pdf_text("Read /tmp/example.pdf")

        self.assertIn("Read the extracted PDF text below", out)
        self.assertNotIn("/tmp/example.pdf", out)
        self.assertIn("PDF SECRET CODE: ORBIT-531", out)

    def test_qwen_global_install_and_restore_existing_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            config = Path(tmp) / "config"
            settings = home / ".qwen" / "settings.json"
            settings.parent.mkdir(parents=True)
            original = {"$version": 3, "model": {"name": "qwen-default"}}
            settings.write_text(json.dumps(original) + "\n")

            old_config_dir = self.sah.CONFIG_DIR
            self.sah.CONFIG_DIR = config / "sah"
            try:
                with mock.patch.object(self.sah.Path, "home", return_value=home):
                    with mock.patch.object(self.sah, "api_base", return_value="http://hub/v1"):
                        with mock.patch("sys.stdout", new=io.StringIO()):
                            self.sah._install_qwen_global("Qwen/Qwen3.6-27B-FP8")
                            installed = json.loads(settings.read_text())
                            self.assertEqual(installed["security"]["auth"]["selectedType"], "openai")
                            self.assertEqual(installed["env"]["OPENAI_API_KEY"], "sah")
                            self.assertEqual(installed["model"]["name"], "Qwen/Qwen3.6-27B-FP8")
                            self.assertTrue((config / "sah" / "qwen-settings.backup.json").is_file())

                            self.sah._restore_qwen_global()
                        self.assertEqual(json.loads(settings.read_text()), original)
            finally:
                self.sah.CONFIG_DIR = old_config_dir

    def test_qwen_global_restore_removes_settings_created_by_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            config = Path(tmp) / "config"
            settings = home / ".qwen" / "settings.json"

            old_config_dir = self.sah.CONFIG_DIR
            self.sah.CONFIG_DIR = config / "sah"
            try:
                with mock.patch.object(self.sah.Path, "home", return_value=home):
                    with mock.patch.object(self.sah, "api_base", return_value="http://hub/v1"):
                        with mock.patch("sys.stdout", new=io.StringIO()):
                            self.sah._install_qwen_global("Qwen/Qwen3.6-27B-FP8")
                            self.assertTrue(settings.is_file())
                            self.sah._restore_qwen_global()
                        self.assertFalse(settings.exists())
            finally:
                self.sah.CONFIG_DIR = old_config_dir

    def test_generic_client_backup_restore_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config" / "sah"
            target = Path(tmp) / "client.json"
            target.write_text('{"before": true}\n')
            old_config_dir = self.sah.CONFIG_DIR
            self.sah.CONFIG_DIR = config
            try:
                self.sah._backup_client_file_once("client", target)
                target.write_text('{"after": true}\n')
                with mock.patch("sys.stdout", new=io.StringIO()):
                    self.sah._restore_client_file("client", target)
                self.assertEqual(target.read_text(), '{"before": true}\n')
                self.assertFalse((config / "client-settings.backup.json").exists())
            finally:
                self.sah.CONFIG_DIR = old_config_dir

    def test_openclaw_profile_paths_are_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with mock.patch.object(self.sah.Path, "home", return_value=home):
                config_path, legacy_path = self.sah._openclaw_config_paths(profile="sah")

        self.assertEqual(config_path, home / ".openclaw-sah" / "openclaw.json")
        self.assertEqual(legacy_path, home / ".openclaw-sah" / "clawdbot.json")

    def test_pi_models_config_registers_hub_provider(self):
        with mock.patch.object(self.sah, "api_base", return_value="http://hub/v1"):
            config = self.sah._pi_models_config(
                "unsloth/Qwen3.6-27B-NVFP4", {"max_model_len": 262144}
            )

        provider = config["providers"]["sah"]
        self.assertEqual(provider["baseUrl"], "http://hub/v1")
        self.assertEqual(provider["api"], "openai-completions")
        # reasoning_effort is what turns thinking on for Hub models — without
        # it they emit zero reasoning tokens, so pi must be allowed to send it.
        self.assertTrue(provider["compat"]["supportsReasoningEffort"])
        self.assertTrue(provider["models"][0]["reasoning"])
        self.assertFalse(provider["compat"]["supportsDeveloperRole"])
        model = provider["models"][0]
        self.assertEqual(model["id"], "unsloth/Qwen3.6-27B-NVFP4")
        self.assertEqual(model["input"], ["text", "image"])
        self.assertEqual(model["contextWindow"], 262144)

    def test_pi_models_config_keeps_other_providers(self):
        base = {"providers": {"ollama": {"baseUrl": "http://localhost:11434/v1"}}}
        with mock.patch.object(self.sah, "api_base", return_value="http://hub/v1"):
            config = self.sah._pi_models_config("meta-llama/Llama-3.3-70B", {}, base)

        self.assertIn("ollama", config["providers"])
        self.assertEqual(config["providers"]["sah"]["models"][0]["input"], ["text"])

    def test_pi_install_and_restore_round_trips_both_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            agent = home / ".pi" / "agent"
            agent.mkdir(parents=True)
            (agent / "settings.json").write_text('{"theme": "light"}\n')

            old_config_dir = self.sah.CONFIG_DIR
            self.sah.CONFIG_DIR = Path(tmp) / "config" / "sah"
            try:
                with mock.patch.dict(self.sah.os.environ, {}, clear=False):
                    self.sah.os.environ.pop("PI_CODING_AGENT_DIR", None)
                    with mock.patch.object(self.sah.Path, "home", return_value=home):
                        with mock.patch.object(self.sah, "api_base", return_value="http://hub/v1"):
                            with mock.patch("sys.stdout", new=io.StringIO()):
                                self.sah._install_pi_global("Qwen/Qwen3.6-27B-FP8", {})

                                settings = json.loads((agent / "settings.json").read_text())
                                self.assertEqual(settings["defaultProvider"], "sah")
                                self.assertEqual(settings["defaultModel"], "Qwen/Qwen3.6-27B-FP8")
                                self.assertEqual(settings["theme"], "light")
                                self.assertTrue((agent / "models.json").is_file())

                                self.sah._restore_pi_global()

                            # settings.json existed before, models.json did not.
                            self.assertEqual(
                                (agent / "settings.json").read_text(), '{"theme": "light"}\n'
                            )
                            self.assertFalse((agent / "models.json").exists())
            finally:
                self.sah.CONFIG_DIR = old_config_dir


    # ---------------------------------------------------- Hub address refresh
    #
    # The saved candidate list goes stale on its own: the Hub's LAN IP moves
    # with its DHCP lease, and a laptop carries a tunnel/Tailscale address back
    # onto the Hub's own LAN. Both are only fixable by asking the Hub, which is
    # what these cover.

    def _connect_reply(self, client_local):
        return {
            "candidates": [
                {"url": "https://hub.example.com", "scope": "remote"},
                {"url": "http://spark.local:9000", "scope": "lan"},
                {"url": "http://spark.tailnet.ts.net:9000", "scope": "vpn"},
                {"url": "http://192.168.3.219:9000", "scope": "lan"},
            ],
            "client_local": client_local,
        }

    def _refresh(self, tmp, saved, reply, alive, base=None):
        """Refresh from `base` — the address hub_url() found answering."""
        config = Path(tmp) / "hub"
        config.write_text("".join(f"{u}\n" for u in saved))
        old = self.sah.CONFIG_FILE
        self.sah.CONFIG_FILE = config
        try:
            with mock.patch.object(
                self.sah.urllib.request, "urlopen",
                return_value=io.BytesIO(json.dumps(reply).encode()),
            ), mock.patch.object(
                self.sah, "_is_alive", side_effect=lambda u, timeout=1.5: u in alive
            ):
                chosen = self.sah._refresh_candidates(base or saved[0])
        finally:
            self.sah.CONFIG_FILE = old
        return chosen, config.read_text().split()

    def test_refresh_promotes_lan_addresses_for_a_local_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            chosen, saved = self._refresh(
                tmp,
                ["https://hub.example.com"],
                self._connect_reply(client_local=True),
                alive={"http://spark.local:9000", "https://hub.example.com"},
            )
        # Reached over the tunnel, told it is on the Hub's LAN: switch now, and
        # keep the tunnel as a fallback for when it leaves again.
        self.assertEqual(chosen, "http://spark.local:9000")
        self.assertEqual(saved[:2],
                         ["http://spark.local:9000", "http://192.168.3.219:9000"])
        self.assertIn("https://hub.example.com", saved)

    def test_refresh_keeps_the_working_address_first_for_a_remote_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            chosen, saved = self._refresh(
                tmp,
                ["https://hub.example.com"],
                self._connect_reply(client_local=False),
                alive={"https://hub.example.com"},
            )
        # From outside, a .local name is not slower — it is unreachable, and
        # probing it would cost a timeout on every single command.
        self.assertEqual(chosen, "https://hub.example.com")
        self.assertEqual(saved[0], "https://hub.example.com")

    def test_refresh_drops_a_stale_ip_and_learns_the_current_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            chosen, saved = self._refresh(
                tmp,
                ["http://192.168.3.16:9000", "http://spark.tailnet.ts.net:9000"],
                self._connect_reply(client_local=True),
                alive={"http://spark.local:9000"},
                # The old lease is gone, so hub_url() fell through to the
                # Tailscale name; that is what the refresh is handed.
                base="http://spark.tailnet.ts.net:9000",
            )
        self.assertEqual(chosen, "http://spark.local:9000")
        self.assertNotIn("http://192.168.3.16:9000", saved)
        self.assertIn("http://192.168.3.219:9000", saved)

    def test_refresh_leaves_the_saved_list_alone_when_the_hub_cannot_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "hub"
            config.write_text("http://spark.local:9000\n")
            old = self.sah.CONFIG_FILE
            self.sah.CONFIG_FILE = config
            try:
                with mock.patch.object(
                    self.sah.urllib.request, "urlopen",
                    side_effect=self.sah.urllib.error.URLError("offline"),
                ):
                    chosen = self.sah._refresh_candidates("http://spark.local:9000")
            finally:
                self.sah.CONFIG_FILE = old
            self.assertEqual(chosen, "http://spark.local:9000")
            self.assertEqual(config.read_text(), "http://spark.local:9000\n")


if __name__ == "__main__":
    unittest.main()


class DefaultModelTests(unittest.TestCase):
    """sah opens each harness on the Hub's default: the starred model, else the biggest."""

    @classmethod
    def setUpClass(cls):
        cls.sah = _load_sah()

    def test_a_starred_model_comes_first(self):
        models = [{"id": "big", "params_b": 122}, {"id": "small", "params_b": 4, "favorite": True}]
        self.assertEqual([m["id"] for m in self.sah.default_first(models)], ["small", "big"])

    def test_without_a_star_the_biggest_comes_first(self):
        models = [{"id": "small", "params_b": 4}, {"id": "big", "params_b": 122}]
        self.assertEqual([m["id"] for m in self.sah.default_first(models)], ["big", "small"])
