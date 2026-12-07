import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bot import contract, kimi, pipeline, target as tg


def _init_git_repo(root: Path, *, ignore_build: bool) -> None:
    def run(*args: str) -> None:
        subprocess.run(["git", *args], cwd=str(root), check=True, capture_output=True, text=True)

    run("init", "-b", "main")
    run("config", "user.name", "tester")
    run("config", "user.email", "tester@example.com")
    if ignore_build:
        (root / ".gitignore").write_text("build/\n", encoding="utf-8")
    (root / "tracked.swift").write_text("let v = 1\n", encoding="utf-8")
    (root / "removed.swift").write_text("let old = true\n", encoding="utf-8")
    run("add", "-A")
    run("commit", "-m", "init")
    run("update-ref", "refs/remotes/origin/main", "HEAD")


class CommitAllTest(unittest.TestCase):
    def test_commit_all_with_ignored_build_dir(self):
        with tempfile.TemporaryDirectory() as d:
            wd = Path(d)
            _init_git_repo(wd, ignore_build=True)
            (wd / "build" / "bot-dd").mkdir(parents=True)
            (wd / "build" / "bot-dd" / "artifact.o").write_text("bin", encoding="utf-8")
            (wd / "tracked.swift").write_text("let v = 2\n", encoding="utf-8")
            (wd / "added.swift").write_text("let added = 1\n", encoding="utf-8")
            (wd / "removed.swift").unlink()

            conf = {"target": {"branch": "main"}}
            self.assertEqual(sorted(tg.changed_files(wd, conf)), ["added.swift", "removed.swift", "tracked.swift"])

            sha = tg.commit_all(wd, "fix: adapt 2.9.0")
            self.assertTrue(len(sha) == 40)

            committed = tg.git(wd, "show", "--name-status", "--format=", sha).splitlines()
            self.assertEqual(
                sorted(committed),
                ["A\tadded.swift", "D\tremoved.swift", "M\ttracked.swift"],
            )

    def test_commit_all_excludes_unignored_build_dir(self):
        with tempfile.TemporaryDirectory() as d:
            wd = Path(d)
            _init_git_repo(wd, ignore_build=False)
            (wd / "build" / "bot-dd").mkdir(parents=True)
            (wd / "build" / "bot-dd" / "artifact.o").write_text("bin", encoding="utf-8")
            (wd / "tracked.swift").write_text("let v = 2\n", encoding="utf-8")

            conf = {"target": {"branch": "main"}}
            self.assertEqual(tg.changed_files(wd, conf), ["tracked.swift"])

            sha = tg.commit_all(wd, "fix: adapt without gitignore")
            committed = tg.git(wd, "show", "--name-only", "--format=", sha).splitlines()
            self.assertEqual(committed, ["tracked.swift"])


