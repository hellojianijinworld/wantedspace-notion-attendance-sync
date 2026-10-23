# WantedSpace → Notion 근태 동기화

Slack의 WantedSpace 근태 메시지를 읽어 Notion 근태 데이터베이스에 동기화하는 의존성 없는 Python 스크립트입니다. LLM 없이 동작하며, 스케줄러는 cron·launchd·n8n 중 하나를 선택할 수 있습니다.

## 동작 흐름

```text
Slack conversations.history
  → scripts/parse_message.py
  → scripts/sync.py
  → Notion data source
  → state/checkpoint.json + checkpoint.json.sync-state.json
```

비즈니스 로직은 Python에 있고 n8n은 선택 사항입니다. n8n을 사용할 때는 Schedule Trigger와 HTTP Request로 `runner_server.py`의 `/run`만 호출합니다.

## 설치

```bash
python3 -m venv .venv
. .venv/bin/activate
cp config/.env.example config/.env
cp config/config.example.yaml config/config.yaml
cp state/checkpoint.example.json state/checkpoint.json
```

`config/.env`에 다음 토큰을 입력합니다. 토큰 파일은 저장소에 커밋하지 않습니다.

```dotenv
SLACK_BOT_TOKEN=xoxb-...
NOTION_API_KEY=secret_...
```

## Notion 설정

### 1. 신청인 매핑 data source — 필수

동기화는 Slack 신청인과 Notion 사용자를 이 표에서 연결합니다. **신청인별 활성 매핑 행이 없으면 해당 근태 메시지는 Notion에 기록하지 않고 `skipped_unmapped`로 처리합니다.**

| 속성 | 형식 | 역할 |
|---|---|---|
| `WantedSpace 신청인` | Title | Slack 메시지의 신청인 표시명과 정확히 일치. 예: `홍길동(Hong)` |
| `동료` | Person | 대상 Notion 사용자 **정확히 1명** |
| `활성` | Checkbox | 현재 사용하는 매핑만 체크 |

매핑 행 설정:

1. `WantedSpace 신청인`에 Slack의 `신청인` 값과 같은 이름·영문 별칭을 입력합니다.
2. `동료`에서 실제 Notion 사용자를 1명 선택합니다.
3. `활성`을 켭니다.
4. 같은 신청인에 활성 행이 여러 개이거나 Person이 0명·여러 명이면 안전을 위해 오류로 중단합니다.

새로운 근태 사용자가 생기면 **먼저 이 매핑 행을 추가한 뒤** 동기화를 실행해야 합니다.

### 2. 근태 대상 data source

다음 속성을 둡니다.

| 속성 | 형식 |
|---|---|
| `휴무` | Title | `이름 시간대 휴무종류` 표시값 |
| `일정` | Date | 근태 일정 |
| `동료` | Person | 대상 사용자 |
| `시간대` | Select | `종일`, `오전`, `오후` |
| `휴무 종류` | Select | 원본 근태명. 예: `연차`, `출산휴가(배우자)`, `[공가] 예비군 공가` |
| `Slack 메시지 링크` | URL | 원본 메시지 링크 |

새 근태명은 새 행을 작성할 때 Select 옵션으로 추가됩니다. 쉼표가 들어간 이름은 Notion Select에서 지원하지 않으므로 수정하지 않고 보류합니다. 기존 행과 Select 값은 변경하지 않습니다.

기존 `캘린더 표시` Formula와 캘린더 View는 운영 설정으로 유지할 수 있습니다. 동기화는 해당 속성·수식·View를 요구하거나 변경하지 않습니다.

### 3. 설정 파일

`config/config.example.yaml`의 다음 값을 실제 값으로 바꿉니다.

- Slack workspace·근태 채널·WantedSpace 봇 ID
- 신청인 매핑 data source ID
- 근태 대상 data source ID
- Notion 속성명
- 제외할 근태명이 다르면 `sync.excluded_attendance_name_phrases`

근태명은 비어 있지 않으면 그대로 사용합니다. 오타·괄호·`[공가]`·내부 공백을 보존하고, 마지막 신청/취소 표시와 오전/오후 표시만 분리합니다. 신청인·일정은 필수이며 날짜·필수 필드 중복·명시된 시간대 충돌을 검증합니다. 명백한 시간 단위 표기(예: `(1시간)`, `(시간)`)는 지원하지 않으므로 종일로 추정하지 않고 보류합니다. 사유·장소·결재 정보와 선택적인 사용/발생 일수는 동기화 판단에 사용하지 않습니다.

