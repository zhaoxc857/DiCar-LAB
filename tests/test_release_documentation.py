from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ReleaseDocumentationTests(unittest.TestCase):
    def test_dashboard_features_are_in_release_notes(self):
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertLess(changelog.index("## v1.17.0"), changelog.index("## v1.16.0"))
        section = changelog.split("## v1.16.0")[0]
        for term in ("Ctrl+K", "总览", "示波器", "未确认"):
            self.assertIn(term, section)

    def test_readme_names_download_and_documents_wireless_flashing(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        version = (ROOT / "VERSION.txt").read_text(encoding="utf-8").strip().split()[-1]
        self.assertIn(f"DiCAR-LAB-{version}-Windows-x64.zip", readme)
        self.assertIn(f"DiCAR-LAB-{version}-Windows-x64-onefile.exe", readme)
        self.assertIn("LOCALAPPDATA", readme)
        self.assertIn("https://github.com/zhaoxc857/DiCar-LAB/releases", readme)
        self.assertIn("无限烧录路线图", readme)
        self.assertIn("stm32flash", readme)
        self.assertIn("BOOT0", readme)

    def test_changelog_starts_with_v181_release(self):
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertLess(changelog.index("## v1.10.0"), changelog.index("## v1.9.0"))

    def test_changelog_documents_v1150_behavior_changes(self):
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertLess(changelog.index("## v1.15.0"), changelog.index("## v1.14.0"))
        head = changelog[changelog.index("## v1.15.0"):changelog.index("## v1.14.0")]
        for fragment in ("闭环仿真", "DeepSeek", "QSettings", "8→4", "系统辨识", "TCP"):
            self.assertIn(fragment, head)

    def test_readme_documents_deepseek_network_and_key_storage(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for fragment in ("DeepSeek", "DEEPSEEK_API_KEY", "ai/deepseek_api_key", "api.deepseek.com",
                         "默认离线", "score_weights", "系统辨识"):
            self.assertIn(fragment, readme)
        self.assertNotIn("AI 规则调参与阶跃测试", readme)


if __name__ == "__main__":
    unittest.main()
