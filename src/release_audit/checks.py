"""判定层：把「这个包能不能用」拆成一条条互不相干的检查。

每条检查返回一个 Result（level 只用 pass / fail / warn），
run_all() 按固定顺序跑完，cli.py 只负责排版和退出码。

原则和 repo-preflight 一致：只报能落到具体文件的问题，不猜、不修。
"""

import os
import platform
import re
import stat
import sys
import zipfile

from .fetch import parse_sha256_file, sha256_of

PASS, FAIL, WARN = "pass", "fail", "warn"

# 判据里的模式一律拆开拼，不然本工具的源码会被自己的脱敏检查命中
# （和 repo-preflight 的 "gh" + "_..." 是同一个坑）。
_BS = chr(92)
_SEP = re.compile(re.escape(_BS) + "{1,2}|[./]")   # 一个或多个 \ ，或 / .

EOL_EXTS = (".ps1", ".psm1", ".vbs", ".vbe", ".bat", ".cmd", ".reg", ".inf")
ENTRY_NAMES = ("main" + ".py", "__main__" + ".py", "cli" + ".py", "setup" + ".py",
               "pyproject" + ".toml", "package" + ".json")
JUNK_DIRS = {"__pycache__", "node_modules", ".venv", "venv", ".git", ".idea", ".vscode"}
JUNK_FILES = (".pyc", ".pyo", ".log", ".tmp", ".DS_Store", "Thumbs.db")

MAX_TEXT_BYTES = 4 * 1024 * 1024


class Result(object):
    def __init__(self, cid, title, level, message, details=None, evidence=""):
        self.cid = cid
        self.title = title
        self.level = level
        self.message = message
        self.details = list(details or [])
        self.evidence = evidence      # 成功时也要有「我看见了什么」的凭据

    def as_dict(self):
        return {"id": self.cid, "title": self.title, "level": self.level,
                "message": self.message, "details": self.details,
                "evidence": self.evidence}


# --------------------------------------------------------------------------
# 脱敏模式
# --------------------------------------------------------------------------
def _token_patterns():
    return [
        ("GitHub 令牌", re.compile("gh" + "[pousr]_[A-Za-z0-9]{30,}")),
        ("GitHub 细粒度令牌", re.compile("github" + "_pat_[A-Za-z0-9_]{20,}")),
        ("sk- 风格密钥", re.compile("sk" + "-[A-Za-z0-9]{20,}")),
        ("AWS 访问密钥", re.compile("AKIA" + "[0-9A-Z]{16}")),
        ("私钥文件", re.compile("-----BEGIN " + "[A-Z ]*PRIVATE KEY-----")),
    ]


def _path_pattern_win():
    # X:\Users\<name>\ 式的本机路径。
    # 反斜杠既要拼开（否则源码本身构成字面量、扫自己就红灯），又要 re.escape
    # （否则 "\\+" 里的 "\\" 是转义字符，整个模式匹配不到任何真路径）。
    bs = re.escape(_BS)
    return re.compile("(?<![A-Za-z0-9])[A-Za-z]:" + bs + "{1,2}Users" + bs
                      + "{1,2}([A-Za-z0-9._-]{2,})")


def _mask(value):
    """报告会被截图、被贴进 issue，泄露值必须打码。"""
    if len(value) <= 6:
        return value[:1] + "…"
    return value[:3] + "…" + value[-2:]


def _short(text, n=120):
    text = text.strip().replace("\r", "").replace("\n", " | ")
    return text if len(text) <= n else text[: n - 1] + "…"


