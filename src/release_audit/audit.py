"""把 fetch + checks 串成一次完整审计。

顺序是固定的，因为报告就是按这个顺序读的：
  资产 → 哈希 → 结构 → 无用物 → 脱敏 → 换行 → 解压 → 自报版本 → 冒烟

前六项只读 zip（不落盘解压），后三项才真的解压到临时目录里跑命令——
「从解压目录跑通」才是「陌生人拿到能用」的直接证据。
"""

import os
import shlex
import shutil
import tempfile

from . import checks
from .fetch import FetchError, get_release

PASS, FAIL, WARN = checks.PASS, checks.FAIL, checks.WARN


class AuditError(Exception):
    """审计没能完成（下载失败、没有资产）。这和「审计出问题」不同，退出码 2。"""


class Report(object):
    def __init__(self, rel, results, extracted_to=""):
        self.rel = rel
        self.results = results
        self.extracted_to = extracted_to

    def count(self, level):
        return len([r for r in self.results if r.level == level])

    @property
    def passed(self):
        return self.count(FAIL) == 0

    def as_dict(self):
        return {
            "tool": "release-audit",
            "repo": self.rel.repo,
            "tag": self.rel.tag,
            "source": self.rel.source,
            "extracted_to": self.extracted_to,
            "pass": self.count(PASS),
            "warn": self.count(WARN),
            "fail": self.count(FAIL),
            "results": [r.as_dict() for r in self.results],
        }


def _extract(view, prefix, dest):
    """安全解压：拒绝绝对路径和 ..，防止 zip slip 写到目标目录外。

    保留 zip 里的原始路径（含顶层目录），因为「用户解压后看到的目录结构」
    本身就是被测对象——剥掉顶层目录会掩盖包本身的结构问题。
    """
    root = os.path.abspath(dest)
    for i in view.infos:
        rel = checks.pathfix(i.filename.replace("\\", "/"))
        target = os.path.abspath(os.path.join(root, rel))
        if not target.startswith(root + os.sep) and target != root:
            raise AuditError("包内有越界路径（zip slip）：%s" % i.filename)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with view.zf.open(i) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)


def _pick_zip(rel, wanted):
    zips = rel.zips()
    if wanted:
        for z in zips:
            if z.name == wanted:
                return z
        raise AuditError("资产里没有叫 %s 的 zip（有：%s）"
                         % (wanted, "、".join(z.name for z in zips)))
    return zips[0]


def run(args):
    """执行一次审计并返回 Report；失败时抛 AuditError。"""
    work = os.path.abspath(args.work or _default_work())
    os.makedirs(work, exist_ok=True)

    try:
        rel = get_release(args, work)
    except FetchError as exc:
        raise AuditError(str(exc))
    results = []

    results.append(checks.check_assets(rel))
    target = _pick_zip(rel, args.asset)
    results.append(checks.check_sha256(rel, [target]))

    if not target.local_path or not os.path.isfile(target.local_path):
        raise AuditError("zip 没下到本地：%s" % target.name)

    view = checks.ZipView(target.local_path)
    try:
        prefix = view.common_prefix()
        results.append(checks.check_layout(view, prefix))
        results.append(checks.check_junk(view, prefix))
        results.append(checks.check_leaks(view, prefix, args.deny or []))
        results.append(checks.check_crlf(view, prefix))

        dest = tempfile.mkdtemp(prefix="release-audit-", dir=work)
        # 保留顶层目录，和用户真正解压看到的完全一样；
        # root 是包里那个顶层目录（有 prefix 时），命令在这里跑
        _extract(view, prefix, dest)
        root = os.path.join(dest, prefix) if prefix else dest

        missing = checks.check_files_exist(view, prefix, dest)
        results.append(checks.Result(
            "extract", "解压",
            FAIL if missing else PASS,
            ("%d 个文件没解出来" % len(missing)) if missing else
            ("%d 个文件全部解出" % len(view.infos)),
            missing[:8]))

        # 自报版本：给了命令就跑，没给但看得出是 Python 包就试着找入口
        extra_roots = [p for p in _package_roots(root) if p != root]
        version_cmd = _split_cmd(args.version_cmd) or _guess_version_cmd(rel.repo, root)
        results.append(checks.check_entry_cmd(version_cmd, root, "version", "自报版本",
                                              extra_roots=extra_roots))

        # 冒烟：真正的「陌生人能不能跑」
        smoke_cmd = _split_cmd(args.cmd)
        results.append(checks.check_entry_cmd(smoke_cmd, root, "smoke", "冒烟运行",
                                              extra_roots=extra_roots))
    finally:
        view.close()

    return Report(rel, results, extracted_to=root)


def _default_work():
    """挑一个真的可写的临时目录。

    tempfile.gettempdir() 在 Windows 上会静默回退：%TEMP% 不可写时就返回当前目录，
    于是审计产物散落在仓库根（clip2md 那次留下过 42 个 tmp 目录，同一个坑）。
    这里显式试写，写不进就依次换 TMP / TEMP / 当前目录下的 .release-audit-tmp。
    """
    cands = [tempfile.gettempdir(), os.environ.get("TMP"), os.environ.get("TEMP"),
             os.path.join(os.getcwd(), ".release-audit-tmp")]
    for c in cands:
        if not c:
            continue
        try:
            os.makedirs(c, exist_ok=True)
            probe = os.path.join(c, ".release-audit-write-probe")
            with open(probe, "w", encoding="utf-8") as fh:
                fh.write("ok")
            os.remove(probe)
            return c
        except OSError:
            continue
    raise AuditError("找不到可写的临时目录，用 --work 指定一个")


def _split_cmd(text):
    """把 --cmd 的字符串拆成参数列表。

    Windows 上必须按 Windows 规则拆：posix=False 会把 "python -m x"
    拆成每个字符一个参数（command not found: p），这是真的踩过的坑。
    """
    text = (text or "").strip()
    if not text:
        return []
    return [p.strip('"') for p in shlex.split(text, posix=(os.name != "nt")) if p != ""]


def _guess_version_cmd(repo, root):
    """从 zip 里 infer 出 --version 该跑什么；推不出来就返回空（WARN，不算阻断）。

    注意一定要带 --version：不少 CLI 不带参数时会读剪贴板 / stdin / 交互，
    「跑通了」可能是它等到了用户输入，而不是程序真的能用。

    两种真实布局都要认：
      root/<pkg>/__init__.py      —— 平铺仓库
      root/src/<pkg>/__init__.py  —— src-layout（本仓库和 repo-preflight 都是）
    """
    _ = repo
    pkg = ""
    for base in (root, os.path.join(root, "src")):
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            if (os.path.isdir(os.path.join(base, name))
                    and os.path.isfile(os.path.join(base, name, "__init__.py"))):
                pkg = name
                break
        if pkg:
            break
    if not pkg:
        return []
    py = checks.find_python()
    if not py:
        return []
    return [py, "-m", pkg, "--version"]


def _package_roots(root):
    """import 时要把哪些目录放进 PYTHONPATH：平铺布局是 root，src-layout 是 root/src。"""
    roots = [root]
    src = os.path.join(root, "src")
    if os.path.isdir(src):
        roots.insert(0, src)
    return roots


def cleanup(report):
    """临时解压目录用完就删；--keep 时保留并返回路径。"""
    if report and report.extracted_to and os.path.isdir(report.extracted_to):
        parent = os.path.dirname(report.extracted_to)
        try:
            shutil.rmtree(parent if os.path.basename(parent).startswith("release-audit-")
                          else report.extracted_to)
        except OSError:
            pass
