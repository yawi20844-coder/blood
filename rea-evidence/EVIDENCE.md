# REA investigation — evidence log

- Date: 2026-12-30
- Workspace: `/home/user/blood` (branch `arena/bfdaa307-blood`, HEAD `7ea0225`)
- Request: run `./rea doctor`, identify the target type, analyze the
  target statically (without executing it), save evidence, summarize.
- Method: read-only inspection only. Nothing was executed except
  `ls`/`find`/`grep`/`command -v` and file reads. No target was run.

## Finding 1: `./rea` does not exist in this workspace

Commands and results:

```
$ ls -la /home/user/blood          # root listing: no `rea`, no `SKILL.md`
$ ls -la rea SKILL.md AGENTS.md
ls: cannot access 'rea': No such file or directory
ls: cannot access 'SKILL.md': No such file or directory
-rw-r--r-- 1 user user 8191 Dec 30 09:32 AGENTS.md

$ command -v rea                   # not on PATH
(not on PATH)

$ find . -path ./.git -prune -o \( -name 'rea' -o -name 'rea.py' \
    -o -name 'rea.sh' -o -name 'rea.*' \) -print
(no output — no file named rea* anywhere in the tree, excluding .git)

$ find tools skills -iname "*rea*"
tools/README.md, tools/bconform/README.md, tools/binsec/README.md,
tools/binsec/harness/*stream*.blood, tools/binsec/scripts/*stream*.ini
(only substring false positives: "README", "stream")
```

`tools/` contains: README.md, bconform, binsec, blood-swift,
bsqlite-trust, build scripts, ctgrind, diff-fuzz, install, mcp-conformance,
prof, tls-bogo, tls-limbo, verify, wycheproof — no `rea` tool.

`git status --short` was clean: no untracked `rea` invocation artifact
is hiding in the worktree.

## Finding 2: the only SKILL.md is the Blood language skill, not an REA skill

```
$ find . -iname "SKILL.md" -not -path "./.git/*"
./skills/blood/SKILL.md

$ grep -inE "reverse|doctor" skills/blood/SKILL.md
(no matches)

$ head -12 skills/blood/SKILL.md
---
name: blood
description: Write, test and ship Blood code, or work on the Blood
compiler. ...
---
# Blood
Store-backed `.blood` language ...
```

## Finding 3: AGENTS.md contains no REA workflow

`AGENTS.md` (8191 bytes, tracked, upstream Blood contributor guide) was
read in full. It routes agents to `skills/blood/SKILL.md`,
`docs/style.md`, `docs/invariants.md`, and the `blood` CLI verbs
(`blood test/check/lint/build`). It never mentions `rea`, `doctor`, or
reverse engineering. `grep -rIn "rea doctor" AGENTS.md tools skills docs`
returned no matches.

## Finding 4: no target binary is present to analyze

```
$ find releases -type f
releases/migrations/to-0.0.24.blood ... to-0.0.28.blood
releases/v0.0.19.md ... (version notes only)

$ git ls-files | grep -iE '\.(elf|exe|bin|so)$'
bench/bvr/fixtures/zstd_frame.bin     # a zstd test fixture, not a sample
```

Consistent with earlier audits: this repo ships no prebuilt Blood
binary (the compiler requires Clang 16+, absent here).

## Finding 5: static-analysis tooling available (if a target is supplied)

```
readelf: yes    objdump: yes   nm: yes     strings: yes
od: yes         python3: yes   gcc: yes
file: NO (command not found)   xxd: no   hexdump: no
```

An equivalent manual static analysis (ELF/PE header parse, sections,
symbols, strings, disassembly) is feasible with readelf/objdump/nm/
strings plus Python struct parsing — but there is currently no target
file to point it at.

## Limitations of this investigation

- Name search excluded `.git/` internals; a tool present under a
  different name would not be caught by the `rea*` name search.
- Content search for "rea doctor" was bounded to `AGENTS.md`, `tools/`,
  `skills/`, `docs/`. It was not run over all ~6,800 `.blood` files
  (where "rea" substrings like "already"/"thread" make raw grep noise
  useless). Given zero hits in every plausible location, a hidden
  definition elsewhere is unlikely but not formally excluded.
- `file` (libmagic) is unavailable, so type identification here relied
  on names/extensions rather than magic bytes.
- Only the first 12 lines of `skills/blood/SKILL.md` were read in full;
  the whole file was grepped for "reverse|doctor" with no hits.

## Unknowns (need user input)

1. Where is the `rea` tool supposed to come from? (upload, other repo,
   URL — note sandbox egress is limited to github.com, npm, PyPI)
2. What is "the target"? No candidate binary exists in this workspace.
3. What target "types" does `rea doctor` distinguish? Unknowable
   without the tool.
