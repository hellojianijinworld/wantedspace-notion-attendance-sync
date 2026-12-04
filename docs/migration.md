# Mac 간 이관과 단일 writer cutover

새 Mac은 [설치 가이드](installation.md)에 따라 **비활성 상태로 준비**합니다. 이 문서에는 실제 호스트 주소·계정·토큰·운영 checkpoint를 적지 않습니다. 실제 source/target, 담당자, 승인된 SHA와 작업 시각은 저장소 밖 private 인수인계 기록에서 관리합니다.

## 이관 전 준비

| 역할 | 책임 |
|---|---|
| 기존 운영 담당자 | 모든 trigger/worker 위치 확인, 안전 정지, 마지막 상태 쌍과 검증값 제공 |
| 새 호스트 관리자 | 비관리자 서비스 계정, 공개 코드 읽기, private 소유/권한과 Python 3.11+ 준비 |
| cutover 담당자 | 단일 writer 확인, 상태 이관/검증, 최종 활성화와 다음 예약 성공 확인 |

새 호스트에 같은 이름의 새 빈 checkpoint를 만들어 두고 시작하지 않습니다. 실제 설정과 상태가 코드와 함께 묶여 있던 옛 설치도 분리해 옮깁니다. Git 접근이 필요한 코드 준비는 설치 담당자의 승인된 접근으로 처리하고 서비스 계정에 Git 인증이나 추가 SSH 권한을 자동 부여하지 않습니다.

## 구 writer 정지 전 읽기 사전 검증

1. 실제 구 수집기의 코드/config/checkpoint/sidecar 경로와 n8n 등 trigger를 확인합니다. 옛 로컬 사본을 운영 상태로 오인하지 않습니다. 이관할 `.env`가 명시적으로 승인된 **동일 근태 수집기용 회사 연동**인지 확인하고, 다른 릴리스 보드 토큰이나 별도 서비스 credential을 재사용하지 않습니다. 회사 연동 권한이 없으면 준비 상태를 유지합니다.
2. 구 trigger는 아직 변경하지 않고, 실행이 없는 시점의 사전 상태 쌍을 비공개 snapshot으로 확보합니다. 복사 전후 원본 두 파일의 존재·해시가 안정적으로 같았는지 확인하고 바뀌었으면 snapshot을 다시 얻습니다. 이 snapshot은 사전 읽기 검증용이며 최종 cutover 상태가 아닙니다.
3. 새 호스트의 private config/.env와 `preflight/state` 같은 별도 snapshot 경로를 서비스 UID 소유 0700/0600으로 준비합니다. 새 코드/Python 테스트, 로컬 `status`, 실제 API 읽기 `dry-run`을 해당 snapshot의 `--checkpoint` 경로로 수행하고 전후 config/상태 존재·해시 불변과 예상 집계를 확인합니다. dry-run은 쓰기 권한을 검증하는 시험 페이지를 만들지 않습니다.
4. 새 plist의 절대 경로·UserName·권한을 렌더/lint로 검증하고 아직 활성화하지 않습니다. 준비된 schedule의 읽기 검증까지 성공한 뒤에만 구 trigger를 잠시 멈출 단계로 넘어갑니다.

## 최종 상태 인수

1. **사전 검증 성공 후** 구 수집기에 해당하는 trigger만 pause합니다. n8n이라면 해당 근태 workflow의 예약 trigger만 중단하고 진행 중 Python 실행의 완료를 확인합니다. 기존 n8n·DB·HTTP 서버·다른 서비스를 전체 정지하지 않습니다. 구 HTTP `/run`이나 CLI를 수동으로 다시 호출하지 않습니다. launchd job은 실행 종료 확인 후 disable/bootout하는 [운영 절차](operations.md)를 따릅니다.
2. 실제 writer가 없는 상태에서 최종 config/.env와 **checkpoint + sidecar(있으면)**를 같은 시점에 다시 백업합니다. sidecar가 없었다면 그 부재도 기록합니다. 사전 snapshot 대신 이 최신 상태를 사용합니다.
3. 승인된 비공개 전송 수단으로 새 private 경로에 최종 상태를 옮깁니다. 토큰·설정·상태를 Git/공개 artifact/메시지 본문에 넣지 않습니다.
4. 새 서비스 UID 소유 0700/0600과 최종 config/checkpoint/sidecar의 존재·해시 일치를 확인하고 `status`/`dry-run`을 다시 수행합니다. 생성/취소 예상 수가 다르면 새 writer를 켜지 않고 원인을 확인합니다.

