# 설치하기 (AI 플러그인 · 한 줄 CLI)

## AI 플러그인으로 설치하기

가장 편한 기본 방법입니다. AI 에이전트에 플러그인을 한 번만 설치하면 저장소를 따로 clone하지 않고도 어느 프로젝트 폴더에서나 평소 말로 묻고 작업 일지·교훈을 남길 수 있습니다. Git과 uv가 먼저 있어야 하며(uv가 없으면 Python 3.11 이상 사용), 처음 쓸 때 필요한 패키지(약 5 MB)를 한 번 내려받습니다.

```sh
# Claude Code
claude plugin marketplace add ko-itbuddy/anchorwiki
claude plugin install anchorwiki@anchorwiki-marketplace

# Codex CLI
codex plugin marketplace add ko-itbuddy/anchorwiki
codex plugin add anchorwiki@anchorwiki-marketplace

# Antigravity (agy): 내려받아 압축을 푼 폴더 경로로 설치
agy plugin install <폴더>

# Gemini CLI: 내려받아 압축을 푼 폴더 경로로 설치 (폴더 신뢰 여부 1회 확인)
gemini extensions install <폴더>

# 파서 패키지 1회 준비
anc install parsers --yes
```

- 설치한 뒤 에이전트를 새로 시작하세요. Codex CLI에서는 `/hooks`에서 보호 장치를 허락해야 켜집니다.
- 질문할 KB는 폴더 경로 또는 내 컴퓨터 KB 목록(`anc peers list`)의 이름으로 말합니다.
- 에이전트가 `trust`를 실행하라고 하면, 출력된 명령을 터미널에 직접 붙여 넣어 확인하세요. 허락은 사람만 합니다.
- 플러그인을 지웠다가 다시 설치해도 KB와 작업 일지(`@work`)는 그대로 남습니다.
- 위키를 만들고 고칠 때는 [AnchorWiki 폴더에서 AI 도구를 바로 열 수](open-ai.md) 있습니다.

---

## 한 줄로 설치하기 (CLI)

