# release-audit

> Tag pushed, CI green — and the zip someone downloads still does not run. `release-audit` pulls the Release asset, unpacks it, runs a real command inside, and tells you PASS or FAIL.

![release-audit checking a real GitHub Release: sha256, package layout, leaks, CRLF, then running the shipped CLI](docs/demo.gif)

## Quick facts

| | |
|---|---|
| What | Audits the **artifact you shipped**, not the repo you built it from |
| Answers | Can a stranger who downloads this zip run it? |
| Checks | 9: asset exists, sha256, layout, junk files, leaked paths/tokens, script line endings, extraction, self-reported version, smoke run |
| Sources | GitHub Release (`owner/repo --tag v0.1.0`) or a local dir of assets (`--source dir`) |
| Exit code | `0` audit passed, `1` the package is broken, `2` the audit could not run (download/args) |
| Needs | Python 3.8+, standard library only |
| Install | `pip install .` gives the `release-audit` command; or `python -m release_audit` with `src` on `PYTHONPATH` |

## Quick start

```powershell
pip install .

# audit a real release, and prove the CLI inside the zip actually runs
release-audit LvHR520/clip2md --tag v0.1.0 --cmd "python -m clip2md --file examples/demo-page.html --stats"
```

## Why this exists

Every release here goes through the same hand-run checklist: download the zip, compare
the sha256, expand it, run one command from the expanded folder, and confirm no
`__pycache__` or machine paths snuck in. `gate` checks the repo, `dl-time` checks the
download cost, `repo-preflight` checks the packaging — but nobody checked **the file that
was actually published**. A green CI proves the build ran; it does not prove the artifact
works.

## What it checks

| Check | Catches |
|---|---|
| Assets exist | Release with no zip, or a 0-byte zip |
| sha256 | GitHub's `digest`, or the shipped `.sha256` file, disagreeing with the downloaded bytes |
| Package layout | No README and no entry point; empty archive |
| Junk files | `__pycache__`, `*.pyc`, `*.log`, `node_modules` shipped to users |
| Leaks | GitHub tokens, `sk-` keys, private keys, this machine's user paths, `--deny` words |
| Script line endings | `.ps1`/`.vbs`/`.bat` that are LF — they fail on double-click and nothing shows it |
| Extraction | Files in the zip that do not land on disk; zip-slip paths are rejected |
| Self-reported version | The shipped program cannot even say what version it is |
| Smoke run | `--cmd` fails **inside the extracted folder**, which is the only result a stranger can reproduce |

Nine checks, three outcomes: `PASS`, `WARN` (skipped, e.g. no `--cmd` given), `FAIL`.

## It does not

- Run your tests, build your package, or start a GUI.
- Judge whether the software is good — only whether the artifact runs.
- Guess your CLI's smoke command: pass `--cmd`. Without it you get a `WARN`, not a fake pass.

## FAQ

**Q:** Why does it need `--cmd` to be useful?
**A:** sha256 says the bytes are what you published; only running it says those bytes work.
A no-argument command is a bad smoke test — some CLIs read the clipboard or stdin and
then "succeed" because they were waiting for input.

**Q:** My network can't reach `github.com/releases/...`.
**A:** Add `--gh-download` so it fetches through `gh release download` first, and
`--token-file` to keep the token off the command line.

## Known limitations

- Only audits the **first zip** unless `--asset` names another one.
- The smoke run is executed on **this** machine (whatever Python/Node is on PATH), not on a
  clean VM; a missing system library that only a fresh machine lacks will not show up.
- Downloads that fail on a private/region-blocked network fall back to `gh`; the audit
  cannot fix a network that reaches neither.
- Token/path scanning reads text files up to 4 MB; larger files are skipped by content.
- `WARN` is not `FAIL`: a missing `--cmd` is reported, not hidden, but it does not pass.

## License

[MIT](LICENSE)