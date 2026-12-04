# 실행·백업·업데이트·장애 복구

[설치](installation.md)에서 정한 릴리스 코드 경로와 private 경로를 사용합니다. daemon은 비관리자 서비스 계정으로 실행합니다. 관리자 설치/launchctl 조작은 승인된 호스트 관리 작업이며 worker가 sudo를 호출하지 않습니다.

## 평상시 확인

`StartInterval=600`은 600초 간격이며 매 시각의 00/10/20분에 맞춘 cron과는 다릅니다. Mac이 잠들었거나 이전 실행이 아직 끝나지 않은 시점의 firing은 건너뜁니다. 누락 간격을 모두 재실행하지 않으므로 전원·네트워크·절전 정책은 운영자가 확인합니다. 다음 실행은 보존한 체크포인트 이후를 읽습니다.

```bash
sudo launchctl print system/org.example.wantedspace-attendance-sync
```

로컬에서 job 상태/PID/마지막 종료 코드를 확인합니다. `StandardOutPath`는 private `logs/stdout.log`, 오류는 `logs/stderr.log`입니다. stdout에는 실행 집계가 쌓입니다. 전체 로그 대신 오류 타입·필요한 source ID·시각·집계만 선별하고, 토큰·실제 설정·Slack 원문을 외부 공유하지 않습니다. 로그 자동 rotation은 포함하지 않으므로 private 보관/용량 정책을 정하고 정리 전에 writer를 멈춥니다.

서비스 계정 세션에서 설치 때 기록한 `ATTENDANCE_*` 경로 변수를 다시 설정하고 명시적 경로로 상태를 확인합니다. 호스트 관리자가 해당 계정 실행을 허용한 경우에만 `sudo -u`를 대신 사용할 수 있습니다.

```bash
"$ATTENDANCE_PYTHON_EXECUTABLE" -B "$ATTENDANCE_CODE_ROOT/scripts/sync.py" status \
  --config "$ATTENDANCE_PRIVATE_ROOT/config/config.yaml" \
  --checkpoint "$ATTENDANCE_PRIVATE_ROOT/state/checkpoint.json"
```

`status` 성공은 원격 API 접근이나 최근 동기화 성공을 의미하지 않습니다. `checkpoint.last_success_at`은 마지막 메시지 처리 시각이며 메시지 없는 정상 실행에서는 갱신되지 않으므로, 하트비트 대신 launchctl/n8n의 실제 실행 시각·종료 코드와 함께 봅니다. 최신 checkpoint/sidecar와 실제 예약 실행 집계도 확인합니다. lock는 동일 상태 경로의 로컬 중복 실행을 막을 뿐, 다른 호스트·서로 복사된 상태 경로의 두 writer를 막지 못합니다.

## 잠시 정지하고 일관된 백업 만들기

1. 새 trigger를 막고 이미 시작한 실행이 끝날 때까지 기다립니다. 다른 scheduler도 없는지 확인합니다.
2. 실행 중 worker가 없을 때 해당 launchd job을 내려 상태가 더 바뀌지 않게 합니다.

```bash
sudo launchctl disable system/org.example.wantedspace-attendance-sync
sudo launchctl print system/org.example.wantedspace-attendance-sync
# 실행 중인 PID가 사라지고 이전 실행이 끝났음을 확인한 뒤:
sudo launchctl bootout system/org.example.wantedspace-attendance-sync
```

`disable`은 영속 활성화 상태를 바꾸며 이미 진행 중인 실행을 완료시키는 명령이 아닙니다. `bootout`도 무조건 실행 중 작업을 죽이는 용도로 쓰지 않습니다. 내려간 job에 대한 실패 메시지를 무시하고 다음 단계를 진행하지 말고 현재 상태를 확인합니다.

서비스 계정 세션에서 백업합니다. 아래 `config`에는 실제 비밀이 있으므로 내용을 출력하거나 Git에 넣지 않습니다.

```bash
umask 077
ATTENDANCE_BACKUP="$ATTENDANCE_PRIVATE_ROOT/backups/$(date -u +%Y%m%dT%H%M%SZ)"
install -d -m 700 "$ATTENDANCE_BACKUP/config" "$ATTENDANCE_BACKUP/state"
cp -p "$ATTENDANCE_PRIVATE_ROOT/config/config.yaml" "$ATTENDANCE_PRIVATE_ROOT/config/.env" "$ATTENDANCE_BACKUP/config/"
cp -p "$ATTENDANCE_PRIVATE_ROOT/state/checkpoint.json" "$ATTENDANCE_BACKUP/state/"
if test -f "$ATTENDANCE_PRIVATE_ROOT/state/checkpoint.json.sync-state.json"; then
  cp -p "$ATTENDANCE_PRIVATE_ROOT/state/checkpoint.json.sync-state.json" "$ATTENDANCE_BACKUP/state/"
fi
```