Mac과 Linux에서 명령 한 줄로 설치하고, 어느 폴더에서나 `anc`로 씁니다. [Git](https://git-scm.com/)과 [uv](https://docs.astral.sh/uv/)가 먼저 있어야 합니다. 없으면 무엇이 필요한지 알려 주고 멈춥니다. 대신 설치하지는 않습니다.

```bash
curl -fsSL https://raw.githubusercontent.com/ko-itbuddy/anchorwiki/main/install.sh | sh
```

실행하기 전에 [install.sh](../../install.sh)를 읽어 볼 수 있습니다. 버전을 고르려면 끝을 `| sh -s -- X.Y.Z`로 바꿉니다. 이 방법은 0.8.0부터 됩니다.

설치가 끝나면 이렇게 묻습니다.

```bash
anc ask "환불 가능 기간은 어디서 검사해?" --kb ../team-wiki/kb
```

- **Windows (PowerShell):** 아래 한 줄로 설치합니다. 실행하기 전에 [install.ps1](../../install.ps1)을 읽어 볼 수 있습니다.
  ```powershell
  irm https://raw.githubusercontent.com/ko-itbuddy/anchorwiki/main/install.ps1 | iex
  ```
  직접 받으려면 [README](../../README.md#5분-안에-해-보기)대로 `git clone` 뒤 `uv run scripts/anc.py setup`을 실행하세요.
- **Homebrew와 winget:** 아직 없습니다. 나중에 만들 계획입니다.
- **예제 지식 베이스:** 이렇게 설치하면 예제와 시험 코드는 받지 않습니다. 예제를 해 보려면 [anchorwiki-examples](https://github.com/ko-itbuddy/anchorwiki-examples)를 받아 그 README를 따르세요.

## 내 컴퓨터에서 바뀌는 것

| 곳 | 무엇 |
|---|---|
| `~/.local/share/anchorwiki/program` | 프로그램. `ANCHORWIKI_HOME`을 정했으면 그 아래 `program` |
| `~/.local/bin/anc` | 명령 |
| `~/.cache/kag-harness` | 다시 만들 수 있는 임시 파일 |

관리자 권한은 쓰지 않습니다. `sudo`로 실행하면 멈춥니다. 셸 설정 파일도 고치지 않습니다. `~/.local/bin`이 `PATH`에 없으면 넣으라고 알려 줍니다. uv는 자기 폴더에 파일을 두고, 맞는 Python이 없으면 내려받습니다.

## 무엇을 확인하고, 무엇은 확인하지 못하나

공개된 릴리스의 압축 파일을 받아 SHA-256을 같은 릴리스의 `SHA256SUMS`와 비교합니다. 다르면 설치하지 않습니다.

- **알 수 있는 것:** 받는 도중에 파일이 깨지거나 바뀌지 않았습니다.
- **알 수 없는 것:** 누가 만들었는지는 증명하지 못합니다. 두 파일이 같은 곳에 있어서, 릴리스를 바꿀 수 있는 사람은 둘 다 바꿀 수 있습니다. `install.sh`도 같은 저장소에서 옵니다. 결국 이 GitHub 저장소를 믿는 것입니다.

## 새 버전 받기

```bash
anc self           # 지금 버전, 폴더, 자동 업데이트 상태
anc self update    # 더 높은 버전이 공개됐으면 설치하고, 터미널이면 AI 플러그인도 함께 갱신
anc self update --no-plugins  # CLI만 업데이트
anc self plugins   # 설치된 AI 도구 플러그인·지시문·스킬을 지금 버전에 맞춤 (--dry-run으로 명령만 확인)
```

`anc self update`는 CLI 폴더를 바꾼 뒤, 사람 터미널에서 실행 중이면 설치된 AI 도구(Antigravity, Claude Code, Codex, Gemini CLI)의 플러그인·지시문·스킬도 함께 맞춥니다. 자동 업데이트나 AI 세션에서 실행할 때는 플러그인을 직접 바꾸지 않고 `anc self plugins` 안내를 남깁니다. 플러그인을 갱신한 뒤에는 해당 AI 도구를 다시 시작해야 새 지시문이 적용됩니다.

- **Antigravity(`agy plugin install`):** `program/versions/<버전>/` 폴더에 `.venv` 심볼릭 링크가 있으면 `agy`가 외부 심볼릭 링크 오류로 설치를 거부합니다. `anc self plugins`는 `.venv`·`.git`·심볼릭 링크를 뺀 임시 복사본으로 설치합니다. 직접 설치할 때는 배포 압축 파일을 풀거나 `.venv`를 제외한 폴더를 넘기세요.

자동 업데이트는 **꺼져 있습니다.** 켜기는 사람이 터미널에서만 할 수 있습니다.

```bash
anc self auto on
anc self auto off
```

켜면 하루에 한 번까지, `anc` 명령이 끝난 뒤에 새 버전을 찾습니다. 켜 둔 동안에는 이 저장소에 공개되는 새 버전을 다시 묻지 않고 설치합니다.

- 지금보다 높은 공개 버전만, 위와 똑같이 비교하고 설치합니다. 맨 앞 숫자가 바뀌는 버전(1.x에서 2.x)은 알리기만 합니다.
- 다른 `anc` 명령이 실행 중이면 바꾸지 않습니다. 새 버전은 다음 명령부터 씁니다. `anc` 없이 스크립트를 직접 실행한 것은 알지 못하지만, 새 버전은 다른 폴더에 놓이므로 그 파일이 바뀌지는 않습니다.
- 새 버전이 시작되지 않으면 쓰던 버전을 그대로 씁니다. 바로 전 버전은 남기고 더 오래된 것은 지웁니다.
- 무엇을 했는지, 왜 못 했는지는 다음 명령이 한 번 알려 줍니다. `anc self`로 다시 볼 수 있습니다.
- 지식 베이스는 옮기거나 고치지 않습니다. 새 버전에서 할 일이 있으면 [변경 기록](../../CHANGELOG.md)에 적혀 있습니다.

`git clone`이나 플러그인으로 설치했다면 `anc self`는 아무것도 바꾸지 않습니다. clone은 `git pull`로, 플러그인은 AI 도구에서 새 버전을 받습니다.

## 지우기

```bash
anc self uninstall
```

프로그램과 `anc` 명령을 지웁니다. 지식 베이스, 설정(`~/.config/anchorwiki`), 임시 파일, 언어 서버는 남습니다. 언어 서버도 지우려면 `anc uninstall all`을 먼저 실행하세요. 프로그램 폴더 안에 직접 만든 파일이 있으면 그 버전의 폴더는 지우지 않고 어디인지 알려 줍니다.
