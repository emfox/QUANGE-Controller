"""Documentation checks: link integrity, asset presence, manifest validity."""
import json
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
MD_FILES = sorted(ROOT.glob("*.md")) + sorted(ROOT.glob("docs/*.md")) + [ROOT / "firmware/README.md"]
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


class LinkTests(unittest.TestCase):
    def test_relative_links_resolve(self):
        missing = []
        for path in MD_FILES:
            text = path.read_text(encoding="utf-8")
            for raw in LINK.findall(text):
                target = raw.split("#")[0]
                if not target or re.match(r"^[a-z]+:", target):
                    continue
                resolved = (path.parent / target).resolve()
                if not resolved.exists():
                    missing.append(f"{path.relative_to(ROOT)} -> {raw}")
        self.assertEqual(missing, [], "broken relative links")

    def test_documented_tools_exist(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        for name in re.findall(r"tools/([A-Za-z0-9_]+\.py)", text):
            self.assertTrue((ROOT / "tools" / name).exists(), name)

    def test_readme_links_the_web_app(self):
        for name in ("README.md", "README.en.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn("phone.html", text)


class AssetTests(unittest.TestCase):
    def test_pwa_assets_exist(self):
        for rel in ("manifest.webmanifest", "sw.js",
                    "icons/icon-192.png", "icons/icon-512.png",
                    "icons/icon-maskable-512.png"):
            self.assertTrue((ROOT / rel).exists(), rel)

    def test_manifest_is_valid(self):
        data = json.loads((ROOT / "manifest.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual(data["start_url"], "./phone.html")
        self.assertEqual(data["display"], "standalone")
        sizes = {icon["sizes"] for icon in data["icons"]}
        self.assertIn("192x192", sizes)
        self.assertIn("512x512", sizes)
        for icon in data["icons"]:
            path = (ROOT / icon["src"]).resolve()
            self.assertTrue(path.exists(), icon["src"])

    def test_service_worker_precaches_existing_files(self):
        text = (ROOT / "sw.js").read_text(encoding="utf-8")
        for rel in re.findall(r'"\./([^"]+)"', text):
            self.assertTrue((ROOT / rel).exists(), rel)


if __name__ == "__main__":
    unittest.main()