class ProbeAndRetryTest(unittest.TestCase):
    def test_probe_release_mode_states(self):
        base = {"upstream": {"seen_version": "2.9.0", "compat_blob": "old"}, "inflight": None}
        self.assertFalse(pipeline.probe_needs_adapt(base, trigger="release", latest_version="2.9.0"))
        self.assertTrue(pipeline.probe_needs_adapt(base, trigger="release", latest_version="2.9.1"))

        # 第 1 次失败后（adapting, attempts=1）：即使版本号未变也要自动重试
        retryable = {
            **base,
            "inflight": {"status": "adapting", "attempts": 1, "label": "2.9.0", "contract_blob": "b1"},
        }
        self.assertTrue(pipeline.probe_needs_adapt(retryable, trigger="release", latest_version="2.9.0"))

        # 耗尽重试次数后（attempts>=2 或 blocked）：同版本不再拉起 runner，新版本才重新探测
        exhausted = {
            **base,
            "inflight": {"status": "adapting", "attempts": 2, "label": "2.9.0", "contract_blob": "b1"},
        }
        self.assertFalse(pipeline.probe_needs_adapt(exhausted, trigger="release", latest_version="2.9.0"))
        self.assertTrue(pipeline.probe_needs_adapt(exhausted, trigger="release", latest_version="2.9.1"))

        blocked = {
            **base,
            "inflight": {"status": "blocked", "attempts": 2, "label": "2.9.0", "contract_blob": "b1"},
        }
        self.assertFalse(pipeline.probe_needs_adapt(blocked, trigger="release", latest_version="2.9.0"))
        self.assertTrue(pipeline.probe_needs_adapt(blocked, trigger="release", latest_version="2.9.1"))

        # PR 待合并：持续轮询
        awaiting = {
            **base,
            "inflight": {"status": "awaiting_merge", "attempts": 1, "pr": "https://example/pr/1"},
        }
        self.assertTrue(pipeline.probe_needs_adapt(awaiting, trigger="release", latest_version="2.9.0"))

    def test_probe_main_mode_states(self):
        base = {"upstream": {"compat_blob": "b0"}, "inflight": None}
        self.assertFalse(pipeline.probe_needs_adapt(base, trigger="main", head_blob="b0"))
        self.assertTrue(pipeline.probe_needs_adapt(base, trigger="main", head_blob="b1"))

        blocked = {**base, "inflight": {"status": "blocked", "attempts": 2, "contract_blob": "b1"}}
        self.assertFalse(pipeline.probe_needs_adapt(blocked, trigger="main", head_blob="b1"))
        self.assertTrue(pipeline.probe_needs_adapt(blocked, trigger="main", head_blob="b2"))

    def _conf(self):
        return {
            "upstream": {
                "repo": "MoonshotAI/kimi-code",
                "branch": "main",
                "trigger": "release",
                "npm_package": "@moonshot-ai/kimi-code",
                "npm_dist_tag": "latest",
                "tag_format": "@moonshot-ai/kimi-code@{version}",
                "contract_path": "packages/kap-server/schema/contract.txt",
                "kap_doc_path": "packages/kap-server/docs/kap.md",
                "seed_ref": "seedsha",
            },
            "target": {"repo": "qkunio/mooncode", "branch": "main"},
            "safety": {"armed_env": "BOT_ARMED"},
        }

    def test_tick_transient_error_does_not_advance_seen_version(self):
        state = {
            "upstream": {"seen_version": "2.8.1", "compat_sha": "base0000", "compat_blob": "blob0"},
            "inflight": None,
            "history": [],
        }
        run = pipeline.Run(conf=self._conf(), id="test-1", state=state, dry_run=False)
        with mock.patch.object(pipeline, "resolve_target", return_value=("head1111", "2.9.0")), \
             mock.patch.object(pipeline.github, "blob_sha", side_effect=RuntimeError("network 502")):
            with self.assertRaises(RuntimeError):
                pipeline.tick(run)
        self.assertEqual(state["upstream"]["seen_version"], "2.8.1")
        self.assertIsNone(state["inflight"])

    def test_tick_retries_adapting_and_marks_blocked_after_second_failure(self):
        state = {
            "upstream": {"seen_version": "2.9.0", "compat_sha": "base0000", "compat_blob": "blob0"},
            "inflight": {
                "head": "head1111",
                "label": "2.9.0",
                "contract_blob": "blob1",
                "status": "adapting",
                "attempts": 1,
            },
            "history": [],
        }
        run = pipeline.Run(conf=self._conf(), id="test-2", state=state, dry_run=False)
        fake_report = contract.Report(
            base_sha="base0000",
            head_sha="head1111",
            contract_unchanged=False,
            total_changes=1,
            consumed=[contract.Change("changed", "GET /api/v1/x response 200.data.a", "GET /api/v1/x", "string", "integer", "breaking", "type changed")],
            ignored_ops=[],
        )
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(pipeline, "RUNS", Path(d)), \
             mock.patch.object(pipeline, "resolve_target", return_value=("head1111", "2.9.0")), \
             mock.patch.object(pipeline.github, "blob_sha", return_value="blob1"), \
             mock.patch.object(pipeline.tg, "ensure_clone", return_value=Path(d)), \
             mock.patch.object(pipeline, "refresh_surface", return_value={"ops": {}}), \
             mock.patch.object(pipeline, "detect", return_value=fake_report), \
             mock.patch.object(pipeline.github, "file_at", return_value=""), \
             mock.patch.object(pipeline, "upstream_intents", return_value=""), \
             mock.patch.object(pipeline, "kap_doc_diff", return_value=""), \
             mock.patch.object(pipeline, "triage", side_effect=RuntimeError("boom")), \
             mock.patch.object(pipeline, "distill"):
            with self.assertRaises(RuntimeError):
                pipeline.tick(run)

        self.assertEqual(state["inflight"]["attempts"], 2)
        self.assertEqual(state["inflight"]["status"], "blocked")
        self.assertEqual(state["upstream"]["seen_version"], "2.9.0")
        self.assertFalse(pipeline.probe_needs_adapt(state, trigger="release", latest_version="2.9.0"))

        # 第 3 次调度（同版本）：直接快速跳过，不再调 github
        run2 = pipeline.Run(conf=self._conf(), id="test-3", state=state, dry_run=False)
        with mock.patch.object(pipeline, "resolve_target", return_value=("head1111", "2.9.0")), \
             mock.patch.object(pipeline.github, "blob_sha", side_effect=AssertionError("should not call")):
            self.assertEqual(pipeline.tick(run2), "no_change")

        # 显式 --version 2.9.0：可绕过 blocked 手动重跑
        run3 = pipeline.Run(conf=self._conf(), id="test-4", state=state, dry_run=False)
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(pipeline, "RUNS", Path(d)), \
             mock.patch.object(pipeline, "resolve_target", return_value=("head1111", "2.9.0")), \
             mock.patch.object(pipeline.github, "blob_sha", return_value="blob1"), \
             mock.patch.object(pipeline.tg, "ensure_clone", return_value=Path(d)), \
             mock.patch.object(pipeline, "refresh_surface", return_value={"ops": {}}), \
             mock.patch.object(pipeline, "detect", return_value=fake_report):
            self.assertEqual(pipeline.tick(run3, skip_agents=True, version="2.9.0"), "needs_adaptation")

    def test_tick_clears_stale_inflight_when_newer_version_is_compatible(self):
        state = {
            "upstream": {"seen_version": "2.9.0", "compat_sha": "base0000", "compat_blob": "blob0"},
            "inflight": {
                "head": "head1111",
                "label": "2.9.0",
                "contract_blob": "blob1",
                "status": "adapting",
                "attempts": 1,
            },
            "history": [],
        }
        run = pipeline.Run(conf=self._conf(), id="test-5", state=state, dry_run=False)
        with mock.patch.object(pipeline, "resolve_target", return_value=("head2222", "2.9.1")), \
             mock.patch.object(pipeline.github, "blob_sha", return_value="blob0"):
            self.assertEqual(pipeline.tick(run), "no_change")
        self.assertIsNone(state["inflight"])
        self.assertEqual(state["upstream"]["seen_version"], "2.9.1")
        self.assertEqual(state["upstream"]["compat_version"], "2.9.1")