**checkpoint와 sidecar는 반드시 같은 시점의 쌍으로 보존**합니다. sidecar가 없던 설치는 그 부재도 기록합니다. 디렉터리 0700, config/.env/상태/로그/백업 파일 0600과 서비스 계정 소유를 확인합니다. 코드 SHA, Python 버전, config 및 두 상태 파일의 존재·SHA-256, scheduler 상태를 private 릴리스 기록에 남깁니다. 실제 비밀값은 기록하지 않습니다.

## 코드 업데이트

- 활성 checkout에서 `git pull`하거나 코드 파일을 일부만 덮지 않습니다. 새로 검증한 전체 SHA의 별도 release 디렉터리를 준비하고 코드 전체가 그 SHA인지 확인합니다.
- config/.env와 최신 상태 쌍은 유지합니다. 코드 패키지에 든 초기 checkpoint나 예제 config로 교체하지 않습니다.
- 새 릴리스 테스트 → 로컬 `status` → 읽기 `dry-run`을 수행하고 상태/설정이 바뀌지 않았는지 확인합니다.
- 렌더된 plist의 코드/Python 경로만 검토해 바꾸고, 기존 writer가 멈춘 상태에서 [cutover](migration.md#cutover-게이트와-활성화) 방식으로 다시 등록합니다.
- 한 번의 실제 결과와 다음 10분 예약 실행을 확인한 뒤 완료로 기록합니다. 설치·dry-run만으로 writer가 정상이라고 판단하지 않습니다.

직접 CLI로 재시도할 때도 scheduler가 멈추고 worker가 없는지 확인합니다. 동일 상태 경로와 같은 서비스 계정을 사용하며, 임의의 빈 상태 경로를 새로 지정하지 않습니다.

```bash
umask 077
"$ATTENDANCE_PYTHON_EXECUTABLE" -B "$ATTENDANCE_CODE_ROOT/scripts/sync.py" run \
  --config "$ATTENDANCE_PRIVATE_ROOT/config/config.yaml" \
  --checkpoint "$ATTENDANCE_PRIVATE_ROOT/state/checkpoint.json"
```

이 명령은 실제 Notion 쓰기이며 예제 실행이나 health check가 아닙니다.

## 오류와 안전한 복구

| 증상 | 처리 |
|---|---|
| 토큰/403/404/속성 오류 | 실제 config 경로와 `.env` 권한, 연결 접근을 확인. [Notion 문제 해결](notion-setup.md#8-문제-해결) 참조 |
| `deferred` 증가 | 짧은 오류와 해당 원본만 확인. 잘못된 날짜/시각쌍·취소 모호함을 해결하고 정상 재시도 |
| lock 오류 | 다른 실제 worker가 있는지 확인. 잠금을 우회하거나 다른 checkpoint로 실행하지 않음 |
| state 손상/취소 불확실 | writer를 멈추고 최신 쌍을 보존. sidecar 삭제·checkpoint reset·페이지 추측 삭제 금지 |
| 무응답/실행 실패 | launchctl 상태, 서비스 UID의 Python/코드 읽기 및 private 파일 접근, 전원/네트워크/절전 확인 |

생성 응답을 잃으면 원본 Slack URL로 중복을 회복합니다. 취소는 먼저 저장한 exact page intent를 재사용하므로, 재시도 때 다른 active 행을 골라 지우지 않습니다. 상태를 되돌리거나 sidecar를 빼면 이 보장이 깨집니다.

롤백이 필요해도 **새 writer 정지 → 최신 상태 쌍 백업 → 복구 코드와 현재 상태 호환성 검토** 순서를 지킵니다. 과거 checkpoint snapshot으로 되돌려 재처리하거나 sidecar를 모르는 옛 코드로 무작정 복귀하지 않습니다. 다른 호스트로 되돌릴 때도 새 writer의 최신 상태 쌍을 넘기고 기존 호스트를 유일 writer로 재개합니다. 호환성을 입증할 수 없다면 안전하게 정지한 채 수정 릴리스를 준비합니다.

## Docker/n8n은 선택 구성

이미 사용 중이면 기존 환경을 유지할 수 있습니다. n8n은 HTTP runner의 내부 `/run`을 한 번 호출하는 scheduler일 뿐이며 정책은 같은 Python worker에 있습니다. `runner_server.py`는 내부 `/health`와 `/run`을 제공하지만 인증 프록시가 아니므로 외부 공개하지 않습니다. 배포 manifest/네트워크/마운트는 운영 환경에 맞게 별도로 검증합니다.

CLI/launchd로 옮길 때는 새 호스트의 읽기 사전 검증을 먼저 마친 뒤 해당 근태 n8n trigger만 pause하고 진행 중 Python 실행의 완료를 확인합니다. 기존 n8n·DB·HTTP 서버·다른 서비스를 전체 정지하지 않으며 구 `/run`이나 CLI를 수동으로 다시 실행하지 않습니다. 최신 상태 쌍을 이관한 뒤 새 writer 하나만 켜고 Docker/n8n과 launchd를 같은 근태 대상에 동시에 활성화하지 않습니다.
