from __future__ import annotations

import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))

multi_model_review = importlib.import_module("multi_model_review")


class LaneConfigurationTest(unittest.TestCase):
    def test_default_reviewer_presets_keep_effort_with_its_harness(self) -> None:
        self.assertEqual(multi_model_review.LANE_MODELS["claude"], "fable")
        self.assertEqual(multi_model_review.CLAUDE_FALLBACK_MODEL, "opus")
        self.assertEqual(multi_model_review.LANE_EFFORTS["claude"], "high")
        self.assertEqual(multi_model_review.LANE_MODELS["codex"], "auto")
        self.assertEqual(multi_model_review.LANE_EFFORTS["codex"], "medium")
        self.assertEqual(multi_model_review.LANE_MODELS["antigravity"], "auto")

    def test_claude_and_codex_commands_use_their_default_presets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            prompt = "review contract marker"
            claude_output = "\n".join(
                [
                    json.dumps({"type": "system", "subtype": "init", "model": "claude-fable-test"}),
                    json.dumps({"type": "result", "result": "review"}),
                ]
            )
            models = [
                {
                    "slug": slug,
                    "priority": priority,
                    "visibility": visibility,
                    "supported_reasoning_levels": [{"effort": effort}],
                }
                for slug, priority, visibility, effort in (
                    ("gpt-6.3-astra", 5, "list", "medium"),
                    ("gpt-7-preview", 1, "hide", "medium"),
                    ("gpt-7-fast", 2, "list", "low"),
                    ("gpt-7-astra", 3, "list", "medium"),
                )
            ]
            with (
                patch.dict(multi_model_review.LANE_EFFECTIVE_MODELS),
                patch.object(
                    multi_model_review, "read_model_catalog", return_value=json.dumps({"models": models})
                ) as catalog,
                patch.object(
                    multi_model_review,
                    "run",
                    side_effect=[
                        CompletedProcess([], 0, claude_output, ""),
                        CompletedProcess([], 0, "review", ""),
                    ],
                ) as run,
            ):
                multi_model_review.lane_claude(prompt, td, out)
                claude_cmd = run.call_args.args[0]
                self.assertEqual(multi_model_review.LANE_EFFECTIVE_MODELS["claude"], "claude-fable-test")

                multi_model_review.lane_codex(prompt, td, out)
                codex_cmd = run.call_args.args[0]
                self.assertEqual(multi_model_review.LANE_EFFECTIVE_MODELS["codex"], "gpt-7-astra")
                catalog.assert_called_once_with(["codex", "debug", "models"])

            self.assertEqual((out / "claude.prompt").read_text(), prompt)
            self.assertEqual((out / "codex.prompt").read_text(), prompt)

        self.assertEqual(claude_cmd[0:2], ["claude", "-p"])
        self.assertNotIn(prompt, claude_cmd)
        self.assertIn("claude.prompt", claude_cmd[2])
        self.assertEqual(claude_cmd[3:7], ["--permission-mode", "bypassPermissions", "--effort", "high"])
        self.assertEqual(claude_cmd[-2:], ["--model", "fable"])
        self.assertNotIn(prompt, codex_cmd)
        self.assertIn("codex.prompt", codex_cmd[-1])
        self.assertIn('model_reasoning_effort="medium"', codex_cmd)
        self.assertEqual(codex_cmd[codex_cmd.index("-m") + 1], "gpt-7-astra")

    def test_antigravity_stays_in_the_hydrogen_usage_tier(self) -> None:
        neon = "gemini-4-neon-high\tGemini Neon (High)\n"
        hydrogen = "gemini-4-hydrogen-high\tGemini Hydrogen (High)\n"
        with patch.object(multi_model_review, "read_model_catalog", return_value=neon + hydrogen) as catalog:
            self.assertEqual(multi_model_review.select_antigravity_model(), "gemini-4-hydrogen-high")
            catalog.return_value = neon
            with self.assertRaisesRegex(ValueError, "neither Gemini Helium nor Gemini Hydrogen"):
                multi_model_review.select_antigravity_model()

    def test_claude_retries_once_with_opus_when_primary_is_unavailable(self) -> None:
        unavailable = CompletedProcess(
            args=[],
            returncode=0,
            stdout="You've reached your Fable 5 limit. /model to switch models.",
            stderr="",
        )
        reviewed = CompletedProcess(args=[], returncode=0, stdout="review", stderr="")

        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            with (
                patch.dict(multi_model_review.LANE_MODELS, {"claude": "claude-fable-5-1"}),
                patch.dict(multi_model_review.LANE_EFFECTIVE_MODELS, {"claude": "claude-fable-5-1"}),
                patch.object(multi_model_review, "run", side_effect=[unavailable, reviewed]) as run,
            ):
                result = multi_model_review.lane_claude("prompt", td, out)
                commands = [call.args[0] for call in run.call_args_list]
                effective_tag = multi_model_review.tag_for("claude")

        self.assertEqual(result, multi_model_review.LaneResult("review", 0, ""))
        self.assertEqual(commands[0][commands[0].index("--model") + 1], "claude-fable-5-1")
        self.assertEqual(commands[1][commands[1].index("--model") + 1], "opus")
        self.assertEqual(effective_tag, "[Claude (opus / high)]")

    def test_claude_retries_once_when_primary_model_is_rejected(self) -> None:
        rejected_messages = (
            "There's an issue with the selected model (fable). It may not exist or you may not have access to it.",
            "Claude Code 2.1.168 does not support this model; version 2.1.251 or newer is required.",
        )
        reviewed = CompletedProcess(args=[], returncode=0, stdout="review", stderr="")

        for message in rejected_messages:
            rejected = CompletedProcess(args=[], returncode=1, stdout=message, stderr="")
            with (
                self.subTest(message=message),
                tempfile.TemporaryDirectory() as td,
                patch.dict(multi_model_review.LANE_MODELS, {"claude": "claude-fable-5-1"}),
                patch.object(multi_model_review, "run", side_effect=[rejected, reviewed]) as run,
            ):
                result = multi_model_review.lane_claude("prompt", td, Path(td))

            self.assertEqual(result, multi_model_review.LaneResult("review", 0, ""))
            self.assertEqual(run.call_count, 2)

    def test_claude_uses_opus_for_spend_limit_and_error_envelope(self) -> None:
        for output in (
            "You've hit your monthly spend limit. Switch to another model to continue.",
            json.dumps({"is_error": True, "result": "request failed"}),
        ):
            failed = CompletedProcess(args=[], returncode=0, stdout=output, stderr="")
            reviewed = CompletedProcess(args=[], returncode=0, stdout="review", stderr="")
            with (
                self.subTest(output=output),
                tempfile.TemporaryDirectory() as td,
                patch.dict(multi_model_review.LANE_MODELS, {"claude": "claude-fable-5-1"}),
                patch.dict(multi_model_review.LANE_EFFECTIVE_MODELS, {"claude": "claude-fable-5-1"}),
                patch.object(multi_model_review, "run", side_effect=[failed, reviewed]) as run,
            ):
                result = multi_model_review.lane_claude("prompt", td, Path(td))
                self.assertEqual(run.call_count, 2)
                self.assertEqual(run.call_args.args[0][-2:], ["--model", "opus"])
                self.assertEqual(result.out, "review")

    def test_claude_fails_without_postable_output_when_fallback_is_unavailable(self) -> None:
        unavailable = CompletedProcess(
            args=[],
            returncode=0,
            stdout="You've reached your model limit. /model to switch models.",
            stderr="",
        )

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(multi_model_review.LANE_MODELS, {"claude": "claude-fable-5-1"}),
            patch.object(
                multi_model_review,
                "run",
                side_effect=(unavailable, unavailable),
            ),
        ):
            result = multi_model_review.lane_claude("prompt", td, Path(td))

        self.assertEqual(result.code, 1)
        self.assertEqual(result.out, "")
        self.assertIn("model limit", result.err)

    def test_claude_retries_once_after_any_failed_initial_invocation(self) -> None:
        auth_failure = CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr="authentication failed",
        )

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(multi_model_review.LANE_MODELS, {"claude": "claude-fable-5-1"}),
            patch.object(
                multi_model_review,
                "run",
                return_value=auth_failure,
            ) as run,
        ):
            result = multi_model_review.lane_claude("prompt", td, Path(td))

        self.assertEqual(result, multi_model_review.LaneResult("", 1, "authentication failed"))
        self.assertEqual(run.call_count, 2)

    def test_claude_does_not_retry_a_structured_review_that_mentions_a_limit(self) -> None:
        review = CompletedProcess(
            args=[],
            returncode=0,
            stdout=('<<<REVIEW_JSON\n{"assessment": "The API reached your configured limit."}\nREVIEW_JSON>>>'),
            stderr="",
        )

        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(
                multi_model_review,
                "run",
                return_value=review,
            ) as run,
        ):
            result = multi_model_review.lane_claude("prompt", td, Path(td))

        self.assertEqual(result.out, review.stdout)
        self.assertEqual(run.call_count, 1)

    def test_antigravity_returns_only_grounded_structured_result(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            worktree = Path(td)
            expected_head = "a" * 40
            provenance_cmd = f"git -C {worktree} rev-parse HEAD"
            review = {
                "eligible": True,
                "behavioral_delta": "Changes behavior.",
                "inspected": [{"path": "src/service.py", "symbols": ["run"], "conclusion": "Correct."}],
                "coverage_gaps": [],
                "change_map": {"components": [], "mermaid": ""},
                "method": "Inspected `src/service.py` and `run`.",
                "assessment": "ready",
                "strengths": [],
                "description_notes": [],
                "findings": [],
            }
            stream = "\n".join(
                [
                    json.dumps(
                        {
                            "event": "step_update",
                            "step_update": {
                                "state": "DONE",
                                "tool_info": {
                                    "name": "run_command",
                                    "parameters": {"CommandLine": provenance_cmd},
                                    "output": f"{expected_head}\n",
                                },
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "event": "step_update",
                            "step_update": {
                                "state": "DONE",
                                "tool_info": {
                                    "name": "view_file",
                                    "parameters": {"AbsolutePath": str(worktree / "src" / "service.py")},
                                },
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "event": "result",
                            "result": {
                                "status": "SUCCESS",
                                "response": f"{json.dumps(review)}\n{json.dumps(review)}",
                                "structured_output": review,
                            },
                        }
                    ),
                ]
            )
            completed = CompletedProcess(args=[], returncode=0, stdout=stream, stderr="")
            head = CompletedProcess(args=[], returncode=0, stdout=f"{expected_head}\n", stderr="")
            with (
                patch.object(multi_model_review, "run", side_effect=[head, completed]) as run,
                patch.dict(multi_model_review.LANE_EFFECTIVE_MODELS),
                patch.object(
                    multi_model_review,
                    "read_model_catalog",
                    return_value=(
                        "claude-opus-5-6-high\tClaude Opus (High)\n"
                        "gemini-pro-orchestrator-high\tOrchestrator\n"
                        "gemini-4-neon-high\tGemini Neon (High)\n"
                        "gemini-helium-medium\tGemini Helium (Medium)\n"
                        "gemini-4-hydrogen-high\tGemini Hydrogen (High)\n"
                        "gemini-helium-high\tGemini Helium (High)\n"
                    ),
                ) as catalog,
            ):
                result = multi_model_review.lane_antigravity("prompt", td, worktree)
                agy_cmd = run.call_args_list[1].args[0]
                self.assertEqual(multi_model_review.LANE_EFFECTIVE_MODELS["antigravity"], "gemini-helium-high")
                catalog.assert_called_once_with(["agy", "models"])

        self.assertIn(multi_model_review.SENTINEL_OPEN, result.out)
        self.assertIn(json.dumps(review), result.out)
        self.assertEqual(result.out.count('"eligible": true'), 1)
        self.assertEqual(result.code, 0)
        self.assertEqual(result.err, "")
        self.assertIn("--output-format", agy_cmd)
        self.assertIn("--json-schema", agy_cmd)
        self.assertEqual(agy_cmd[agy_cmd.index("--model") + 1], "gemini-helium-high")
        grounded_prompt = agy_cmd[agy_cmd.index("-p") + 1]
        self.assertIn(str(worktree), grounded_prompt)
        self.assertIn(expected_head, grounded_prompt)

    def test_antigravity_preserves_structured_output_rejected_by_result_status(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            worktree = root / "review"
            worktree.mkdir()
            out = root / "out"
            out.mkdir()
            expected_head = "a" * 40
            provenance_cmd = f"git -C {worktree} rev-parse HEAD"
            review = {"findings": [{"title": "recover me"}]}
            stream = "\n".join(
                [
                    json.dumps(
                        {
                            "event": "step_update",
                            "step_update": {
                                "state": "DONE",
                                "tool_info": {
                                    "name": "run_command",
                                    "parameters": {"CommandLine": provenance_cmd},
                                    "output": expected_head,
                                },
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "event": "result",
                            "result": {
                                "status": "ERROR",
                                "structured_output": review,
                                "error": "renderer failed after generation",
                            },
                        }
                    ),
                ]
            )
            completed = CompletedProcess(args=[], returncode=1, stdout=stream, stderr="")
            head = CompletedProcess(args=[], returncode=0, stdout=f"{expected_head}\n", stderr="")
            with (
                patch.object(multi_model_review, "run", side_effect=[head, completed]),
                patch.dict(multi_model_review.LANE_MODELS, {"antigravity": ""}),
            ):
                result = multi_model_review.lane_antigravity("prompt", str(worktree), out)

            self.assertEqual(result.code, 1)
            self.assertEqual(result.out, "")
            self.assertIn("structured result status was ERROR", result.err)
            self.assertEqual(
                json.loads((out / "antigravity.rejected.raw").read_text()),
                review,
            )

    def test_antigravity_keeps_checkpoint_recovery_in_the_prompt_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            worktree = root / "review"
            worktree.mkdir()
            out = root / "out"
            out.mkdir()
            expected_head = "a" * 40
            provenance_cmd = f"git -C {worktree} rev-parse HEAD"
            review = {
                "eligible": True,
                "behavioral_delta": "Changes behavior.",
                "inspected": [],
                "coverage_gaps": ["Not inspected."],
                "change_map": {"components": [], "mermaid": ""},
                "method": "Inspected the diff.",
                "assessment": "incomplete",
                "strengths": [],
                "description_notes": [],
                "findings": [],
            }
            stream = "\n".join(
                [
                    json.dumps(
                        {
                            "event": "step_update",
                            "step_update": {
                                "state": "DONE",
                                "tool_info": {
                                    "name": "run_command",
                                    "parameters": {"CommandLine": provenance_cmd},
                                    "output": expected_head,
                                },
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "event": "step_update",
                            "step_update": {
                                "state": "DONE",
                                "tool_info": {
                                    "name": "view_file",
                                    "parameters": {"AbsolutePath": str(out / "antigravity.diff")},
                                },
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "event": "result",
                            "result": {
                                "status": "SUCCESS",
                                "structured_output": review,
                            },
                        }
                    ),
                ]
            )
            calls = 0

            def run(cmd: list[str], **_kwargs: object) -> CompletedProcess[str]:
                nonlocal calls
                calls += 1
                if calls == 1:
                    return CompletedProcess(args=cmd, returncode=0, stdout=f"{expected_head}\n", stderr="")

                instruction_path = out / "antigravity.prompt"
                instructions = instruction_path.read_text()
                self.assertIn("checkpoint recovery contract marker", instructions)
                self.assertIn(str(instruction_path), cmd[cmd.index("-p") + 1])
                self.assertNotIn("checkpoint recovery contract marker", cmd[cmd.index("-p") + 1])
                self.assertIn("transcript", instructions.lower())
                self.assertIn(str(out / "antigravity.diff"), instructions)
                self.assertIn("For every changed", instructions)
                self.assertIn("top-level directory", instructions)
                schema_path = Path(cmd[cmd.index("--json-schema") + 1])
                self.assertEqual(json.loads(schema_path.read_text()), multi_model_review.ANTIGRAVITY_REVIEW_SCHEMA)
                return CompletedProcess(args=cmd, returncode=0, stdout=stream, stderr="")

            with (
                patch.object(multi_model_review, "run", side_effect=run),
                patch.dict(multi_model_review.LANE_MODELS, {"antigravity": ""}),
            ):
                result = multi_model_review.lane_antigravity("checkpoint recovery contract marker", str(worktree), out)

            self.assertEqual(result.code, 0)
            self.assertTrue((out / "antigravity.prompt").exists())
            self.assertTrue((out / "antigravity.schema.json").exists())

    def test_antigravity_retries_a_structured_generation_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            worktree = Path(td)
            expected_head = "a" * 40
            provenance_cmd = f"git -C {worktree} rev-parse HEAD"
            timed_out = CompletedProcess(
                args=[],
                returncode=1,
                stdout=json.dumps(
                    {
                        "event": "result",
                        "result": {
                            "status": "ERROR",
                            "response": "",
                            "error": "timeout waiting for response",
                        },
                    }
                ),
                stderr="",
            )
            reviewed = CompletedProcess(
                args=[],
                returncode=0,
                stdout="\n".join(
                    [
                        json.dumps(
                            {
                                "event": "step_update",
                                "step_update": {
                                    "state": "DONE",
                                    "tool_info": {
                                        "name": "run_command",
                                        "parameters": {"CommandLine": provenance_cmd},
                                        "output": expected_head,
                                    },
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "event": "result",
                                "result": {
                                    "status": "SUCCESS",
                                    "response": json.dumps(
                                        {
                                            "eligible": True,
                                            "behavioral_delta": "Changes behavior.",
                                            "inspected": [],
                                            "coverage_gaps": [],
                                            "change_map": {"components": [], "mermaid": ""},
                                            "method": "Inspected the diff.",
                                            "assessment": "ready",
                                            "strengths": [],
                                            "description_notes": [],
                                            "findings": [],
                                        }
                                    ),
                                },
                            }
                        ),
                    ]
                ),
                stderr="",
            )
            head = CompletedProcess(args=[], returncode=0, stdout=f"{expected_head}\n", stderr="")
            with (
                patch.object(
                    multi_model_review,
                    "run",
                    side_effect=[head, timed_out, reviewed],
                ) as run,
                patch.dict(multi_model_review.LANE_MODELS, {"antigravity": ""}),
            ):
                result = multi_model_review.lane_antigravity("prompt", td, worktree)

            self.assertEqual(result.code, 0)
            self.assertTrue((worktree / "antigravity.attempt1.stream.jsonl").exists())
            self.assertEqual(len(run.call_args_list), 3)

    def test_antigravity_print_timeout_resumes_the_same_conversation_for_its_result(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            worktree = Path(td)
            expected_head = "a" * 40
            provenance_cmd = f"git -C {worktree} rev-parse HEAD"
            inspected = json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "conversation_id": "conv-1",
                        "state": "DONE",
                        "tool_info": {
                            "name": "run_command",
                            "parameters": {"CommandLine": provenance_cmd},
                            "output": expected_head,
                        },
                    },
                }
            )
            cut_off = json.dumps(
                {"event": "result", "result": {"conversation_id": "conv-1", "status": "SUCCESS", "response": ""}}
            )
            timed_out = CompletedProcess(
                args=[],
                returncode=1,
                stdout=f"{inspected}\n{cut_off}",
                stderr="[agy] print timeout after 30m0s with turn in progress; returning partial output",
            )
            review = {
                "eligible": True,
                "behavioral_delta": "Changes behavior.",
                "inspected": [],
                "coverage_gaps": [],
                "change_map": {"components": [], "mermaid": ""},
                "method": "Inspected the diff.",
                "assessment": "ready",
                "strengths": [],
                "description_notes": [],
                "findings": [],
            }
            finished = CompletedProcess(
                args=[],
                returncode=0,
                stdout=json.dumps(
                    {
                        "event": "result",
                        "result": {"conversation_id": "conv-1", "status": "SUCCESS", "response": json.dumps(review)},
                    }
                ),
                stderr="",
            )
            head = CompletedProcess(args=[], returncode=0, stdout=f"{expected_head}\n", stderr="")
            with (
                patch.object(multi_model_review, "run", side_effect=[head, timed_out, finished]) as run,
                patch.dict(multi_model_review.LANE_MODELS, {"antigravity": ""}),
            ):
                result = multi_model_review.lane_antigravity("prompt", td, worktree)

            self.assertEqual(result.code, 0, result.err)
            resume_cmd = run.call_args_list[2].args[0]
            self.assertIn("--conversation", resume_cmd)
            self.assertEqual(resume_cmd[resume_cmd.index("--conversation") + 1], "conv-1")
            self.assertTrue((worktree / "antigravity.timeout.stream.jsonl").exists())

    def test_antigravity_surfaces_stream_error_after_retry(self) -> None:
        timed_out = CompletedProcess(
            args=[],
            returncode=1,
            stdout=json.dumps(
                {
                    "event": "result",
                    "result": {
                        "status": "ERROR",
                        "response": "",
                        "error": "timeout waiting for response",
                    },
                }
            ),
            stderr="",
        )

        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(
                multi_model_review,
                "run",
                side_effect=[
                    CompletedProcess(args=[], returncode=0, stdout=f"{'a' * 40}\n", stderr=""),
                    timed_out,
                    timed_out,
                ],
            ),
            patch.dict(multi_model_review.LANE_MODELS, {"antigravity": ""}),
        ):
            result = multi_model_review.lane_antigravity("prompt", td, Path(td))

        self.assertEqual(result.code, 1)
        self.assertIn("timeout waiting for response", result.err)

    def test_antigravity_rejects_missing_checkout_provenance(self) -> None:
        stream = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "review"}})
        response, error = multi_model_review._parse_antigravity_stream(
            stream,
            worktree=Path("/tmp/review-worktree"),
            provenance_cmd="git -C /tmp/review-worktree rev-parse HEAD",
            expected_head="a" * 40,
        )

        self.assertEqual(response, "")
        self.assertIn("did not prove the review checkout", error or "")

    def test_antigravity_checks_head_inside_successful_command_output(self) -> None:
        expected_head = "a" * 40
        provenance_cmd = "git -C /tmp/review-worktree rev-parse HEAD"
        cases = (
            (expected_head, True),
            (f"Command exited with code 0.\n\nCommand output:\n{expected_head}\n", True),
            (f"Command exited with code 0.\r\n\r\nCommand output:\r\n{expected_head}\r\n", True),
            (f"Command exited with code 1.\n\nCommand output:\n{expected_head}\n", False),
            (f"Command exited with code 0.\n\nCommand output:\n{'b' * 40}\n", False),
            (f"Command exited with code 0.\n\nCommand output:\n{expected_head}\nextra output", False),
            (
                f"Working Directory: /tmp/elsewhere\nCommand exited with code 0.\n\nCommand output:\n{expected_head}\n",
                False,
            ),
        )
        timestamps = "Created At: 2026-11-13T12:00:00Z\nCompleted At: 2026-11-13T12:00:01Z\n"
        cases += tuple((timestamps + output, valid) for output, valid in cases[1:])
        for output, valid in cases:
            with self.subTest(output=output):
                stream = "\n".join(
                    json.dumps(event)
                    for event in (
                        {
                            "event": "step_update",
                            "step_update": {
                                "state": "DONE",
                                "tool_info": {
                                    "parameters": {"CommandLine": provenance_cmd},
                                    "output": output,
                                },
                            },
                        },
                        {"event": "result", "result": {"status": "SUCCESS", "response": "review"}},
                    )
                )
                response, error = multi_model_review._parse_antigravity_stream(
                    stream,
                    worktree=Path("/tmp/review-worktree"),
                    provenance_cmd=provenance_cmd,
                    expected_head=expected_head,
                )
                self.assertEqual(response, "review" if valid else "")
                self.assertEqual(error is None, valid)

    def test_antigravity_rejects_repository_tool_cwd_outside_worktree(self) -> None:
        expected_head = "a" * 40
        provenance_cmd = "git -C /tmp/review-worktree rev-parse HEAD"
        stream = "\n".join(
            [
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "state": "DONE",
                            "tool_info": {
                                "name": "run_command",
                                "parameters": {"CommandLine": provenance_cmd},
                                "output": expected_head,
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "state": "DONE",
                            "tool_info": {
                                "name": "run_command",
                                "parameters": {
                                    "CommandLine": "git status",
                                    "Cwd": "/opt/unrelated-checkout",
                                },
                            },
                        },
                    }
                ),
                json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "review"}}),
            ]
        )

        response, error = multi_model_review._parse_antigravity_stream(
            stream,
            worktree=Path("/tmp/review-worktree"),
            provenance_cmd=provenance_cmd,
            expected_head=expected_head,
        )

        self.assertEqual(response, "")
        self.assertIn("escaped the review worktree", error or "")

    def test_antigravity_allows_temp_file_without_explicit_registration(self) -> None:
        expected_head = "a" * 40
        provenance_cmd = "git -C /tmp/review-worktree rev-parse HEAD"
        stream = "\n".join(
            [
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "state": "DONE",
                            "tool_info": {
                                "name": "run_command",
                                "parameters": {"CommandLine": provenance_cmd},
                                "output": expected_head,
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "state": "DONE",
                            "tool_info": {
                                "name": "view_file",
                                "parameters": {"AbsolutePath": "/tmp/base_component.py"},
                            },
                        },
                    }
                ),
                json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "review"}}),
            ]
        )

        for parameter in ("AbsolutePath", "Path", "Cwd", "SearchDirectory", "SearchPath"):
            for root in (Path("/tmp"), Path(tempfile.gettempdir())):
                with self.subTest(parameter=parameter, root=root):
                    response, error = multi_model_review._parse_antigravity_stream(
                        stream.replace('"AbsolutePath"', json.dumps(parameter)).replace(
                            "/tmp/base_component.py", str(root / "base_component.py")
                        ),
                        worktree=Path("/tmp/review-worktree"),
                        provenance_cmd=provenance_cmd,
                        expected_head=expected_head,
                    )
                    self.assertEqual(response, "review")
                    self.assertIsNone(error)

    def test_antigravity_allows_file_in_cli_scratch_directory(self) -> None:
        expected_head = "a" * 40
        provenance_cmd = "git -C /tmp/review-worktree rev-parse HEAD"
        scratch_file = Path.home() / ".gemini" / "antigravity-cli" / "scratch" / "diff.patch"
        stream = "\n".join(
            [
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "state": "DONE",
                            "tool_info": {
                                "name": "run_command",
                                "parameters": {"CommandLine": provenance_cmd},
                                "output": expected_head,
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "state": "DONE",
                            "tool_info": {
                                "name": "view_file",
                                "parameters": {"AbsolutePath": str(scratch_file)},
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "result",
                        "result": {"status": "SUCCESS", "response": "review"},
                    }
                ),
            ]
        )

        response, error = multi_model_review._parse_antigravity_stream(
            stream,
            worktree=Path("/tmp/review-worktree"),
            provenance_cmd=provenance_cmd,
            expected_head=expected_head,
        )

        self.assertEqual(response, "review")
        self.assertIsNone(error)

    def test_antigravity_allows_file_in_conversation_brain_scratch_directory(self) -> None:
        expected_head = "a" * 40
        provenance_cmd = "git -C /tmp/review-worktree rev-parse HEAD"
        scratch_file = (
            Path.home() / ".gemini" / "antigravity-cli" / "brain" / "conversation-id" / "scratch" / "pr_diff.diff"
        )
        for parameter_name in ("AbsolutePath", "Path"):
            with self.subTest(parameter_name=parameter_name):
                stream = "\n".join(
                    [
                        json.dumps(
                            {
                                "event": "step_update",
                                "step_update": {
                                    "state": "DONE",
                                    "tool_info": {
                                        "name": "run_command",
                                        "parameters": {"CommandLine": provenance_cmd},
                                        "output": expected_head,
                                    },
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "event": "step_update",
                                "step_update": {
                                    "state": "DONE",
                                    "tool_info": {
                                        "name": "view_file",
                                        "parameters": {parameter_name: str(scratch_file)},
                                    },
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "event": "result",
                                "result": {"status": "SUCCESS", "response": "review"},
                            }
                        ),
                    ]
                )

                response, error = multi_model_review._parse_antigravity_stream(
                    stream,
                    worktree=Path("/tmp/review-worktree"),
                    provenance_cmd=provenance_cmd,
                    expected_head=expected_head,
                )

                self.assertEqual(response, "review")
                self.assertIsNone(error)

    def test_antigravity_rejects_unrelated_file_in_conversation_brain_directory(self) -> None:
        expected_head = "a" * 40
        provenance_cmd = "git -C /tmp/review-worktree rev-parse HEAD"
        brain_file = Path.home() / ".gemini" / "antigravity-cli" / "brain" / "conversation-id" / "notes" / "review.md"
        stream = "\n".join(
            [
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "state": "DONE",
                            "tool_info": {
                                "name": "run_command",
                                "parameters": {"CommandLine": provenance_cmd},
                                "output": expected_head,
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "state": "DONE",
                            "tool_info": {
                                "name": "view_file",
                                "parameters": {"AbsolutePath": str(brain_file)},
                            },
                        },
                    }
                ),
                json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "review"}}),
            ]
        )

        response, error = multi_model_review._parse_antigravity_stream(
            stream,
            worktree=Path("/tmp/review-worktree"),
            provenance_cmd=provenance_cmd,
            expected_head=expected_head,
        )

        self.assertEqual(response, "")
        self.assertIn("escaped the review worktree", error or "")

    def test_antigravity_only_reads_announced_step_output_in_its_conversation(self) -> None:
        root = multi_model_review.ANTIGRAVITY_BRAIN_ROOT
        path = root / "session" / ".system_generated/steps/5/output.txt"
        proof = "git -C /tmp/review-worktree rev-parse HEAD"
        head = "a" * 40

        def step(index, name, params, output="", session="session"):
            return json.dumps(
                {
                    "step_update": {
                        "conversation_id": session,
                        "step_index": index,
                        "state": "DONE",
                        "tool_info": {"name": name, "parameters": params, "output": output},
                    }
                }
            )

        notice = (
            "The tool's output was truncated due to being too long. "
            f"You can find the full output in a file at {path.as_uri()}.\n\nPreview"
        )
        for tool, key, target, session, announced, accepted in (
            ("read_file", "Path", path, "session", notice, True),
            ("read_file", "Path", path, "session", "", False),
            ("read_file", "Path", path, "other", notice, False),
            ("read_file", "Path", path.with_name("other.txt"), "session", notice, False),
            ("read_file", "Path", path.parent.parent / "6/output.txt", "session", notice, False),
            ("write_file", "Path", path, "session", notice, False),
            ("run_command", "Cwd", path.parent, "session", notice, False),
        ):
            with self.subTest(tool=tool, target=target, session=session, announced=bool(announced)):
                stream = "\n".join(
                    [
                        step(2, "run_command", {"CommandLine": proof}, head),
                        step(5, "run_command", {"CommandLine": "git diff"}, announced),
                        step(6, tool, {key: str(target)}, session=session),
                        json.dumps({"result": {"status": "SUCCESS", "response": "review"}}),
                    ]
                )
                response, error = multi_model_review._parse_antigravity_stream(
                    stream,
                    worktree=Path("/tmp/review-worktree"),
                    provenance_cmd=proof,
                    expected_head=head,
                )
                if accepted:
                    self.assertEqual((response, error), ("review", None))
                else:
                    self.assertEqual(response, "")
                    self.assertIn("escaped the review worktree", error or "")

    def test_antigravity_rejects_brain_scratch_as_repository_path(self) -> None:
        expected_head = "a" * 40
        provenance_cmd = "git -C /tmp/review-worktree rev-parse HEAD"
        scratch_directory = Path.home() / ".gemini" / "antigravity-cli" / "brain" / "conversation-id" / "scratch"
        for parameter_name in ("Cwd", "SearchDirectory", "SearchPath"):
            with self.subTest(parameter_name=parameter_name):
                stream = "\n".join(
                    [
                        json.dumps(
                            {
                                "event": "step_update",
                                "step_update": {
                                    "state": "DONE",
                                    "tool_info": {
                                        "name": "run_command",
                                        "parameters": {"CommandLine": provenance_cmd},
                                        "output": expected_head,
                                    },
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "event": "step_update",
                                "step_update": {
                                    "state": "DONE",
                                    "tool_info": {
                                        "name": "run_command",
                                        "parameters": {
                                            "CommandLine": "git status",
                                            parameter_name: str(scratch_directory),
                                        },
                                    },
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "event": "result",
                                "result": {"status": "SUCCESS", "response": "review"},
                            }
                        ),
                    ]
                )

                response, error = multi_model_review._parse_antigravity_stream(
                    stream,
                    worktree=Path("/tmp/review-worktree"),
                    provenance_cmd=provenance_cmd,
                    expected_head=expected_head,
                )

                self.assertEqual(response, "")
                self.assertIn("escaped the review worktree", error or "")

    def test_antigravity_rejects_file_outside_worktree_and_system_temp_directory(self) -> None:
        expected_head = "a" * 40
        provenance_cmd = "git -C /tmp/review-worktree rev-parse HEAD"
        stream = "\n".join(
            [
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "state": "DONE",
                            "tool_info": {
                                "name": "run_command",
                                "parameters": {"CommandLine": provenance_cmd},
                                "output": expected_head,
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "state": "DONE",
                            "tool_info": {
                                "name": "view_file",
                                "parameters": {"AbsolutePath": "/opt/unrelated-checkout/service.py"},
                            },
                        },
                    }
                ),
                json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "review"}}),
            ]
        )

        response, error = multi_model_review._parse_antigravity_stream(
            stream,
            worktree=Path("/tmp/review-worktree"),
            provenance_cmd=provenance_cmd,
            expected_head=expected_head,
        )

        self.assertEqual(response, "")
        self.assertIn("escaped the review worktree", error or "")

    def test_antigravity_allows_sed_range_expressions_in_worktree(self) -> None:
        expected_head = "a" * 40
        provenance_cmd = "git -C /tmp/review-worktree rev-parse HEAD"
        stream = "\n".join(
            [
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "state": "DONE",
                            "tool_info": {
                                "name": "run_command",
                                "parameters": {"CommandLine": provenance_cmd},
                                "output": expected_head,
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "state": "DONE",
                            "tool_info": {
                                "name": "run_command",
                                "parameters": {
                                    "CommandLine": "sed -n '/async def evaluate/,/def /p' api/trading_engine/engine.py",
                                    "Cwd": "/tmp/review-worktree",
                                },
                            },
                        },
                    }
                ),
                json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "review"}}),
            ]
        )

        response, error = multi_model_review._parse_antigravity_stream(
            stream,
            worktree=Path("/tmp/review-worktree"),
            provenance_cmd=provenance_cmd,
            expected_head=expected_head,
        )

        self.assertEqual(response, "review")
        self.assertIsNone(error)


if __name__ == "__main__":
    unittest.main()
