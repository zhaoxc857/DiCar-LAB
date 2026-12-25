from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "windows-release.yml"


class WindowsReleaseWorkflowTests(unittest.TestCase):
    def test_workflow_builds_tests_and_publishes_portable_release(self):
        self.assertTrue(WORKFLOW.is_file(), "Windows release workflow is missing")

        source = WORKFLOW.read_text(encoding="utf-8")
        workflow = yaml.load(source, Loader=yaml.BaseLoader)

        # 顶层只读（审计整改）：写权限只允许出现在标签发布 job 上
        self.assertEqual(workflow["permissions"]["contents"], "read")
        jobs = workflow["jobs"]
        self.assertIn("build", jobs)
        self.assertIn("release", jobs)
        self.assertEqual(jobs["build"]["permissions"]["contents"], "read")
        self.assertEqual(jobs["release"]["permissions"]["contents"], "write")
        self.assertEqual(
            "startsWith(github.ref, 'refs/tags/v')",
            jobs["release"].get("if"),
            "发布 job 必须只在 v 标签推送时触发",
        )
        # 发布必须同时依赖 Windows 构建与 Linux 测试 job
        self.assertEqual(["build", "test-linux"], jobs["release"].get("needs"))

        # Linux 测试 job：只读权限、offscreen 跑全量单测
        self.assertIn("test-linux", jobs)
        self.assertEqual(jobs["test-linux"]["permissions"]["contents"], "read")
        self.assertEqual(jobs["test-linux"]["env"]["QT_QPA_PLATFORM"], "offscreen")
        linux_steps = " ".join(str(step) for step in jobs["test-linux"]["steps"])
        self.assertIn("python -B tools/run_tests.py -v", linux_steps)

        # build job 在测试之前先跑 ruff
        build_names = [step.get("name") for step in jobs["build"]["steps"]]
        self.assertLess(build_names.index("Lint (ruff)"), build_names.index("Run test suite"))
        self.assertIn("python -m ruff check .", source)
        self.assertIn("python -B tools/run_tests.py -v", str(jobs["build"]["steps"]))
        self.assertIn("build_portable_windows.ps1", source)
        self.assertIn("build_onefile_windows.ps1", source)
        # 第三方 action 全部固定到完整 commit SHA（供应链收紧），不得用可移动 tag
        self.assertIn(
            "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",
            source,
        )
        self.assertIn(
            "actions/checkout@11d5960a326750d5838078e36cf38b85af677262",
            source,
        )
        self.assertIn(
            "actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065",
            source,
        )
        self.assertIn(
            "softprops/action-gh-release@3bb12739c298aeb8a4eeaf626c5b8d85266b0e65",
            source,
        )
        # 不残留任何可移动 major tag 引用
        self.assertNotIn("action-gh-release@v2", source)
        self.assertNotIn("actions/checkout@v4", source)
        self.assertNotIn("actions/setup-python@v5", source)
        self.assertNotIn("actions/upload-artifact@v4", source)
        self.assertNotIn("actions/download-artifact@v4", source)

    def test_upload_and_release_steps_are_in_separate_jobs(self):
        source = WORKFLOW.read_text(encoding="utf-8")
        workflow = yaml.load(source, Loader=yaml.BaseLoader)
        upload_job = workflow["jobs"]["build"]["steps"]
        release_job = workflow["jobs"]["release"]["steps"]
        upload_text = " ".join(str(s) for s in upload_job)
        release_text = " ".join(str(s) for s in release_job)
        self.assertIn("actions/upload-artifact@", upload_text)
        self.assertIn("softprops/action-gh-release@", release_text)
        self.assertNotIn("softprops", upload_text)


if __name__ == "__main__":
    unittest.main()
