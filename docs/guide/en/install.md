# Install (AI Plugin & One-line CLI)

## Install as an AI plugin

This is the recommended way to use AnchorWiki. Install the plugin once in your AI agent, and you can ask grounded questions and keep work logs/lessons from any project folder without cloning AnchorWiki into every repo. You need Git and uv (or Python 3.11+ without uv); the first run fetches the parser packages once (~5 MB).

```sh
# Claude Code
claude plugin marketplace add ko-itbuddy/anchorwiki
claude plugin install anchorwiki@anchorwiki-marketplace

# Codex CLI
codex plugin marketplace add ko-itbuddy/anchorwiki
codex plugin add anchorwiki@anchorwiki-marketplace

# Antigravity (agy): pass the extracted plugin folder
agy plugin install <folder>

# Gemini CLI: pass the extracted plugin folder (asks to trust once)
gemini extensions install <folder>

# Fetch parser packages once
anc install parsers --yes
```

- Restart your AI agent after installing. In Codex CLI, approve the guard hook under `/hooks`.
- Refer to a KB by its folder path or its local name from `anc peers list`.
- Whenever an agent asks for `trust`, paste the printed command into your own terminal. Only a person approves trust.
- Removing or reinstalling the plugin leaves your knowledge bases and `@work` log untouched.
- To make and change wikis, you can [open an AI tool in the folder of AnchorWiki](open-ai.md).

---

## Install with one line (CLI)

On macOS and Linux, one line installs AnchorWiki, and `anc` then works in any folder. [Git](https://git-scm.com/) and [uv](https://docs.astral.sh/uv/) have to be there first. If one is missing, the script says which and stops. It does not install them for you.

```bash
curl -fsSL https://raw.githubusercontent.com/ko-itbuddy/anchorwiki/main/install.sh | sh
```

You can read [install.sh](../../../install.sh) before you run it. To choose a version, end the line with `| sh -s -- X.Y.Z`. This works from version 0.8.0 on.

Then ask like this.

```bash
anc ask "where is the refund period checked?" --kb ../team-wiki/kb
```

- **Windows (PowerShell):** install with one line below. You can read [install.ps1](../../../install.ps1) before you run it.
  ```powershell
  irm https://raw.githubusercontent.com/ko-itbuddy/anchorwiki/main/install.ps1 | iex
  ```
  Or use `git clone` as in the [README](../../i18n/README.en.md#try-it-in-5-minutes), then run `uv run scripts/anc.py setup` in that folder.
- **Homebrew and winget:** not there yet. They are planned for later.
- **The example knowledge bases:** a program installed this way holds no examples and no tests. To try an example, get [anchorwiki-examples](https://github.com/ko-itbuddy/anchorwiki-examples) and follow its README.

## What changes on your computer

| Place | What |
|---|---|
| `~/.local/share/anchorwiki/program` | the program; when `ANCHORWIKI_HOME` is set, `program` below that folder |
| `~/.local/bin/anc` | the command |
| `~/.cache/kag-harness` | temporary files that can be made again |

It needs no administrator rights, and stops when it is run with `sudo`. It does not change your shell profile; when `~/.local/bin` is not in `PATH`, it tells you to add it. uv keeps files in its own folders and downloads a Python when no suitable one is there.

## What is checked, and what is not

The script downloads the archive of a published release and compares its SHA-256 with the file `SHA256SUMS` of the same release. If they differ, nothing is installed.

- **What this shows:** the file was not damaged or changed on the way to you.
- **What it does not show:** who made it. Both files come from the same place, so whoever can change the release can change both. `install.sh` comes from the same repository too. In the end you trust this GitHub repository.

## Get a new version

```bash
anc self           # the version, its folder, and whether it updates by itself
anc self update    # installs a higher version when one is published, and syncs plugins in a terminal
anc self update --no-plugins  # update only the CLI
anc self plugins   # sync installed AI tool plugins, instructions, and skills (--dry-run to preview)
```

In a human terminal, `anc self update` also updates installed AI tool plugins (Antigravity, Claude Code, Codex, Gemini CLI) so their instructions, skills, and guards match the CLI version. Automatic updates and AI sessions never edit plugin folders directly; they print a reminder to run `anc self plugins`. Restart your AI tool after syncing plugins so the new instructions load.

- **Antigravity (`agy plugin install`):** `program/versions/<version>/` may contain a `.venv` symlink that `agy` refuses. `anc self plugins` stages a clean copy without `.venv`, `.git`, or symlinks before installing. If installing manually, use a fresh release archive or a copy without `.venv`.

Automatic update is **off**. Only a person can turn it on, in a terminal.

```bash
anc self auto on
anc self auto off
```

When it is on, it looks for a new version at most once a day, after an `anc` command has ended. While it is on, it installs new versions published in this repository without asking you again.

- It installs only a published version higher than yours, with the same comparison as above. A version whose first number changes (1.x to 2.x) is only announced.
- It changes nothing while another `anc` command is running. The new version is used from the next command on. It cannot see a script that was started without `anc`, but the new version goes into another folder, so the files of that script do not change.
- If the new version does not start, you keep the one you had. The version just before stays, older ones are deleted.
- The next command tells you once what was done, or why it could not be done. `anc self` shows it again.
- Knowledge bases are not moved or changed. If a new version needs something from you, the [change log](../../../CHANGELOG.md) says so (Korean).

If you installed with `git clone` or as a plugin, `anc self` changes nothing. A clone gets new versions with `git pull`, a plugin through the AI tool.

## Uninstall

```bash
anc self uninstall
```

This deletes the program and the command `anc`. Knowledge bases, settings (`~/.config/anchorwiki`), temporary files and language servers stay. To delete the language servers as well, run `anc uninstall all` first. If you made files of your own inside the folder of the program, that version's folder is kept and you are told where it is.
