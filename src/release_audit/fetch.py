"""Release 抓取层：只负责「拿到资产」和「拿到清单」，不做判定。

两条路：
  github —— 走 GitHub API（需要 gh 已登录，或 --token / GH_TOKEN）
  dir    —— 直接读一个本地目录，CI 拿 action 产物、离线时核对下载包都用这条

判定逻辑全部在 checks.py，所以这一层可以被替身测试（见 tests/）。
"""

import hashlib
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request

API_ROOT = "https://api.github.com"


class FetchError(Exception):
    """下载失败。和「包有问题」不是一类事，退出码也不同（2 vs 1）。"""


# --------------------------------------------------------------------------
# 数据结构
# --------------------------------------------------------------------------
class Asset(object):
    def __init__(self, name, url="", size=None, digest="", local_path=""):
        self.name = name
        self.url = url
        self.size = size
        self.digest = digest or ""      # 形如 "sha256:abcd..."
        self.local_path = local_path     # 已在本地的文件（dir 源）

    def __repr__(self):
        return "Asset(%r)" % self.name


class Release(object):
    def __init__(self, repo, tag, assets, source=""):
        self.repo = repo
        self.tag = tag
        self.assets = assets
        self.source = source

    def asset(self, name):
        for a in self.assets:
            if a.name == name:
                return a
        return None

    def zips(self):
        return [a for a in self.assets if a.name.lower().endswith(".zip")]


# --------------------------------------------------------------------------
# 本机 sha256 文件
# --------------------------------------------------------------------------
SHA256_ASSET_SUFFIXES = (".sha256", ".sha256sum", ".sha", ".checksum")


def parse_sha256_file(path):
    """读取常见的 .sha256 文件，返回 {文件名: 小写 hex}。

    兼容三种真实写法：
      74C896....                 （只有哈希，文件名来自资产本身）
      74C896....  clip2md.zip    （sha256sum / certutil 风格）
      74C896.... *clip2md.zip    （二进制模式标记）
    """
    out = {}
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(None, 1)
            hexpart = parts[0].lower()
            if len(hexpart) != 64 or any(c not in "0123456789abcdef" for c in hexpart):
                continue
            name = ""
            if len(parts) > 1:
                name = parts[1].lstrip("*").strip()
            out[name] = hexpart
    return out


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------
# 源 1：GitHub API
# --------------------------------------------------------------------------
def _gh_token(args):
    if getattr(args, "token", ""):
        return args.token
    path = getattr(args, "token_file", "") or os.environ.get("RELEASE_AUDIT_TOKEN_FILE", "")
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            tok = fh.read().strip()
        if tok:
            return tok
    for env in ("GH_TOKEN", "GITHUB_TOKEN"):
        if os.environ.get(env):
            return os.environ[env]
    return ""


def _http_json(url, token):
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "release-audit",
    })
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _gh_api(path, token, gh_path):
    cmd = [gh_path, "api", path]
    env = dict(os.environ)
    if token:
        # 显式传令牌：否则 gh 只认自己的登录态，没登录就白等一次子进程。
        # 同时塞进环境变量：gh 的 api 子命令只认 --header，release download 只认环境变量，
        # 两处都给才不会出现「刚才还能下的包现在找不到」。
        cmd += ["--header", "Authorization: Bearer " + token]
        env["GH_TOKEN"] = token
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8", errors="replace", env=env)
    except OSError as exc:
        raise FetchError("找不到 gh（%s）：%s" % (gh_path, exc))
    if proc.returncode != 0:
        raise FetchError("gh api %s 失败：%s" % (path, (proc.stderr or "").strip()[:300]))
    return json.loads(proc.stdout)


def fetch_release_github(repo, tag, args):
    token = _gh_token(args)
    tag = (tag or "latest").strip()
    # 注意：按 tag 取 Release 的路径是 releases/tags/<tag>；
    # 只有 release id 才能写成 releases/<id>，写成 releases/v0.1.0 会 404。
    api_path = "releases/latest" if tag == "latest" else "releases/tags/" + tag

    # 带 token 时直接问 API（gh CLI 没登录也能用）；
    # 不带 token 时优先 gh api（它自己会找本机凭据），再退回匿名 API。
    data = None
    errors = []
    if token:
        url = "%s/repos/%s/%s" % (API_ROOT, repo, api_path)
        try:
            data = _http_json(url, token)
        except (urllib.error.URLError, ValueError) as exc:
            errors.append(str(exc))
    if data is None:
        try:
            data = _gh_api("repos/%s/%s" % (repo, api_path), token, args.gh)
        except (FetchError, ValueError, OSError) as exc:
            errors.append(str(exc))
    if data is None:
        raise FetchError("查不到 %s 的 Release %s（%s）" % (repo, tag, "；".join(errors)))

    assets = []
    for a in data.get("assets") or []:
        assets.append(Asset(
            name=a.get("name", ""),
            url=a.get("browser_download_url", ""),
            size=a.get("size"),
            digest=a.get("digest") or "",
        ))
    return Release(repo, data.get("tag_name", tag), assets, source="github")


