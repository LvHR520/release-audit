# AGENTS.md

给编码助手读的项目说明书。人读的版本在 [README.md](README.md)。

## 这个项目是什么

一个零依赖的 Python CLI：把 GitHub Release 上的 zip 拉下来、解压、在里面**真的跑一条命令**，
判定「陌生人下载到手上能不能用」。判定分九项，结果只有 PASS / WARN / FAIL。
它和 `repo-preflight`（查仓库）、`dl-time`（查下载耗时）分工：这一层查**发出去的那个包**。

单包 `src/release_audit/`，无框架、无构建步骤：

| 文件 | 职责 |
|---|---|
| `fetch.py` | 取 Release：GitHub API / `gh release download` / 本地目录；sha256 文件解析 |
| `checks.py` | 九项判定，一项一个函数，返回 `Result`；子进程执行的统一入口 `_run()` |
| `audit.py` | 串流程：先只读 zip，再解压到临时目录跑命令 |
| `cli.py` | 参数、排版、退出码 |

## 怎么跑起来

```powershell
$env:PYTHONPATH = 'src'
python -m release_audit LvHR520/clip2md --tag v0.1.0 --cmd "python -m clip2md --version"
```

装了以后是 `release-audit ...`。

## 验证改动的命令

改完必须跑这几条，全部通过才算没弄坏：

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests          # 19 项回归，含全部坏包用例
python -m release_audit --version             # 入口能起来，应输出 release-audit 0.1.0
python -m release_audit owner/repo --tag v0.1.0 --cmd "<一条真实命令>"   # 拿真 Release 跑一次
```

第 3 条是本工具的用法本身：**它得能审计一个真发出去的包**，不能只过自己的单测。
坏包用例是现场压出来的 zip，不是手写假数据——`tests/test_audit.py` 里每个负向用例都断言
具体那一项是 FAIL。

## 不要动的地方

| 位置 | 原因 |
|---|---|
| `checks.py` 里 `re.escape(_BS)` 的写法 | 反斜杠必须既拆开拼（否则扫自己时把 "Users 目录" 那类路径当真的泄露）又 `re.escape`（否则 `\+` 永远匹配不到真路径） |
| `_run()` 里注入 `PYTHONPATH=cwd` | 陌生人解压后站在这个目录里跑 `python -m <包名>`；不注入时 Windows 上会「No module named」，好包被判坏 |
| `_extract()` 保留 zip 原始路径 | 剥掉顶层目录会掩盖包本身的结构问题，也让命令站错目录 |
| 退出码 `0/1/2` | 0 通过 / 1 包坏了 / 2 审计没跑起来，CI 和 README 都按这个接 |
| `--version` 推断里的 `--version` | 不带参数时有些 CLI 会读剪贴板或 stdin，「跑通了」其实是它在等输入 |

## 已知限制

- 默认只审第一个 zip；别的用 `--asset` 指定。
- 冒烟命令跑在**本机**，不是干净虚拟机：只有全新机器才缺的系统库查不出来。
- 直连下载失败会退回 `gh`；两条都不通时审计直接退出 2，不假装通过。
- 内容扫描只读 4 MB 以内的文本文件。
- 没给 `--cmd` 时冒烟项是 WARN，不会算成 PASS。

## 提交前

- 不要提交 `models/`、`*.log`、`__pycache__/`、`_release_audit_tmp/`（测试的临时目录）
- 改行为要更新 `CHANGELOG.md`
- 发版：打 `v*` tag，CI 自动构建并发布到 Release
- 推送前跑 `pwsh ..\_factory\gate.ps1 -RepoPath .`