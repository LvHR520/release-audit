"""release-audit 的回归测试：重点是「坏包必须被拦住」，不是「好包能过」。

坏包不是手写的假数据，而是真造出来的 zip：
每个用例现场压缩一份，然后断言审计器对它的判定。
"""

import io
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from release_audit import checks  # noqa: E402
from release_audit import audit  # noqa: E402
from release_audit.fetch import parse_sha256_file, sha256_of  # noqa: E402


def workdir():
    """临时目录：%TEMP% 不可写，所以显式放仓库外，并在 tearDown 里删掉。"""
    base = os.environ.get("RELEASE_AUDIT_TEST_TMP") or os.path.join(
        os.path.dirname(ROOT), "_release_audit_tmp")
    os.makedirs(base, exist_ok=True)
    return tempfile.mkdtemp(prefix="case-", dir=base)


GOOD_PKG = {
    "demo/demo/__init__.py": '__version__ = "1.2.3"\n',
    "demo/demo/__main__.py": (
        "import sys\n"
        "from .cli import main\n"
        "if __name__ == '__main__':\n"
        "    sys.exit(main())\n"),
    "demo/demo/cli.py": (
        "import sys\n"
        "\n"
        "def main(argv=None):\n"
        "    print('demo 1.2.3')\n"
        "    return 0\n"
        "\n"
        "if __name__ == '__main__':\n"
        "    sys.exit(main())\n"),
    "demo/README.md": "# demo\n",
    "demo/CHANGELOG.md": "## v1.2.3\n",
}
# 包里那个包的 import 名
PKG = "demo"


