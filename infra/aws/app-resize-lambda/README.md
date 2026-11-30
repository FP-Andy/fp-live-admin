# 앱 서버 사양 바꾸기 Lambda (평소 2코어 ↔ 다경기 4코어)

콘솔 **System → 앱 서버 사양** 카드의 [다경기 모드로 올리기]·[평소로 돌리기] 버튼이 부르는 함수입니다.
앱 서버는 자기 자신을 끄고 사양을 바꿀 수 없어서, 서버 밖의 이 함수가 **끄기 → 사양 바꾸기 → 켜기**를 합니다.
구조는 옆의 `media-control-lambda`(미디어 서버 켜고 끄기)와 같습니다.

## 동작

| 요청(`POST`, JSON) | 하는 일 | 응답 |
|---|---|---|
| `{"action":"status"}` | 지금 사양·켜짐 상태·진행 상태(태그) | 200 |
| `{"action":"scale_up"}` | 다경기 사양(`APP_TYPE_MATCHDAY`)으로 바꾸기 시작 | 202(접수) / 409(이미 그 사양·진행 중) |
| `{"action":"scale_down"}` | 평소 사양(`APP_TYPE_NORMAL`)으로 바꾸기 시작 | 202 / 409 |

- 202 를 돌려주기 전에 **자기 자신을 비동기로 다시 부릅니다**(`InvocationType=Event`). 실제 작업은 그쪽에서:
  stop → stopped 대기 → `modify-instance-attribute` → start → running 대기.
- 진행 상태는 앱 서버 인스턴스의 태그 `fpc:resize-*`(state·target·from·started-at·finished-at·message·mode-since)에 적습니다.
  앱 서버가 꺼져 있는 동안에도 `status` 로 읽힙니다.
- **켜기가 실패하면(용량 부족 등) 원래 사양으로 되돌려 켭니다.** 되돌린 켜기도 3번 실패하면 태그를 `failed_off`
  로 남깁니다 — 이때만 사람이 EC2 콘솔에서 직접 켜야 합니다.
- 토큰(`Authorization: Bearer …`)이 맞지 않으면 401, 필수 환경변수가 빠져 있으면 아무것도 하지 않고 503.

## 대표님 설치 순서 (us-east-1)

1. **IAM 역할 만들기** — 신뢰 대상 `lambda.amazonaws.com`.
   - 관리형 정책 `AWSLambdaBasicExecutionRole`(로그) 연결.
   - 인라인 정책으로 `iam-policy.json` 붙여 넣기. 붙이기 전에 두 곳을 바꿉니다.
     - `REPLACE_APP_INSTANCE_ID` → 앱 서버(`live-admin-app`) 인스턴스 ID (2곳)
     - `REPLACE_FUNCTION_NAME` → 아래 2번에서 지을 함수 이름 (예: `fpc-app-resize`)
   - 앱 서버 디스크가 **고객 관리형 KMS 키**로 암호화돼 있으면 그 키의 `kms:CreateGrant`·`kms:Decrypt` 도 필요합니다
     (기본 `aws/ebs` 키면 필요 없음). 켜기가 `Client.InternalError` 로 실패하면 이것부터 보세요.
2. **Lambda 함수 만들기** — 이름 `fpc-app-resize`, 런타임 **Python 3.12**, 아키텍처 아무거나, 위 역할 선택.
   - 코드: `lambda_function.py` 내용을 그대로 붙여 넣기(추가 패키지 없음 — boto3 는 런타임에 들어 있음).
   - 구성 → 일반 구성 → **제한 시간 10분**, 메모리 128MB.
   - 구성 → 비동기 호출 → **재시도 0회**(같은 작업이 두 번 돌지 않게. 코드도 막지만 설정으로도 막습니다).
3. **환경변수**

   | 이름 | 값 |
   |---|---|
   | `APP_INSTANCE_ID` | 앱 서버 인스턴스 ID |
   | `APP_TYPE_NORMAL` | `m7i-flex.large` |
   | `APP_TYPE_MATCHDAY` | `c7i-flex.xlarge` |
   | `APP_RESIZE_TOKEN` | 긴 임의 문자열(예: `openssl rand -hex 32`). 앱 서버 `.env` 와 같은 값 |
   | `APP_RESIZE_ALLOWED_ORIGIN` | `https://console.fineludens.kr` (선택) |
   | `APP_RESIZE_STOP_TIMEOUT_SECONDS` / `APP_RESIZE_START_TIMEOUT_SECONDS` | 선택, 기본 240 / 180 |

4. **Function URL 만들기** — 인증 유형 `NONE`(토큰으로 보호). CORS 는 꺼 둬도 됩니다(브라우저가 아니라 앱 서버 API 가 부릅니다).
5. **시험 호출**(아무것도 바꾸지 않음):

   ```bash
   curl -s -X POST "$URL" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"action":"status"}'
   ```

   `instance_type`·`mode`(`normal`/`matchday`/`other`) 가 맞게 나오면 됩니다.
6. **앱 서버 `.env`** 에 두 줄 넣고(GitHub `Sync Server Env` 시크릿을 쓰면 거기에) api 를 다시 만듭니다.

   ```env
   APP_RESIZE_CONTROL_URL=https://xxxx.lambda-url.us-east-1.on.aws/
   APP_RESIZE_CONTROL_TOKEN=위 APP_RESIZE_TOKEN 과 같은 값
   ```

   비워 두면 콘솔 카드는 "설정 안 됨"으로 보이고 버튼이 눌리지 않습니다.

## 주의

- `APP_TYPE_NORMAL`/`APP_TYPE_MATCHDAY` 가 아닌 사양(예: 지금의 큰 서버)에서는 [다경기 모드로 올리기]·[평소로 돌리기] 둘 다 가능합니다.
  같은 사양으로 바꾸는 요청만 막습니다.
- 사양을 바꾸면 앱 서버가 1~2분 꺼집니다(콘솔·FLA·쇼룸·앱 결과 모두). 공인 IP 는 탄력적 IP 라 바뀌지 않지만,
  탄력적 IP 가 아닌 경우 주소가 바뀌므로 먼저 확인하세요.
- 경기·녹화·렌더가 도는 중인지 확인하는 일은 앱 서버 API 가 버튼을 누를 때 합니다(이 함수는 확인하지 않습니다).

## 시험

```bash
python -m unittest infra/aws/app-resize-lambda/test_lambda_function.py -v
```

AWS 에 접속하지 않습니다(가짜 EC2·Lambda 클라이언트). 정상 올림·내림, 켜기 실패 시 원복, 같은 사양 거부, 토큰 거부,
진행 중 중복 거부, 오래된 진행 태그, HTTP 요청이 작업 호출을 흉내 내는 경우를 확인합니다.
