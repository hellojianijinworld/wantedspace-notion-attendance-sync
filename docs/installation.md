# Python CLI 설치와 macOS 실행 준비

기본 실행 환경은 **Python 3.11 이상과 표준 라이브러리**입니다. Docker와 n8n은 필수가 아닙니다. 이 문서는 설치 준비만 다루며, 마지막 [cutover](migration.md)를 마치기 전에는 `run`, `launchctl enable`, `bootstrap`, `kickstart`를 실행하지 않습니다.

## 계정·릴리스·경로 정하기

호스트 관리자가 승인된 초기 설정 때 동기화 전용 **비관리자 표준 계정**을 준비합니다. 계정 생성·SSH 접근·관리자 권한 부여를 자동화하지 않습니다. 서비스 계정은 코드 읽기와 전용 데이터 디렉터리 접근만 필요하며 sudo 권한이 필요하지 않습니다. UserName을 쓰는 LaunchDaemon은 로그인 세션에 의존하지 않는 system domain 작업입니다.

아래는 운영값이 아닌 경로 예시입니다. 절대 경로를 정하고 필요한 변수만 실제 값으로 바꿉니다. 기존 설치에는 초기 파일 복사 단계를 다시 적용하지 않습니다.

```bash
umask 077
export ATTENDANCE_SERVICE_USER='SERVICE_ACCOUNT_SHORT_NAME'
export ATTENDANCE_REPO_URL='https://github.com/OWNER/REPOSITORY.git'
export ATTENDANCE_RELEASE_SHA='REVIEWED_FULL_40_CHARACTER_COMMIT_SHA'
export ATTENDANCE_CODE_ROOT="/usr/local/share/wantedspace-attendance-sync/releases/$ATTENDANCE_RELEASE_SHA"
export ATTENDANCE_PRIVATE_ROOT='/Library/Application Support/WantedSpaceAttendanceSync'
export ATTENDANCE_PYTHON_3_11='/ABSOLUTE/PATH/TO/python3.11'
export ATTENDANCE_PYTHON_EXECUTABLE="$ATTENDANCE_PRIVATE_ROOT/venv/bin/python3"
id "$ATTENDANCE_SERVICE_USER"
```

코드 디렉터리는 설치 담당자 소유로 서비스 계정이 읽을 수 있게 하고, 비밀·상태·로그는 저장소 밖의 private 디렉터리에 둡니다. Desktop/Documents/iCloud 등 로그인·개인정보 접근에 의존하는 경로는 피합니다. 아래 관리자 명령은 승인된 초기 설정에서 사람이 실행하는 예시이며 스케줄러가 실행하는 명령이 아닙니다.

```bash
(
set -eu
id "$ATTENDANCE_SERVICE_USER" >/dev/null
sudo install -d -o "$(id -un)" -g wheel -m 755 "$ATTENDANCE_CODE_ROOT"
git clone --no-checkout "$ATTENDANCE_REPO_URL" "$ATTENDANCE_CODE_ROOT"
git -C "$ATTENDANCE_CODE_ROOT" checkout --detach "$ATTENDANCE_RELEASE_SHA"
test "$(git -C "$ATTENDANCE_CODE_ROOT" rev-parse HEAD)" = "$ATTENDANCE_RELEASE_SHA"
chmod -R a+rX "$ATTENDANCE_CODE_ROOT"

ATTENDANCE_SERVICE_GROUP=$(id -gn "$ATTENDANCE_SERVICE_USER")
sudo install -d -o "$ATTENDANCE_SERVICE_USER" -g "$ATTENDANCE_SERVICE_GROUP" -m 700 \
  "$ATTENDANCE_PRIVATE_ROOT" "$ATTENDANCE_PRIVATE_ROOT/config" \
  "$ATTENDANCE_PRIVATE_ROOT/state" "$ATTENDANCE_PRIVATE_ROOT/logs" \
  "$ATTENDANCE_PRIVATE_ROOT/backups"
sudo -u "$ATTENDANCE_SERVICE_USER" "$ATTENDANCE_PYTHON_3_11" -m venv "$ATTENDANCE_PRIVATE_ROOT/venv"
sudo -u "$ATTENDANCE_SERVICE_USER" "$ATTENDANCE_PYTHON_EXECUTABLE" -B -c \
  'import sys; assert sys.version_info >= (3, 11), sys.version; print(sys.version.split()[0])'
)
```

