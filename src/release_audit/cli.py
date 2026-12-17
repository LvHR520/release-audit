"""命令行入口：跑审计、排版、给退出码。

退出码是承诺（CI 和 README 都靠它）：
  0 = 审计通过（可能有提醒）
  1 = 审计发现问题：这个包陌生人拿到用不了
  2 = 审计没能完成：下载失败、没有 zip、参数错
"""

import argparse
import json
import os
import sys

from . import __version__, audit

PASS, FAIL, WARN = audit.PASS, audit.FAIL, audit.WARN

LABEL = {PASS: "[PASS]", WARN: "[WARN]", FAIL: "[FAIL]"}
COLORS = {
    PASS: "\x1b[90m",
    WARN: "\x1b[33m",
    FAIL: "\x1b[31m",
    "head": "\x1b[36m",
    "dim": "\x1b[90m",
    "reset": "\x1b[0m",
}


def build_parser():
    ap = argparse.ArgumentParser(
        prog="release-audit",
        description="把 Release 上的包拉下来，证明陌生人拿到能跑。",
        epilog='例子：release-audit LvHR520/clip2md --tag v0.1.0 --cmd "python -m clip2md --version"',
    )
    ap.add_argument("repo", nargs="?", default="", help="owner/repo（--source dir 时可省略）")
    ap.add_argument("--tag", default="latest", help="tag 或 latest，默认 latest")
    ap.add_argument("--source", choices=("github", "dir"), default="github",
                    help="从 GitHub API 取，还是直接审计一个本地目录里的资产")
    ap.add_argument("--assets-dir", default="", help="--source dir 时资产的目录")
    ap.add_argument("--asset", default="", help="指定审计哪个 zip，默认第一个")
    ap.add_argument("--cmd", default="", help="解压后在这个目录里跑的命令（判断能不能用）")
    ap.add_argument("--version-cmd", default="",
                    help="自报版本用的命令，默认按包名推 python -m <pkg>")
    ap.add_argument("--deny", action="append", default=[], metavar="TEXT",
                    help="额外敏感词（可多次），出现在包里算 FAIL")
    ap.add_argument("--work", default="", help="下载/解压用的目录，默认系统临时目录")
    ap.add_argument("--keep", action="store_true", help="审计完保留解压目录")
    ap.add_argument("--token", default="", help="GitHub 令牌（也可以用 GH_TOKEN 环境变量）")
    ap.add_argument("--token-file", default="",
                    help="从文件读 GitHub 令牌（避免令牌出现在命令行 / 进程列表里）")
    ap.add_argument("--gh", default="gh", help="gh CLI 的路径，默认 gh")
    ap.add_argument("--gh-download", action="store_true",
                    help="先用 gh release download 取资产再直连（国内网络经常只有 gh 通）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="一项一行，不展开证据（终端 GIF 演示用，九项正好一屏）")
    ap.add_argument("--no-color", action="store_true", help="关掉颜色")
    ap.add_argument("--version", action="version", version="release-audit " + __version__)
    return ap


def _force_utf8():
    """管道里一律 UTF-8。Windows 上默认 cp936，CI 日志和终端渲染都会乱码。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def _use_color(args):
    if args.no_color or os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


def _paint(text, color, enabled):
    if not enabled or not color:
        return text
    return color + text + COLORS["reset"]


def render(report, color, verbose=True):
    lines = []
    head = "release-audit %s  ·  %s %s  ·  %d 项检查" % (
        __version__, report.rel.repo or "(本地目录)", report.rel.tag,
        len(report.results))
    lines.append(_paint(head, COLORS["head"], color))
    lines.append("-" * 72)
    for r in report.results:
        lines.append("  " + _paint(LABEL[r.level], COLORS[r.level], color)
                     + " " + r.title + "  " + r.message)
        if not verbose:
            # 一行一项：九项检查刚好塞进终端 GIF 的 24 行窗口，
            # 给 GIF 用的时候不被截断（term2gif 只画前 16 行 + 后 6 行）
            continue
        for det in r.details[:4]:
            lines.append("         " + _paint("- " + det, COLORS["dim"], color))
        if len(r.details) > 4:
            lines.append("         " + _paint("- …还有 %d 条" % (len(r.details) - 4),
                                              COLORS["dim"], color))
    lines.append("-" * 72)
    p, w, f = report.count(PASS), report.count(WARN), report.count(FAIL)
    lines.append("通过 %d / 提醒 %d / 阻断 %d" % (p, w, f))
    if f:
        lines.append(_paint("结论：这个包陌生人拿到用不了，%d 处在拦。" % f,
                            COLORS[FAIL], color))
    else:
        lines.append(_paint("结论：这个包能跑。可以贴进 README 当证据。",
                            COLORS[PASS], color))
    return "\n".join(lines)


def main(argv=None):
    _force_utf8()
    args = build_parser().parse_args(argv)

    if args.source == "dir" and not args.assets_dir and not args.repo:
        print("--source dir 需要 --assets-dir", file=sys.stderr)
        return 2
    if args.source == "github" and "/" not in args.repo:
        print("需要 owner/repo，比如 LvHR520/clip2md", file=sys.stderr)
        return 2

    report = None
    try:
        report = audit.run(args)
    except audit.AuditError as exc:
        print("审计没能完成：%s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # 网络、权限、zip 损坏：都归到「没完成」
        if os.environ.get("RELEASE_AUDIT_DEBUG"):
            import traceback
            traceback.print_exc()
        print("审计没能完成（%s）：%s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False))
    else:
        print(render(report, _use_color(args), verbose=not args.quiet))
        if args.keep and report.extracted_to:
            print("解压目录：%s" % report.extracted_to)

    code = 0 if report.passed else 1
    if not args.keep:
        audit.cleanup(report)
    return code


if __name__ == "__main__":
    sys.exit(main())