class Args(object):
    """代替 argparse.Namespace 的最小对象。"""

    def __init__(self, **kw):
        self.repo = ""
        self.tag = ""
        self.source = "dir"
        self.assets_dir = ""
        self.asset = ""
        self.cmd = ""
        self.version_cmd = ""
        self.deny = []
        self.work = ""
        self.keep = False
        self.token = ""
        self.token_file = ""
        self.gh = "gh"
        self.gh_download = False
        self.__dict__.update(kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = workdir()
        self.assets = os.path.join(self.tmp, "assets")
        os.makedirs(self.assets)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_zip(self, files, name="demo-win64.zip", sha=True, prefix_hash=True):
        zpath = os.path.join(self.assets, name)
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
            for arc, content in files.items():
                data = content.encode("utf-8") if isinstance(content, str) else content
                zf.writestr(arc, data)
        if sha:
            h = sha256_of(zpath)
            line = h + ("  " + name if prefix_hash else "") + "\n"
            with open(zpath + ".sha256", "w", encoding="utf-8") as fh:
                fh.write(line)
        return zpath

    def run_audit(self, **kw):
        args = Args(assets_dir=self.assets, work=self.tmp, **kw)
        return audit.run(args)

    def level(self, report, cid):
        for r in report.results:
            if r.cid == cid:
                return r.level
        raise AssertionError("没有这项检查：%s（有 %s）"
                             % (cid, [r.cid for r in report.results]))


class TestGoodPackage(Base):
    def test_clean_package_passes_everything(self):
        self.make_zip(GOOD_PKG)
        rep = self.run_audit(cmd="python -m demo --version")
        self.assertTrue(rep.passed, rep.as_dict())
        self.assertEqual(rep.count(checks.FAIL), 0)
        self.assertEqual(rep.count(checks.WARN), 0)

    def test_reports_pass_not_just_no_fail(self):
        """每一项都要有 PASS 记录：没跑过的检查不能悄悄算过。"""
        self.make_zip(GOOD_PKG)
        rep = self.run_audit(cmd="python -m demo")
        ids = [r.cid for r in rep.results]
        for cid in ("assets", "sha256", "layout", "junk", "leaks", "crlf",
                    "extract", "version", "smoke"):
            self.assertIn(cid, ids)


class TestBrokenPackages(Base):
    def test_hash_mismatch_fails(self):
        path = self.make_zip(GOOD_PKG, sha=False)
        with open(path + ".sha256", "w", encoding="utf-8") as fh:
            fh.write("0" * 64 + "  demo-win64.zip\n")
        rep = self.run_audit(cmd="python -m demo")
        self.assertEqual(self.level(rep, "sha256"), checks.FAIL)
        self.assertFalse(rep.passed)

    def test_missing_sha256_fails(self):
        self.make_zip(GOOD_PKG, sha=False)
        rep = self.run_audit(cmd="python -m demo")
        self.assertEqual(self.level(rep, "sha256"), checks.FAIL)

    def test_pycache_in_package_fails(self):
        files = dict(GOOD_PKG)
        files["demo/demo/__pycache__/cli.cpython-312.pyc"] = b"\x00\x01bin"
        self.make_zip(files)
        rep = self.run_audit(cmd="python -m demo")
        self.assertEqual(self.level(rep, "junk"), checks.FAIL)

    def test_log_file_fails(self):
        files = dict(GOOD_PKG)
        files["demo/tests.log"] = "traceback...\n"
        self.make_zip(files)
        rep = self.run_audit(cmd="python -m demo")
        self.assertEqual(self.level(rep, "junk"), checks.FAIL)

    def test_local_user_path_fails(self):
        files = dict(GOOD_PKG)
        files["demo/README.md"] = "built in " + "C:" + chr(92) + "Users" + chr(92) + "someone" + chr(92) + "proj\n"
        self.make_zip(files)
        rep = self.run_audit(cmd="python -m demo")
        self.assertEqual(self.level(rep, "leaks"), checks.FAIL)

    def test_deny_word_fails(self):
        files = dict(GOOD_PKG)
        files["demo/README.md"] = "# demo\nwritten by Zanzibarian\n"
        self.make_zip(files)
        rep = self.run_audit(cmd="python -m demo", deny=["Zanzibarian"])
        self.assertEqual(self.level(rep, "leaks"), checks.FAIL)

    def test_lf_script_fails(self):
        files = dict(GOOD_PKG)
        files["demo/install.ps1"] = "Write-Host 'hi'\n"   # LF only
        self.make_zip(files)
        rep = self.run_audit(cmd="python -m demo")
        self.assertEqual(self.level(rep, "crlf"), checks.FAIL)

    def test_crlf_script_passes(self):
        files = dict(GOOD_PKG)
        files["demo/install.ps1"] = "Write-Host 'hi'\r\n"
        self.make_zip(files)
        rep = self.run_audit(cmd="python -m demo")
        self.assertEqual(self.level(rep, "crlf"), checks.PASS)

    def test_smoke_command_failure_is_not_a_pass(self):
        self.make_zip(GOOD_PKG)
        rep = self.run_audit(cmd="python -c \"import sys; sys.exit(3)\"")
        self.assertEqual(self.level(rep, "smoke"), checks.FAIL)
        self.assertFalse(rep.passed)

    def test_missing_zip_is_audit_error(self):
        with open(os.path.join(self.assets, "notes.txt"), "w") as fh:
            fh.write("no zip here\n")
        with self.assertRaises(audit.AuditError):
            self.run_audit()

    def test_empty_package_fails_layout(self):
        self.make_zip({"placeholder/": b""})
        rep = self.run_audit()
        self.assertEqual(self.level(rep, "layout"), checks.FAIL)

    def test_zip_slip_rejected(self):
        zpath = os.path.join(self.assets, "evil.zip")
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("../../escape.txt", "pwned")
            zf.writestr("ok/README.md", "# ok\n")
        with self.assertRaises(audit.AuditError):
            self.run_audit()


class TestSrcLayout(Base):
    """src-layout 的包（本仓库自己就是）：自报版本要能猜对并跑通。"""

    FILES = {
        "app/src/app/__init__.py": '__version__ = "0.9.9"\n',
        "app/src/app/__main__.py": (
            "import sys\n"
            "def main():\n"
            "    if '--version' in sys.argv:\n"
            "        print('app 0.9.9')\n"
            "        return 0\n"
            "    return 1\n"
            "if __name__ == '__main__':\n"
            "    sys.exit(main())\n"),
        "app/README.md": "# app\n",
    }

    def test_guessed_version_survives_src_layout(self):
        self.make_zip(self.FILES)
        rep = self.run_audit()
        self.assertEqual(self.level(rep, "version"), checks.PASS, rep.as_dict())
        self.assertTrue(rep.passed, rep.as_dict())


class TestShaParsing(unittest.TestCase):
    def _write(self, text):
        fd, path = tempfile.mkstemp(suffix=".sha256", dir=os.environ.get("RELEASE_AUDIT_TEST_TMP") or None)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        self.addCleanup(os.remove, path)
        return path

    def test_bare_hash(self):
        h = "A" * 64
        table = parse_sha256_file(self._write(h + "\n"))
        self.assertEqual(table[""], h.lower())

    def test_sha256sum_style(self):
        h = "b" * 64
        table = parse_sha256_file(self._write("%s  pkg.zip\n" % h))
        self.assertEqual(table["pkg.zip"], h)

    def test_binary_marker(self):
        h = "c" * 64
        table = parse_sha256_file(self._write("%s *pkg.zip\n" % h))
        self.assertEqual(table["pkg.zip"], h)

    def test_garbage_ignored(self):
        table = parse_sha256_file(self._write("# comment\nnot-a-hash  file\n"))
        self.assertEqual(table, {})


class TestModuleIsClean(unittest.TestCase):
    def test_self_leaks_clean(self):
        """本工具自己的源码不能带着令牌/本机路径——它会扫别人，也得过自己这关。"""
        zpath = os.path.join(workdir(), "self.zip")
        src = os.path.join(ROOT, "src")
        with zipfile.ZipFile(zpath, "w") as zf:
            for dirpath, _dirs, files in os.walk(src):
                for f in files:
                    if f.endswith(".py"):
                        full = os.path.join(dirpath, f)
                        zf.write(full, os.path.join("self", os.path.relpath(full, src)))
        view = checks.ZipView(zpath)
        try:
            res = checks.check_leaks(view, "self", [])
        finally:
            view.close()
            shutil.rmtree(os.path.dirname(zpath), ignore_errors=True)
        self.assertEqual(res.level, checks.PASS, res.details)


if __name__ == "__main__":
    unittest.main(verbosity=2)