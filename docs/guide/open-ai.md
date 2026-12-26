# AnchorWiki 폴더에서 AI 도구 열기

`anc claude`, `anc codex`, `anc agy`는 `~/anchorwiki` 폴더에서 그 도구를 엽니다. 위키를 만들고 고치고 검토할 때 씁니다. 내 코드에서 일하다가 위키에 묻기만 할 때는 [플러그인](install.md)을 쓰면 됩니다.

```sh
anc claude                        # ~/anchorwiki 에서 연다
anc codex backend                 # 위키 backend 의 폴더에서 연다
anc claude backend --model opus   # 뒤의 옵션은 도구에 그대로 넘긴다
anc claude -- "이 위키를 검토해 줘"   # 옵션이 아닌 첫 단어 앞에는 -- 를 쓴다
anc clone https://example.com/team/wiki.git   # 팀 위키를 ~/anchorwiki/wiki 에 받아 목록에 올린다
```

- 위키 이름은 내 목록(`anc peers list`)에서 먼저 찾고, 없으면 `~/anchorwiki/<이름>`을 엽니다.
- `~/anchorwiki`의 `CLAUDE.md`와 `AGENTS.md`에 규칙이 들어갑니다. AnchorWiki를 올리면 다음에 열 때 새 내용으로 바뀝니다. 직접 고친 파일은 덮어쓰지 않고 알려 줍니다. 지우면 다시 만듭니다.
- Claude Code는 그 세션에만 AnchorWiki의 스킬과 보호 장치를 읽습니다. 설치해 둔 AnchorWiki 플러그인이 있어도 두 번 켜지지 않습니다.
- Codex와 Antigravity의 스킬과 보호 장치는 [플러그인](install.md)을 설치해야 켜집니다. 없으면 열 때 설치 명령을 알려 줍니다.
- `anc clone`은 아무것도 대신 믿지 않습니다. 저장소를 믿을지는 `anc trust`가 지금처럼 사람에게 묻습니다.
- 도구의 원래 설정 파일은 바꾸지 않습니다.
