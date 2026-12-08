# Codex에서 xFP Lab 개선본 만들기

FPC Lab의 저장본을 불러와 실제 경기를 같은 표본으로 두 번 계산하고, 검토한 설정을 FPC에서 열 수 있는 새 개선본으로 저장한다. 새 버전은 Lab의 개선본 목록에 표시되며 운영 점수는 기존 게시 경로로 관리한다.

## 연결

1. [FPC xFP Lab](https://console.fineludens.kr/admin/fpa/xfp-lab)에서 관리자 계정으로 **개선본 → FPC에 저장·불러오기 → MCP 연결 키 발급 → 복사**를 선택한다. 연결 키는 발급한 로그인 세션에 묶이며 최대 8시간 동안 사용할 수 있다.
2. Node.js 18 이상을 사용한다. 아래 명령이 기다릴 때 복사한 키를 붙여넣고 Enter를 누른다. 파일은 브리지에서 자동으로 읽는다.

```sh
read -r -s fpc_xfp_lab_token && [ -n "$fpc_xfp_lab_token" ] && (
  umask 077
  mkdir -p "$HOME/.config/fpc-xfp-lab"
  printf '%s\n' "$fpc_xfp_lab_token" > "$HOME/.config/fpc-xfp-lab/token"
  chmod 600 "$HOME/.config/fpc-xfp-lab/token"
)
unset fpc_xfp_lab_token
```

3. Codex 사용자 설정 `~/.codex/config.toml`에 아래 서버를 추가한다. `command -v node`로 Node 경로를 확인하고 브리지 경로도 설치 위치에 맞춘다. 설정 변경 후 새 Codex 대화에서 도구 목록을 확인한다. [Codex MCP 등록 문서](https://developers.openai.com/codex/mcp/)

```toml
[mcp_servers.fpc_xfp_lab]
command = "/opt/homebrew/bin/node"
args = ["/absolute/path/to/fp-live-admin/scripts/xfp-lab-mcp.mjs"]
startup_timeout_sec = 20
tool_timeout_sec = 125
```

연결 키를 다시 발급하면 같은 파일을 갱신한다. 다른 위치는 `FPC_XFP_LAB_MCP_TOKEN_FILE`로 지정할 수 있고, 실행 환경에서 `FPC_XFP_LAB_MCP_TOKEN`을 제공할 수도 있다. 브리지의 기본 연결 주소는 `https://console.fineludens.kr/api/mcp/xfp-lab`이다. 테스트 환경은 `FPC_XFP_LAB_MCP_URL`로 지정한다.

## 대화 예시

1. “최근 개선본 보여주고 12번에 적용한 패스 설정을 불러와 줘.”
2. “그 개선본 기준으로 신청 496번에서 `P-PASS` 목표 평균을 73점으로 바꿔서 액션 분포와 FW2 산출률을 비교해 줘.”
3. “방금 비교한 개선본을 `FW2 전진 패스 실험`으로 저장해 줘.”

## 도구 입력

| 도구 | 입력과 결과 |
| --- | --- |
| `list_xfp_lab_versions` | 최근 저장본의 ID, 이름, 저장일, 경기 범위를 반환한다. 이전 페이지는 `before`로 요청한다. |
| `get_xfp_lab_context` | `versionId`에 해당하는 저장본의 설정을 반환한다. 편집 가능한 정의 목록은 `includeCatalog: true`로 요청한다. |
| `get_xfp_lab_release_manifest` | FPC에서 검증한 개선본의 인수 자료를 `versionId`로 읽는다. `section`은 `summary`, `policy`, `verification`, `fixture` 중 하나다. |
| `preview_xfp_lab_draft` | `baseVersionId`와 `changes`를 받아 같은 원본에서 이전 개선본과 수정안을 계산한다. `requestIds` 또는 `scope: "all"`로 경기 범위를 선택한다. 범위를 생략하면 기준 저장본의 범위를 사용한다. `actionIds`·`axisIds`를 지정하면 결과가 같은 항목도 비교할 수 있다. 결과에 표본 ID, 변경 내역, 전후 요약, 저장에 쓸 `previewId`가 포함된다. |
| `save_xfp_lab_draft` | 검토한 `previewId`와 `name`을 받아 Lab에 새 버전을 추가한다. 저장한 버전 ID로 FPC에서 열 수 있다. |

`changes`에는 액션 목표 평균, 축·역할 가중치, 이벤트·역할 정의, 보조 근거 실험 설정을 담는다. 예를 들어 `{"actionMeans":{"P-PASS":73}}`은 `P-PASS`만 변경한다. 축·역할 가중치와 이벤트·역할 정의는 해당 ID의 설정 단위로 교체한다. 기존 저장본의 일부 설정을 기본값으로 복귀시킬 때는 `resetOverrides`에 설정 그룹과 ID 목록을 지정한다.

직접 반영 항목의 장면 조건은 `changes.axisConditions`에서 수정한다. 예를 들어 `{"axisConditions":{"DF5":{"P-PASS":{"startX":[null,52.5],"epvDelta":[0.01,null]}}}}`는 DF5의 전진 패스 중 출발점과 EPV 범위를 모두 충족한 장면을 고른다. 전후 PC, 거리, 도착·개입 위치, 슈팅 위치 xG, 이벤트 결과, 수신과 소유도 설정할 수 있다. 수치 범위는 양 끝을 포함하며 `axisConditionRanges`로 허용 범위를 조회한다. 현재 버전의 해당 축 조건 전체를 교체하므로 다른 항목 조건을 유지하려면 함께 전송한다. 축 조건을 모두 해제하려면 `resetOverrides: {"axisConditions":["DF5"]}`를 사용한다. DF5의 전 구역 빌드업은 `verifiedCoverageEvidence` 옵션에서 사용한다.

MF2·MF3·MF5의 이벤트 결과 근거를 실험할 때는 `changes: {"midfieldOutcomeEvidence":true}`를 사용한다. 이 축들의 별도 가중치가 들어 있는 저장본을 기준으로 새 기본 가중치까지 비교하려면 `resetOverrides: {"axisWeights":["MF2","MF3","MF5"]}`를 함께 보낸다. 원래 저장본은 계속 열 수 있다.

장면 조건의 `useDefaultGate: false`는 해당 항목의 기본 축 조건을 해제하고 `excludeGoalsConceded: true`는 명시적인 실점 기록을 제외한다. `changes.gkLongDistributionMinMeters`는 긴 배급의 최소 거리이며, `null`을 보내면 저장본에서 거리 재정의를 제거한다.

DF2 협력 수비에서는 수비 개입자의 같은 이벤트에서 확인된 동료의 위치를 `changes.df2TeammateCredit`로 실험한다. `verifiedCoverageEvidence`가 켜진 개선본에서 `{"df2TeammateCredit":{}}`으로 처음 활성화하면 반경 `10m`, 최대·최소 반영 비율 `0.9`, `0.3`, 최대 동료 수 `2`를 사용한다. `{"df2TeammateCredit":{"radiusMeters":8}}`처럼 반경을 지정할 수 있다. 허용 범위는 반경 `1~30m`, 비율 `0~1`, 동료 수 `1~2명`이며 `minFactor`는 `maxFactor` 이하여야 한다. 저장본에서 일부 필드만 바꾸면 다른 값은 유지되고, `null`을 보내면 동료 거리 반영에 대한 재정의를 제거한다. 설정을 바꾼 프리뷰에는 DF2 결과가 포함된다.

축 점수 보정 실험에는 `changes.axisCalibration`으로 미리 계산한 선수 표본의 기준표를 지정한다. 예를 들어 `{"axisCalibration":{"references":{"MF4":{"mean":68.5,"stdev":5.2,"players":12}}}}`는 MF4에만 고정 기준표를 적용한다. 기본 목표 평균은 `75`, 목표 표준편차는 `8`, 표준편차 확대 배율의 상한은 `1.5`다. `targetMean`은 `60~90`, `targetSigma`는 `1~20`, `maxSpreadMultiplier`는 `1~3` 범위에서 조정할 수 있다. 각 기준표의 평균은 `50~100`, 표준편차는 `0` 초과 `25` 이하, 선수 수는 `2` 이상의 정수여야 한다.

새 설정에는 하나 이상의 축 기준표가 필요하다. 기존 버전에서 일부 목표 설정이나 축 기준표만 보내면 다른 축은 유지된다. 축 하나를 바꿀 때는 그 축의 평균, 표준편차, 선수 수를 함께 보낸다. `{"axisCalibration":null}`을 보내면 그 버전에서 보정 재정의를 제거한다. 입력한 기준표는 모두 잠정 실험으로 표시하며, 정식 기준표의 표본 요건은 그대로 적용된다. 기준표에 연결된 축은 점수가 같은 경우에도 전후 비교에 포함된다.

축 기준표에 `"preserveSpread":true`를 넣으면 배율이 1로 고정되어 기준표 평균과 목표 평균의 차이만큼 점수를 이동한다. 예를 들어 `{"axisCalibration":{"references":{"MF4":{"mean":73.28,"stdev":9.38,"players":19,"preserveSpread":true}}}}`는 MF4의 평균만 보정한다. 표시점수에는 기존 정수 반올림과 51~100점 범위를 적용한다.

## 개발팀 인수와 Lab 정본

1. FPC의 **FPC에 저장·불러오기**에서 저장한 개선본을 고른 뒤 **실경기 검증**을 실행한다. 저장본의 경기 범위를 기본으로 쓴다. API의 `requestIds`로 별도 검증 경기를 지정할 수 있다. 검증을 마치면 해당 개선본에 정책과 결과가 고정된다.
2. 개발팀은 `get_xfp_lab_release_manifest`에 개선본 번호를 보낸다. `summary`에서 변경 설정, 적용한 카탈로그와 엔진 커밋, 정책 해시, 검증 스냅샷을 확인한다. `policy`에서 기본값을 합친 이벤트·액션·축·역할과 계산 방식을 읽고, `verification`에서 같은 표본의 전후 분포·산출률과 검산용 점수를 읽는다. `fixture`는 보관 가능한 크기의 비식별 검산 입력이 있는 경우 반환한다.
3. 승인한 개선본으로 **정본 지정**하면 Lab 화면과 비교 계산에 그 정책을 사용한다. 기존 개선본을 수정하거나 FinePlay 앱 점수를 게시하는 동작은 없다. 동시에 다른 관리자가 정본을 변경했으면 최신 상태를 불러와 다시 검토한다. 이전 정본으로 되돌리는 변경도 이력에 추가한다.
4. 개발팀은 인수 자료의 버전과 정책 해시를 FinePlay 서버 PR에 기록한다. 같은 입력에서 모델 효과, 축 원점수·표시점수, 산출률, 역할·오버롤을 비교한 뒤 별도 출시 절차로 운영 정책을 적용한다.

`preview_xfp_lab_draft`에서 기준 저장본을 생략하면 활성 Lab 정본을 출발점으로 사용한다. 엔진이 바뀌면 새 검산 결과를 저장할 새 개선본이 필요하다. 이 경우 새 개선본의 검증은 기본 정본을 비교 기준으로 삼고 실제 비교 기준을 응답에 표시한다. 이전 인수 자료는 해당 버전으로 계속 조회할 수 있다.

브리지는 `node --test scripts/xfp-lab-mcp.test.mjs`로 테스트할 수 있다.
