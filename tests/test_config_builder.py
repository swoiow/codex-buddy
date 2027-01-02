"""Behavioral and native-artifact contract tests for the local config builder."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codex_buddy.config_builder import transaction
from codex_buddy.config_builder.cli import create_source
from codex_buddy.config_builder.compiler import compile_blueprint
from codex_buddy.config_builder.model import (
    NS,
    RESOURCE,
    Blueprint,
    DocumentInput,
    Layout,
    Section,
    merge,
    read_toml,
)
from codex_buddy.config_builder.render import render
from codex_buddy.config_builder.toml_codec import dump_toml


ROOT = Path(__file__).resolve().parents[1]


class RenderTests(unittest.TestCase):
    def test_missing_and_blank_skip_entire_section(self):
        layout = Layout((Section("one", "{{ a }}", "## A"), Section("two", "{{ b }}", "## B")))
        value = render(layout, DocumentInput("x", {"a": "Hello", "b": "  "}))
        self.assertEqual(value.text, "## A\n\nHello\n")
        self.assertEqual(value.included, ("one",))
        self.assertEqual(value.omitted, ("two",))

    def test_new_section_and_multiple_placeholders(self):
        layout = Layout((Section("new", "{{ body }}: {{ detail }}", "## {{ title }}"),))
        self.assertEqual(
            render(
                layout, DocumentInput("x", {"title": "Heading", "body": "X", "detail": "Y"})
            ).text,
            "## Heading\n\nX: Y\n",
        )

    def test_partial_section_rejected(self):
        layout = Layout((Section("new", "{{ a }} {{ b }}"),))
        with self.assertRaisesRegex(ValueError, "partial section"):
            render(layout, DocumentInput("x", {"a": "X"}))

    def test_required_section_rejected(self):
        layout = Layout((Section("privacy", "{{ privacy }}"),))
        with self.assertRaisesRegex(ValueError, "required section"):
            render(layout, DocumentInput("x", {}), ("privacy",))

    def test_unknown_value_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown rendering keys"):
            render(Layout((Section("x", "{{ value }}"),)), DocumentInput("x", {"typo": "X"}))

    def test_values_are_not_recursively_evaluated(self):
        result = render(
            Layout((Section("x", "{{ value }}"),)),
            DocumentInput("x", {"value": "literal {{ not_a_variable }}"}),
        )
        self.assertEqual(result.text, "literal {{ not_a_variable }}\n")

    def test_invalid_template_rejected(self):
        with self.assertRaisesRegex(ValueError, "Invalid placeholder"):
            render(Layout((Section("x", "{{ unsafe.expression }}"),)), DocumentInput("x", {}))


class BuilderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        create_source(self.source, RESOURCE)
        host = "windows" if os.name == "nt" else "posix"
        self.edit("shared.toml", lambda d: d[NS].update(target_platform=host))
        if host == "windows":
            self.edit(
                "shared.toml",
                lambda d: d["config"]["permissions"]["non-codex-workspace"]["filesystem"].update(
                    {":root": "read"}
                ),
            )
        self.home = self.root / "home"
        self.out = self.root / "review"
        self.catalog = self.root / "glm.json"
        self.catalog.write_bytes(b'{"models":[{"slug":"glm-5.2"}]}\r\n')
        self.overrides = {"glm": self.catalog}

    def edit(self, filename, fn):
        path = self.source / filename
        data = read_toml(path)
        fn(data)
        path.write_bytes(dump_toml(data, False, multiline=True))

    def generate(self):
        transaction.build(self.source, self.home, self.out, self.overrides)

    def native(self, name):
        return read_toml(self.home / name)

    def test_build_check_apply_boundary_and_sections(self):
        self.generate()
        self.assertEqual([p.name for p in self.out.iterdir()], ["plan.json"])
        self.assertFalse(self.home.exists())
        plan, files = transaction.check(self.out)
        self.assertNotIn("model-catalogs/glm.json", files)
        self.assertEqual(plan["catalog_references"], {"glm": str(self.catalog)})
        self.assertIn("privacy", plan["sections"]["AGENTS.gpt.md"]["omitted"])
        self.assertIn("privacy", plan["sections"]["AGENTS.glm.md"]["included"])
        self.assertFalse(self.home.exists())
        transaction.apply(self.out)
        self.assertEqual(
            self.native("glm.config.toml")["model_catalog_json"], self.catalog.as_posix()
        )
        self.assertFalse((self.home / "model-catalogs").exists())
        self.assertEqual(self.catalog.read_bytes(), b'{"models":[{"slug":"glm-5.2"}]}\r\n')

    def test_policy_and_instruction_boundaries(self):
        self.edit("glm.toml", lambda d: d["config"].update(features={"memories": True}))
        self.generate()
        transaction.apply(self.out)
        common = self.native("config.toml")
        gpt = merge(common, self.native("gpt.config.toml"))
        glm = merge(common, self.native("glm.config.toml"))
        self.assertTrue(gpt["features"]["memories"])
        self.assertFalse(glm["features"]["memories"])
        self.assertFalse(glm["memories"]["use_memories"])
        self.assertFalse(glm["memories"]["generate_memories"])
        self.assertTrue(gpt["mcp_servers"]["gad-mem"]["enabled"])
        self.assertFalse(glm["mcp_servers"]["gad-mem"]["enabled"])
        self.assertEqual(set(gpt["mcp_servers"]), set(glm["mcp_servers"]))
        self.assertNotIn("model_catalog_json", gpt)
        for id, cfg in (("gpt", gpt), ("glm", glm)):
            self.assertEqual(
                cfg["developer_instructions"], (self.home / f"AGENTS.{id}.md").read_text()
            )
            self.assertEqual(
                Path(cfg["model_instructions_file"]).read_text(),
                (self.home / f"instructions/{id}.md").read_text(),
            )
            self.assertNotIn(NS, cfg)

    def test_native_profile_materializes_only_overridden_mcp_servers(self):
        self.edit(
            "shared.toml",
            lambda d: d["config"]["mcp_servers"].update(
                local={
                    "command": "local-tool",
                    "args": ["serve"],
                    "enabled": True,
                    "env": {"ROOT": "workspace", "MODE": "default"},
                },
                remote={"url": "https://example.invalid/mcp", "enabled": True},
                inherited={"command": "unchanged-tool"},
            ),
        )
        self.edit(
            "glm.toml",
            lambda d: d["config"].update(
                mcp_servers={
                    "local": {"env": {"MODE": "restricted"}},
                    "remote": {"enabled": False},
                }
            ),
        )
        blueprint = Blueprint.read(self.source)
        expected = {}
        for profile in blueprint.profiles:
            overlay = merge(profile.config, profile.policy.enforce)
            effective = merge(blueprint.shared, overlay)
            expected[profile.id] = effective["mcp_servers"]

        self.generate()
        transaction.check(self.out)
        transaction.apply(self.out)
        common = self.native("config.toml")
        for profile in blueprint.profiles:
            native = self.native(f"{profile.id}.config.toml")
            overridden = merge(profile.config, profile.policy.enforce)["mcp_servers"]
            self.assertEqual(
                native["mcp_servers"],
                {name: expected[profile.id][name] for name in overridden},
            )
            self.assertEqual(merge(common, native)["mcp_servers"], expected[profile.id])

    def test_missing_security_section_fails(self):
        self.edit("glm.toml", lambda d: d[NS]["agents"]["md"]["glm"].pop("privacy"))
        with self.assertRaisesRegex(ValueError, "required section missing: privacy"):
            self.generate()

    def test_new_section_requires_only_data(self):
        self.edit(
            "templates.toml",
            lambda d: d["agents"]["sections"].update(
                extra={"heading": "## Extra", "body": "{{ new_value }}"}
            ),
        )
        self.edit(
            "shared.toml", lambda d: d[NS]["agents"]["md"]["shared"].update(new_value="New rule")
        )
        self.generate()
        transaction.apply(self.out)
        self.assertIn("## Extra\n\nNew rule", (self.home / "AGENTS.md").read_text())
        self.assertNotIn("## Extra", (self.home / "AGENTS.gpt.md").read_text())

    def test_new_profile_requires_only_data(self):
        self.edit("shared.toml", lambda d: d[NS]["profiles"].append("mimo"))
        profile = read_toml(self.source / "glm.toml")
        profile["config"]["model"] = "mimo-v2.5"
        for key in ("agents", "instruction"):
            mapping = profile[NS][key]["md"] if key == "agents" else profile[NS][key]
            mapping["${model}"] = mapping.pop("glm")
        (self.source / "mimo.toml").write_bytes(dump_toml(profile, False, multiline=True))
        catalog = self.root / "mimo.json"
        catalog.write_text('{"models":[{"slug":"mimo-v2.5"}]}')
        self.overrides["mimo"] = catalog
        self.generate()
        transaction.apply(self.out)
        self.assertEqual(self.native("mimo.config.toml")["model"], "mimo-v2.5")
        self.assertTrue((self.home / "AGENTS.mimo-v2.5.md").exists())
        self.assertTrue((self.home / "instructions/mimo-v2.5.md").exists())
        self.assertEqual(self.native("mimo.config.toml")["model_catalog_json"], catalog.as_posix())
        self.assertFalse((self.home / "model-catalogs").exists())

    def test_new_policy_requires_only_data(self):
        self.edit(
            "policies.toml",
            lambda d: d["policies"].update(
                native_simple={
                    "provider": "native",
                    "catalog": "forbidden",
                    "enforce": {"features": {"memories": False}},
                }
            ),
        )
        self.edit("gpt.toml", lambda d: d[NS].update(policy="native_simple"))
        self.generate()
        transaction.apply(self.out)
        self.assertFalse(self.native("gpt.config.toml")["features"]["memories"])

    def test_empty_instruction_keeps_native(self):
        self.edit("gpt.toml", lambda d: d[NS].update(instruction={"gpt": {}}))
        self.generate()
        transaction.apply(self.out)
        self.assertNotIn("model_instructions_file", self.native("gpt.config.toml"))
        self.assertFalse((self.home / "instructions/gpt.md").exists())

    def test_shared_default_and_explicit_empty(self):
        self.edit(
            "shared.toml", lambda d: d[NS].update(instruction={"shared": {"role": "Shared role"}})
        )
        self.edit("gpt.toml", lambda d: d[NS].pop("instruction"))
        self.edit("glm.toml", lambda d: d[NS].update(instruction={"glm": {}}))
        self.generate()
        transaction.apply(self.out)
        self.assertIn("Shared role", (self.home / "instructions/gpt.md").read_text())
        self.assertNotIn("model_instructions_file", self.native("glm.config.toml"))

    def test_catalog_bad_slug(self):
        self.catalog.write_text('{"models":[{"slug":"other"}]}')
        with self.assertRaisesRegex(ValueError, "selected model"):
            self.generate()

    def test_catalog_forbidden(self):
        self.overrides["gpt"] = self.catalog
        with self.assertRaisesRegex(ValueError, "forbids"):
            self.generate()

    def test_required_catalog_missing_no_plan(self):
        self.overrides.clear()
        with self.assertRaises(ValueError):
            self.generate()
        self.assertFalse(self.out.exists())
        self.assertFalse(self.home.exists())

    def test_optional_catalog_does_not_create_reference(self):
        self.edit(
            "policies.toml", lambda d: d["policies"]["third-party"].update(catalog="optional")
        )
        self.overrides.clear()
        self.generate()
        plan, files = transaction.check(self.out)
        self.assertNotIn("model_catalog_json", plan["configs"]["glm.config.toml"])
        self.assertEqual(plan["catalog_references"], {})
        self.assertNotIn("model-catalogs/glm.json", files)

    def test_catalog_drift_blocks_apply_without_copy(self):
        self.generate()
        self.catalog.write_text('{"models":[{"slug":"glm-5.2","context_window":1234}]}')
        with self.assertRaises(ValueError):
            transaction.apply(self.out)
        self.assertFalse(self.home.exists())
        self.assertFalse((self.out / "backups").exists())

    def windows_target(self, backend="elevated", root_read=False, shared_builtin=False):
        def update(d):
            d[NS]["target_platform"] = "windows"
            config = d["config"]
            config["windows"] = {"sandbox": backend}
            fs = config["permissions"]["non-codex-workspace"]["filesystem"]
            fs.pop(":root", None)
            if root_read:
                fs[":root"] = "read"
            if shared_builtin:
                config["default_permissions"] = ":workspace"

        self.edit("shared.toml", update)

    def test_windows_elevated_default_profile_rejected_prewrite(self):
        self.windows_target()
        with self.assertRaises(ValueError):
            self.generate()
        self.assertFalse(self.home.exists())
        self.assertFalse(self.out.exists())

    def test_windows_elevated_selected_profile_rejected_even_with_shared_builtin(self):
        self.windows_target(shared_builtin=True)
        with self.assertRaises(ValueError):
            self.generate()
        self.assertFalse(self.out.exists())

    def test_windows_elevated_explicit_root_read_preserves_denies(self):
        self.windows_target(root_read=True)
        self.generate()
        plan, _ = transaction.check(self.out)
        fs = plan["configs"]["config.toml"]["permissions"]["non-codex-workspace"]["filesystem"]
        self.assertEqual(fs[":root"], "read")
        self.assertEqual(fs[":workspace_roots"]["**/.env"], "deny")
        self.assertFalse(self.home.exists())

    def test_windows_unelevated_rejects_deny(self):
        self.windows_target(backend="unelevated", root_read=True)
        with self.assertRaises(ValueError):
            self.generate()
        self.assertFalse(self.out.exists())

    def test_windows_mxc_does_not_apply_elevated_root_requirement(self):
        self.windows_target(backend="mxc")
        self.generate()
        plan, _ = transaction.check(self.out)
        self.assertNotIn(
            ":root",
            plan["configs"]["config.toml"]["permissions"]["non-codex-workspace"]["filesystem"],
        )
        self.assertFalse(self.home.exists())

    def test_windows_target_inferred_from_explicit_backend(self):
        self.windows_target()
        self.edit("shared.toml", lambda d: d[NS].pop("target_platform"))
        with self.assertRaises(ValueError):
            self.generate()
        self.assertFalse(self.out.exists())

    def test_third_party_policy_rejects_builtin_or_legacy_mode(self):
        for override in (
            {"default_permissions": ":workspace"},
            {"sandbox_mode": "workspace-write"},
        ):
            with self.subTest(override=override):
                self.edit("glm.toml", lambda d: d["config"].update(override))
                with self.assertRaises(ValueError):
                    self.generate()
                self.assertFalse(self.out.exists())

    def test_provider_policy_cannot_set_platform_permissions(self):
        self.edit(
            "policies.toml",
            lambda d: d["policies"]["third-party"]["enforce"].update(
                default_permissions="non-codex-workspace"
            ),
        )
        with self.assertRaises(ValueError):
            self.generate()
        self.assertFalse(self.out.exists())
        self.assertFalse(self.home.exists())

    def test_cross_target_apply_rejected_before_home_creation(self):
        target = "posix" if os.name == "nt" else "windows"
        if target == "windows":
            self.windows_target(root_read=True)
        else:
            self.edit("shared.toml", lambda d: d[NS].update(target_platform=target))
        self.generate()
        with self.assertRaises(ValueError):
            transaction.apply(self.out)
        self.assertFalse(self.home.exists())

    def test_unknown_policy(self):
        self.edit("glm.toml", lambda d: d[NS].update(policy="unknown"))
        with self.assertRaisesRegex(ValueError, "unknown policy"):
            self.generate()

    def test_template_drift_requires_rebuild(self):
        self.generate()
        self.edit(
            "templates.toml",
            lambda d: d["agents"]["sections"]["title"].update(body="# Changed {{ title }}"),
        )
        with self.assertRaisesRegex(ValueError, "Plan or source changed"):
            transaction.apply(self.out)

    def test_policy_drift_requires_rebuild(self):
        self.generate()
        self.edit(
            "policies.toml",
            lambda d: d["policies"]["native-memory"]["enforce"]["features"].update(memories=False),
        )
        with self.assertRaisesRegex(ValueError, "Plan or source changed"):
            transaction.apply(self.out)

    def test_plan_edit_requires_rebuild(self):
        self.generate()
        p = self.out / "plan.json"
        data = json.loads(p.read_text())
        data["documents"]["AGENTS.md"] = "tampered"
        p.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "Plan or source changed"):
            transaction.check(self.out)

    def test_destination_drift_rejected(self):
        self.generate()
        self.home.mkdir()
        (self.home / "config.toml").write_text("different")
        with self.assertRaisesRegex(ValueError, "Destination changed"):
            transaction.apply(self.out)

    def test_restore_backup_idempotent(self):
        self.home.mkdir()
        (self.home / "auth.json").write_text("unmanaged fixture")
        (self.home / "config.toml").write_text("# original")
        self.generate()
        transaction.apply(self.out)
        transaction.apply(self.out)
        self.assertEqual(len(list((self.out / "backups").glob("*/config.toml"))), 1)
        self.assertEqual(
            next((self.out / "backups").glob("*/config.toml")).read_text(), "# original"
        )
        self.assertEqual((self.home / "auth.json").read_text(), "unmanaged fixture")

    def test_apply_lock_blocks_parallel_writer(self):
        self.generate()
        self.home.mkdir()
        lock = self.home / ".buddy-config.apply.lock"
        lock.write_text("another process")
        with self.assertRaisesRegex(ValueError, "Another apply"):
            transaction.apply(self.out)
        self.assertEqual(lock.read_text(), "another process")
        self.assertFalse((self.home / "config.toml").exists())
        lock.unlink()
        transaction.apply(self.out)
        self.assertFalse(lock.exists())

    def test_rollback(self):
        self.generate()
        original = transaction.replace
        count = 0

        def failing(path, blob):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError("simulated")
            original(path, blob)

        with patch.object(transaction, "replace", side_effect=failing):
            with self.assertRaisesRegex(OSError, "simulated"):
                transaction.apply(self.out)
        self.assertEqual([p for p in self.home.rglob("*") if p.is_file()], [])
        transaction.apply(self.out)

    def test_profile_document_collision(self):
        def change(d):
            for mapping in (d[NS]["agents"]["md"], d[NS]["instruction"]):
                mapping["GPT"] = mapping.pop("glm")

        self.edit("glm.toml", change)
        with self.assertRaisesRegex(ValueError, "collision|collide"):
            self.generate()

    def test_unsafe_document_key(self):
        self.edit(
            "glm.toml",
            lambda d: d[NS]["agents"]["md"].update({"../../bad": d[NS]["agents"]["md"].pop("glm")}),
        )
        with self.assertRaisesRegex(ValueError, "unsafe identifier"):
            self.generate()

    def test_catalog_in_place(self):
        dest = self.home / "model-catalogs/glm.json"
        dest.parent.mkdir(parents=True)
        dest.write_bytes(self.catalog.read_bytes())
        transaction.build(self.source, self.home, self.out, {})
        transaction.apply(self.out)
        transaction.check(self.out)
        self.assertEqual(dest.read_bytes(), self.catalog.read_bytes())

    def test_import_native_keeps_config_and_only_source_files(self):
        self.generate()
        transaction.apply(self.out)
        config = self.native("config.toml")
        config["mcp_servers"]["custom"] = {"command": "local-tool", "enabled": False}
        (self.home / "config.toml").write_bytes(dump_toml(config))
        dest = self.root / "imported"
        create_source(dest, RESOURCE, self.home)
        self.assertEqual(
            {p.name for p in dest.iterdir()},
            {"shared.toml", "gpt.toml", "glm.toml", "templates.toml", "policies.toml"},
        )
        self.assertEqual(
            read_toml(dest / "shared.toml")["config"]["mcp_servers"]["custom"]["command"],
            "local-tool",
        )

    def test_nonempty_agents_override_rejected(self):
        self.home.mkdir()
        (self.home / "AGENTS.override.md").write_text("overrides")
        with self.assertRaisesRegex(ValueError, "shadow"):
            self.generate()

    def test_public_scaffold(self):
        dest = self.root / "public"
        create_source(dest, RESOURCE)
        data = read_toml(dest / "shared.toml")
        data[NS]["target_platform"] = "posix"
        (dest / "shared.toml").write_bytes(dump_toml(data, False, multiline=True))
        blueprint = Blueprint.read(dest)
        result = compile_blueprint(blueprint, self.home, self.overrides)
        self.assertIn("gpt.config.toml", result.configs)
        self.assertEqual(
            result.configs["glm.config.toml"]["model_catalog_json"], self.catalog.as_posix()
        )

    def test_deterministic_plan(self):
        self.generate()
        other = self.root / "other"
        transaction.build(self.source, self.home, other, self.overrides)
        self.assertEqual((self.out / "plan.json").read_bytes(), (other / "plan.json").read_bytes())

    def test_import_module_does_not_dispatch_cli(self):
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        result = subprocess.run(
            [sys.executable, "-B", "-c", "import codex_buddy.config_builder.__main__"],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_help_reads_bundled_contract_without_touching_home(self):
        command = [sys.executable, "-B", "-m", "codex_buddy.config_builder"]
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "CODEX_HOME": str(self.home)}
        before = set(self.root.iterdir())
        result = subprocess.run(
            command + ["help"],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, (RESOURCE / "OPERATOR-GUIDE.md").read_text("utf-8"))
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertFalse(self.home.exists())
        short = subprocess.run(
            command + ["--help"],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(short.returncode, 0, short.stderr)
        self.assertNotEqual(short.stdout, result.stdout)
        self.assertFalse(self.home.exists())

    def test_cli_end_to_end(self):
        command = [sys.executable, "-B", "-m", "codex_buddy.config_builder"]
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        for args in (
            [
                "build",
                "--source",
                str(self.source),
                "--home",
                str(self.home),
                "--out",
                str(self.out),
                "--catalog",
                f"glm={self.catalog}",
            ],
            ["check", "--out", str(self.out)],
            ["apply", "--out", str(self.out)],
        ):
            result = subprocess.run(command + args, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.home / "config.toml").is_file())


if __name__ == "__main__":
    unittest.main()