def download_asset(asset, dest_dir, args):
    """把资产下到 dest_dir，返回本地路径。已有同尺寸文件就跳过。"""
    dest = os.path.join(dest_dir, os.path.basename(asset.name))
    if not asset.url:
        raise FetchError("资产 %s 没有下载地址" % asset.name)
    with urllib.request.urlopen(asset.url, timeout=120) as resp, open(dest, "wb") as fh:
        shutil.copyfileobj(resp, fh)
    return dest


def download_with_gh(repo, tag, names, dest_dir, args):
    """退回 gh release download：本机网络对 release 下载有时比直连更稳。"""
    cmd = [args.gh, "release", "download", tag, "-R", repo, "-D", dest_dir]
    for n in names:
        cmd += ["-p", n]
    if _gh_token(args):
        # gh release download 读 GH_TOKEN 环境变量；带上它，gh 就不用先登录
        os.environ.setdefault("GH_TOKEN", _gh_token(args))
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        raise FetchError("找不到 gh（%s）：%s" % (args.gh, exc))
    if proc.returncode != 0:
        raise FetchError("gh release download 失败：%s" % (proc.stderr or "").strip()[:300])


# --------------------------------------------------------------------------
# 源 2：本地目录（CI 产物 / 已经下好的包）
# --------------------------------------------------------------------------
def fetch_release_dir(path, repo="", tag=""):
    if not os.path.isdir(path):
        raise FetchError("目录不存在：%s" % path)
    assets = []
    for name in sorted(os.listdir(path)):
        full = os.path.join(path, name)
        if not os.path.isfile(full):
            continue
        assets.append(Asset(name=name, size=os.path.getsize(full), local_path=full))
    return Release(repo or os.path.basename(os.path.abspath(path)), tag, assets, source="dir")


# --------------------------------------------------------------------------
# 统一入口：拿 Release 并保证资产都在本地
# --------------------------------------------------------------------------
def get_release(args, workdir):
    """按参数取回 Release，并把 zip / sha256 落盘到 workdir。

    返回 Release，其中资产的 local_path 都已填好。
    """
    if args.source == "dir":
        rel = fetch_release_dir(args.assets_dir or ".", repo=args.repo, tag=args.tag)
    else:
        if not args.repo:
            raise FetchError("github 源需要 owner/repo")
        rel = fetch_release_github(args.repo, args.tag, args)

    targets = [a for a in rel.assets
               if a.name.lower().endswith(".zip")
               or a.name.lower().endswith(SHA256_ASSET_SUFFIXES)]
    if not targets:
        raise FetchError("%s %s 的 Release 里没有任何 zip / sha256 资产"
                         % (rel.repo, rel.tag))

    if rel.source == "dir":
        return rel

    os.makedirs(workdir, exist_ok=True)
    missing = []
    gh_first = bool(getattr(args, "gh_download", False))
    if gh_first:
        # gh 先下（国内网络经常只有 gh / 镜像通，直连 443 超时）
        try:
            download_with_gh(rel.repo, rel.tag, [a.name for a in targets], workdir, args)
        except FetchError:
            pass
    for a in targets:
        local = os.path.join(workdir, a.name)
        if os.path.isfile(local) and os.path.getsize(local) == (a.size or os.path.getsize(local)):
            a.local_path = local
            continue
        try:
            a.local_path = download_asset(a, workdir, args)
        except Exception:            # 网络问题一律降级到 gh，不直接判死
            missing.append(a)

    if missing:
        try:
            download_with_gh(rel.repo, rel.tag, [a.name for a in targets], workdir, args)
        except FetchError as exc:
            raise FetchError("下载失败（直连 + gh 都不行）：%s" % exc)
        for a in missing:
            local = os.path.join(workdir, a.name)
            if os.path.isfile(local):
                a.local_path = local
    return rel