from hashlib import sha256
from io import BytesIO
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import tomllib
import unittest
from unittest.mock import patch

from deploy import verify_release
from fdu_mcp import __main__ as app, browser


class VersionCheck(unittest.IsolatedAsyncioTestCase):
    async def test_version_agreement(self):
        root = Path(__file__).resolve().parents[1]
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        packages = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))["package"]
        version = project["version"]
        self.assertEqual([p["version"] for p in packages if p["name"] == project["name"]], [version])
        with TemporaryDirectory() as d, patch.object(browser, "state_dir", return_value=Path(d)):
            self.assertEqual((await app.server.health(None)).version, version)


class ReleaseFiles(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.rev = "e" * 40
        self.path = self.root / "bundle.tgz"
        (self.root / "REVISION").write_text(self.rev)
        (self.root / "fdu_mcp").mkdir()
        self.paths = ["pyproject.toml", "uv.lock", "README.md", "fdu_mcp/__main__.py", "fdu_mcp/dispatch.py"]
        for name in self.paths:
            (self.root / name).write_bytes(b"demo")
        self.build()

    def build(self, extra=None):
        with tarfile.open(self.path, "w:gz", pax_headers={"comment": self.rev}) as tar:
            for name in self.paths + ([extra] if extra else []):
                entry = tarfile.TarInfo(name)
                entry.size = 4
                tar.addfile(entry, BytesIO(b"demo"))
        self.sha = sha256(self.path.read_bytes()).hexdigest()

    def test_archive_and_installed_revision(self):
        self.assertEqual(verify_release.verify(self.root, self.path, self.sha), (self.rev, len(self.paths)))
        for digest, rev in [(self.sha, "d" * 40), ("b" * 64, self.rev)]:
            with self.assertRaises(ValueError):
                verify_release.verify(self.root, self.path, digest, rev)
        (self.root / "REVISION").write_text("a" * 40)
        with self.assertRaises(ValueError):
            verify_release.verify(self.root, self.path, self.sha)

    def test_modified_missing_and_extra_files(self):
        extra = self.root / "fdu_mcp/extra.py"
        extra.write_bytes(b"demo")
        with self.assertRaises(ValueError):
            verify_release.verify(self.root, self.path, self.sha)
        extra.unlink()
        target = self.root / "fdu_mcp/dispatch.py"
        target.write_bytes(b"diff")
        with self.assertRaises(ValueError):
            verify_release.verify(self.root, self.path, self.sha)
        target.unlink()
        with self.assertRaises(OSError):
            verify_release.verify(self.root, self.path, self.sha)

    def test_rejects_noncanonical_and_duplicate_names_without_extraction(self):
        for extra in ["../bad", "/bad", "C:/bad", "bad\\bad", "README.md"]:
            self.build(extra)
            with self.assertRaises(ValueError):
                verify_release.verify(self.root, self.path, self.sha)