실제 배포는 브랜치 이름이 아닌 **검증된 전체 commit SHA**에 고정합니다. clone URL에 토큰을 넣지 않고 설치 담당자의 승인된 Git 인증을 사용합니다. 서비스 계정에 Git 자격증명을 복사하지 않습니다. 기능 수정 기준은 `30c4504`이며, 배포할 문서·템플릿까지 포함한 최종 SHA는 릴리스 검증 후 `git rev-parse HEAD`로 기록합니다. 문서에 자신의 commit SHA를 미리 써 두지 않습니다.

## 새 설치의 private 파일 준비

**기존 운영은 이 단계를 건너뛰고 최신 운영 설정·상태를 이관합니다.** 빈 체크포인트는 기본 180일의 과거 메시지를 처리하므로 기존 경계를 덮어쓰면 안 됩니다.

```bash
(
set -eu
sudo -u "$ATTENDANCE_SERVICE_USER" install -m 600 \
  "$ATTENDANCE_CODE_ROOT/config/config.example.yaml" "$ATTENDANCE_PRIVATE_ROOT/config/config.yaml"
sudo -u "$ATTENDANCE_SERVICE_USER" install -m 600 \
  "$ATTENDANCE_CODE_ROOT/config/.env.example" "$ATTENDANCE_PRIVATE_ROOT/config/.env"
sudo -u "$ATTENDANCE_SERVICE_USER" install -m 600 \
  "$ATTENDANCE_CODE_ROOT/state/checkpoint.example.json" "$ATTENDANCE_PRIVATE_ROOT/state/checkpoint.json"
)
```

관리자가 허용한 편집 방법으로 private `config/config.yaml`에 실제 Slack 채널/봇과 Notion data source ID를 넣고, 같은 디렉터리의 `.env`에 `SLACK_BOT_TOKEN`, `NOTION_API_KEY` 값을 입력합니다. 이 자격증명은 명시적으로 승인된 동일 근태 수집기용 회사 연동이어야 합니다. 다른 릴리스 보드의 토큰이나 별도 서비스 credential을 재사용하지 않습니다. 해당 회사 연동 권한이 없거나 출처가 확인되지 않으면 준비 상태를 유지하고 API 호출과 활성화를 진행하지 않습니다. 토큰은 출력·셸 명령 기록·plist·Git에 넣지 않습니다. 파일 소유자는 서비스 계정, 모드는 0600으로 유지합니다. [Notion 구성](notion-setup.md)을 먼저 완료하세요.

확장자는 `.yaml`이지만 현재 로더는 **JSON 문법**을 사용합니다. 예제 전체를 유지해 편집하고 YAML 전용 주석·들여쓰기 문법으로 바꾸지 않습니다. API 키는 config 본문에 넣지 않습니다. CLI는 config 옆 `.env`를 읽으며 같은 이름의 프로세스 환경변수가 있으면 그 값이 우선합니다.

## 네트워크 없는 확인과 읽기 미리보기

```bash
(
set -eu
cd "$ATTENDANCE_CODE_ROOT"
sudo -u "$ATTENDANCE_SERVICE_USER" "$ATTENDANCE_PYTHON_EXECUTABLE" -B -m unittest discover -s tests -p 'test_*.py'
sudo -u "$ATTENDANCE_SERVICE_USER" "$ATTENDANCE_PYTHON_EXECUTABLE" -B "$ATTENDANCE_CODE_ROOT/scripts/sync.py" status \
  --config "$ATTENDANCE_PRIVATE_ROOT/config/config.yaml" \
  --checkpoint "$ATTENDANCE_PRIVATE_ROOT/state/checkpoint.json"
)
```

테스트는 합성 데이터만 사용합니다. `status`는 로컬 config/checkpoint 형식을 검증하며 토큰이나 원격 API를 읽지 않습니다. `dry-run`은 실제 Slack/Notion 읽기가 필요하지만 Notion·체크포인트·sidecar는 쓰지 않습니다. lock 파일은 생길 수 있습니다.