class KimiErrorSurfacingTest(unittest.TestCase):
    def test_ensure_ok_includes_stderr_and_last_meta_event(self):
        with tempfile.TemporaryDirectory() as d:
            sd = Path(d)
            tr = sd / "patch.transcript.jsonl"
            err = sd / "patch.stderr.log"
            tr.write_text(
                '{"role":"meta","type":"system.version","version":"2.9.0"}\n'
                '{"role":"meta","type":"turn.step.retrying","error_name":"invalid_tool_arguments","error_message":"/line_offset must be integer"}\n',
                encoding="utf-8",
            )
            err.write_text("error: failed to run prompt: Prompt turn ended with reason: failed\n", encoding="utf-8")
            ok_res = kimi.KimiResult(0, "s1", "done", 3, 12.0, tr, err)
            kimi.ensure_ok(ok_res, "patch")

            bad_res = kimi.KimiResult(1, None, "", 15, 146.0, tr, err)
            with self.assertRaises(RuntimeError) as ctx:
                kimi.ensure_ok(bad_res, "patch")
            msg = str(ctx.exception)
            self.assertIn("exit=1", msg)
            self.assertIn("Prompt turn ended with reason: failed", msg)
            self.assertIn("invalid_tool_arguments: /line_offset must be integer", msg)

    def test_patch_surfaces_kimi_failure_instead_of_no_changes(self):
        with tempfile.TemporaryDirectory() as d:
            sd = Path(d)
            tr = sd / "patch.transcript.jsonl"
            err = sd / "patch.stderr.log"
            tr.write_text("", encoding="utf-8")
            err.write_text("error: Prompt turn ended with reason: failed\n", encoding="utf-8")
            bad_res = kimi.KimiResult(1, None, "", 5, 30.0, tr, err)
            conf = {"target": {"branch": "main", "branch_prefix": "bot/kap-"}, "verify": {"commands": []}}
            run = pipeline.Run(conf=conf, id="test-patch-err", state={}, dry_run=True, label="2.9.0")
            rep = contract.Report(
                base_sha="base0000",
                head_sha="head1111",
                contract_unchanged=False,
                total_changes=1,
                consumed=[],
                ignored_ops=[],
            )
            tri = {"incompatible": True, "items": [{"id": "T1", "title": "err"}]}
            with mock.patch.object(pipeline, "RUNS", sd), \
                 mock.patch.object(pipeline, "run_kimi", return_value=bad_res):
                with self.assertRaises(RuntimeError) as ctx:
                    pipeline.patch(run, rep, tri, sd, {"ops": {}})
            self.assertIn("kimi [patch] 异常退出", str(ctx.exception))
            self.assertNotIn("没有产生任何改动", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
