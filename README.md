# WantedSpace → Notion 근태 동기화

Slack의 WantedSpace 근태 메시지를 읽어 Notion 근태 데이터베이스에 동기화하는 의존성 없는 Python 스크립트입니다. LLM 없이 동작하며, 스케줄러는 cron·launchd·n8n 중 하나를 선택할 수 있습니다.

처음 설치한다면 [Notion 설정 가이드](docs/notion-setup.md)에서 두 데이터베이스 생성, 연결 권한, 속성 형식과 data source ID 설정을 먼저 확인하세요.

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

서로 독립된 원본 데이터베이스 두 개가 필요합니다. [Notion 설정 가이드](docs/notion-setup.md)에 생성 순서와 예제 설정을 정리했습니다.

| 데이터베이스 | 역할 | 필수 속성 |
|---|---|---|
| 신청인 매핑 | Slack 신청인을 Notion 사용자 1명에 연결 | Title, Person, Checkbox 3개 |
| 근태 캘린더 | 근태 행과 캘린더 표시 | Title, Date, Person, Select 2개, URL 총 6개 |

두 원본 데이터베이스에 내부 연결의 접근을 허용하고, 각각의 **data source ID**를 설정합니다. Relation/Rollup은 필요하지 않습니다. 신청인당 활성 매핑은 하나, Person은 정확히 한 명이어야 합니다. 매핑이 없으면 `skipped_unmapped`로 처리하므로 새 사용자는 메시지를 처리하기 전에 매핑을 추가하세요.

`휴무 종류` Select에는 원본 근태명을 저장하며 새 이름은 페이지 생성 시 옵션으로 추가됩니다. 쉼표가 있는 이름은 Notion Select 제약으로 보류합니다. 기존 행의 일괄 마이그레이션은 하지 않으며, 신규 취소 알림은 정상 처리합니다. 기존 `캘린더 표시` Formula와 View 필터는 보존할 수 있고 동기화의 필수 조건은 아닙니다.

### 설정 파일

`config/config.example.yaml`의 다음 값을 실제 값으로 바꿉니다.

- Slack workspace·근태 채널·WantedSpace 봇 ID
- 신청인 매핑 data source ID
- 근태 대상 data source ID
- Notion 속성명
- 제외할 근태명이 다르면 `sync.excluded_attendance_name_phrases`

근태명은 비어 있지 않으면 그대로 사용합니다. 오타·괄호·`[공가]`·내부 공백을 보존하고, 마지막 신청/취소 표시와 오전/오후 표시만 분리합니다. 등록 대상 근태는 신청인·일정이 필수이며 날짜·필수 필드 중복·명시된 시간대 충돌을 검증합니다. 실제 시각쌍이 없는 시간제 휴가(예: `(1시간)`, `(시간)`)는 종일로 추정하지 않고 보류합니다. 노동 근태명의 시간 표기는 원문으로 보존하고, 유효한 대체 일정과 시각쌍이 있으면 그 날짜와 시각으로 휴무를 기록합니다. 사유·장소·결재 정보와 선택적인 사용/발생 일수는 동기화 판단에 사용하지 않습니다.

기본 제외 문구는 `재택근무`, `외근`, `휴일근로`, `휴일근무`, `연장근로`, `연장근무`입니다. 근태명의 공백만 제거해 문구를 비교하며 사유·장소는 비교하지 않습니다. 휴일/연장 근로·근무 계열에 명시적인 `휴일대체 일정`이 있으면 그 일정의 휴무를 먼저 생성합니다. 그 외 제외 문구가 포함된 근태는 건너뛰고, 나머지 근태(단독 `대체휴가`·`보상휴가` 포함)는 메시지 일정에 생성합니다.

Slack의 `시작시간`·`종료시간`, `휴일대체 시작시간`·`휴일대체 종료시간`은 각각 완결된 시각쌍으로 읽습니다. 단일 날짜의 유효한 `HH:MM[:SS]` 범위는 `sync.timezone`(기본 `Asia/Seoul`)의 offset을 포함한 Date 시작·종료 시각으로 저장하고, `시간대` Select와 제목에 `10:00–15:00` 같은 정확한 구간을 씁니다. 새 Notion 속성은 필요하지 않습니다. 시각 없는 일반 날짜형 근태의 `종일`·`오전`·`오후`는 유지하며, 한쪽 시각 누락·잘못된 값·0/음수 길이·다일/자정 넘김 시각 범위는 보류합니다. 시간제 노동 근태의 대체 시각이 없으면 원래 근무 시각을 대입하거나 종일로 바꾸지 않습니다.

생성하는 모든 행의 `휴무 종류`는 원본 근태명이며 제목은 `Notion 사용자명 실제 시간대 원본 근태명`입니다. 예를 들어 `휴일근로`의 대체 일정이 오후이면 `Hong GilDong 오후 휴일근로`로 생성합니다. 이전 `parser` 목록·별칭과 `sync` 포함 목록·종류 매핑·고정 제목 설정은 호환을 위해 읽을 수 있지만 새 동기화 정책에서는 무시합니다.

## 실행

```bash
python scripts/sync.py status
python scripts/sync.py dry-run
python scripts/sync.py run
```

체크포인트 이후 메시지만 오래된 순서대로 처리합니다. 새 정책 적용을 위해 체크포인트를 초기화하거나 이전 전체 메시지를 다시 처리하지 않습니다. 이전 실행에서 중단된 메시지는 그대로 새 파서로 재시도합니다.

파싱 오류·지원하지 않는 Select 이름·취소 대상의 모호함은 메시지 ID와 짧은 오류만 sidecar에 보류하고 다음 메시지를 계속 처리합니다. 다음 실행에서 보류된 원본만 Slack에서 정확한 ID로 다시 조회합니다. 이전 보류가 성공해도 체크포인트는 뒤로 이동하지 않습니다. Slack/Notion API·전송·상태 저장 오류는 즉시 중단해 재시도하며, 매핑이 없는 신청인은 기존처럼 `skipped_unmapped`로 처리합니다.

`state/checkpoint.json.sync-state.json`은 원본 채널/메시지 ID, 근태명, 사용자 ID, 원래 일정·시간대와 명시된 시각쌍, 대체 일정·시간대와 시각쌍, Notion 페이지 ID와 취소 처리 상태만 저장합니다. 사유·장소·원문 전체는 저장하지 않습니다. 취소는 동일한 원본 신청 정보를 정확히 확인한 하나의 행만 대상으로 합니다. 기존 일반 종류의 행은 필요한 취소 후보에 한해 Slack 링크로 원본 정보를 복구하며, 증거가 없거나 여러 후보가 일치하면 보류합니다. 새 취소를 판정할 때 더 이전 보류 메시지가 있으면, 현재 일치 후보가 하나이더라도 또 다른 신청이 숨어 있을 수 있으므로 취소를 보류합니다. 원문을 저장하지 않아 무관함을 증명할 수 없을 때는 삭제보다 지연을 택합니다. 이전 메시지가 해결되면 신청과 취소를 순서대로 재시도합니다. 시각 정보가 없는 옛 신청 캐시는 원문에도 시각이 없었다는 증거로 보지 않아 취소 전에 원본을 다시 확인합니다. 시각이 빠진 취소나 옛 날짜형 행과 시각형 원문의 불일치는 삭제하지 않고 보류합니다. 이미 대상 페이지를 저장한 취소는 이 판단을 다시 하지 않고 저장한 대상만 재시도합니다.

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
