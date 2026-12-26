# Open an AI tool in the folder of AnchorWiki

`anc claude`, `anc codex` and `anc agy` open that tool in `~/anchorwiki`. Use them to make, change and review wikis. To only ask a wiki while you work on your own code, the [plugin](install.md) is enough.

```sh
anc claude                        # opens in ~/anchorwiki
anc codex backend                 # opens in the folder of the wiki backend
anc claude backend --model opus   # further options go to the tool as they are
anc claude -- "review this wiki"  # write -- before a first word that is not an option
anc clone https://example.com/team/wiki.git   # a team wiki into ~/anchorwiki/wiki, and onto your list
```

- A wiki name is looked up on your list (`anc peers list`) first, else `~/anchorwiki/<name>` is opened.
- `CLAUDE.md` and `AGENTS.md` in `~/anchorwiki` hold the rules. After an update of AnchorWiki they are brought up to date the next time you open a tool. A file that you changed is not overwritten, you are told. Delete it to have it written again.
- Claude Code gets the skills and guards of AnchorWiki for that session only. An installed AnchorWiki plugin is not switched on twice.
- Codex and Antigravity have the skills and guards only with the [plugin](install.md). Without it, you are told the command when the tool opens.
- `anc clone` accepts nothing for you. Whether to trust a repository is still asked of you by `anc trust`.
- The settings files of your tools are not changed.
