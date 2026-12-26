"""Exercise role resolution through its command-line interface."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
RESOLVER = (
    ROOT
    / "plugins/dev-core/skills/codex-collab/scripts/resolve_execution_role.py"
)


class ExecutionRoleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="execution-role-fixture-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.capabilities = self.write_json(
            "capabilities.json",
            {
                "can_select_model": True,
                "can_select_effort": True,
                "models": {
                    "gpt-5.6-sol": ["low", "medium", "high"],
                    "gpt-6.3-astra": ["medium", "high", "xhigh"],
                    "gpt-6.2-sol": ["medium", "high"],
                    "gpt-6-luna": ["high", "max"],
                },
            },
        )
        self.profile = self.write_json(
            "profile.json",
            {
                "schema_version": 1,
                "parent_recommendation": {
                    "model": "gpt-6.3-astra",
                    "reasoning_effort": "high",
                },
                "roles": {
                    "implementer": {
                        "model": "gpt-5.6-sol",
                        "reasoning_effort": "medium",
                        "write_policy": "scoped-write",
                    },
                    "reviewer": {
                        "model": "gpt-6.3-astra",
                        "reasoning_effort": "high",
                        "write_policy": "read-only",
                    },
                },
            },
        )

    def write_json(self, name, value):
        path = self.directory / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def run_resolver(self, *arguments, cwd=None):
        return subprocess.run(
            ["python3", str(RESOLVER), *arguments],
            cwd=cwd or self.directory,
            capture_output=True,
            text=True,
            timeout=5,
        )

    def assert_rejected(self, result):
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr.strip())

    def test_bundled_parent_recommends_astra_high(self):
        profile = json.loads((RESOLVER.parent.parent / "assets/execution-profile.json").read_text())
        self.assertEqual(profile["parent_recommendation"],
                         {"model": "gpt-6.3-astra", "reasoning_effort": "high"})

    def test_bundled_researcher_resolves_to_astra_medium_read_only(self):
        result = self.run_resolver("--role", "researcher", "--capabilities", str(self.capabilities))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "role": "researcher", "model": "gpt-6.3-astra", "reasoning_effort": "medium",
            "write_policy": "read-only", "fork_turns": "none",
        })

    def test_legacy_custom_profile_does_not_inherit_bundled_researcher(self):
        for override in ([], ["--model", "gpt-6.3-astra", "--effort", "high"]):
            with self.subTest(override=override):
                result = self.run_resolver("--role", "researcher", "--capabilities", str(self.capabilities),
                                           "--profile", str(self.profile), *override)
                self.assert_rejected(result)
                self.assertIn("profile does not define role: researcher", result.stderr)

    def test_custom_researcher_and_explicit_override_preserve_read_only(self):
        profile = json.loads(self.profile.read_text())
        profile["roles"]["researcher"] = {"model": "gpt-6-luna", "reasoning_effort": "high",
                                         "write_policy": "read-only"}
        self.profile.write_text(json.dumps(profile))
        for override, expected in (([], ("gpt-6-luna", "high")),
                                   (["--model", "gpt-5.6-sol", "--effort", "low"],
                                    ("gpt-5.6-sol", "low"))):
            with self.subTest(override=override):
                result = self.run_resolver("--role", "researcher", "--capabilities", str(self.capabilities),
                                           "--profile", str(self.profile), *override)
                self.assertEqual(result.returncode, 0, result.stderr)
                output = json.loads(result.stdout)
                self.assertEqual((output["model"], output["reasoning_effort"]), expected)
                self.assertEqual(output["write_policy"], "read-only")

    def test_researcher_unavailable_model_or_effort_never_falls_back(self):
        for models, message in (({"gpt-6-luna": ["medium", "high"]},
                                 "model is unavailable: gpt-6.3-astra"),
                                ({"gpt-6.3-astra": ["high"], "gpt-6-luna": ["medium"]},
                                 "effort is unavailable for gpt-6.3-astra: medium")):
            with self.subTest(models=models):
                capabilities = self.write_json("research-capabilities.json", {
                    "can_select_model": True, "can_select_effort": True, "models": models})
                result = self.run_resolver("--role", "researcher", "--capabilities", str(capabilities))
                self.assert_rejected(result)
                self.assertIn(message, result.stderr)

    def test_custom_researcher_missing_model_does_not_fall_back_to_reviewer(self):
        profile = json.loads(self.profile.read_text())
        profile["roles"]["researcher"] = {"model": "gpt-6-luna", "reasoning_effort": "high",
                                         "write_policy": "read-only"}
        self.profile.write_text(json.dumps(profile))
        capabilities = self.write_json("no-research-model.json", {
            "can_select_model": True, "can_select_effort": True,
            "models": {"gpt-6.3-astra": ["high"]}})
        result = self.run_resolver("--role", "researcher", "--capabilities", str(capabilities),
                                   "--profile", str(self.profile))
        self.assert_rejected(result)
        self.assertIn("model is unavailable: gpt-6-luna", result.stderr)

    def test_optional_researcher_is_validated_when_present(self):
        for value in (None, {"model": "gpt-5.6-sol", "reasoning_effort": "medium",
                             "write_policy": "scoped-write"}):
            with self.subTest(value=value):
                profile = json.loads(self.profile.read_text())
                profile["roles"]["researcher"] = value
                path = self.write_json("bad-researcher.json", profile)
                result = self.run_resolver("--role", "implementer", "--capabilities", str(self.capabilities),
                                           "--profile", str(path))
                self.assert_rejected(result)
                self.assertIn("researcher", result.stderr)

    def test_bundled_implementer_defaults_resolve_to_astra_medium_spawn_request(self):
        result = self.run_resolver(
            "--role",
            "implementer",
            "--capabilities",
            str(self.capabilities),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "role": "implementer",
                "model": "gpt-6.3-astra",
                "reasoning_effort": "medium",
                "write_policy": "scoped-write",
                "fork_turns": "none",
            },
        )

    def test_bundled_implementer_allows_explicit_sol_medium(self):
        result = self.run_resolver(
            "--role",
            "implementer",
            "--capabilities",
            str(self.capabilities),
            "--model",
            "gpt-6.2-sol",
            "--effort",
            "medium",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "role": "implementer",
                "model": "gpt-6.2-sol",
                "reasoning_effort": "medium",
                "write_policy": "scoped-write",
                "fork_turns": "none",
            },
        )

    def test_bundled_implementation_presets_select_model_and_inherit_write_policy(self):
        profile = json.loads((RESOLVER.parent.parent / "assets/execution-profile.json").read_text())
        self.assertEqual(profile["schema_version"], 1)
        self.assertEqual(profile["implementation_presets"], {
            "routine": {"model": "gpt-6-luna", "reasoning_effort": "high"},
            "bounded": {"model": "gpt-6-luna", "reasoning_effort": "max"},
            "complex": {"model": "gpt-6.3-astra", "reasoning_effort": "high"},
        })
        for preset, model, effort in (
            ("routine", "gpt-6-luna", "high"),
            ("bounded", "gpt-6-luna", "max"),
            ("complex", "gpt-6.3-astra", "high"),
        ):
            with self.subTest(preset=preset):
                result = self.run_resolver("--role", "implementer", "--preset", preset,
                                           "--capabilities", str(self.capabilities))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {
                    "role": "implementer", "model": model, "reasoning_effort": effort,
                    "write_policy": "scoped-write", "fork_turns": "none",
                })

    def test_custom_profile_preset_is_selected_without_bundled_merging(self):
        missing = self.run_resolver("--role", "implementer", "--profile", str(self.profile),
                                    "--preset", "routine", "--capabilities", str(self.capabilities))
        self.assert_rejected(missing)
        self.assertIn("profile does not define implementation preset: routine", missing.stderr)
        profile = json.loads(self.profile.read_text())
        profile["implementation_presets"] = {
            "local": {"model": "gpt-6.3-astra", "reasoning_effort": "xhigh"}}
        self.profile.write_text(json.dumps(profile))
        result = self.run_resolver("--role", "implementer", "--profile", str(self.profile),
                                   "--preset", "local", "--capabilities", str(self.capabilities))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "role": "implementer", "model": "gpt-6.3-astra", "reasoning_effort": "xhigh",
            "write_policy": "scoped-write", "fork_turns": "none",
        })
        for preset in ("routine", "bounded"):
            with self.subTest(preset=preset):
                result = self.run_resolver("--role", "implementer", "--profile", str(self.profile),
                                           "--preset", preset, "--capabilities", str(self.capabilities))
                self.assert_rejected(result)
                self.assertIn(f"profile does not define implementation preset: {preset}", result.stderr)

    def test_preset_requires_implementer_and_disallows_explicit_overrides(self):
        for role in ("reviewer", "researcher"):
            with self.subTest(role=role):
                result = self.run_resolver("--role", role, "--preset", "routine",
                                           "--capabilities", str(self.capabilities))
                self.assert_rejected(result)
                self.assertIn("--preset requires implementer role", result.stderr)
        for override in (("--model", "gpt-6.2-sol"), ("--effort", "high"),
                         ("--model", "gpt-6.2-sol", "--effort", "high")):
            with self.subTest(override=override):
                result = self.run_resolver("--role", "implementer", "--preset", "routine",
                                           "--capabilities", str(self.capabilities), *override)
                self.assert_rejected(result)
                self.assertIn("--preset cannot be combined with --model or --effort", result.stderr)

    def test_preset_selection_checks_only_selected_model_and_effort(self):
        luna_only = self.write_json("luna-only.json", {
            "can_select_model": True, "can_select_effort": True,
            "models": {"gpt-6-luna": ["high", "max"]},
        })
        result = self.run_resolver("--role", "implementer", "--preset", "bounded",
                                   "--capabilities", str(luna_only))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["reasoning_effort"], "max")
        no_luna = self.write_json("no-luna.json", {
            "can_select_model": True, "can_select_effort": True,
            "models": {"gpt-6.3-astra": ["medium", "high"]},
        })
        result = self.run_resolver("--role", "implementer", "--preset", "bounded",
                                   "--capabilities", str(no_luna))
        self.assert_rejected(result)
        self.assertIn("model is unavailable: gpt-6-luna", result.stderr)
        no_max = self.write_json("no-max.json", {
            "can_select_model": True, "can_select_effort": True,
            "models": {"gpt-6-luna": ["high"]},
        })
        result = self.run_resolver("--role", "implementer", "--preset", "bounded",
                                   "--capabilities", str(no_max))
        self.assert_rejected(result)
        self.assertIn("effort is unavailable for gpt-6-luna: max", result.stderr)
        profile = json.loads(self.profile.read_text())
        profile["implementation_presets"] = {
            "unsupported": {"model": "gpt-6-luna", "reasoning_effort": "ultra"}}
        profile_path = self.write_json("unsupported-preset.json", profile)
        result = self.run_resolver("--role", "implementer", "--preset", "unsupported",
                                   "--profile", str(profile_path),
                                   "--capabilities", str(self.capabilities))
        self.assert_rejected(result)
        self.assertIn("effort is unavailable for gpt-6-luna: ultra", result.stderr)

    def test_malformed_implementation_presets_rejected_even_if_unused(self):
        bad_mappings = (None, [], "routine", {"": {"model": "gpt-6-luna", "reasoning_effort": "high"}},
                        {"   ": {"model": "gpt-6-luna", "reasoning_effort": "high"}},
                        {"routine": None}, {"routine": []},
                        {"routine": {"model": "", "reasoning_effort": "high"}},
                        {"routine": {"model": "gpt-6-luna", "reasoning_effort": "   "}},
                        {"routine": {"model": "gpt-6-luna"}},
                        {"routine": {"model": "gpt-6-luna", "reasoning_effort": "high",
                                     "write_policy": "read-only"}},
                        {"routine": {"model": "gpt-6-luna", "reasoning_effort": "high",
                                     "extra": True}})
        for index, presets in enumerate(bad_mappings):
            with self.subTest(presets=presets):
                profile = json.loads(self.profile.read_text())
                profile["implementation_presets"] = presets
                profile_path = self.write_json(f"bad-presets-{index}.json", profile)
                result = self.run_resolver("--role", "reviewer", "--profile", str(profile_path),
                                           "--capabilities", str(self.capabilities))
                self.assert_rejected(result)
                self.assertIn("implementation preset", result.stderr)

    def test_bundled_implementer_rejects_missing_astra_without_fallback(self):
        no_astra = self.write_json(
            "no-astra.json",
            {
                "can_select_model": True,
                "can_select_effort": True,
                "models": {
                    "gpt-6.2-sol": ["medium", "high"],
                    "gpt-6-luna": ["high", "max"],
                },
            },
        )
        result = self.run_resolver(
            "--role",
            "implementer",
            "--capabilities",
            str(no_astra),
        )

        self.assert_rejected(result)
        self.assertIn("model is unavailable: gpt-6.3-astra", result.stderr)

    def test_bundled_reviewer_does_not_require_worker_selection_availability(self):
        high_only = self.write_json(
            "astra-high-only.json",
            {
                "can_select_model": True,
                "can_select_effort": True,
                "models": {"gpt-6.3-astra": ["high"]},
            },
        )
        implementer = self.run_resolver(
            "--role", "implementer", "--capabilities", str(high_only)
        )
        self.assert_rejected(implementer)
        result = self.run_resolver(
            "--role", "reviewer", "--capabilities", str(high_only)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual((output["model"], output["reasoning_effort"]),
                         ("gpt-6.3-astra", "high"))

    def test_reviewer_does_not_require_implementer_model_availability(self):
        no_worker_model = self.write_json(
            "no-worker-model.json",
            {
                "can_select_model": True,
                "can_select_effort": True,
                "models": {"gpt-6.3-astra": ["high"]},
            },
        )
        common = ["--capabilities", str(no_worker_model), "--profile", str(self.profile)]
        implementer = self.run_resolver("--role", "implementer", *common)
        self.assert_rejected(implementer)
        self.assertIn("model is unavailable: gpt-5.6-sol", implementer.stderr)
        result = self.run_resolver("--role", "reviewer", *common)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual((output["model"], output["reasoning_effort"]),
                         ("gpt-6.3-astra", "high"))

    def test_bundled_implementer_rejects_missing_medium_effort_without_change(self):
        no_astra_medium = self.write_json(
            "no-astra-medium.json",
            {
                "can_select_model": True,
                "can_select_effort": True,
                "models": {
                    "gpt-6.3-astra": ["high"],
                    "gpt-6.2-sol": ["medium"],
                },
            },
        )
        result = self.run_resolver(
            "--role", "implementer", "--capabilities", str(no_astra_medium)
        )

        self.assert_rejected(result)
        self.assertIn("effort is unavailable for gpt-6.3-astra: medium", result.stderr)

    def test_custom_profile_implementer_overrides_bundled_astra_medium_default(self):
        result = self.run_resolver(
            "--role",
            "implementer",
            "--capabilities",
            str(self.capabilities),
            "--profile",
            str(self.profile),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "role": "implementer",
                "model": "gpt-5.6-sol",
                "reasoning_effort": "medium",
                "write_policy": "scoped-write",
                "fork_turns": "none",
            },
        )

    def test_reviewer_defaults_and_default_profile_are_script_relative(self):
        unrelated_cwd = self.directory / "unrelated" / "working-directory"
        unrelated_cwd.mkdir(parents=True)
        result = self.run_resolver(
            "--role",
            "reviewer",
            "--capabilities",
            str(self.capabilities),
            cwd=unrelated_cwd,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["model"], "gpt-6.3-astra")
        self.assertEqual(json.loads(result.stdout)["reasoning_effort"], "high")
        self.assertEqual(json.loads(result.stdout)["write_policy"], "read-only")

    def test_complete_explicit_override_is_validated_and_used(self):
        result = self.run_resolver(
            "--role",
            "implementer",
            "--capabilities",
            str(self.capabilities),
            "--profile",
            str(self.profile),
            "--model",
            "gpt-6.3-astra",
            "--effort",
            "xhigh",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual((output["model"], output["reasoning_effort"]),
                         ("gpt-6.3-astra", "xhigh"))
        self.assertEqual(output["write_policy"], "scoped-write")

    def test_model_override_preserves_reviewer_read_only_policy(self):
        result = self.run_resolver(
            "--role",
            "reviewer",
            "--capabilities",
            str(self.capabilities),
            "--profile",
            str(self.profile),
            "--model",
            "gpt-5.6-sol",
            "--effort",
            "medium",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual((output["model"], output["reasoning_effort"]),
                         ("gpt-5.6-sol", "medium"))
        self.assertEqual(output["write_policy"], "read-only")

    def test_partial_override_and_unknown_role_are_rejected(self):
        common = ["--capabilities", str(self.capabilities), "--profile", str(self.profile)]
        for arguments in (
            ["--role", "implementer", *common, "--model", "gpt-6.3-astra"],
            ["--role", "implementer", *common, "--effort", "high"],
            ["--role", "operator", *common],
        ):
            with self.subTest(arguments=arguments):
                self.assert_rejected(self.run_resolver(*arguments))

    def test_unavailable_model_or_effort_never_falls_back(self):
        unsupported = self.write_json(
            "unsupported.json",
            {
                "can_select_model": True,
                "can_select_effort": True,
                "models": {"gpt-5.6-sol": ["low"]},
            },
        )
        for arguments in (
            ["--role", "reviewer", "--capabilities", str(unsupported),
             "--profile", str(self.profile)],
            ["--role", "implementer", "--capabilities", str(self.capabilities),
             "--profile", str(self.profile), "--model", "gpt-6.3-astra",
             "--effort", "ultra"],
        ):
            with self.subTest(arguments=arguments):
                self.assert_rejected(self.run_resolver(*arguments))

    def test_false_selectors_and_invalid_capability_types_are_rejected(self):
        invalid_documents = (
            {"can_select_model": False, "can_select_effort": True, "models": {}},
            {"can_select_model": True, "can_select_effort": False, "models": {}},
            {"can_select_model": "yes", "can_select_effort": True, "models": {}},
            {"can_select_model": True, "can_select_effort": True, "models": []},
            {"can_select_model": True, "can_select_effort": True,
             "models": {"gpt-5.6-sol": "medium"}},
            {"can_select_model": True, "can_select_effort": True,
             "models": {"gpt-5.6-sol": ["medium", 1]}},
        )
        for index, document in enumerate(invalid_documents):
            with self.subTest(document=document):
                path = self.write_json(f"bad-capabilities-{index}.json", document)
                self.assert_rejected(
                    self.run_resolver("--role", "implementer", "--capabilities", str(path),
                                      "--profile", str(self.profile))
                )

    def test_malformed_json_and_missing_files_are_rejected(self):
        malformed = self.directory / "malformed.json"
        malformed.write_text("{not json", encoding="utf-8")
        missing = self.directory / "missing.json"
        for capabilities, profile in (
            (malformed, self.profile),
            (self.capabilities, malformed),
            (missing, self.profile),
            (self.capabilities, missing),
        ):
            with self.subTest(capabilities=capabilities, profile=profile):
                self.assert_rejected(
                    self.run_resolver("--role", "implementer",
                                      "--capabilities", str(capabilities),
                                      "--profile", str(profile))
                )

    def test_invalid_profile_shapes_and_values_are_rejected(self):
        invalid_documents = (
            [],
            {"schema_version": 2, "parent_recommendation": {}, "roles": {}},
            {"schema_version": 1, "parent_recommendation": {}, "roles": []},
            {"schema_version": 1,
             "parent_recommendation": {"model": "gpt-6.3-astra", "reasoning_effort": "high"},
             "roles": {"implementer": {"model": "gpt-5.6-sol",
                                         "reasoning_effort": "medium"}}},
            {"schema_version": 1,
             "parent_recommendation": {"model": 6, "reasoning_effort": "high"},
             "roles": {"implementer": {"model": "gpt-5.6-sol",
                                         "reasoning_effort": "medium",
                                         "write_policy": "scoped-write"}}},
        )
        for index, document in enumerate(invalid_documents):
            with self.subTest(document=document):
                path = self.write_json(f"bad-profile-{index}.json", document)
                self.assert_rejected(
                    self.run_resolver("--role", "implementer",
                                      "--capabilities", str(self.capabilities),
                                      "--profile", str(path))
                )

    def test_role_write_policy_cannot_expand_or_swap_ownership(self):
        for role_name, invalid_policy in (
            ("implementer", "read-only"),
            ("reviewer", "scoped-write"),
            ("reviewer", "arbitrary-policy"),
        ):
            with self.subTest(role=role_name, policy=invalid_policy):
                profile = json.loads(self.profile.read_text(encoding="utf-8"))
                profile["roles"][role_name]["write_policy"] = invalid_policy
                path = self.write_json(
                    f"bad-{role_name}-{invalid_policy}.json", profile
                )
                self.assert_rejected(
                    self.run_resolver("--role", role_name,
                                      "--capabilities", str(self.capabilities),
                                      "--profile", str(path))
                )

    def test_whitespace_only_profile_and_capability_values_are_rejected(self):
        whitespace_profile = json.loads(self.profile.read_text(encoding="utf-8"))
        whitespace_profile["roles"]["implementer"]["model"] = "   "
        profile_path = self.write_json("whitespace-profile.json", whitespace_profile)
        capabilities_with_whitespace_model = self.write_json(
            "whitespace-model-capabilities.json",
            {
                "can_select_model": True,
                "can_select_effort": True,
                "models": {
                    "   ": ["medium"],
                    "gpt-5.6-sol": ["medium"],
                    "gpt-6.3-astra": ["high"],
                },
            },
        )
        capabilities_with_whitespace_effort = self.write_json(
            "whitespace-effort-capabilities.json",
            {
                "can_select_model": True,
                "can_select_effort": True,
                "models": {
                    "gpt-5.6-sol": ["medium", "   "],
                    "gpt-6.3-astra": ["high"],
                },
            },
        )

        cases = (
            (profile_path, capabilities_with_whitespace_model),
            (self.profile, capabilities_with_whitespace_model),
            (self.profile, capabilities_with_whitespace_effort),
        )
        for profile, capabilities in cases:
            with self.subTest(profile=profile, capabilities=capabilities):
                self.assert_rejected(
                    self.run_resolver("--role", "implementer",
                                      "--capabilities", str(capabilities),
                                      "--profile", str(profile))
                )

    def test_required_arguments_are_rejected_by_cli(self):
        for arguments in (
            ["--capabilities", str(self.capabilities)],
            ["--role", "implementer"],
        ):
            with self.subTest(arguments=arguments):
                self.assert_rejected(self.run_resolver(*arguments))


if __name__ == "__main__":
    unittest.main()