# --------------------------------------------------------------------------
# zip 读取：不落盘就能看内容，也顺便拦 zip slip / 炸弹
# --------------------------------------------------------------------------
class ZipView(object):
    def __init__(self, path):
        self.path = path
        self.zf = zipfile.ZipFile(path)
        self.infos = [i for i in self.zf.infolist() if not i.is_dir()]
        self.total = sum(i.file_size for i in self.infos)

    def close(self):
        self.zf.close()

    def read(self, info, limit=MAX_TEXT_BYTES):
        """只读前 limit 字节；压缩炸弹不能把内存吃穿。"""
        with self.zf.open(info) as fh:
            return fh.read(limit)

    def common_prefix(self):
        """包内统一顶层目录（git archive --prefix=xxx/ 的产物）。没有就返回空串。"""
        tops = set()
        for i in self.infos:
            parts = i.filename.replace("\\", "/").split("/")
            if len(parts) >= 2 and parts[0]:
                tops.add(parts[0])
        if len(self.infos) and len(tops) == 1:
            top = tops.pop()
            for i in self.infos:
                if not i.filename.replace("\\", "/").startswith(top + "/"):
                    return ""
            return top
        return ""

    def strip(self, name, prefix):
        n = name.replace("\\", "/")
        if prefix and n.startswith(prefix + "/"):
            n = n[len(prefix) + 1:]
        return n


# --------------------------------------------------------------------------
# 各项检查
# --------------------------------------------------------------------------
def check_assets(rel):
    """1. zip 在不在、大小合不合理。"""
    zips = rel.zips()
    if not zips:
        return Result("assets", "资产存在", FAIL,
                      "Release 里没有 .zip，用户下了也没东西",
                      [a.name for a in rel.assets] or ["（资产列表为空）"])
    details = []
    empty = []
    for a in zips:
        size = a.size
        if a.local_path and os.path.isfile(a.local_path):
            size = os.path.getsize(a.local_path)
        details.append("%s  %s" % (a.name, fmt_bytes(size or 0)))
        if not size:
            empty.append(a.name)
    if empty:
        return Result("assets", "资产存在", FAIL,
                      "zip 大小是 0：%s" % "、".join(empty), details)
    return Result("assets", "资产存在", PASS,
                  "有 %d 个 zip" % len(zips), details)


def check_sha256(rel, zips):
    """2. sha256 对得上：先认 GitHub 的 digest，再认包内的 .sha256 文件。"""
    sha_assets = [a for a in rel.assets
                  if a.name.lower().endswith((".sha256", ".sha256sum", ".sha", ".checksum"))]
    details = []
    problems = []
    for z in zips:
        if not z.local_path:
            problems.append("%s 没下到本地，无法核对" % z.name)
            continue
        actual = sha256_of(z.local_path)
        expected = ""
        origin = ""
        if z.digest.startswith("sha256:"):
            expected, origin = z.digest.split(":", 1)[1].lower(), "GitHub digest"
        if not expected:
            for sa in sha_assets:
                if not sa.local_path:
                    continue
                table = parse_sha256_file(sa.local_path)
                # 只有哈希没文件名时，认为它属于同目录的唯一一个 zip
                if len(table) == 1 and "" in table:
                    expected, origin = list(table.values())[0], sa.name
                elif z.name in table:
                    expected, origin = table[z.name], sa.name
                if expected:
                    break
        if not expected:
            problems.append("%s 没有任何 sha256（既无 GitHub digest 也无校验文件）" % z.name)
            continue
        if expected == actual:
            details.append("%s  %s…  (%s)" % (z.name, actual[:12], origin))
        else:
            problems.append("%s 哈希不符：期望 %s…，实际 %s…（来源 %s）"
                            % (z.name, expected[:12], actual[:12], origin))
    if problems:
        return Result("sha256", "sha256 校验", FAIL,
                      "%d 处不对" % len(problems), problems + details)
    return Result("sha256", "sha256 校验", PASS,
                  "%d 个 zip 全部对上" % len(zips), details)


