# 更新日志

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## v0.1.1 - 2026-12-17

### 修复

- `src/` 布局的包猜不出自报版本命令，自报版本永远停在 WARN；现在同时认
  `root/<pkg>/` 和 `root/src/<pkg>/` 两种布局，并把 `src/` 也放进 `PYTHONPATH`。
  （拿本仓库自己的 Release 跑一次才发现的——自测全绿不代表真包能过。）

## v0.1.0 - 2026-12-17

### 新增

- `release-audit owner/repo --tag v0.1.0 --cmd "..."`：下载 Release 资产，解压，
  在解压目录里真的跑一条命令，把「陌生人拿到能不能用」判成 PASS/FAIL。
- 九项检查：资产存在、sha256 校验、包内结构、包内无用物、脱敏、脚本换行、解压、
  自报版本、冒烟运行。
- `--source dir`：直接审计一个本地目录里的资产（CI 用 Actions 产物，离线用已下好的包）。
- `--gh-download`：国内网络直连下载超时时，先用 `gh release download` 取资产。
- `--token-file` / `RELEASE_AUDIT_TOKEN_FILE`：令牌不写在命令行上。
- `--json`、`--deny`、`--keep`、`--work`。

### 修复

- 解压保留 zip 里的顶层目录。之前剥掉 `--prefix`，跑命令时站错了目录，
  一个好好的包会被判成「找不到模块」。
- 子进程的 `PYTHONPATH` 指到解压目录：Windows 上 `python -m <包名>` 不一定会搜当前目录。
- `--version` 推断必须带 `--version`：不带参数时有些 CLI 会去读剪贴板 / stdin，
  「跑通了」其实是它在等用户输入。
- 本机用户目录的正则修了两处：`\+` 少了 `re.escape` 导致永远匹配不到真路径，
  以及前面缺边界，导致 `C` 被当成普通单词。这个问题是负向测试抓出来的。