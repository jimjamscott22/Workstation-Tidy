# Workstation Tidy

A small, local Python CLI for cleaning up after development:

**Scan → explain → select → preview → confirm → clean → verify.**

Python 3.11+ is required. Cleanup runs on Linux. `scan`, `show`, `doctor`, `history`, `config`, and `tui` also run on Windows and identify the same regenerable project folders there. `clean` stays on Linux, where open files can be checked, and `tui` is always in dry-run mode on Windows. The CLI has no third-party runtime dependencies; the optional TUI uses [Textual](https://textual.textualize.io/). Cleanup tools (`npm`, `uv`, `pip3`, Cargo and Git) are optional: missing tools block their handlers while leaving reports available.

## Run

From this project:

```sh
uv sync
uv run workstation-tidy scan
uv run workstation-tidy scan --min-size 500MiB
uv run workstation-tidy scan --older-than 90d
uv run workstation-tidy show imager
uv run workstation-tidy clean --dry-run
uv run workstation-tidy clean
```

For a command available outside the project, optionally install with `uv tool install .`. Without uv, use `PYTHONPATH=src python3 -m workstation_tidy scan` from the project root, or install the package in a virtual environment.

`clean` requires an interactive terminal. Enter target numbers separated by spaces or commas; nothing is preselected. Review each eligible operation and its consequences, then type `CLEAN`. Enter at the selection prompt or any other confirmation cancels. Unsafe targets are skipped rather than forced. There is no unattended `--yes` flag.

`clean --dry-run` never deletes or writes history. In a terminal it accepts a selection; when redirected it previews all supported candidates. It still performs safety checks, and may report that host process visibility is unavailable.

Use `show TARGET --files` to list names, types, sizes, and modification dates for a scanned target. Pass a directory relative to the target to go deeper, or add `--json` for allocated and logical byte counts. Links appear in the listing and cannot be opened as directories. The browser reads metadata only.

```sh
uv run workstation-tidy show thumbnails --files
uv run workstation-tidy show thumbnails --files normal
uv run workstation-tidy clean --target thumbnails --file normal/example.png --dry-run
```

`clean --target ID` selects one target directly. Repeat `--file` to select exact files within that target. Individual cleanup is available for recognized GNOME thumbnail PNGs and Imager's `lastdownload.cache`. Other cleanup handlers operate on whole targets. Remove `--dry-run` to clean in an interactive terminal after reviewing the exact paths and typing `CLEAN`. History records the selected paths and the operation outcome.

```sh
uv run workstation-tidy scan --category packages --json
uv run workstation-tidy doctor --json
uv run workstation-tidy config --json
uv run workstation-tidy history
```

JSON reports carry `schema_version: 1`. Target IDs remain stable for a fixed profile; use IDs or exact paths with `show`, not row numbers from an earlier scan. Exit codes are 0 for successful requests (including cancellation/dry-run), 1 for errors or incomplete cleanup, 2 for argument syntax errors, and 130 for interruption. `doctor` returns 1 when process visibility or discovery is incomplete. Candidate-level measurement errors and blocked/missing targets remain visible in scan results.

## Interactive TUI

An optional full-screen interface runs the same scan → preview → confirm → clean flow with the same safety checks. It needs the `tui` extra:

```sh
uv sync --extra tui
uv run workstation-tidy tui
uv run workstation-tidy tui --dry-run          # browse and preview only
uv tool install '.[tui]'                       # optional global install
```

`--profile` and `--config` work as for other commands. Without the extra, `tui` prints the install command and exits 1; every other command keeps working.

![Workstation Tidy in dry-run mode with demo data, showing scan filters and the details for one selected cleanup candidate](docs/tui-screenshot.png)

| Key | Action |
| --- | --- |
| ↑/↓ | Move; the panel below explains the highlighted target |
| Space / Enter | Select or deselect a candidate (nothing is preselected; blocked and report-only rows cannot be selected) |
| f | Browse files in the highlighted target |
| p | Run safety preflight on the selection and preview each operation |
| r | Rescan |
| d / h / c | Doctor, history and configuration views |
| q | Quit (blocked while cleanup is running) |

The category menu, minimum-size box, and older-than box filter the table. A banner shows whether process visibility is verified. The detail pane shows size, age, the parent project, and the marker that qualified a discovered folder. From the preview, **Clean…** opens a confirmation that only proceeds when you type `CLEAN`. While cleaning, results appear as each target finishes; **Stop after current target** skips the remaining targets but does not interrupt the operation already running. History is written exactly as for the CLI.

In the file browser, press Enter to open a directory, Backspace to go up, or Esc to return to the target list. A checkbox marks files available for individual selection. Press Space to toggle a file and `p` to preview the selected files. Selections carry across directories while the browser is open.

## What v1 cleans

- npm's `_cacache` through npm; preserves `_npx` and installed dependencies.
- uv package cache, only after ruling out dependent symlinks and centralized environments.
- pip HTTP/wheel caches through pip; retains self-check metadata.
- Recognized Cargo `target` output beside a manifest, after checking Git-tracked files, configuration, desktop launchers and running processes. Explicit arguments constrain both artifact and intermediate directories.
- GNOME thumbnail PNGs in recognized cache directories.
- Raspberry Pi Imager's recognized `lastdownload.cache` file.
- `node_modules` beside `package.json` when a lockfile is present (`package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`, `bun.lock`, or `bun.lockb`).
- `.venv` and `venv` directories that contain `pyvenv.cfg`.
- `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, and `.tox` beside a Python project file.
- `.next`, `.nuxt`, `.turbo`, and `.parcel-cache` beside `package.json`.

The same search reports `dist`, `build`, `out`, `coverage`, and `htmlcov` when a project file sits beside them, and does not delete those. A `node_modules` folder without a lockfile is listed and blocked. `__pycache__` is not listed.

Discovery is on by default under `project_roots` (normally `~/Desktop/GitHub-Repos`). It does not follow symlinks or junctions, does not enter `node_modules`, virtualenvs, `.git`, Cargo `target`, or other recognized artifact directories, and stops at a depth of 12. Set `discover_artifacts = false` to opt out. A missing default root is skipped. A root you configured that cannot be read fails the scan.

The default `usual` profile includes the eight Cargo output paths from the October 2026 cleanup. It also reports JetBrains, Cursor, Chrome, LM Studio and downloaded browser runtimes without deleting them. Missing folders are normal after cleanup and are reported as such.

No root execution, system cleanup, arbitrary command plugins, package uninstallation, Docker pruning, runtime pruning, browser-profile clearing or model deletion. JetBrains Local History and application state are retained by leaving those targets report-only.

## Configuration

Defaults work without a configuration file. The CLI only displays configuration; it never creates or edits it automatically. To customize, create `$XDG_CONFIG_HOME/workstation-tidy/config.toml` (normally `~/.config/workstation-tidy/config.toml`) using [config.example.toml](config.example.toml).

Choose another profile with `--profile NAME`, or another file with `--config /absolute/path.toml`, after the subcommand. An explicitly named missing file uses defaults and is marked `using_defaults` by `config`.

- Paths must be absolute or begin with `~/`, without `..`. Cleanup locations and discovery roots must be below your home directory. On Windows, where nothing is deleted, `project_roots` may also name folders elsewhere, such as `project_roots = ['D:\Code']` (single quotes keep the backslash literal).
- Omitting `caches` uses all standard cache locations. Supplying the table selects only its entries; `false` disables an entry. Desktop-cache paths must match the standard layout.
- Omitting `cargo_targets` uses the eight historical paths. Set `cargo_targets = []` to opt out.
- `discover_artifacts` defaults to true. It records regenerable project folders under `project_roots` and reports ambiguous build directories without deleting them. `--older-than 90d` (or `12h`) keeps rows whose newest file is at least that old.
- `discover_cargo = true` discovers additional manifests with existing `target` folders under `project_roots`, including worktrees. It skips symlinks, other filesystems, dependencies, Git internals, virtual environments, and recognized artifact directories, with a depth limit of 12. Limits and discovery failures are reported.
- Exclusions are literal path subtrees. A target containing an excluded child is blocked entirely because owning tools cannot honor arbitrary exclusions.
- Profiles contain locations and preferences only; command strings are rejected.

## Safety and verification boundaries

Scans read directory metadata; they do not inspect personal file contents. Preflight reads relevant manifests/configuration, cache markers, Git file lists and desktop launcher definitions. Target paths, outcomes and measurements are stored; credentials and raw external-tool output are not logged.

Symlinked paths, unknown layouts, inaccessible entries, changed identities, active targets, unsupported Cargo overrides and incomplete process visibility block cleanup. Project-artifact cleanup also requires Git to confirm the folder is untracked, refuses when a nested Git repository is inside it, and refuses when any process has the folder open. Symlinks inside `node_modules` and virtualenvs are unlinked as links and are not followed, so a pnpm store or a system Python stays in place. uv dependency inspection walks metadata under your home directory, skipping `.git`, `node_modules`, `__pycache__` and Cargo `target` folders beside a `Cargo.toml`, with a 3,000,000-entry/20-second limit; reaching the limit blocks cleanup. Scans identify candidates, not guarantees that preflight will pass.

Process checks require the host Linux PID namespace. A sandbox, container, `/proc` restrictions or protected processes can prevent verification: `doctor` explains this and cleanup is deferred. Run from your normal host terminal without sudo. The app never escalates or terminates processes.

Some session daemons mark themselves non-dumpable, so even their owner cannot read their open files: `systemd --user`, `(sd-pam)`, `ssh-agent`, `gpg-agent` and `gnome-keyring-daemon`. These are accepted only when both the process name and its command line match the system binary, and they are always listed as not inspected in `doctor`, the `clean` preview and the TUI. Any other process that cannot be inspected still blocks cleanup. There is no bypass flag.

Preflight and path identity are rechecked before each operation; direct desktop deletion uses directory descriptors and no-follow opens. Package-manager commands still operate on paths, and checks cannot eliminate every race with another process changing files or starting after inspection. Close affected applications and builds. This utility is not intended for adversarial concurrently modified directories.

Cleanup is permanent. Cancellation does not undo completed deletions. The last 50 runs are kept under `$XDG_STATE_HOME/workstation-tidy` (normally `~/.local/state/workstation-tidy`). A lock prevents concurrent cleanup runs; history is written atomically before and after operations. A hard termination can leave a run marked `running`; inspect its paths before trying again. Corrupt/unwritable history blocks further cleanup instead of discarding evidence.

`history.json` is an array of run objects. A legacy record needs only a non-blank
string `id`. If present, `started_at`, `finished_at`, and `profile` must be strings,
and `status` must be `running`, `completed`, or `interrupted`. Each entry in
`results` must include `target_id`, `path`, `outcome`, `reason`, `before_bytes`,
and `after_bytes`. Each entry in `filesystems` is keyed by device ID and must
include `path`, `before_available_bytes`, `after_available_bytes`, and
`available_change_bytes`. Byte fields are integers (not booleans); after values
and filesystem changes can be `null` when unverified. Unknown fields are
preserved, not interpreted. CLI and TUI history report invalid entries without
rewriting the file.

Reports distinguish allocated bytes from logical bytes and deduplicate hardlinks. Filesystem free-space deltas are recorded once per device and can differ from estimates because of shared blocks, metadata and concurrent activity. Success means the supported payload is absent; empty cache folders and known metadata can remain. It does not establish that applications were launched or rebuilt successfully.

## Development

```sh
uv sync --extra tui
uv run python -m unittest discover -s tests -v
uv build
git diff --check
```

Tests use disposable directories. Real npm, uv, pip and Cargo integration checks run only against fixture caches/build outputs and skip when the required tool is unavailable. Process visibility is simulated for fixture cleanup; live user cleanup is intentionally not part of automated validation.

## Tool references

- [npm cache](https://docs.npmjs.com/cli/commands/npm-cache)
- [uv caching](https://docs.astral.sh/uv/concepts/cache/)
- [pip cache](https://pip.pypa.io/en/stable/cli/pip_cache/)
- [Cargo clean](https://doc.rust-lang.org/cargo/commands/cargo-clean.html)
- [Cargo build directories](https://doc.rust-lang.org/cargo/reference/build-cache.html)

See [project status](docs/project-status.md) for implemented behavior and verification evidence.
