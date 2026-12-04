# Notion 설정 가이드

이 가이드는 새 Notion 워크스페이스에 신청인 매핑 표와 근태 캘린더를 만들고, 이 저장소의 설정에 연결하는 절차입니다. 코드 설치와 Slack 설정은 [README](../README.md)를 함께 확인하세요. 아래 이름과 UUID는 모두 설명용 예시입니다.

## 1. 두 개의 원본 데이터베이스 만들기

일반 페이지 하나를 만들고, 그 아래에 **서로 독립된 새 데이터베이스 두 개**를 만듭니다. 예를 들어 부모 페이지는 `근태 동기화`, 데이터베이스는 `신청인 매핑`과 `근태 캘린더`로 정합니다. 기존 표의 연결된 보기만 추가하는 대신 각각 새 원본 데이터베이스를 만드세요. 처음에는 각 데이터베이스에 데이터 소스 하나만 두면 됩니다.

```mermaid
flowchart TD
    P["일반 부모 페이지: 근태 동기화"] --> M["Database: 신청인 매핑"]
    P --> A["Database: 근태 캘린더"]
    M --> MS["Data source: 매핑 속성과 행"]
    A --> AS["Data source: 근태 속성과 행"]
    A --> V["View: 표 또는 캘린더"]
    V -. "근태 데이터를 표시" .-> AS
```

