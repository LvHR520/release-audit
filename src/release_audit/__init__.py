"""release-audit —— 把 Release 上的包拉下来，证明陌生人拿到能跑。

发版的三件事经常被混为一谈：
  1. tag 推上去了
  2. CI 绿了
  3. 用户下载到的那个 zip 真的能用

前两件有工具在管（gate、Actions），第三件以前靠手工核对。
这个包只做第三件，而且只读：下载、解包、检查、跑一条命令，给 PASS/FAIL。
"""

__version__ = "0.1.0"

__all__ = ["__version__"]