def check_layout(view, prefix):
    """3. 解压后结构对：有 README、入口文件、不是空包。"""
    names = [view.strip(i.filename, prefix) for i in view.infos]
    if not names:
        return Result("layout", "包内结构", FAIL, "zip 里一个文件都没有")
    readme = [n for n in names if "/" not in n and n.lower() == "readme.md"]
    entries = [n for n in names if "/" not in n and n in ENTRY_NAMES]
    src_dirs = sorted({n.split("/")[1] for n in names
                       if n.count("/") >= 2 and n.split("/")[0] in ("src",)})
    py_pkg = sorted({n.split("/")[0] for n in names if n.count("/") >= 1
                     and n.split("/")[-1] == "__init__.py"})
    details = ["文件 %d 个，解压后 %s" % (len(names), fmt_bytes(view.total))]
    if prefix:
        details.append("顶层目录 %s/（git archive --prefix 风格）" % prefix)
    else:
        details.append("没有统一顶层目录（解压会散在当前目录）")
    if readme:
        details.append("README：%s" % readme[0])
    if entries:
        details.append("入口：%s" % "、".join(entries))
    if src_dirs:
        details.append("src/ 包：%s" % "、".join(src_dirs))
    if py_pkg:
        details.append("Python 包：%s" % "、".join("/%s/" % p for p in py_pkg))
    if not readme and not entries:
        return Result("layout", "包内结构", FAIL,
                      "既没有 README 也没有任何入口文件，陌生人打不开", details)
    return Result("layout", "包内结构", PASS, "结构完整", details)


def check_junk(view, prefix):
    """4. 包里不该有的东西：缓存、日志、本机临时文件。"""
    hits = []
    for i in view.infos:
        n = view.strip(i.filename, prefix)
        parts = n.split("/")
        if any(p in JUNK_DIRS for p in parts[:-1]):
            hits.append(n)
        elif n.endswith(JUNK_FILES) or parts[-1] in JUNK_FILES:
            hits.append(n)
    if hits:
        return Result("junk", "包内无用物", FAIL,
                      "%d 个不该发出去的文件" % len(hits), hits[:12])
    return Result("junk", "包内无用物", PASS,
                  "%d 个文件里没有 __pycache__ / *.pyc / *.log / node_modules" % len(view.infos))


def check_leaks(view, prefix, deny):
    """5. 脱敏：令牌、本机路径、自定义敏感词。"""
    pats = _token_patterns()
    win = _path_pattern_win()
    hits = []
    scanned = 0
    for i in view.infos:
        n = view.strip(i.filename, prefix)
        if n.endswith((".pyc", ".pyo")) or i.file_size > MAX_TEXT_BYTES:
            continue
        try:
            raw = view.read(i)
        except Exception:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1", errors="replace")
        scanned += 1
        for lineno, line in enumerate(text.splitlines(), 1):
            for label, pat in pats:
                m = pat.search(line)
                if m:
                    hits.append("%s:%d  %s（值 %s）" % (n, lineno, label, _mask(m.group(0))))
                    break
            else:
                m = win.search(line)
                if m:
                    hits.append("%s:%d  本机用户目录（%s…）" % (n, lineno, m.group(0)[:3]))
                else:
                    for word in deny:
                        if word and word in line:
                            hits.append("%s:%d  敏感词 %s" % (n, lineno, _mask(word)))
                            break
    if hits:
        return Result("leaks", "脱敏", FAIL, "发现 %d 处" % len(hits), hits[:12])
    msg = "%d 个文本文件里没有令牌、本机路径" % scanned
    if deny:
        msg += "、%d 个自定义敏感词" % len(deny)
    return Result("leaks", "脱敏", PASS, msg)


def pathfix(name):
    """把 zip 里的 / 换成当前系统的分隔符（Windows 上不少工具认 /，但不全是）。"""
    return name.replace("/", os.sep)


def check_crlf(view, prefix):
    """6. Windows 脚本换行必须是 CRLF：LF 的 .vbs/.ps1 双击前看不出来，双击就语法错误。"""
    scripts = [i for i in view.infos if i.filename.lower().endswith(EOL_EXTS)]
    if not scripts:
        return Result("crlf", "脚本换行", PASS, "包内没有 .ps1/.vbs/.bat/cmd，不涉及")
    bad = []
    for i in scripts:
        data = view.read(i, limit=8 * 1024 * 1024)
        if b"\r\n" not in data and b"\n" in data:
            bad.append(view.strip(i.filename, prefix))
    if bad:
        return Result("crlf", "脚本换行", FAIL,
                      "%d 个脚本是 LF 换行，双击会语法错误" % len(bad), bad[:12])
    return Result("crlf", "脚本换行", PASS, "%d 个脚本都是 CRLF" % len(scripts))