새 Mac에 같은 이름의 빈 checkpoint를 만들어 두고 시작하지 않습니다. 과거 snapshot과 병합하거나 현재 시각으로 checkpoint를 옮기지 않습니다. 기존 Notion 행/Select/Formula/View의 일괄 변경은 이관에 포함하지 않습니다.

## Cutover 게이트와 활성화

다음이 모두 확인된 뒤에만 아래 system 설치·활성화 명령을 사용합니다.

- 새 호스트의 config/API 읽기/status/dry-run·schedule 사전 검증이 먼저 성공함
- 기존 수집기 trigger만 정지했고 진행 중 Python 실행이 완료됨
- 새 호스트가 검토한 전체 SHA의 코드와 Python 3.11+ 사용
- 최신 상태 쌍과 실제 config/.env의 소유·권한·해시 확인
- 테스트/status/dry-run과 예상 집계 검토 완료
- 실패 시 최신 상태를 보존할 담당자와 복구 절차 확인

이 단계의 `sudo`는 호스트 관리자가 승인된 설치/cutover 때 실행합니다. 템플릿을 private 경로에서 lint한 것과 system domain에 등록하는 것은 다릅니다. 서비스 계정에 관리자 권한을 주지 않습니다.

```bash
(
set -eu
sudo install -o root -g wheel -m 644 \
  "$ATTENDANCE_PRIVATE_ROOT/config/org.example.wantedspace-attendance-sync.plist" \
  /Library/LaunchDaemons/org.example.wantedspace-attendance-sync.plist
sudo launchctl enable system/org.example.wantedspace-attendance-sync
sudo launchctl bootstrap system /Library/LaunchDaemons/org.example.wantedspace-attendance-sync.plist
sudo launchctl kickstart system/org.example.wantedspace-attendance-sync
sudo launchctl print system/org.example.wantedspace-attendance-sync
)
```

macOS는 disable/enable 상태를 plist 밖에도 영속 저장합니다. 템플릿의 `Disabled=true`는 준비 기본값이며 기존 enable 상태를 지우는 보장이 아닙니다. 그래서 게이트 전에는 `/Library/LaunchDaemons`에 설치하거나 bootstrap하지 않습니다. 게이트 후 enable로 비활성을 해제하고 bootstrap으로 system job을 등록한 뒤 kickstart로 한 번 실행합니다. `RunAtLoad=false`여도 등록 후 600초 timer는 실제 쓰기를 시작할 수 있습니다. `kickstart -k`로 실행 중 worker를 강제 재시작하지 않습니다.

이미 같은 label이 등록돼 있으면 위 명령을 덮어 실행하지 말고, 기존 job의 실행 종료와 bootout을 먼저 확인합니다. 명령이 실패하면 뒤 명령으로 넘어가지 않습니다. 대상 macOS에서 설치 상태와 실제 예약 실행을 검증하며, 이 저장소의 lint/offline test는 관리자 설치를 대신하지 않습니다.

첫 실제 실행의 종료 코드, 생성·취소·보류 집계, checkpoint 전진과 sidecar 저장을 확인합니다. 이어 **다음 예약 실행**도 성공해야 이관 완료입니다. 기존 writer는 계속 비활성으로 두고 실수로 다시 시작하지 않도록 실제 인수인계 기록을 갱신합니다.

## 인수인계 기록과 되돌리기

private 기록에는 source/target 역할, 코드 전체 SHA, Python 버전, 실제 코드·config·상태·로그 경로, 서비스 UID, scheduler label/주기, 백업 위치/해시, 첫 실행과 다음 예약 성공 시각, 담당자를 남깁니다. 토큰·인증 URL·전체 원문은 남기지 않습니다.

문제가 나면 새 trigger/worker부터 멈추고 최신 checkpoint/sidecar를 함께 백업합니다. 기존 Mac으로 돌아갈 때도 **새 worker가 마지막으로 저장한 최신 상태**를 이전하고 코드 호환성을 확인한 뒤 기존 writer 하나만 재개합니다. 이관 전 snapshot이나 빈 상태로 되돌려 중복 생성을 유도하지 않습니다. [운영·복구 절차](operations.md)를 따릅니다.
