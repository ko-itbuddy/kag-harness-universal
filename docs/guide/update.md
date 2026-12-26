# 바뀐 뒤에 맞추기

코드나 문서가 바뀌면 지식 베이스를 다시 맞춥니다. 바뀐 것만 다시 읽습니다.

## 맞추기 전에 물으면

묻기만 하는 사람은 아래 "맞추기" 명령을 실행하지 않아도 됩니다. `answer.py`가 답하기 전에 원격 저장소의 최신 내용과 기록을 비교합니다.

- **줄만 밀렸으면** 새 줄 번호로 답합니다.
- **내용이 바뀌었으면** 그 근거를 표에서 빼고, "4b. 바뀐 원본" 항목에 기록할 때와 지금의 내용을 함께 보여 줍니다.
- **원본을 열 수 없으면** 바뀌었다고 하지 않고, "4d. 확인하지 못한 원본" 항목에 이유와 함께 보여 줍니다. 연결하지 않은 드라이브에 있는 폴더가 그런 예입니다.

새로 생긴 함수와 연결은 지식 베이스를 관리하는 사람이 아래처럼 맞춘 뒤에 나옵니다. 최근에 만든 기능이 안 나오면 그 사람에게 맞춰 달라고 하세요.

## 맞추기

여러 사람이 각자 맞춰도 됩니다. 합칠 때 Git이 충돌로 멈추면 [명령 하나로 행마다 합칩니다](#병합-버튼이-충돌이라고-할-때).

에이전트에게 "KB 최신으로 맞춰 줘. KB 폴더는 ../team-wiki/kb 야."라고 하거나, 직접 실행합니다.

```bash
uv run scripts/update.py --kb ../team-wiki/kb
```

새 커밋 확인부터 문서 읽기, 지도 그리기, 검색 준비, 검사까지 차례로 하고, 단계마다 결과를 한 줄씩 보여 줍니다. 지도를 다시 그릴 때 언어 서버가 필요합니다. 지도를 그대로 두려면 `--no-map`을 붙이세요.

마지막에는 사람이나 AI가 할 일이 몇 개 남았는지 나옵니다. 아무 문제가 없으면 종료코드가 0입니다. 새 지식 베이스에서는 `NOT YET`이 나올 수 있습니다. 기록하거나 검토한 내용이 아직 없어서 그 검사는 하지 않았다는 뜻이고, 종료코드는 0입니다. 다음에 할 일도 함께 나옵니다. `FAIL C3_inputs_present`에 `chunks=0 from`이나 `nodes=0 from`과 소스 이름이 나오면 그 소스에서 아무것도 읽지 못한 것입니다. 폴더와 등록할 때 고른 종류가 맞는지 확인하세요.

읽지 못한 저장소나 파일이 있어도 나머지는 업데이트됩니다. 읽지 못한 것은 `NOT UP TO DATE` 아래에 이유와 함께 한 줄씩 나오고, 전에 저장한 내용이 그대로 남습니다. 이유를 해결하고 같은 명령을 다시 실행하세요. `STOPPED at`으로 멈췄다면 지식 베이스 파일 자체에 문제가 있는 것이라 다시 실행해도 풀리지 않습니다. 위에 나온 `FAIL` 줄을 에이전트에게 보여 주고 원인을 찾아 달라고 하세요.

근거로 든 원본이 바뀌면 확정했던 답은 `미확인`으로 내려갑니다. 사람이 확인한 답도 같습니다. [빈 곳 채우기](fill-gaps.md)에 나온 말로 AI에게 다시 맡기고, 사람의 확인도 다시 남기세요.

## 문서에 적힌 규칙과 결정을 항목으로 만들기

맞추기가 끝날 때 `to read: 문서 수 document(s)...` 줄이 나오면, 아직 뜻까지 읽지 않은 문서가 있다는 뜻입니다. AI에게 이어서 읽으라고 하면 가벼운 모델이 문서를 나눠 읽고, 규칙과 의무와 결정을 한 문장짜리 항목으로 적습니다. 원문은 옮겨 적지 않고 근거가 된 문단만 가리킵니다.

- 문서는 한 번만 읽습니다. 문단이 바뀐 문서만 다시 읽습니다. 읽었다는 기록은 위키에 남아서 팀원이 같은 문서를 또 읽지 않습니다.
- 언제든 "멈춰"라고 하면 됩니다. 그때까지 적은 항목은 남고, 나머지 문서는 다음에 이어서 읽습니다.
- 새 항목은 `미확인`입니다. 다른 AI나 사람이 검토해야 확인된 사실이 됩니다.
- 몇 개가 남았는지는 `uv run scripts/read_documents.py --kb ../team-wiki/kb`로 봅니다. 읽은 문서를 다시 읽히려면 `--document '<소스>:<경로>'`를 붙입니다.

## 틀린 내용 지우고 되살리기

에이전트에게 말로 부탁하세요.

```text
보증금 3만 원은 잘못 적은 거야. 지워 줘.
아까 지운 거 되살려 줘.
이거 누가 언제 지웠어?
```

- **바로 지우지 않습니다.** 먼저 무엇이 함께 지워지는지 보여 주고, 그래도 된다고 답해야 지웁니다. 이유도 물어봅니다. 이유는 지운 기록에 남습니다.
- **내용이 바뀐 것이라면 지울 필요가 없습니다.** 새 결정이 생겼으면 새 결정을 적어 달라고 하세요. 옛 결정은 새 결정으로 바뀌었다는 표시가 붙어 남습니다.
- **되살린 내용은 미확인으로 돌아옵니다.** 전에 확정했던 것도 다시 검토해야 합니다.
- **원본 문서나 코드는 그대로입니다.** 문서에 틀린 내용이 있으면 문서를 고친 뒤 위의 "맞추기"를 하세요.
- **지운 글은 Git 기록과 팀원이 받아 간 복사본에 남습니다.** 비밀번호나 토큰을 적었다면 지우는 것으로 끝나지 않습니다. 그 값을 먼저 못 쓰게 만드세요.

지운 것도 아래처럼 팀에 나눠야 다른 사람에게서 사라집니다. 명령으로 직접 하는 방법은 [행을 지우고 되살리기](../reference.md#행을-지우고-되살리기)에 있습니다.

## 자주 묻는 말에 아직 답하는지 확인하기

내용을 더 적으면 비슷한 낱말이 늘어, 잘 나오던 답이 뒤로 밀릴 수 있습니다. 자주 묻는 말과 나와야 할 항목을 파일에 적어 두면 명령 하나로 확인합니다. 함께 들어 있는 쇼핑몰 예제로 해 보려면 아래를 `eval.try.json`으로 저장하세요.

```json
{
  "floor": {"first5": 2},
  "questions": [
    {"question": "환불은 며칠까지 돼?", "expected": ["rule.refund_window"]},
    {"question": "출고 전에 주문을 취소할 수 있어?", "expected": ["rule.cancel_before_ship"]}
  ]
}
```

```bash
uv run scripts/build.py --kb examples/shop/kb
uv run scripts/eval.py --kb examples/shop/kb --eval eval.try.json
```

`expected`에는 나와야 할 항목의 ID를 적습니다(답의 근거 명세표 둘째 열). `"first5": 2`는 5번째 안에 나오는 질문이 2개 이상이어야 한다는 뜻이고, `first`는 1번째, `first20`은 20번째 안입니다. 통과하면 `ok eval`로 시작하는 줄이 나오고 종료코드는 0입니다.

실패를 보려면 `floor`를 `{"first": 2}`로, 첫 질문의 `expected`를 `["rule.partial_refund"]`로 바꿔 다시 실행하세요. 종료코드 1과 함께 이런 줄이 나옵니다.

```text
FAIL eval eval.try.json is below its floor: first 1 < 2
FAIL eval eval.try.json: "환불은 며칠까지 돼?" expected rule.partial_refund, now place 4 (needed 1)
```

4번째에 나오는데 1번째여야 한다는 뜻입니다. 20번째 안에 없으면 `not among the first 20`이라고 나옵니다. 고치는 방법은 둘 중 하나입니다.

- 적어 둔 항목이 맞는 답이면 낱말을 붙입니다. 에이전트에게 "이렇게 물으면 이 항목이 나오게 낱말을 붙여 줘"라고 질문과 ID를 알려 주세요. 붙인 낱말은 검토를 통과해야 순위에 반영됩니다.
- 답이 바뀌어 다른 항목이 맞다면 파일의 `expected`를 고칩니다.

내 지식 베이스의 질문 파일은 KB 폴더 옆의 `eval.json`(`../team-wiki/eval.json`)입니다. 커밋하기 전에 실행하고, 종료코드가 0이 아니면 먼저 고치세요. 자동으로 실행하는 장치는 설치하지 않습니다.

```bash
uv run scripts/eval.py --kb ../team-wiki/kb
```

## 팀에 나누기

```bash
git -C ../team-wiki add -A
git -C ../team-wiki commit -m "Update the team wiki"
git -C ../team-wiki push
```

이제 팀원은 `git -C ../team-wiki pull`로 받은 뒤 바로 물어보면 됩니다.

### 새 커밋 자동으로 받기 (선택)

기본값은 꺼져 있습니다. 켜면 읽기·갱신 명령이 팀 위키 저장소가 뒤처졌을 때만 새 커밋을 확인해 fast-forward로 받습니다.

```bash
uv run scripts/fetch.py --auto-pull on --kb ../team-wiki/kb
uv run scripts/fetch.py --auto-pull status --kb ../team-wiki/kb
uv run scripts/fetch.py --auto-pull off --kb ../team-wiki/kb
```

- 설정은 이 컴퓨터의 설정 폴더(`auto-pull.toml`)에만 저장되며 `kb.toml`이나 Git에 들어가지 않습니다. 켜는 작업(`on`)은 사람이 직접 터미널에서 실행해야 합니다.
- 현재 브랜치가 있고(detached HEAD 아님), 작업 폴더가 깨끗하며, 올리지 않은 로컬 커밋이나 진행 중인 Git 작업(merge/rebase 등)이 없을 때만 실행합니다.
- 바뀐 파일이 모두 위키의 `dumps/` 폴더 안일 때만 받습니다. `kb.toml`, 팩, 그 밖의 파일이 바뀌었거나 `dumps/` 폴더가 사라지면 받지 않고 직접 받으라고 알려 줍니다.
- 합치기 전에 임시 폴더에서 SQLite를 끝까지 만들어 검사하므로, 열리지 않는 위키는 받지 않으며 받기에 성공하면 한 줄로 알려 줍니다.

### 병합 버튼이 충돌이라고 할 때

브랜치를 합치는데 GitHub 같은 곳의 병합 버튼이 `deleted_row.sql`, `row_time.sql`, `note.sql`, `review.sql`에서 충돌을 알리면 내 컴퓨터에서 합칩니다. 내 컴퓨터의 Git은 이 파일들을 양쪽 다 남기며 합칩니다.

```bash
git -C ../team-wiki fetch origin
git -C ../team-wiki switch <내 브랜치>
git -C ../team-wiki merge origin/main
uv run scripts/build.py --kb ../team-wiki/kb
uv run scripts/check.py --kb ../team-wiki/kb
git -C ../team-wiki push
```

올리고 나면 병합 버튼이 다시 눌립니다.

셋째 명령이 `CONFLICT`로 멈추면 파일을 손으로 고치지 말고 `migrate.py --merge`를 실행합니다. 첫 명령은 결과만 보여 주고, `--apply`를 붙인 명령이 파일을 쓴 뒤 검사까지 합니다.
한쪽만 바꾼 행, 양쪽이 똑같이 바꾼 행, 한쪽이 지우고 다른 쪽은 그대로 둔 행은 스스로 합칩니다.
양쪽이 다르게 바꾼 행은 두 내용을 나란히 보여 줍니다. 나온 명령에서 행마다 `ours`(지금 브랜치)나 `theirs`(들어오는 브랜치)를 골라 다시 실행하세요. 고른 쪽의 행을 근거까지 통째로 가져오고, 검토는 두 쪽 것을 모두 남깁니다. 다 고르기 전에는 아무것도 쓰지 않습니다.

```bash
uv run scripts/migrate.py --merge --kb ../team-wiki/kb
uv run scripts/migrate.py --merge --apply --kb ../team-wiki/kb
git -C ../team-wiki add -A
git -C ../team-wiki commit --no-edit
git -C ../team-wiki push
```

합치는 도중에 위키에 무언가를 적었다면 이 명령은 아무것도 쓰지 않고 그 행의 이름을 알려 줍니다. 그 행을 지키는 방법도 함께 나옵니다.

**웹 편집기에서 한쪽만 고르지 마세요.** 다른 사람이 지운 기록이 흔적 없이 사라져, 지운 내용을 명령으로 되살릴 수 없고 누가 왜 지웠는지도 알 수 없게 됩니다. 날짜도 함께 사라집니다.

## 이전 형식의 지식 베이스 옮기기

이전 형식의 지식 베이스는 한 번 옮겨야 합니다. 옮기기 전에는 모든 명령이 그 사실만 알리고 아무것도 바꾸지 않습니다. 옮긴 지식 베이스는 이전 버전에서 열리지 않으니 팀원 모두 AnchorWiki를 먼저 올리세요. 그다음 한 사람이 터미널에서 실행합니다.

형식이 `sqldump-4`인 지식 베이스는 옮기지 않아도 읽고 쓸 수 있습니다. 다만 파일에 원본에서 옮긴 글이 들어 있어, `update.py`와 `check.py`가 옮기는 명령을 한 줄로 알려 줍니다. 아래의 `migrate.py`부터 실행하세요.

```bash
printf '.state/\nkb.db\nkb.db-*\n' >> ../team-wiki/kb/.gitignore
git -C ../team-wiki/kb rm -r --cached --ignore-unmatch .state kb.db 'kb.db-*'
git -C ../team-wiki add -A
git -C ../team-wiki commit -m "내 컴퓨터에만 두는 파일 빼기"
uv run scripts/migrate.py --format --kb ../team-wiki/kb
uv run scripts/build.py --kb ../team-wiki/kb
git -C ../team-wiki add -A
git -C ../team-wiki commit -m "Move the knowledge base to the new format"
```

- **처음 네 줄은 컴퓨터마다 따로 만드는 파일을 Git에서 뺍니다.** 검색용 파일 `kb.db`와 `.state` 폴더입니다. 파일은 컴퓨터에 그대로 남습니다. 이미 빠져 있으면 넷째 줄에서 커밋할 것이 없다고 나올 수 있으니 다음 줄로 넘어가세요.
- **빠지는 것이 없습니다.** `migrate.py`는 옛 파일을 `kb/.state/backup/`에 복사하고, 모든 줄을 읽어 행마다 번호를 붙인 뒤, 새 파일을 옛 파일과 비교하고 나서야 바꿉니다. 마지막 줄에 `all N rows moved`가 나옵니다.
- **새 파일에는 원본에서 옮겨 적은 글이 없습니다.** 명령이 그 글을 이 컴퓨터의 데이터베이스에 넣고, 원본에서 하나씩 다시 읽어 옛 글과 같은지 봅니다. 하나라도 같게 돌아오지 않으면 멈추고, 어느 소스의 어느 파일에서 몇 건인지 보여 줍니다. 원본을 제자리에 두고 다시 실행하거나, 그 글 없이 옮기려면 `--without-text-of <소스>`를 붙입니다. 그러면 그 글은 이 컴퓨터의 데이터베이스와 백업에만 남고 다른 컴퓨터에는 가지 않습니다. 옛 글은 Git 기록에 그대로 있으며, AnchorWiki는 기록을 고치지 않습니다.
- **멈추면 아무것도 바뀌지 않습니다.** 읽을 수 없는 줄, `dumps/`에 있는 모르는 파일, Git에 딸려 갈 백업(`.gitignore`에 `.state/` 줄을 더하세요) 가운데 무엇이 막는지 알려 줍니다. 바로잡고 같은 명령을 다시 실행합니다.
- **도중에 끊겨도** 치울 것이 없습니다. 같은 명령을 다시 실행하면 됩니다.
- **0.2.0 전에 만든 지식 베이스**는 두 번 옮깁니다. 먼저 AnchorWiki 0.5.0에서 `uv run --extra map scripts/migrate.py --ids --apply --kb ../team-wiki/kb`를 실행하고, 이어서 지금 버전에서 위의 `--format` 명령을 실행합니다.
- **Git에 두지 않은 지식 베이스**는 커밋할 것이 없으니 `git` 줄을 건너뜁니다. `--format`이 옛 파일을 `kb/.state/backup/`에 남기고, 옮기기 전에 지식 베이스 폴더를 통째로 복사해 두면 그것으로 충분합니다.
- **팩을 직접 만들어 쓴다면** 이 버전이 그릴 수 있는데 그 팩에 없는 종류와 관계를 `note:` 줄이 알려 주고, 복사해 넣을 줄도 보여 줍니다. 넣지 않아도 지식 베이스는 그대로 쓸 수 있습니다.

### 0.5.0에서 0.8.0으로

0.5.0으로 만든 위키는 모두 이전 형식입니다. 위키를 함께 쓰는 사람이 모두 AnchorWiki를 올린 뒤, 한 사람이 위키마다 한 번 실행합니다. 첫 줄은 `git clone`으로 받았을 때이고, 플러그인은 AI 도구에서 새 버전을 받습니다.

첫 줄이 실패하면 `release/0.8.0`처럼 버전 하나를 만들던 브랜치를 받은 것일 수 있습니다. 그 브랜치는 버전을 공개할 때 지웁니다. AnchorWiki 폴더에서 아래를 차례로 실행하세요. 그다음부터는 `git pull`만 하면 됩니다.

```bash
git remote set-branches origin "*"
git fetch origin
git checkout main
git pull
```

회사 보안 프로그램이 인터넷 통신을 검사하는 곳에서는 `git pull` 다음에 실행하는 `migrate.py`가 `invalid peer certificate`로 끝날 수 있습니다. 필요한 패키지를 받지 못한 것입니다. AnchorWiki 폴더에서 `sh scripts/anc install parsers --yes --system-certificates`를 한 번 실행하세요. Windows에서는 `scripts\anc.cmd install parsers --yes --system-certificates`입니다. 이번에 받을 때만 이 컴퓨터가 믿는 인증서를 씁니다. 회사 패키지 서버를 쓰도록 설정한 컴퓨터에서도 이 명령은 `pypi.org`와 `files.pythonhosted.org`에서 받습니다.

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

- **`migrate.py`가 끝나면** 마지막 줄에 `all N rows moved`가 나옵니다. 그 전에는 다른 명령이 `older format (sqldump-3)`이라고 알리고 종료코드 1로 끝납니다. 바뀌는 것은 없습니다.
- **`build.py`는** 옛 데이터베이스를 `kb.db-legacy-...`로 복사해 두었다고 한 번 알려 줍니다. 빠진 것이 없으면 그 복사본과 `kb/.state/backup/`의 폴더를 지워도 됩니다. 둘 다 원본에서 옮긴 글이 들어 있습니다.
- **`update.py`는** 모든 소스를 한 번 다시 읽습니다. 지도가 있으면 다시 그리므로 처음처럼 오래 걸립니다.
- **`holds personal data and was not stored`가 나오면** 휴대전화 번호나 주민등록번호처럼 보이는 값이 든 문서입니다. 저장해도 되면 메시지에 나온 네 줄을 `kb.toml`에 적고 다시 실행합니다.
- **Confluence, Jira, Figma에서 가져온 것은** `connect.py ... sync`로 한 번 더 가져옵니다.
- **한 컴퓨터에 두 버전을 두지 마세요.** 0.5.0은 옮긴 위키를 열지 못하고(`unknown codec adapter: 'sqldump-5'`), 내 목록에 그런 위키가 있으면 다른 위키에도 소스를 등록하지 못합니다. clone과 플러그인을 함께 올립니다.
- **PHP 언어 서버를 받아 두었다면** `update.py` 전에 `uv run scripts/anc.py uninstall php`로 지우고 `uv run scripts/anc.py install php --yes`로 새로 받습니다.
- **나머지 사람은** `git -C ../team-wiki pull`만 하면 됩니다. 문단의 글은 각자의 컴퓨터가 등록된 원본에서 읽으니, 원본 저장소도 제자리에 있어야 합니다.

#### 직접 만든 스크립트

AnchorWiki의 Python 코드를 불러 쓰는 스크립트는 0.8.0에서 고쳐야 합니다. 저장이 모두 SQLite를 거치게 바뀌어 `codec.read`와 `codec.write`가 없어졌습니다. 고치지 않으면 `'SqlDumpCodec' object has no attribute 'read'`가 나옵니다.

| 0.5.0 | 0.8.0부터 |
|---|---|
| `rows = codec.read(dump_dir)` | `with codec.look(dump_dir) as look:` 안에서 `rows, mark = look.everything(), look.mark()` |
| `codec.write(dump_dir, rows)` | `with codec.change(dump_dir) as unit:` 안에서 `unit.become(rows, of=mark)`, 이어서 `unit.keep(Why(whole=True))` |

`mark`는 읽은 때의 상태입니다. 읽고 나서 쓰기 전에 다른 사람이 위키를 고쳤으면 `ChangedMeanwhile`이 나고 아무것도 저장되지 않습니다. 그때는 처음부터 다시 읽으세요.

모두 읽어 모두 다시 쓰는 것보다 필요한 행만 읽고 고치는 편이 빠릅니다. 아래는 규칙의 수를 세고 행 하나를 고치는 스크립트입니다.

```python
import sys

sys.path.insert(0, "/work/anchorwiki")  # AnchorWiki 폴더
from kagkit.ports.rows import Why
from scripts._wiring import load_kb_context

ctx = load_kb_context("../team-wiki/kb")
dump_dir = str(ctx.dump_dir)

with ctx.codec.look(dump_dir) as look:  # 읽기
    print(len(look.find("node", type="policy_rule")))

with ctx.codec.change(dump_dir) as unit:  # 고치기
    row = unit.get("node", ("rule.free_shipping",))
    unit.put("node", [{**row, "summary": "Orders over 50,000 won ship free."}])
    refused = unit.keep(Why(whole=True))

for one in refused:  # 거절된 행이 있으면 아무것도 저장되지 않았습니다
    print(one)
sys.exit(1 if refused else 0)
```

- **실행할 때는** `uv run --project /work/anchorwiki python my_script.py`처럼 AnchorWiki의 패키지를 함께 씁니다.
- **`keep`이 돌려준 값을 꼭 확인하세요.** 비어 있지 않으면 거절된 행이 있다는 뜻입니다. `Why(whole=True)`를 주면 하나라도 거절될 때 아무것도 저장하지 않습니다.
- **저장한 뒤에는** `build.py`와 `check.py`를 실행합니다.
- **스크립트에서 써도 되는 것은** `load_kb_context`, `codec.look`과 `codec.change`, 그 안의 `get`, `find`, `everything`, `mark`, `put`, `take`, `become`, `keep`, 그리고 `Why`입니다. 이것이 바뀌는 버전에서는 이 안내서에 고치는 방법을 적습니다. 나머지는 알리지 않고 바뀔 수 있습니다.

## 자주 보는 메시지

| 메시지 | 뜻 |
|---|---|
| `... 커밋 안 한 ... 빠졌습니다` · `커밋 안 된 파일 N개는 빠졌습니다` | git에 커밋한 내용만 읽습니다(원격이 있으면 올린 내용만). 커밋하고, 원격이 있으면 올린 뒤 다시 맞추세요. |
| `추적 안 함` | git 폴더가 아닙니다. 읽기는 하지만 변경과 삭제를 따라가지 않습니다. |
| 종료코드 `4` | 원격 저장소를 확인하지 못했습니다. 접속을 확인하고 다시 실행하세요. |
| `git was not started` · `names places outside its own repository` | 이 컴퓨터에서 아직 허락하지 않은 설정이나 폴더입니다. [처음 여는 폴더](../reference.md#처음-여는-폴더와-받은-kb)를 보세요. |
| `KB repository is behind` | 팀 저장소에 더 새로운 지식이 있습니다. `git -C ../team-wiki pull`로 먼저 받으세요. (`fetch.py --auto-pull on`으로 `dumps/` 변경만 자동 fast-forward로 받을 수도 있습니다.) |

다음: [답에 붙는 표시 읽기](badges.md)