기본 제외 문구는 `재택근무`, `외근`, `휴일근로`, `휴일근무`, `연장근로`, `연장근무`입니다. 근태명의 공백만 제거해 문구를 비교하며 사유·장소는 비교하지 않습니다. 휴일/연장 근로·근무 계열에 명시적인 `휴일대체 일정`이 있으면 그 일정의 휴무를 먼저 생성합니다. 그 외 제외 문구가 포함된 근태는 건너뛰고, 나머지 근태(단독 `대체휴가`·`보상휴가` 포함)는 메시지 일정에 생성합니다.

생성하는 모든 행의 `휴무 종류`는 원본 근태명이며 제목은 `Notion 사용자명 실제 시간대 원본 근태명`입니다. 예를 들어 `휴일근로`의 대체 일정이 오후이면 `Olivia Kim 오후 휴일근로`로 생성합니다. 이전 `parser` 목록·별칭과 `sync` 포함 목록·종류 매핑·고정 제목 설정은 호환을 위해 읽을 수 있지만 새 동기화 정책에서는 무시합니다.

## 실행

```bash
python scripts/sync.py status
python scripts/sync.py dry-run
python scripts/sync.py run
```

체크포인트 이후 메시지만 오래된 순서대로 처리합니다. 새 정책 적용을 위해 체크포인트를 초기화하거나 이전 전체 메시지를 다시 처리하지 않습니다. 이전 실행에서 중단된 메시지는 그대로 새 파서로 재시도합니다.

파싱 오류·지원하지 않는 Select 이름·취소 대상의 모호함은 메시지 ID와 짧은 오류만 sidecar에 보류하고 다음 메시지를 계속 처리합니다. 다음 실행에서 보류된 원본만 Slack에서 정확한 ID로 다시 조회합니다. 이전 보류가 성공해도 체크포인트는 뒤로 이동하지 않습니다. Slack/Notion API·전송·상태 저장 오류는 즉시 중단해 재시도하며, 매핑이 없는 신청인은 기존처럼 `skipped_unmapped`로 처리합니다.

`state/checkpoint.json.sync-state.json`은 원본 채널/메시지 ID, 근태명, 사용자 ID, 원래 일정·시간대, 명시된 대체 일정·시간대, Notion 페이지 ID와 취소 처리 상태만 저장합니다. 사유·장소·원문 전체는 저장하지 않습니다. 취소는 동일한 원본 신청 정보를 정확히 확인한 하나의 행만 대상으로 합니다. 기존 일반 종류의 행은 필요한 취소 후보에 한해 Slack 링크로 원본 정보를 복구하며, 증거가 없거나 여러 후보가 일치하면 보류합니다. 새 취소를 판정할 때 더 이전 보류 메시지가 있으면, 현재 일치 후보가 하나이더라도 또 다른 신청이 숨어 있을 수 있으므로 취소를 보류합니다. 원문을 저장하지 않아 무관함을 증명할 수 없을 때는 삭제보다 지연을 택합니다. 이전 메시지가 해결되면 신청과 취소를 순서대로 재시도합니다. 이미 대상 페이지를 저장한 취소는 이 판단을 다시 하지 않고 저장한 대상만 재시도합니다.

취소 전에 대상 페이지 ID를 원자적으로 저장하므로 응답 유실이나 체크포인트 저장 실패 후에도 같은 페이지로만 재시도합니다. 완료한 취소 ID도 유지합니다. **체크포인트와 sidecar는 함께 보존·백업하고 sidecar 오류가 나면 삭제해 재시작하지 말고 원인을 확인합니다.** `dry-run`은 Notion·체크포인트·sidecar를 쓰지 않습니다. 실행 잠금 파일은 생성될 수 있습니다.

기존 `preview-titles`/`reconcile-titles` 명령은 수동 도구로 남아 있으며 일반 동기화에서는 실행하지 않습니다. 기존 데이터 변경이 필요할 때만 별도로 명시해 사용합니다.

## n8n 선택 구성

n8n에는 다음 두 노드만 있으면 됩니다.

1. Schedule Trigger: `0,10,20,30,40,50 * * * *`
2. HTTP Request: `POST http://wantedspace-sync:8787/run`

`runner_server.py`는 `/run`에서 `python3 scripts/sync.py run`을 실행하고 `/health`를 제공합니다. 8787 포트는 외부에 공개하지 않고 n8n 내부 네트워크에서만 사용합니다.

## 테스트

```bash
python -m unittest discover -s tests -p 'test_*.py'
```

## 보안

실제 `.env`, 체크포인트, Slack/Notion ID와 토큰은 공유 저장소에 넣지 않습니다. 이 저장소의 설정 파일은 예시용 placeholder만 포함합니다.
