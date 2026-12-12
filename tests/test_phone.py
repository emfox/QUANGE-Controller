"""phone.html sanity: the script parses, and every id it touches exists."""
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "phone.html").read_text(encoding="utf-8")
SCRIPT = HTML.split("<script>")[1].split("</script>")[0]


class PhoneTests(unittest.TestCase):
    def test_script_parses(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
            fh.write(SCRIPT)
            path = fh.name
        try:
            subprocess.run([node, "--check", path], check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        finally:
            pathlib.Path(path).unlink()

    def test_every_referenced_id_exists(self):
        ids = set(re.findall(r'\$\("([A-Za-z0-9_]+)"\)', SCRIPT))
        present = set(re.findall(r'id="([A-Za-z0-9_]+)"', HTML))
        self.assertEqual(sorted(ids - present), [], "ids used by the script but absent from the DOM")

    def test_no_inner_html_with_device_data(self):
        # Device bytes are rendered with textContent/createElement only; innerHTML
        # is reserved for static empty-state markup.
        for line in SCRIPT.splitlines():
            if "innerHTML" not in line:
                continue
            stripped = line.strip()
            # Only the static empty-state placeholders and clearing are allowed.
            self.assertTrue(stripped.endswith('"";') or "empty" in stripped, stripped)


if __name__ == "__main__":
    unittest.main()