Database는 데이터를 담는 상위 구성, data source는 실제 속성과 행을 가진 표, view는 데이터를 보여 주는 방식입니다. 셋은 **서로 다른 ID**를 가집니다. 이 프로그램의 `data_source_id`에는 실제 표의 ID를 넣습니다. 일반 부모 페이지 ID, Database ID, Calendar view ID를 대신 넣지 않습니다. [공식 데이터베이스 구조 설명](https://developers.notion.com/guides/data-apis/working-with-databases)

두 데이터베이스 사이에 Notion Relation이나 Rollup을 만들 필요는 없습니다. 프로그램이 매핑 행의 Person에서 사용자 ID를 읽어, 생성하는 근태 행의 Person 값으로 직접 씁니다. 사용자가 ID를 수동으로 복사하는 별도 열도 필요하지 않습니다.

## 2. 내부 연결과 접근 권한 설정하기

워크스페이스 소유자 권한으로 Notion Developer portal에서 내부 연결(Internal connection)을 만듭니다. 사용할 워크스페이스를 선택하고, 연결의 Configuration에서 토큰과 권한을 설정합니다. OAuth 앱을 따로 구현할 필요는 없습니다. [공식 내부 연결 생성 안내](https://developers.notion.com/guides/get-started/internal-connections)

이 프로그램에 필요한 권한은 다음과 같습니다.

| 권한 | 필요한 이유 |
|---|---|
| Read content | 매핑 행과 기존 근태 행 조회 |
| Insert content | 새 근태 페이지 생성 |
| Update content | 취소 대상 페이지를 휴지통으로 이동 |
| User information without email addresses | Person의 사용자 ID와 표시 이름 읽기 |

이메일 주소 접근은 필요하지 않습니다. 현재 코드는 매핑 행의 `people[0].name`으로 생성 제목을 만들며, 이름이 없으면 중단합니다. 별도 사용자 조회 API로 이름을 보충하지 않습니다. 사용자 정보 접근을 끄면 Person ID가 보여도 이름이 없어 실패할 수 있습니다. [공식 연결 권한 설명](https://developers.notion.com/reference/capabilities), [공식 User 응답 설명](https://developers.notion.com/reference/user)

**두 원본 데이터베이스 모두** 연결의 접근 대상에 포함해야 합니다. 각 원본 데이터베이스를 열어 `•••` → Connections에서 연결을 추가하거나, Developer portal의 Content access에서 선택합니다. 부모 페이지에 부여한 접근이 자식에 상속될 수도 있지만, 실제 두 원본 데이터베이스에 접근되는지 확인하세요. [공식 페이지 접근 설정](https://developers.notion.com/guides/get-started/internal-connections#granting-page-access)

다른 페이지에 만든 linked view만 공유해서는 원본 표에 접근할 수 있다고 볼 수 없습니다. 원본 데이터베이스를 공유해야 합니다. [공식 data source 조회 안내](https://developers.notion.com/reference/retrieve-a-data-source)

## 3. 신청인 매핑 표 구성하기

`신청인 매핑`의 기본 제목 열을 바꾸고 아래 세 속성을 준비합니다. 속성명은 [예제 설정](../config/config.example.yaml) 기준입니다.

| 설정 키 | 예제 속성명 | Notion 형식 | 입력 내용 |
|---|---|---|---|
| `mapping.properties.applicant` | `WantedSpace 신청인` | Title / 제목 | Slack 신청인. 예: `홍길동(Hong)` |
| `mapping.properties.person` | `동료` | Person / 사람 | 대응하는 Notion 사용자 정확히 1명 |
| `mapping.properties.active` | `활성` | Checkbox / 체크박스 | 사용할 매핑만 체크 |

예제 행은 `WantedSpace 신청인 = 홍길동(Hong)`, `동료 = Hong GilDong`, `활성 = 체크`입니다. 제목에는 Slack의 신청인 이름과 영문 별칭을 맞춰 입력하고, Person에는 해당 워크스페이스 사용자를 선택합니다. 프로그램이 그 사용자의 표시 이름 `Hong GilDong`을 생성 제목에 사용합니다.

같은 신청인의 활성 행이 여러 개이거나, 활성 행의 Person이 비어 있거나 여러 명이면 오류로 중단합니다. 비활성 행은 매핑에 사용하지 않습니다.

새 사용자는 **해당 메시지를 처리하기 전에** 매핑을 추가하세요. 매핑이 없으면 `skipped_unmapped`로 건너뛰고 체크포인트를 전진합니다. 나중에 매핑을 추가해도 이미 건너뛴 메시지가 자동 복구되지는 않습니다. 누락분을 처리하려고 기존 운영 체크포인트를 초기화하지 말고, 별도로 처리할 범위를 확인하세요.

## 4. 근태 캘린더의 속성 구성하기

`근태 캘린더`에는 다음 여섯 속성을 준비합니다. 기본 제목 열을 `휴무`로 바꾸면 됩니다.

| 설정 키 | 예제 속성명 | Notion 형식 | 저장 내용 |
|---|---|---|---|
| `destination.properties.title` | `휴무` | Title / 제목 | 사용자명 + 시간대 + 원본 근태명 |
| `destination.properties.date` | `일정` | Date / 날짜 | 날짜 범위 또는 offset을 포함한 시작·종료 시각 |
| `destination.properties.person` | `동료` | Person / 사람 | 매핑에서 읽은 사용자 1명 |
| `destination.properties.time_segment` | `시간대` | Select / 선택 | `종일`, `오전`, `오후` 또는 `10:00–15:00` 같은 정확한 시각 구간 |
| `destination.properties.leave_kind` | `휴무 종류` | Select / 선택 | 원본 근태명. 예: `출산휴가(배우자)` |
| `destination.properties.source_message_url` | `Slack 메시지 링크` | URL | 원본 Slack 메시지 링크 |

`시간대`는 기본 세 옵션을 준비합니다. 실제 시각이 명시된 기록은 `10:00–15:00`, `15:00–19:00`처럼 서로 다른 구간 이름을 사용하며, 새 Select 옵션은 페이지 쓰기 때 추가됩니다. `휴무 종류`는 Multi-select, Status, 텍스트가 아닌 **Select**로 만듭니다. 근태명 목록을 미리 모두 등록할 필요는 없으며, 새 이름은 실제 페이지 쓰기 때 옵션으로 추가됩니다. 옵션 추가에도 해당 쓰기 권한이 필요합니다. Notion Select 이름에는 쉼표를 사용할 수 없어, 그런 근태명은 임의로 바꾸지 않고 보류합니다. [공식 Select 값 쓰기](https://developers.notion.com/reference/page-property-values#select), [공식 Select 스키마 제약](https://developers.notion.com/reference/property-object#select)

예제와 다른 속성명을 사용해도 되지만 설정의 오른쪽 값을 실제 열 이름과 정확히 맞추세요. 예를 들어 `휴무` 대신 `이름`을 쓰면 `destination.properties.title`을 `이름`으로 바꿉니다. `title`, `date` 같은 왼쪽 설정 키는 그대로 둡니다. 속성명을 바꾸어도 **형식까지 바꾸면 안 됩니다.**

정상 URL 속성인 `Slack 메시지 링크` 값이 비어 있는 수동 행은 동기화 조회 대상에서 제외합니다. 프로그램은 그 행의 내용이나 보관 상태를 바꾸거나 삭제하지 않습니다. 원본 링크가 있는 동기화 행은 Person·날짜·제목·시간대 등의 필수 값이 유효해야 하며, 손상된 값이 있으면 계속 오류로 중단합니다. 설정한 링크 속성이 아예 없거나 URL 형식이 아니어도 오류입니다. 속성명 오타로 모든 기존 행을 수동 행으로 오인해 중복 생성하는 것을 막기 위한 구분입니다. 별도 Source Key, 신청인 ID, Relation, Rollup 열은 필수 구성에 없습니다.

### Slack 시각 필드와 Notion 저장 방식

다음은 Slack 메시지의 필드이며, 새로 만들 Notion 속성이 아닙니다.

| 원본 필드 | 의미 |
|---|---|
| `시작시간` | 원래 일정의 시작 시각 |
| `종료시간` | 원래 일정의 종료 시각 |
| `휴일대체 시작시간` | 대체 휴무 일정의 시작 시각 |
| `휴일대체 종료시간` | 대체 휴무 일정의 종료 시각 |

각 시작·종료는 `HH:MM` 또는 `HH:MM:SS` 형식의 쌍이어야 합니다. 등록할 일정의 단일 날짜와 결합해 `sync.timezone`(기본 `Asia/Seoul`)의 offset을 포함한 시각으로 기록합니다. 예를 들어 10시~15시는 기존 `일정` Date에 `2026-12-04T10:00:00+09:00`~`2026-12-04T15:00:00+09:00`, 기존 `시간대` Select에 `10:00–15:00`으로 저장하며 제목은 `Hong GilDong 10:00–15:00 휴일근로(시간)`이 됩니다. 기존 제목 검증 Formula는 이 구간 이름을 그대로 조합할 수 있습니다.

시간제 근태는 실제 등록 대상의 시각쌍이 있어야 합니다. 노동계열의 대체 휴무에는 원래 근무 시각이 아닌 **대체 시작·종료 시각**을 사용합니다. 한쪽 누락·잘못된 시각·종료가 시작보다 늦지 않은 범위·다일/자정 넘김 시각 범위는 보류하며, 종일로 추정하지 않습니다. 시각 없는 일반 날짜형 근태의 `종일`·`오전`·`오후`와 다일 날짜 범위는 기존대로 처리합니다. [공식 Date 값 형식](https://developers.notion.com/reference/page-property-values#date)

## 5. Data source ID를 찾아 설정에 연결하기

### Notion 화면에서 복사

각 원본 데이터베이스의 설정 메뉴에서 Manage data sources를 열고, 사용할 데이터 소스의 `•••` → Copy data source ID로 복사합니다. 매핑용과 근태용을 각각 확보합니다. 메뉴 이름은 Notion 화면 언어에 따라 다를 수 있습니다. [공식 ID 찾기 안내](https://developers.notion.com/reference/retrieve-a-data-source#finding-a-data-source-id)

### API로 확인

화면에서 찾기 어렵다면 원본 Database ID로 `GET /v1/databases/{database_id}`를 요청하고 응답의 `data_sources` 배열에서 원하는 표의 `id`를 선택합니다. 데이터베이스 링크의 경로에 있는 ID는 Database ID이고, `?v=` 뒤 값은 view ID이므로 둘을 혼동하지 마세요. [공식 Database 조회 API](https://developers.notion.com/reference/retrieve-database)

다음은 **가짜 UUID를 사용한 읽기 요청 예시**입니다. 실제 호출에서는 원본 Database ID로 바꾸고 `NOTION_API_KEY`를 안전하게 환경변수로 준비합니다. `config/.env`는 worker가 읽는 파일이며 curl이 자동으로 불러오지는 않습니다. 토큰 값을 명령 기록이나 출력에 붙이지 마세요.

```bash
curl --fail --silent --show-error \
  'https://api.notion.com/v1/databases/00000000-0000-0000-0000-000000000010' \
  --header "Authorization: Bearer ${NOTION_API_KEY:?set NOTION_API_KEY}" \
  --header 'Notion-Version: 2026-03-11'
```

응답에서 필요한 부분은 다음과 같습니다. 여기서 설정에 넣는 값은 바깥쪽 `id`가 아닌 `data_sources` 안의 `id`입니다.

```json
{
  "object": "database",
  "id": "00000000-0000-0000-0000-000000000010",
  "data_sources": [
    {
      "id": "00000000-0000-0000-0000-000000000001",
      "name": "신청인 매핑"
    }
  ]
}
```

Data source가 여러 개라면 이름을 확인해 해당 표를 선택합니다. 필요하면 `GET /v1/data_sources/{data_source_id}`로 속성명과 형식을 확인할 수 있습니다. 조회 가능 여부와 해당 ID의 존재뿐 아니라 **표의 속성 구성까지** 확인하는 단계입니다.

### 설정 파일 편집

처음 설치할 때 [설치 가이드](installation.md)에 따라 [예제 설정 전체](../config/config.example.yaml)를 저장소 밖 private `config/config.yaml`로 복사한 다음 Slack 항목과 함께 Notion 항목을 채웁니다. 다음은 그 파일의 **`notion` 부분만** 보여 준 것으로, 전체 설정 파일을 이 조각으로 대체하면 안 됩니다. 이미 운영 중이면 실제 설정을 보존하고 필요한 값만 검토해 수정하세요.

```json
{
  "notion": {
    "api": {
      "base_url": "https://api.notion.com/v1",
      "version": "2026-03-11",
      "token_env": "NOTION_API_KEY",
      "request_timeout_seconds": 30,
      "max_rate_limit_retries": 2
    },
    "mapping": {
      "data_source_id": "00000000-0000-0000-0000-000000000001",
      "properties": {
        "applicant": "WantedSpace 신청인",
        "person": "동료",
        "active": "활성"
      }
    },
    "destination": {
      "data_source_id": "00000000-0000-0000-0000-000000000002",
      "properties": {
        "title": "휴무",
        "date": "일정",
        "person": "동료",
        "time_segment": "시간대",
        "leave_kind": "휴무 종류",
        "source_message_url": "Slack 메시지 링크"
      }
    }
  }
}
```

설정의 API 버전은 현재 예제와 코드가 사용하는 `2026-03-11`을 유지합니다. 토큰은 JSON 설정에 넣지 않고 실제 config 옆 private `config/.env`의 다음 이름에 저장합니다. 아래 값은 placeholder이므로 실제 내부 연결 토큰으로 바꾸세요. Slack 토큰 항목도 기존 설치 안내대로 준비해야 합니다.

```dotenv
NOTION_API_KEY=<internal-connection-token>
```

`config/.env`와 실제 설정/상태 파일은 공개 저장소에 올리지 않습니다. 프로세스에 같은 이름의 환경변수가 있으면 `.env` 값보다 우선합니다.

## 6. 캘린더 보기 설정과 생성 결과 이해하기

근태 데이터베이스에 Calendar view를 만들고 표시할 날짜 속성을 `일정`으로 선택합니다. 필요하면 `동료` Person으로 사용자별 필터를 추가합니다. 보기의 제목이나 표시 속성은 팀 용도에 맞춰 정하면 됩니다. view ID는 동기화 설정에 넣지 않습니다. [공식 캘린더 보기 안내](https://www.notion.com/help/calendars)

Formula나 특정 캘린더 필터는 동기화의 필수 조건이 아닙니다. 예전 `캘린더 표시` Formula와 기존 view 필터를 사용 중이면 보존할 수 있지만, 그 이름이나 필터를 새 설치에 강제할 필요는 없습니다. 행이 생성됐는데 보이지 않으면 캘린더의 현재 월과 날짜 속성, Person 필터부터 확인하세요.

생성 예시는 다음과 같습니다.

| 원본 근태명·시간 | `휴무 종류` | 생성 제목과 일정 |
|---|---|---|
| `출산휴가(배우자)` · 오전 | `출산휴가(배우자)` | `Hong GilDong 오전 출산휴가(배우자)`, 메시지의 휴가 일정 |
| `연챠` · 종일 | `연챠` | `Hong GilDong 종일 연챠`, 오타를 자동 교정하지 않음 |
| `휴일근로`, 명시된 `휴일대체 일정`이 오후 | `휴일근로` | `Hong GilDong 오후 휴일근로`, 근무일 대신 대체 일정의 날짜 |

이 프로그램의 분류는 캘린더 표시 정책입니다. 기본적으로 근태명의 공백을 제거해 `재택근무`, `외근`, `휴일근로`, `휴일근무`, `연장근로`, `연장근무` 문구를 포함하면 제외합니다. 다만 휴일/연장 근로·근무 계열에 유효한 대체 일정이 있으면 그 일정의 휴무를 먼저 생성합니다. 나머지 근태명과 단독 `대체휴가`/`보상휴가`는 메시지 일정으로 생성합니다. 사유·장소에 제외 문구가 있어도 이 판단에는 쓰지 않습니다. 제외 목록은 `sync.excluded_attendance_name_phrases`로 조정합니다.

원문 근태명과 대체 일정 필드 유무를 먼저 판단해 명백한 제외 근태는 시간 표기 파싱 전에 건너뜁니다. 노동계열의 `(시간)`·`(2시간)` 표기는 원문 이름으로 보존하며 원래 근무 시각을 대체 휴무 시각으로 해석하지 않습니다. 시간제 대체 휴무는 검증된 `휴일대체 일정`과 대체 시각쌍을 사용하며, 대체 시각이 빠지면 보류합니다. 일반 날짜형 대체 휴무의 종일/오전/오후는 유지합니다.

새 정책은 앞으로 처리할 메시지에 적용됩니다. 기존 Notion 행·Select 값·제목을 일괄 변경하거나 과거 기록을 마이그레이션하지 않습니다.

## 7. 첫 실행과 기존 운영의 경계

새 설치에서 비어 있는 체크포인트(`last_processed_message_id = null`)로 시작하면 기본적으로 **실행 시점 기준 180일 전부터** 처리합니다. 따라서 새로 만든 표에도 과거 근태가 생성될 수 있습니다. 처음 실행하기 전에 `sync.first_run_days`를 필요한 양의 정수로 조정하고 dry-run 결과를 검토하세요. 기존 운영에 설정 예제를 다시 복사하거나 체크포인트를 초기화해서 시작 범위를 바꾸면 안 됩니다.

[설치 가이드](installation.md)의 서비스 계정과 절대 경로로 순서대로 확인합니다. 아래 명령은 안내이며, 이 가이드를 읽는 것만으로 실행되는 작업은 없습니다.

```bash
"$ATTENDANCE_PYTHON_EXECUTABLE" -B "$ATTENDANCE_CODE_ROOT/scripts/sync.py" status \
  --config "$ATTENDANCE_PRIVATE_ROOT/config/config.yaml" \
  --checkpoint "$ATTENDANCE_PRIVATE_ROOT/state/checkpoint.json"
"$ATTENDANCE_PYTHON_EXECUTABLE" -B "$ATTENDANCE_CODE_ROOT/scripts/sync.py" dry-run \
  --config "$ATTENDANCE_PRIVATE_ROOT/config/config.yaml" \
  --checkpoint "$ATTENDANCE_PRIVATE_ROOT/state/checkpoint.json"
```

- `status`는 **로컬 설정과 체크포인트의 형식만** 확인해 보여 줍니다. 실제 토큰 값, Notion 접근 권한, 원격 속성 형식, Select 옵션 추가 가능 여부를 검사하지 않습니다.
- `dry-run`은 실제 Slack/Notion 읽기를 사용하므로 접근과 조회한 행의 형태를 확인하는 데 도움이 됩니다. 처리할 휴무 메시지가 없으면 Notion을 조회하지 않을 수 있고, 빈 표의 속성 형식까지 모두 검사하는 별도 schema 검증기는 아닙니다. 페이지 생성·Select 옵션 추가·취소 쓰기 권한의 성공도 보장하지 않습니다.
- `dry-run`은 Notion, 체크포인트, sidecar를 쓰지 않습니다. 실행 잠금 파일은 생길 수 있습니다.

dry-run의 예상 생성/취소/건너뛰기/보류 수를 확인한 뒤 실제 실행 범위를 결정하세요. 첫 실제 실행에서는 이미 예정된 정상 신청 한 건의 결과를 확인하고, Person·날짜·시간대·원문 종류·제목·Slack 링크가 맞는지 검토합니다. 프로그램이 자동으로 테스트 페이지를 만들거나 지우지는 않습니다. 첫 실행은 해당 체크포인트 범위 전체를 처리하므로 `run`을 한 건만 생성하는 명령으로 생각하면 안 됩니다.

취소는 시각쌍을 포함한 정확한 원본 신청 정보로 대상 하나를 확인하고, 휴지통으로 옮기기 전에 해당 페이지 ID를 저장합니다. 시각 필드가 없던 옛 캐시는 원문에도 시각이 없었다는 증거가 아니므로 취소 전에 원문을 다시 확인합니다. 시각이 빠진 취소나 시각형 원문과 옛 날짜형 행의 불일치는 날짜만 맞춰 삭제하지 않고 보류합니다. 모호함·원문 확인 불가·이전 보류가 있으면 잘못된 삭제 대신 보류합니다. 사유·장소·전체 Slack 본문은 Notion이나 로컬 상태에 저장하지 않습니다.

운영 상태는 private 경로의 다음 두 파일을 **함께 보존·백업**하세요. 코드 저장소의 초기 예제 상태로 덮어쓰지 않습니다.

- `state/checkpoint.json`: 어디까지 처리했는지 나타내는 경계
- `state/checkpoint.json.sync-state.json`: 최소 신청 정보, 취소 대상/완료 기록, 보류 ID. 첫 실제 실행에서 생성될 수 있음

sidecar가 있으면 백업·이동·복구할 때 빠뜨리지 마세요. 체크포인트만 되돌리거나 sidecar를 삭제하면 취소 재시도의 안전성이 깨질 수 있습니다. 오류가 나면 상태를 보존한 채 원인을 확인하고, sidecar를 모르는 이전 코드로 무작정 되돌리지 않습니다.

## 8. 문제 해결

| 증상 | 먼저 확인할 내용 |
|---|---|
| `data_source_id must be a UUID` | 전체 링크 대신 하이픈을 포함한 data source UUID를 넣었는지 확인 |
| 404 / `object_not_found` | Database/view/page ID를 넣었는지, 올바른 원본 표인지, 두 원본 DB가 해당 연결에 공유됐는지 확인. 접근 불가도 404일 수 있음 |
| 401 / `unauthorized` | `.env`의 `NOTION_API_KEY`, 프로세스 환경변수 우선순위, 토큰과 워크스페이스 일치 확인 |
| 403 / `restricted_resource`, 생성·취소만 실패 | 연결의 Read/Insert/Update content 권한과 원본 DB 접근 확인. dry-run 성공만으로 쓰기 권한이 검증되지는 않음 |
| Person 이름 오류 | 사용자 정보 읽기 권한과 매핑 Person 선택 확인. 이메일 권한은 필요 없음 |
| `skipped_unmapped` | 신청인 제목·영문 별칭, 활성 체크, 사용자 1명 선택 확인. 이미 건너뛴 메시지를 위해 체크포인트를 초기화하지 않음 |
| 매핑 중복/여러 사람 오류 | 신청인당 활성 행 하나, 그 행의 Person 한 명으로 정리 |
| 속성·date·time segment 오류 | 설정 오른쪽 열 이름과 Notion 형식, 원본 링크가 있는 동기화 행의 필수 값 확인. 링크 속성 누락/형식 오류는 중단하지만 링크 값만 비어 있는 수동 행은 제외 |
| `deferred` 증가 | sidecar의 짧은 오류와 원본 메시지를 대조. 날짜/시간대 충돌, 지원하지 않는 시간 표기, 모호한 취소 후보 또는 이전 보류를 해결하고 다음 실행에서 재시도 |
| 쉼표가 있는 근태명 보류 | Notion Select 제약. 동기화가 임의로 이름을 바꾸지 않으므로 원본 이름을 조정할지 별도로 결정 |
| 생성됐지만 캘린더에 안 보임 | `일정` 날짜, 표시 월, `동료`와 기존 Formula/view 필터 확인 |

Notion의 [공식 오류 코드](https://developers.notion.com/reference/status-codes)와 [data source 조회/공유 안내](https://developers.notion.com/reference/retrieve-a-data-source)도 참고하세요. 문제를 공유할 때는 토큰이나 전체 Slack 원문 대신 오류 타입·필요한 메시지 ID·집계만 남깁니다.
