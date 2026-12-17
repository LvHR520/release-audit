"""演示入口：给 term2gif 用。

term2gif 用 `--` 分隔自己的参数和要跑的命令，而 release-audit 自己也要 `--cmd "..."`，
两层 -- 会打架。所以把「审计 clip2md v0.1.0」这一条真实命令固定下来，
term2gif 只需要跑 `python docs/demo.py`——它跑的就是真的审计，没有任何假数据。
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

# 本机 gh 不在 PATH，但国内网络直连 github.com 的 release 下载会超时，
# 走 gh 是唯一稳定的路；令牌从环境变量读，不落盘。
# 令牌文件按「仓库根 → 往上一级 → 再上一级」找 build/gh_token.txt，
# 不写死盘符，换台机器/换个位置也能找到。
if "GH_TOKEN" not in os.environ:
    for base in (ROOT, os.path.dirname(ROOT), os.path.dirname(os.path.dirname(ROOT))):
        cand = os.path.join(base, "build", "gh_token.txt")
        if os.path.isfile(cand):
            with open(cand, "r", encoding="utf-8", errors="replace") as fh:
                os.environ["GH_TOKEN"] = fh.read().strip()
            break

GH = os.environ.get("RELEASE_AUDIT_GH") or "gh"

from release_audit import cli  # noqa: E402

argv = [
    "LvHR520/clip2md",
    "--tag", "v0.1.0",
    "--gh", GH,
    "--gh-download",
    "-q",
    "--cmd", "python -m clip2md --file examples/demo-page.html --stats",
]
sys.exit(cli.main(argv))