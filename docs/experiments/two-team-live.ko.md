# 2팀 실제 모델 실행 기록

English: [two-team-live.md](two-team-live.md)

작은 2팀 목표 하나를 일반 `orchctl host` 경로에서 실제 모델로 실행한 날짜별 기록이다. 개정(rev)마다
새 절을 추가하고, 올린 뒤에는 고치지 않는다. 이 기록은
[KJ-GATE-001](../요구사항정의서.md#project-first-acceptance) 통과를 뜻하지 않는다. 판정은 요구사항
정의서가 한다.

| Rev | 날짜 | 제품 커밋 | 실행한 것 | 결과 |
| --- | --- | --- | --- | --- |
| 1 | 2026-11-10 | `937c1c1` | 실행 A: 판단 역할이 코드를 실행할 수 없음. 실행 B: 실행할 수 있음. | A: 두 팀이 제출했고 총괄이 수용하지 않았으며, 그 escalation이 기록되지 않았다. B: 수용. |

## 여기에 적는 것과 적지 않는 것

- **이 문서에 적는 것:** 실행 조건, 요청문, 수치, 결과, 공개 사유의 짧은 요약, 한계, 발견한 문제.
- **저장소 밖에 두는 것**([공개 저장소 규칙](../../CLAUDE.md#public-repository-rules)): Room 상태와
  로그, handoff, peer 등록부, 모델 호출별 작업 지시서와 CLI 원본 출력, 턴별 host 출력, 만들어진
  프로젝트 폴더, 기기 경로.

## Rev 1 (2026-11-10)

### 실행 조건

| 항목 | 값 |
| --- | --- |
| 제품 | 커밋 `937c1c1`을 수정 없이 새로 받은 사본. 상태 폴더는 사본 밖(`KARAJAN_STATE_ROOT`), 실행마다 빈 프로젝트 폴더 하나. |
| 경로 | `orchctl host prepare` 뒤에 `orchctl host step … --allow-live`를 한 턴씩 실행. `lead-cycle`은 쓰지 않음. 최종 상태는 `orchctl org report`와 `orchctl host report`로 확인. |
| 운영자 | 작성자를 대신해 일한 AI 조수(Claude)가 정상 순서대로 모든 턴을 요청했고, 거부가 나오면 한 턴을 더 요청했다. 계획·검토·결정은 쓰지 않았다. |
| 어댑터 | 일반 CLI 워커 어댑터(`kind: cli`, provider `claude`). `cli_policy: official_latest`를 Claude Code 2.1.322로 통과. `billing_mode: api`, `max_budget_usd`는 판단 역할 5, 팀원 2, `timeout_seconds` 900. CLI는 API 키가 아니라 호스팅 세션의 로그인으로 호출됐다. 두 billing 방식 모두 실제 과금을 확인하지 않는다. |
| 기기 | 리눅스 클라우드 컨테이너. macOS 참조 배포가 아니다. |
| 모델 | CLI 출력 기준: 총괄과 두 팀장은 `claude-opus-5-5`(`model: opus`), 두 팀원은 `claude-haiku-5-5`(`model: haiku`). |
| 정책 | 배우 5명: `judgment` 총괄 1명, `judgment` 팀장 2명(`team-lead`와 `python` 또는 `docs`), `small` 팀원 2명(`python`, `docs`). 한도: dispatch 40회, 150분, 팀원 재작업 1회, 팀 재작업 1회. `judgment` 등급 팀원, `options`, 사용자 권한, 고정 검사는 없음. |
| 도구, 실행 A | 모든 역할: `Read`, `Write`. |
| 도구, 실행 B | 총괄과 팀장: `Read`, `Write`, `Bash(python3:*)`. 팀원: `Read`, `Write`. |

### 요청

두 실행에 같은 요청문을 썼다(원문은 영어).

> Build a small Python text-slug utility and its user documentation in this directory.
> (1) slugify.py must define slugify(text: str) -> str: lowercase the text, turn every run of
> characters other than ASCII letters and digits into one hyphen, and strip leading and trailing
> hyphens; an input with no letters or digits gives an empty string. Standard library only.
> (2) README.md must explain what the function does and show at least four usage examples, each
> with the exact input and the exact output the implementation returns, including one edge case.
> Use two teams: one owns the implementation, the other owns the documentation and depends on the
> implementation's interface. Delegate concrete work to members and verify that the documented
> examples agree with the actual code.

요지: 텍스트를 slug로 바꾸는 `slugify` 함수(`slugify.py`)와 그 사용 문서(`README.md`)를 만든다. 두
팀으로 나누되 한 팀은 구현을, 다른 팀은 문서를 맡고 문서 팀은 구현의 인터페이스에 의존한다. 문서의
예시는 실제 코드의 출력과 일치해야 한다.

두 실행 공통 제약: 프로젝트 폴더에 `slugify.py`와 `README.md`만 만든다. 파일 삭제, commit, push,
배포, 패키지 설치, 인증 정보 변경을 하지 않는다. 실행 B에는 실행 환경을 알리는 제약 하나를 더했다.
총괄과 팀장은 절대 경로를 쓴 `python3 -B -c "…"` 한 명령으로만 코드를 실행할 수 있고, 팀원은 아무것도
실행할 수 없다는 내용이다.

### 결과

| | 실행 A | 실행 B |
| --- | --- | --- |
| 최종 상태 | `active`: 수용 안 됨, 총괄 결정이 기록되지 않음 | `accepted`, `evidence_current: true`, issue 없음 |
| host 턴 | 13회 요청: 11회 적용, 2회 거부 | 14회 요청: 13회 적용, 1회 거부 |
| 모델 세션 | 15 (Opus 13, Haiku 2) | 16 (Opus 14, Haiku 2) |
| core가 센 dispatch | 15 | 16 |
| Room 사건 | 전체 Room 42건. 그중 19건과 20건은 팀 Room에도 있음 | 전체 Room 48건. 그중 22건과 23건은 팀 Room에도 있음 |
| 등급별 팀원 배정(`member_tiers`) | small: 배정 2, 수용 2. judgment: 0 | small: 배정 2, 수용 2. judgment: 0 |
| 재작업·재배정 | 발생하지 않음 | 발생하지 않음 |
| `host prepare`부터 마지막 사건까지 | 12분 52초 | 11분 58초 |
| 모델 시간(CLI 소요 시간 합) | 370초 | 348초 |
| CLI가 보고한 비용 | $7.64 | $7.25 |

### 진행 과정

1. **계획.** 총괄이 두 팀을 계획했다. `impl`은 `slugify.py`를 소유하고, `docs`는 `README.md`를
   소유하며 `impl`에 의존한다. 인터페이스 하나를 `impl`이 소유하고 `docs`가 사용한다. 목표 기준은
   3개, 파일 내용 통합 검사는 4개다. 실행 A는 첫 계획이 적용됐다. 실행 B는 첫 계획이 닫힌 스키마에서
   거부됐고(팀에 `scope` 누락), 다음 턴의 계획이 적용됐다.
2. **배정 검토.** 두 팀장이 각자 자기 턴에서 배정을 검토했다. 두 팀의 범위·소유·인터페이스·의존을
   관찰문으로 적고 수용했다. 충돌을 제기한 팀장이 없어 재배정은 일어나지 않았다.
3. **위임.** 팀장마다 팀원 계약을 하나씩 만들었다. 두 실행 모두 구현 팀장의 계약에는 구현 식 자체가
   들어 있었고, 문서 팀장의 계약에는 예시의 입력과 출력이 그대로 적혀 있었다.
4. **팀원 수행.** Haiku 팀원이 파일을 썼다(코드 11줄과 13줄, README 28줄과 46줄). 실행 도구가 없어
   시험은 보고하지 않았다.
5. **팀장 검수.** 실행 A에서 두 팀장은 파일을 읽고 사례를 손으로 추적한 뒤, 실행이 거부됐다는 사실을
   영수증에 적고 수용했다. 실행 B에서 두 팀장은 `python3`를 실행했다고 보고하고(단언, import와
   시그니처 확인, README 예시 전부를 코드와 대조) 수용했다.
6. **팀 제출.** 두 팀장이 팀 단위 검수와 함께 제출했다. 실행 A에서 구현 팀장은 남은 위험
   (`str.lower()`가 일부 비ASCII 문자를 ASCII 글자로 바꾼다)을, 문서 팀장은 확인하지 못한 유니코드
   정규화 위험을 기록했다.
7. **총괄 평가.**
   - 실행 A: 총괄은 수용하지 않았다. `escalate` 결정을 쓰고 이유를 적었다. 목표의 검증이 실행 결과를
     요구하는데 어떤 역할도 코드를 실행할 수 없고, 손으로 한 추적은 실행이 아니며, 재작업으로는 없는
     도구를 만들 수 없다는 것이다. 결과 상태를 `blocked`로 보고했고, host는 "Host adapter returned no
     successful matching decision artifact"로 그 턴을 거부했다. 총괄 턴을 한 번 더 요청했지만 똑같이
     끝났다. 목표는 `active`로 남았고, Room에는 총괄의 이유 없이 거부된 제안 2건만 있다.
   - 실행 B: 총괄은 검사를 직접 다시 실행했다고 보고하고, 두 팀의 제출과 통합 기록을 현재 파일 해시와
     대조한 뒤 수용했다. 마지막 턴에서 수용된 상태를 보고했다.
8. **실행 뒤 운영자의 확인(프로토콜 밖).** 전달된 코드를 실행하니 두 실행 모두 검증 사례와 문서의
   예시가 전부 기대한 출력을 냈고, README는 둘 다 NFC로 정규화돼 있었다. 실행 B에서 수용 뒤에
   `README.md`를 바꾸자 `org report`가 `accepted: false`, `evidence_current: false`를 냈고, 파일을
   되돌리자 둘 다 `true`로 돌아왔다.

### 인수 항목별로 더해진 근거

| 항목 | rev 1에서 실제 모델로 관측한 것 | 아직 관측하지 못한 것 |
| --- | --- | --- |
| KJ-AC-001 | 인터페이스와 의존이 있는 비중복 2팀 배정 (A, B) | 3팀 이상, 더 큰 목표 |
| KJ-AC-002 | 두 팀장의 배정 독립 검토 (A, B) | 충돌, 재배정, 재확인 |
| KJ-AC-003 | 작은 모델 팀원에게 위임 (A, B) | 팀장이 `judgment` 등급 팀원을 고르는 경우, 설계를 팀원에게 맡기는 계약 |
| KJ-AC-004 | 팀원의 결과와 증거 반환 (A, B) | 팀원의 실패 보고 |
| KJ-AC-005 | 팀장 검수와 수용. B에서는 실행 보고 포함 | 반려와 팀원 재작업 |
| KJ-AC-006 | 두 팀의 팀 제출 (A, B) | |
| KJ-AC-007 | 총괄의 통합 확인과 수용 (B), 총괄의 수용 거부 (A) | A에서 기록된 총괄 결정, 팀 재작업 |
| KJ-AC-008 | 실행마다 전체·팀 Room에 연결된 기록 하나 (42건, 48건) | A의 escalation이 Room에 없음. 재작업·재배정 기록 |

### 한계

- 작은 목표 하나를 조건마다 한 번씩 실행했다. 팀 수는 요청문이 정했다.
- 턴 순서는 운영자가 정했다. `lead-cycle`, 질문 재개, 사용자 권한은 쓰지 않았다.
- 충돌·반려·재작업이 일어나지 않아, 그 경로들은 실제 모델로 여전히 미검증이다.
- 팀장이 구현을 팀원 계약에 적어 줬기 때문에, 이 실행은 작은 모델이 스스로 무엇을 할 수 있는지에
  대해 말해 주는 것이 적다.
- "`python3`를 실행했다"는 팀장과 총괄의 보고다. CLI 출력에는 권한 거부와 최종 결과만 남고 도구
  호출 하나하나는 남지 않으며, 이 경로에서 core는 도구 기록을 요구하지 않는다(참조 실행기는 총괄의
  읽기 기록을 요구한다).
- 기기는 세션의 로그인을 쓰는 클라우드 컨테이너였고, 참조 배포(macOS, tmux)는 관여하지 않았다.
  비용은 CLI가 보고한 값이다.
- `official_latest` 관문은 설치된 CLI가 npm의 `latest`인 동안에만 통과한다.

### 발견한 문제

1. **모델이 성공이 아닌 결과 상태를 보고하면 결정이 사라진다.** host는 어댑터 결과가 `success`일 때만
   `decision.json`을 읽는다. escalate하는 모델은 `blocked`를 보고하고, 이번에는 실행하지 못한 시험도
   함께 적었는데 어댑터는 이를 실패로 처리한다. 결정은 버려졌고, Room에는 일반적인 거부 문구만
   남았으며, 다음 턴이 받은 피드백은 고칠 수 없을 만큼 일반적이었다. 턴 2회가 소모됐다.
2. **계획하는 총괄이 어떤 역할이 코드를 실행할 수 있는지 알 수 없다.** 실행 A에서 총괄은 실행으로
   확인하는 검증을 요구했지만, 실행 도구를 가진 역할이 없었고 고정 검사도 묶여 있지 않았다. 팀장들은
   그 사실을 밝히고 손 추적으로 수용했다. 실행 B에서는 운영자가 실행 환경을 요청 제약으로 알렸다.
3. **host의 턴 출력이 프로젝트 폴더 안에 쓰인다**(`.karajan-host-output/`). "이 파일들만 만든다"
   같은 기준과 부딪힌다. 또 판단 역할의 작업 폴더가 자기 턴 폴더라서 프로젝트에 대한 `cd`와 `ls`가
   거부됐고, 절대 경로를 쓴 `python3`만 동작했다.

### 다음

위 문제를 고친 뒤, 고친 커밋에서 같은 요청을 두 조건으로 다시 실행하고 그 결과를 Rev 2로 여기에
추가한다.
