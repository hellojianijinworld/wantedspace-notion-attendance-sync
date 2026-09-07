# WantedSpace → Notion 근태 동기화

Slack의 WantedSpace 근태 메시지를 읽어 Notion 근태 데이터베이스에 동기화하는 의존성 없는 Python 스크립트입니다. LLM 없이 동작하며, 스케줄러는 cron·launchd·n8n 중 하나를 선택할 수 있습니다.

## 동작 흐름

```text
Slack conversations.history
  → scripts/parse_message.py
  → scripts/sync.py
  → Notion data source
  → state/checkpoint.json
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
| `휴무 종류` | Select | `휴무`, `대휴`, **`경조사`** |
| `Slack 메시지 링크` | URL | 원본 메시지 링크 |
| `캘린더 표시` | Formula | 제목과 구조화 속성 일치 여부 |

`휴무 종류` Select에 `경조사` 옵션을 반드시 추가합니다. 이 저장소의 기본 설정은 경조사 메시지를 `경조사` 옵션으로 저장합니다.

Formula 예시:

```text
prop("휴무") == format(prop("동료")) + " " + prop("시간대") + " " + prop("휴무 종류")
```

캘린더 View는 `캘린더 표시`가 `checked`인 항목만 보이도록 필터링합니다.

### 3. 설정 파일

`config/config.example.yaml`의 다음 값을 실제 값으로 바꿉니다.

- Slack workspace·근태 채널·WantedSpace 봇 ID
- 신청인 매핑 data source ID
- 근태 대상 data source ID
- 캘린더 view ID
- Notion 속성명
- `parser.attendance_types`와 `sync.included_leave_types`
- 경조사 제목이 추가되면 `parser.heading_aliases`
- Notion 선택값이 유형별로 다르면 `sync.leave_kind_by_attendance_type`

## 실행

```bash
python scripts/sync.py status
python scripts/sync.py dry-run
python scripts/sync.py run
```

체크포인트 이후 메시지만 오래된 순서대로 처리합니다. 파싱·매핑·API 오류가 나면 해당 메시지에서 멈추며, 실패한 메시지는 체크포인트에 기록하지 않아 다음 실행에서 재시도합니다.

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