```bash
(
set -eu
sudo -u "$ATTENDANCE_SERVICE_USER" "$ATTENDANCE_PYTHON_EXECUTABLE" -B "$ATTENDANCE_CODE_ROOT/scripts/sync.py" dry-run \
  --config "$ATTENDANCE_PRIVATE_ROOT/config/config.yaml" \
  --checkpoint "$ATTENDANCE_PRIVATE_ROOT/state/checkpoint.json"
)
```

`dry-run` 전후 checkpoint와 sidecar의 존재·해시를 확인하고 예상 생성·취소·보류 수를 검토합니다. 빈 표의 전체 schema나 신규 Select 옵션 추가 권한까지 보장하는 검사는 아닙니다.

## LaunchDaemon 파일만 준비하기

[템플릿](../ops/launchd/org.example.wantedspace-attendance-sync.plist.example)의 절대 경로 placeholder를 아래처럼 채웁니다. 비밀은 포함하지 않습니다. 이 단계는 private staging 파일 생성과 문법 검사뿐이며 system domain에 설치하거나 작업을 시작하지 않습니다.

```bash
(
set -eu
sudo -u "$ATTENDANCE_SERVICE_USER" /usr/bin/env \
  ATTENDANCE_CODE_ROOT="$ATTENDANCE_CODE_ROOT" \
  ATTENDANCE_PRIVATE_ROOT="$ATTENDANCE_PRIVATE_ROOT" \
  ATTENDANCE_SERVICE_USER="$ATTENDANCE_SERVICE_USER" \
  ATTENDANCE_PYTHON_EXECUTABLE="$ATTENDANCE_PYTHON_EXECUTABLE" \
  "$ATTENDANCE_PYTHON_EXECUTABLE" -B - <<'PY'
import os
import plistlib
from pathlib import Path

code = Path(os.environ['ATTENDANCE_CODE_ROOT'])
private = Path(os.environ['ATTENDANCE_PRIVATE_ROOT'])
values = {
    '__SERVICE_USER__': os.environ['ATTENDANCE_SERVICE_USER'],
    '__PYTHON_EXECUTABLE__': os.environ['ATTENDANCE_PYTHON_EXECUTABLE'],
    '__CODE_ROOT__': str(code),
    '__PRIVATE_ROOT__': str(private),
}
job = plistlib.loads((code / 'ops/launchd/org.example.wantedspace-attendance-sync.plist.example').read_bytes())
def render(value):
    if isinstance(value, str):
        for key, replacement in values.items():
            value = value.replace(key, replacement)
        if '__' in value:
            raise ValueError('unfilled placeholder')
        return value
    if isinstance(value, list):
        return [render(item) for item in value]
    if isinstance(value, dict):
        return {key: render(item) for key, item in value.items()}
    return value
output = private / 'config/org.example.wantedspace-attendance-sync.plist'
with output.open('wb') as handle:
    plistlib.dump(render(job), handle)
output.chmod(0o600)
PY
sudo -u "$ATTENDANCE_SERVICE_USER" /usr/bin/plutil -lint "$ATTENDANCE_PRIVATE_ROOT/config/org.example.wantedspace-attendance-sync.plist"
)
```

위 예시는 초기 설정 담당자가 서비스 계정으로 실행하며 `env`로 전달하는 값도 경로·계정명뿐입니다. 서비스 계정 세션에서 직접 준비하는 경우에는 같은 메타데이터 변수를 설정하고 해당 계정으로 실행합니다. 파일은 0600으로 유지합니다. 렌더된 venv Python도 서비스 계정으로 실행 가능해야 합니다.

템플릿은 `Disabled=true`, `RunAtLoad=false`, `KeepAlive=false`, `StartInterval=600`, `Umask=63`(077), `-B`와 `PYTHONDONTWRITEBYTECODE=1`을 사용합니다. launchd는 셸의 `~`, `$변수`, 가상환경 활성화를 대신 해 주지 않으므로 렌더된 경로는 모두 절대 경로여야 합니다. **활성화는 [단일 writer cutover](migration.md#cutover-게이트와-활성화)를 통과한 뒤에만** 진행합니다.

macOS 의미는 호스트의 `man launchd.plist`, `man launchctl`을 기준으로 확인했습니다. 다른 대상 macOS에서는 plist lint와 실제 계정/부팅/예약 실행을 별도로 검증합니다.