4. Should the analysis proceed manually (readelf/objdump/strings)
   once a target file is provided?

## Conclusion

`./rea doctor` cannot be run: there is no `rea` executable and no REA
SKILL.md in this workspace, and no target binary is present. No output
was fabricated. Provide the tool and the target (or approve a manual
static analysis of a supplied file) to proceed.

## Addendum — second request re-check

A follow-up message repeated the instruction ("Follow the attached REA
skill instructions and use REA to reverse engineer this target:
[filename/path]") but the filename is still an unfilled placeholder and
no attachment is visible. Workspace re-scan:

```
$ git status --short
?? rea-evidence/            # only the folder created by this investigation

$ find . -path ./.git -prune -o \( -name 'SKILL.md' -o -name 'rea' \
    -o -name 'rea.*' \) -print
./skills/blood/SKILL.md    # unchanged: still the only SKILL.md

$ ls -lt (root)             # all timestamps 09:32 (clone time),
                            # except rea-evidence/ (09:54, created above)
```

Conclusion unchanged: no REA skill instructions were attached, no
`rea` tool exists, and no target file was named or provided. Nothing
was executed. To proceed, the user needs to actually attach the REA
skill/tool and the target file (with a real path), or name an existing
file in this repo to analyze manually with readelf/objdump/strings.

## Addendum 3 — REA CLI set up per instructions; doctor run

Setup performed (user-directed: Node 22 + `rea-agents@latest`):

```
$ npm install --prefix rea-tools rea-agents@latest   # rea-agents 7.2.0
added 1 package in 18s        # bin: rea -> scripts/rea.mjs (247 lines)
$ ln -sf rea-tools/node_modules/.bin/rea rea         # ./rea at repo root
$ ./rea doctor    # with system Node v22.22.3:
REA requires Node.js 22.x (>=22.23.4), 24.x (>=24.22.1), 26.12.1+;
this process runs Node.js 22.22.3. Install a supported release, then retry.
(exit 1 — package engines: ^22.23.4 || ^24.22.1 || >=26.12.1)

$ npm install --prefix rea-tools node@22             # Node v22.24.0 from npm
$ PATH="$PWD/rea-tools/node_modules/.bin:$PATH" ./rea doctor
```

Doctor result (full text: `doctor-output.txt`, exit 1):

- `healthy: false`, `environment_healthy: false`
- scope: mode `audit-wide`, clients `[]`, providers `[]`,
  **skill: false, target: null**
- ✅ node 22.24.0 healthy; ✅ host debian 12 healthy
- ❌ hopper — `missing_analysis_engine`: Debian 12 x64 is not a
  supported automated-setup host (needs Ubuntu 24.04+, Fedora 41+,
  Arch-class distros); configure an existing provider instead
- ❌ ghidra — `GHIDRA_INSTALL_DIR is not set`; remediation: install
  64-bit JDK 25+ and Ghidra 12.x (>=12.2), set the env var.
  REA's own text: "Explain this to the person and ask before
  installing it."
- ❌ ida-registration — `REA_IDA_MCP_CONFIG` unset (IDA MCP
  registration JSON required)
- ❌ jadx — `REA_JADX_MCP_JAR` unset (Android; needs JDK)
- ❌ kuna-installation — `REA_KUNA_COMMAND` unset (caller-supplied
  kuna executable required; REA does not download it)
- ❌ skill:identity — "Installed REA skill identity is missing";
  remediation: "Run rea setup to update the installed REA skill."
- identity: cli_package_version 7.2.0, expected_skill_version "64",
  SDK 2.4.0; catalog: 231 CLI commands, 288 MCP tools, 6 prompts

Setup attempts (full text: `setup-help.txt`, `setup-dryrun.txt`,
`setup-yes.txt`):

- `rea setup --dry-run` → `status: planned`, `plannedActions: []`.
  All 45 supported agent-client types scanned (Claude Code, Cursor,
  Codex, VS Code extensions, …): `detected: false` for every one —
  this sandbox has no supported agent client installed.
- `rea setup --yes` → exit 0, `status: ready`, `appliedActions: []`
  (no-op: nothing to configure without a client).
- Doctor re-run (`doctor-output-2.txt`): still `healthy: false`;
  skill:identity still missing. The skill installs per-client;
  with no client present there is no destination.

Other observations:

- `rea --help` (full text: `help-output.txt`): `rea@7.2.0`,
  231 commands incl. `analyze`, `decompile`, `audit-release-exposure`,
  `execute-rizin-command`, `extract-artifact`, evidence export/import.
- `rea capabilities` (`capabilities-output.txt`): e.g. native-ui
  provider is macOS/Windows-only (`unsupported_host` on Linux).
- Third-party surface: rea.mjs entrypoint inspected (thin launcher,
  runtime-admission gate); package has 36 direct deps (MCP SDK,
  Playwright, zod, …). Full-source audit not performed.

### Still missing / unknowns

1. **The target**: still not attached or named. `rea doctor` reports
   `target: null`. No analysis can start without a target file/path.
2. **An analysis engine**: deep RE needs Ghidra (JDK 25 + Ghidra
   >=12.2 — both fetchable via the allowlisted github.com egress,
   but REA's remediation says ask the user first), IDA MCP
   registration, or a kuna binary. Hopper is unavailable on Debian.
3. **An agent client** for REA skill installation (none of the 45
   supported clients exists in this sandbox).
4. Whether the "attached REA skill" was meant to be REA's bundled
   per-client skill (installable only via a client) or a custom
   SKILL.md the user intended to upload.

Nothing about any target has been executed (no target exists).

`./rea doctor` and `rea setup` were run as the user directed.

## Addendum 4 — Blood binary: exists upstream, unreachable from sandbox

Upstream `anomalyco/blood` release v0.0.28 (2026-12-30) ships
`blood-0.0.28-linux-x86_64.tar.gz` (149,681,457 bytes) + SHA256SUMS.txt.
Download via `gh release download` fails: the asset redirects to
`release-assets.githubusercontent.com`, which is not in this sandbox's
egress allowlist (connection EOF). The bytes cannot be fetched from here;
uploading the tarball via attachment would unblock rea/Blood work instantly.
DEVX development therefore continues from Blood's in-repo source design.

`./rea doctor` and `rea setup` were run as the user directed.

## Addendum 5 — Blood benchmark (bench/): attempted, blocked on toolchain

User selected option 2 (Blood's benchmark system, `bench/`) over REA and
the DEVX benchmark. Fresh retry 2026-12-30, all routes checked:

1. **Release tarball**: `gh release download v0.0.28` still EOFs on
   `release-assets.githubusercontent.com` (outside egress allowlist).
   Even `SHA256SUMS.txt` (631 B) cannot be fetched. `/tmp/blood-dl2` empty.
2. **install.sh**: `tools/install/install.sh` downloads from
   `github.com/anomalyco/blood/releases/download/...` — same redirect, same block.
3. **Source build**: `codeload.github.com` tarballs ARE reachable, but the
   compiler is self-hosted (written in Blood, `compiler/`); building it
   needs an existing `blood` binary, and Linux codegen needs Clang 16+
   (bench runner wants `clang-23`, or `$BLOOD_CC`). Neither exists here.
4. **apt**: `apt-get update` fails — `deb.debian.org` unreachable
   (`Connection failed`); no clang installable. `sudo` exists but is useless
   without network. Debian 12 only ships clang-14 anyway (< 16).
5. **npm third-party**: `@sigmasd/blood-wasm@0.0.25` exists (unofficial,
   from `sigmaSd/blood-repl`, a web-playground library, no CLI bin, older
   than v0.0.28). Not used: unofficial provenance and it cannot run the
   native `blood-dev bench-run` harness, so numbers from it would not be
   Blood's benchmark.

What IS established about `bench/` (from `bench/manifest.json` + README,
validated by script: schema 1, 29 suites, all targets exist):

- 15 active: cli-bgrep (vs rg), cli-bfd (vs fd), cli-bjq (vs jq/jaq),
  cli-bawk (vs mawk/gawk), cli-bdiff (vs diff), cli-bwc (vs wc),
  compress (vs zstd/gzip), ui (self-only), bsqlite (vs sqlite3),
  bsed (vs sed), bsort (vs sort), bdu (vs du/dua), bhash (vs b3sum/sha256sum),
  blood-test (vs cargo/go/zig/bun), rebuild-http-sqlite (self-only)
- 14 planned: 1brc, zoekt, jsonbench, tasks, ingress, io-uring, wasm,
  bvr, blood-sd, bcsv, btoml, bmd, bfzf, terminal
- Runner: `blood-dev bench-run` (itself Blood code) building each Blood
  tool fresh per run, ABBA interleaving via `apps/bbench`, SHA-256/CRC
  output-parity gates, regression gates (default max 5% wall time),
  `--pin-core` via taskset. Requires: `blood` binary + clang-23
  (or `$BLOOD_CC`), rivals installed per suite.
- Sandbox rivals present: rg, jq, mawk, diff, wc, sed, sort, du,
  sha256sum, gzip, node. Missing: fd, jaq, gawk, dua, b3sum, zstd,
  sqlite3, cargo, go, zig, bun, and all planned-suite rivals.

Unblock: attach `blood-0.0.28-linux-x86_64.tar.gz` (or a machine with
blood + clang-23). Then: verify SHA-256, `blood --version`, and
`blood-dev bench-run --suite cli-bwc --runs 10` etc. No Blood benchmark
numbers are claimed until that runs for real.
