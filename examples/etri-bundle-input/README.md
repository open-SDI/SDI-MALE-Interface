# ETRI Bundle 입력 예시

이 디렉터리는 ETRI -> KETI bundle API 연동을 위한 입력 예시를 담고 있다.
현재 flat `/v1/apply` 요청 예시인 `examples/requests/*.json`과 구분하기 위해
별도 디렉터리로 분리했다.

## 파일 구성

- `object-detection-iac.json`: ETRI 측에서 생성한 Kubernetes IaC manifest 목록
- `object-detection-male.json`: ETRI 측에서 생성한 MALE intent
- `object-detection-bundle.json`: 위 두 입력을 규칙 기반 bundler로 조립한 최종 bundle 예시
- `post-bundle.sh`: bundle 예시를 API Server로 POST하는 보조 스크립트

## 의도한 흐름

```text
object-detection-iac.json
  + object-detection-male.json
  -> ETRI 규칙 기반 bundler
  -> object-detection-bundle.json
  -> POST /v1/render-bundle 또는 /v1/apply-bundle
```

## 역할 분담

### ETRI 담당

- Kubernetes IaC manifest 목록을 생성해 `workloadManifests[]` 입력으로 전달한다.
- MALE intent와 target 식별 정보를 생성해 `maleBindings[]` 입력으로 전달한다.
- IaC 입력과 MALE 입력을 규칙 기반 bundler로 `IaCMaleBundle` 요청 JSON으로 조립한다.
- 완성된 bundle을 `/v1/render-bundle` 또는 `/v1/apply-bundle`로 전송한다.

### KETI 담당

- `workloadManifests[]`를 검증하고, apply 경로에서는 Kubernetes 리소스로
  적용한다.
- `maleBindings[]`를 `MaleWorkload` CR로 변환한다.
- `manifestId`로 target manifest를 검증/해결하고, 생성되는
  `MaleWorkload.spec.targetRef`에는 CRD 기준 필드인 `apiVersion`, `kind`,
  `name`만 반영한다.
- support resource와 workload가 같은 배치 결과로 전파되도록
  `PropagationPolicy`를 생성한다.
- 적용 순서는 support resource(예: ConfigMap/Secret), Deployment,
  `MaleWorkload`, `PropagationPolicy` 기준으로 처리한다.
- 적용 이후 상태는 `MaleWorkload.status.conditions`로 제공한다.

### 경계

- ETRI bundle 입력에는 생성 결과물인 `MaleWorkload`와 `PropagationPolicy`를
  직접 포함하지 않는다.
- ETRI는 입력 생성과 bundle 조립을 담당하고, KETI는 bundle 검증, CR 변환,
  적용, `PropagationPolicy` 생성 및 상태 제공을 담당한다.

`/v1/render-bundle`은 검증/미리보기 경로이고, `/v1/apply-bundle`은 실제
적용 경로다. 두 경로 모두 같은 bundle 입력을 사용한다.

`manifestId`는 bundle render 단계에서 target workload manifest를 찾기 위한
내부 식별자다. 이 값은 `MaleWorkload.spec.targetRef`로 복사하지 않는다.
생성되는 `MaleWorkload.spec.targetRef`에는 CRD 기준 필드인 `apiVersion`,
`kind`, `name`만 남긴다.
`manifestId`가 가리키는 manifest가 bundle에 없으면 render 단계에서
검증 실패로 처리하는 것을 전제로 한다.

`Service`와 `ConfigMap`은 support manifest로 포함되며, 선택된 workload와
함께 `PropagationPolicy.resourceSelectors`에 묶여 전파된다. `Service`와
`ConfigMap`은 MALE 스코어링 기준이나 상태 확인 대상이 아니다.

`mcSpec`은 선택 필드다. 이 object-detection 예시는 실시간/혼합 중요도
필드 전달 방식을 함께 보여주기 위해 `mcSpec`을 포함했다.

## POST 예시

```bash
# 렌더링/검증 경로
API_BASE_URL=http://<api-server-host>:8000 ./post-bundle.sh render

# 실제 적용 경로
API_BASE_URL=http://<api-server-host>:8000 ./post-bundle.sh apply
```

스크립트는 기본적으로 `render` 모드로 동작하며
`object-detection-bundle.json`을 전송한다.