def _run(cmd, cwd, timeout, env=None, extra=None):
    import subprocess
    e = dict(os.environ)
    e["PYTHONIOENCODING"] = "utf-8"
    e["PYTHONUTF8"] = "1"
    # 把解压目录放到 PYTHONPATH 最前面：陌生人解压后就站在这个目录里跑
    # `python -m <包名>`，没有 PYTHONPATH 时 python 只搜 sys.path[0]（这里是 ''），
    # 在 Windows 上不一定会把当前目录算进去，结果一个正常的包被判成「找不到模块」。
    # extra 用来补 src-layout 的 src/ 目录。
    if cwd:
        parts = [os.path.abspath(p) for p in ([cwd] + list(extra or []))]
        old = e.get("PYTHONPATH", "")
        e["PYTHONPATH"] = os.pathsep.join(parts + ([old] if old else []))
    if env:
        e.update(env)
    try:
        proc = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, env=e)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except FileNotFoundError:
        return 127, "command not found: %s" % cmd[0]
    except OSError as exc:
        # Windows 上 cwd 不存在报的是 WinError 2（FileNotFoundError），
        # 路径太长报的是别的 OSError，两种都得变成「命令失败」而不是让审计崩掉
        return 126, "%s: %s" % (type(exc).__name__, exc)
    except subprocess.TimeoutExpired:
        return 124, "timeout after %ss" % timeout


def python_candidates():
    cands = []
    if sys.executable:
        cands.append(sys.executable)
    for name in ("python", "python3"):
        cands.append(name)
    return cands


def find_python():
    for c in python_candidates():
        code, out = _run([c, "-c", "print(1)"], cwd=None, timeout=20)
        if code == 0 and "1" in out:
            return c
    return ""


def check_entry_cmd(entry_cmd, cwd, label, title, extra_roots=None):
    """一个「在解压目录里跑一条命令」的通用检查。"""
    if not entry_cmd:
        return Result(label, title, WARN, "没有指定入口命令，跳过（建议加 --cmd）")
    code, out = _run(entry_cmd, cwd=cwd, timeout=120, extra=extra_roots)
    first = [l for l in out.splitlines() if l.strip()][:1]
    detail = "命令：%s（在解压目录里执行）" % " ".join(entry_cmd)
    if first:
        detail += "；首行输出：%s" % _short(first[0])
    if code != 0:
        return Result(label, title, FAIL,
                      "退出码 %d" % code, [detail] + [_short(l) for l in out.splitlines()[-6:]])
    return Result(label, title, PASS, "退出码 0", [detail], evidence=_short(" ".join(first)))


def check_files_exist(view, prefix, cwd):
    """解压后的文件和 zip 清单一致，没有「解压了但少了几个」。

    解压保留原始路径（含顶层目录），所以这里也从 dest（不是 root）检查。
    """
    missing = []
    for i in view.infos:
        p = os.path.join(cwd, pathfix(i.filename.replace("\\", "/")))
        if not os.path.isfile(p):
            missing.append(p)
    return missing


def fmt_bytes(n):
    n = float(n or 0)
    if n >= 1024 * 1024:
        return "%.1f MB" % (n / 1024 / 1024)
    if n >= 1024:
        return "%.0f KB" % (n / 1024)
    return "%d B" % n


def host_triple():
    return "%s %s %s" % (platform.system(), platform.release(), platform.machine())


def is_executable_bit_set(info):
    mode = (info.external_attr >> 16) & 0xFFFF
    return bool(mode & stat.S_IXUSR)