# Catch up after changes

When code or documents change, bring the knowledge base up to date again. Only what changed is read again.

## If you ask before it is updated

If you only ask questions, you do not have to run the commands under "Update" below. Before answering, `answer.py` compares the latest content of the remote repository with the records.

- **If lines have only shifted,** it answers with the new line numbers.
- **If the content has changed,** it takes that evidence out of the table and shows both the content at the time of recording and the content now under "4b. 바뀐 원본" (changed originals).
- **If the original cannot be opened,** it does not call it changed. It shows the evidence with the reason under "4d. 확인하지 못한 원본" (could not be checked). A folder on a drive that is not connected is one example.

Newly added functions and links appear only after the person who maintains the knowledge base updates it as below. If a recently built feature does not show up, ask that person to update it.

## Update

Several people can do this, each on their own. If Git stops with a conflict when you merge, [one command joins the rows one by one](#when-the-merge-button-reports-a-conflict).

Tell the agent "Bring the KB up to date. The KB folder is ../team-wiki/kb.", or run the commands yourself.

```bash
uv run scripts/update.py --kb ../team-wiki/kb
```

It looks for new commits, reads the documents, draws the map, prepares the search and runs the checks, and prints one line per step. Drawing the map again needs the language servers. To leave the map as it is, add `--no-map`.

At the end it shows how much is left for a person or an AI. When everything is fine the exit code is 0. A new knowledge base can show `NOT YET`: nothing was recorded or reviewed yet, so that check had nothing to look at. The exit code is still 0, and the next step is shown beside it. If `FAIL C3_inputs_present` names a source after `chunks=0 from` or `nodes=0 from`, nothing in that source could be read. Check its folder and the kind you registered it as.

If a repository or file cannot be read, the rest is still updated. What could not be read is listed under `NOT UP TO DATE`, one line each with the reason, and keeps what was stored before. Solve the reason and run the same command again. If it stops with `STOPPED at`, the files of the knowledge base itself have a problem, and running it again does not help. Show the `FAIL` line above it to your agent and ask it to find the cause.

When an original cited as evidence changes, a confirmed answer drops to `미확인` (unverified). The same goes for answers a person confirmed. Hand it to the AI again with the words in [Fill the gaps](fill-gaps.md), and leave the person's confirmation again too.

## Turn the rules and decisions in documents into items

When an update ends with a line `to read: ... document(s) ...`, there are documents that nobody has read for their meaning yet. Tell the AI to go on: a light model reads them part by part and writes each rule, duty and decision down as an item of one sentence. The text is not copied; the item points to the passage it rests on.

- A document is read once, and again only when its passages change. The wiki remembers it, so a teammate does not have the same document read again.
- Say "stop" at any time. The items written so far stay, and the other documents are read next time.
- A new item is `미확인` (unverified). It becomes a confirmed fact when another AI or a person has reviewed it.
- `uv run scripts/read_documents.py --kb ../team-wiki/kb` says how many are left. To have one read again, add `--document '<source>:<path>'`.

## Delete something wrong, and bring it back

Ask the agent in your own words.

```text
The deposit of 30,000 won was a mistake. Please remove it.
Bring back what I just deleted.
Who deleted this, and when?
```

- **Nothing is deleted at once.** The agent first shows what goes with it and deletes only after you agree. It also asks for the reason, which is kept with the deletion.
- **If things have changed, there is no need to delete.** When there is a new decision, ask the agent to write down the new one. The old one stays, marked as replaced.
- **What you bring back is unverified again.** It has to be reviewed anew, even if it was confirmed before.
- **The original document or code stays as it is.** If the document itself is wrong, correct it and then follow "Update" above.
- **The deleted text stays in the Git history and in the copies your teammates have.** If you wrote down a password or a token, deleting is not enough. Make that value invalid first.

A deletion reaches the others only when you share it, as described below. To do it with commands, see [the reference](../../reference.md#행을-지우고-되살리기) (Korean).

## Check that the usual questions are still answered

The more you record, the more rows share the same words, and an answer that used to come first can be pushed down. Write your usual questions and the rows they should find into a file, and one command checks them. To try it on the shop example that comes along, save this as `eval.try.json`.

```json
{
  "floor": {"first5": 2},
  "questions": [
    {"question": "where is apply_coupon?", "expected": ["fn.shop-code/coupons.py::apply_coupon"]},
    {"question": "where is cancel_order?", "expected": ["fn.shop-code/orders.py::cancel_order"]}
  ]
}
```

```bash
uv run scripts/build.py --kb examples/shop/kb
uv run scripts/eval.py --kb examples/shop/kb --eval eval.try.json
```

`expected` holds the ids of the rows to find (the second column of the evidence table in an answer). `"first5": 2` means that at least 2 questions must find their row within the first 5; `first` is place 1 and `first20` is within 20. A pass prints a line that starts with `ok eval` and the exit code is 0.

To see a failure, change `floor` to `{"first": 2}` and the `expected` of the first question to `["fn.shop-code/coupons.py::get_coupon_discount"]`, then run it again. The exit code is 1 and these lines appear.

```text
FAIL eval eval.try.json is below its floor: first 1 < 2
FAIL eval eval.try.json: "where is apply_coupon?" expected fn.shop-code/coupons.py::get_coupon_discount, now place 3 (needed 1)
```

The row is in place 3 and has to be in place 1. A row that is not within the first 20 is shown as `not among the first 20`. There are two ways to fix it.

- If the row you wrote down is the right answer, give it words. Tell the agent the question and the id and ask it to add words so that the question finds that row. New words count for the ranking only after they pass a review.
- If the answer has changed and another row is right now, correct `expected` in the file.

For your own knowledge base the question file is `eval.json` beside the KB folder (`../team-wiki/eval.json`). Run it before you commit, and fix things first if the exit code is not 0. We install nothing that runs it for you.

```bash
uv run scripts/eval.py --kb ../team-wiki/kb
```

## Share with the team

```bash
git -C ../team-wiki add -A
git -C ../team-wiki commit -m "Update the team wiki"
git -C ../team-wiki push
```

Now team members only need to get it with `git -C ../team-wiki pull` and can ask right away.

### Auto-pull new commits (opt-in)

Off by default. When turned on, read and update commands check a behind team wiki repository and fast-forward validated commits automatically.

```bash
uv run scripts/fetch.py --auto-pull on --kb ../team-wiki/kb
uv run scripts/fetch.py --auto-pull status --kb ../team-wiki/kb
uv run scripts/fetch.py --auto-pull off --kb ../team-wiki/kb
```

- The switch lives only in this computer's settings folder (`auto-pull.toml`), never in `kb.toml` or Git. Turning it `on` requires a human terminal.
- Runs only when on a branch (not detached HEAD), the working tree is clean, and there are no unpushed commits or in-progress Git operations (merge/rebase, etc.).
- Accepts only commits whose changed files stay inside the wiki's `dumps/` folder. Changes to `kb.toml`, packs, or any other file—or removing `dumps/`—are skipped with a notice to pull manually.
- Builds SQLite end-to-end in a temporary folder before fast-forwarding, so an unbuildable wiki is never pulled. When it updates, it prints a one-line notice.

### When the merge button reports a conflict

If the merge button of GitHub or a similar service reports a conflict in `deleted_row.sql`, `row_time.sql`, `note.sql` or `review.sql`, merge on your own computer. Git on your computer keeps both sides of these files.

```bash
git -C ../team-wiki fetch origin
git -C ../team-wiki switch <your branch>
git -C ../team-wiki merge origin/main
uv run scripts/build.py --kb ../team-wiki/kb
uv run scripts/check.py --kb ../team-wiki/kb
git -C ../team-wiki push
```

After the push the merge button works again.

If the third command stops with `CONFLICT`, do not repair the files by hand but run `migrate.py --merge`. The first command only shows the result; the one with `--apply` writes the files and runs the checks.
It joins by itself what one side changed, what both changed alike, and what one side deleted while the other left it alone.
A row that both changed differently is shown with both versions. In the command that it prints, choose `ours` (your branch) or `theirs` (the branch that comes in) for each row and run it again. The row is taken whole, with its evidence, and the reviews of both sides stay. Until all are chosen, nothing is written.

```bash
uv run scripts/migrate.py --merge --kb ../team-wiki/kb
uv run scripts/migrate.py --merge --apply --kb ../team-wiki/kb
git -C ../team-wiki add -A
git -C ../team-wiki commit --no-edit
git -C ../team-wiki push
```

If something was written into the wiki while the merge was open, the command writes nothing and names those rows. It also says how to keep them.

**Do not pick one side in the web editor.** The record of what the other person deleted would be gone without a trace: `restore.py` could no longer bring it back, and nobody could see who deleted it and why. The dates would be lost too.

## Move a knowledge base of an older format

A knowledge base of an older format has to move once. Every command says so and changes nothing until it has moved. Older versions of AnchorWiki do not open the moved one, so everyone in the team updates first. Then one person runs these in a terminal.

A knowledge base of the format `sqldump-4` can be read and written without a move. Its files hold text copied from your originals, though, so `update.py` and `check.py` say in one line how to move it. Begin below at `migrate.py`.

```bash
printf '.state/\nkb.db\nkb.db-*\n' >> ../team-wiki/kb/.gitignore
git -C ../team-wiki/kb rm -r --cached --ignore-unmatch .state kb.db 'kb.db-*'
git -C ../team-wiki add -A
git -C ../team-wiki commit -m "Keep the files of one computer out of git"
uv run scripts/migrate.py --format --kb ../team-wiki/kb
uv run scripts/build.py --kb ../team-wiki/kb
git -C ../team-wiki add -A
git -C ../team-wiki commit -m "Move the knowledge base to the new format"
```

- **The first four lines take the files that each computer makes for itself out of Git.** These are the search file `kb.db` and the folder `.state`. The files stay on the computer. If they are out already, the fourth line can say that there is nothing to commit: go on with the next one.
- **Nothing is lost.** `migrate.py` copies the old files to `kb/.state/backup/`, reads every line, gives every row a number of its own and compares the new files with the old ones before it exchanges them. Its last line says `all N rows moved`.
- **The new files hold no text copied from your originals.** The command puts these texts into the database of this computer, reads each one again from its original and compares it with the old one. If one does not come back equal it stops and shows how many are missing, by source and file. Put the original back and run it again, or add `--without-text-of <source>` to move without them: they stay in the database and the backup of this computer then, and other computers do not get them. The old text is still in the Git history, which AnchorWiki does not change.
- **When it stops, nothing is exchanged.** It says what stands in the way: a line that cannot be read, a file in `dumps/` that it does not know, or a backup that Git would take in (add the line `.state/` to `.gitignore`). Put that right and run the same command again.
- **A run that was broken off** needs no cleaning up: run the same command again.
- **From before version 0.2.0**, it is moved twice: first with AnchorWiki 0.5.0, `uv run --extra map scripts/migrate.py --ids --apply --kb ../team-wiki/kb`, then with this version and the `--format` command above.
- **A knowledge base outside Git** has nothing to commit: leave out the `git` lines. `--format` keeps the old files in `kb/.state/backup/`, and a copy of the whole knowledge base folder made before the move is enough as a second safety.
- **With a pack of your own**, a line that begins with `note:` names the types and relations that this version can draw and your pack lacks, with the lines to copy. The knowledge base works without them.

### From 0.5.0 to 0.8.0

Every wiki made with 0.5.0 has an older format. When everybody who shares the wiki has updated AnchorWiki, one person runs this once for each wiki. The first line is for a `git clone`; a plugin gets the new version in your AI tool.

If the first line fails, your clone may be on a branch such as `release/0.8.0`, which was used to make one version. That branch is deleted when the version is published. In the folder of AnchorWiki run the lines below, one after the other. From then on `git pull` is enough.

```bash
git remote set-branches origin "*"
git fetch origin
git checkout main
git pull
```

Where a security program of your company inspects internet traffic, `migrate.py`, which you run after `git pull`, may end with `invalid peer certificate`: the packages it needs could not be fetched. In the folder of AnchorWiki run `sh scripts/anc install parsers --yes --system-certificates` once. On Windows it is `scripts\anc.cmd install parsers --yes --system-certificates`. For this one download it uses the certificates that your computer trusts. It fetches from `pypi.org` and `files.pythonhosted.org`, also when your computer is set to a package server of your company.

```bash
git pull
git -C ../team-wiki pull
uv run scripts/migrate.py --format --kb ../team-wiki/kb
uv run scripts/build.py --kb ../team-wiki/kb
uv run --extra map --extra ddl scripts/update.py --kb ../team-wiki/kb
git -C ../team-wiki add -A
git -C ../team-wiki commit -m "Move the wiki to AnchorWiki 0.8.0"
git -C ../team-wiki push
```

- **When `migrate.py` is done,** its last line says `all N rows moved`. Until then the other commands say `older format (sqldump-3)` and end with exit code 1. They change nothing.
- **`build.py`** says once that it copied the old database to `kb.db-legacy-...`. When nothing is missing, you can delete that copy and the folder in `kb/.state/backup/`. Both hold text copied from your originals.
- **`update.py`** reads every source once more. If the wiki has a map, it is drawn again, which takes as long as the first time.
- **When you see `holds personal data and was not stored`,** the document holds a value that looks like a mobile number or a resident registration number, for example. If it may be stored, write the four lines from the message into `kb.toml` and run the command again.
- **What came from Confluence, Jira or Figma** has to be fetched once more with `connect.py ... sync`.
- **Do not keep two versions on one computer.** 0.5.0 cannot open a wiki that was moved (`unknown codec adapter: 'sqldump-5'`), and with such a wiki on your list it cannot register a source in any other wiki either. Update a clone and a plugin together.
- **If you installed the language server for PHP,** take it out before `update.py` with `uv run scripts/anc.py uninstall php` and get the new one with `uv run scripts/anc.py install php --yes`.
- **Everybody else** only needs `git -C ../team-wiki pull`. Each computer reads the text of the passages from the registered originals, so these repositories have to be in their places too.

#### Scripts of your own

A script that imports the Python code of AnchorWiki has to be changed for 0.8.0. Everything is now stored through SQLite, so `codec.read` and `codec.write` are gone. Without the change you see `'SqlDumpCodec' object has no attribute 'read'`.

| 0.5.0 | From 0.8.0 |
|---|---|
| `rows = codec.read(dump_dir)` | `rows, mark = look.everything(), look.mark()` inside `with codec.look(dump_dir) as look:` |
| `codec.write(dump_dir, rows)` | `unit.become(rows, of=mark)` and then `unit.keep(Why(whole=True))`, inside `with codec.change(dump_dir) as unit:` |

`mark` is the state that you read. When somebody changed the wiki between your reading and your writing, you get `ChangedMeanwhile` and nothing is stored. Read again from the start then.

Reading and changing only the rows you need is faster than reading and writing all of them. This script counts the rules and changes one row.

```python
import sys

sys.path.insert(0, "/work/anchorwiki")  # the folder of AnchorWiki
from kagkit.ports.rows import Why
from scripts._wiring import load_kb_context

ctx = load_kb_context("../team-wiki/kb")
dump_dir = str(ctx.dump_dir)

with ctx.codec.look(dump_dir) as look:  # read
    print(len(look.find("node", type="policy_rule")))

with ctx.codec.change(dump_dir) as unit:  # change
    row = unit.get("node", ("rule.free_shipping",))
    unit.put("node", [{**row, "summary": "Orders over 50,000 won ship free."}])
    refused = unit.keep(Why(whole=True))

for one in refused:  # when a row was refused, nothing was stored
    print(one)
sys.exit(1 if refused else 0)
```

- **To run it**, use the packages of AnchorWiki too: `uv run --project /work/anchorwiki python my_script.py`.
- **Always look at what `keep` returns.** If it is not empty, some rows were refused. With `Why(whole=True)` one refused row means that nothing is stored.
- **After it has stored something**, run `build.py` and `check.py`.
- **A script may use** `load_kb_context`, `codec.look` and `codec.change`, inside them `get`, `find`, `everything`, `mark`, `put`, `take`, `become` and `keep`, and `Why`. When a version changes one of these, this guide says how to change your script. Anything else may change without notice.

## Common messages

| Message | Meaning |
|---|---|
| `... 커밋 안 한 ... 빠졌습니다` · `커밋 안 된 파일 N개는 빠졌습니다` | Only committed content is read (with a remote, only what is pushed). Commit, push if there is a remote, then update again. |
| `추적 안 함` | The folder is not in git. It is read, but changes and deletions are not followed. |
| Exit code `4` | A remote repository could not be checked. Check the connection and run again. |
| `git was not started` · `names places outside its own repository` | Settings or a folder that this computer has not accepted yet. See [Folders opened for the first time](../../reference.md#처음-여는-폴더와-받은-kb) (Korean). |
| `KB repository is behind` | The team repository has newer knowledge. Get it first with `git -C ../team-wiki pull`. (Or enable `dumps/`-only fast-forward updates with `fetch.py --auto-pull on`.) |

Next: [Read the marks on an answer](badges.md)
