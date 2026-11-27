# 창고 통로 감시와 재고 기록 공동 시험

통로 감시(C)는 모의 거리 값을 20 ms마다 읽고 통과 또는 정지를 권고합니다. 최초 번들의 응답 마감은 10 ms이고 후속 비교 번들의 마감은 30 ms입니다. 재고 기록(B)은 이미 판독한 선반 태그를 입력 순서대로 저장하며 지연 예산은 40 ms입니다. ETRI와 KETI가 각자 시험망에서 같은 입력과 부하를 사용해 결과를 비교하기 위한 예제입니다.

## 공동 시험 결과와 재현 자료

| 시험 | 확인한 내용 | 자료 |
|---|---|---|
| 통로 감시 주기 20 ms, 마감 30 ms | ETRI는 minikube에서 두 작업의 CPU를 수동으로 분리했고, KETI는 같은 장치에서 HC 보호를 적용했습니다(D판). 일반 부하에서 통로 감시의 10 ms 초과는 각각 1/270건과 0/270건이었습니다. 두 환경 모두 세 조건에서 30 ms 초과는 0건이었습니다. | [영어 요구사항, 번들 및 부하 비교](load-20ms-30ms/README.md) |
| 재고 Pod 수동 재배치 | ETRI 서버 한 대의 2노드 minikube에서 저장 서비스를 원래 노드에 유지했습니다. 두 번 모두 새 재고 Pod에서 이전 태그 5건을 읽었고, 5건을 추가한 뒤 전체 10건의 순서와 누락 및 중복 여부를 확인했습니다. | [재현 코드와 태그 조회 결과](inventory-migration/README.md) |

[이슈 회신용 자료 ZIP](results/aisle-patrol-20ms-30ms-results.zip)에는 영어 요구사항, 30 ms 번들, 양측 부하 비교표와 ETRI 수동 재배치 결과가 있습니다. KETI 시험망의 배치와 HC 보호 설정은 [KETI 시험 결과](https://github.com/open-SDI/SDI-MALE-Interface/issues/1#issuecomment-7210393136)에 있습니다. KETI의 KubeEdge 장치 Pod에서는 Service 이름이나 ClusterIP로 접속할 수 없어 부하 시험에서 Pod IP를 사용했습니다.

## ETRI의 최초 시험 결과 (마감 10 ms)

ETRI는 [영어 요구사항](requirement.txt)에서 [MALE 번들](male-bundle.json)을 생성했습니다. 단일 노드 minikube에서 KETI Bridge `96624a5`가 번들을 검증하고 리소스 8개를 적용했습니다. 2026년 11월 27일 시험에서 두 응용은 같은 논리 CPU를 사용했고 별도 측정 Pod는 다른 물리 코어를 사용했습니다. 시간은 요청을 보내기로 한 시각부터 HTTP 응답 수신까지입니다.

| 조건 | 통로 감시 10 ms 초과 | 재고 기록 40 ms 초과 |
|---|---:|---:|
| 추가 부하 없음 | 20/270 | 0/135 |
| 재고 Pod에 일반 우선순위 CPU 작업 3개 | 104/270 | 0/135 |
| 같은 부하 작업 3개에만 nice +10 적용 | 117/270 | 0/135 |

통로 감시 판정 810건과 재고 기록 405건을 확인했습니다. ETRI 로컬 Operator는 요청 등급 C와 B를 모두 유효 등급 A로 평가했고 두 Pod의 실제 우선순위는 0이었습니다. WCET를 생략하자 로컬 CRD가 30 ms를 설정했습니다. [조건별 결과](results/summary.json) / [요청별 측정값](results/requests.csv)

ETRI가 재고 컨테이너를 약 240 ms 동안 수동으로 정지한 별도 시험도 수행했습니다. 정지 구간에 예정된 통로 감시 12건은 모두 마감을 지켰고, 정지 구간에 예정된 재고 요청 6건은 송신 측에서 대기해 모두 늦었습니다. 재개 후 전체 태그 30건의 순서를 확인했습니다. 이 시험은 별도로 기록했습니다. 아래의 공통 부하 측정은 세 조건만 실행합니다. [수동 정지 및 재개 결과](results/manual-pause.json)

## 번들 준비 및 적용

이 디렉터리에서 실행합니다. `sdi-patrol` 네임스페이스를 시험망에 준비합니다. 아래 명령은 시험용 이미지를 빌드합니다. ETRI는 linux/amd64에서 실행했습니다.

```sh
IMAGE=sdi-patrol:20261127-1
PULL_POLICY=Never
docker build -t "$IMAGE" ./runtime
```

로컬 적재 방식을 사용하면 워크로드와 측정 Pod를 실행할 각 노드의 컨테이너 런타임에 해당 노드 아키텍처용 이미지를 적재합니다. 시험망 레지스트리를 사용하면 운영자가 이미지를 등록한 뒤 `IMAGE`를 레지스트리 이미지 참조로, `PULL_POLICY`를 `IfNotPresent`로 설정합니다. 세 Pod에 같은 이미지 버전을 사용합니다.

`TARGET_DEVICE`에 KETI 장치 이름을 지정합니다. ETRI 원본을 보존하고 시험망용 복사본을 만듭니다. 아래 예시는 30 ms 비교 번들을 사용합니다. 10 ms 최초 시험을 재현하려면 입력 파일을 `male-bundle.json`으로 바꿉니다.

```sh
jq --arg dev "${TARGET_DEVICE:?시험 장치 이름을 지정하세요}" \
   --arg image "$IMAGE" --arg policy "$PULL_POLICY" '
  (.maleBindings[] | select(.placement == "deviceLocked") | .targetDevice) = $dev |
  (.workloadManifests[].manifest | select(.kind == "Deployment")
   | .spec.template.spec.containers[]) |= (.image = $image | .imagePullPolicy = $policy)
' load-20ms-30ms/male-bundle.json > patrol-test.json
```

check-18에서 사용한 전송 플레이북을 사용합니다. 파일이 없으면 저장소 접근 권한이 있는 환경에서 아래 명령으로 받습니다.

```sh
gh api 'repos/open-SDI/SDI-MALE-Interface/contents/examples/etri-bundle-input/check-18/send_bundle.yml?ref=84eda1405d0484c742afec6f7af07bed137b1063' \
  -H 'Accept: application/vnd.github.raw+json' > send_bundle.yml
```

`API_BASE_URL`에 시험망 내부 Bridge 기본 주소와 포트를 지정합니다. 먼저 render 결과와 경고를 확인합니다.

```sh
ansible-playbook -i localhost, ./send_bundle.yml -e sdi_bundle_path=./patrol-test.json \
  -e "sdi_bridge_url=${API_BASE_URL:?Bridge 기본 주소를 지정하세요}" -e sdi_render_only=true
```

적용할 준비가 되면 같은 명령에서 마지막 인자 `-e sdi_render_only=true`를 빼고 실행합니다. 두 Pod가 Ready 상태인지 확인합니다. 아래 `kubectl` 명령은 서비스와 Pod가 실제로 실행되는 클러스터에서 사용합니다.

## 같은 부하로 측정

아래 명령은 측정 Pod에서 두 ClusterIP 서비스에 접근할 수 있을 때 사용합니다. 두 서비스가 다른 멤버 클러스터에 있으면 측정 Pod에서 접근할 수 있는 서비스 주소를 지정합니다.

```sh
kubectl -n sdi-patrol get pods -o wide
kubectl -n sdi-patrol get endpointslices
kubectl -n sdi-patrol run patrol-probe --restart=Never --image="$IMAGE" \
  --image-pull-policy="$PULL_POLICY" --command -- sleep 1800
kubectl -n sdi-patrol wait --for=condition=Ready pod/patrol-probe --timeout=120s
kubectl -n sdi-patrol get pods -o wide
```

ETRI의 CPU 경합 조건을 재현하려면 두 응용 Pod가 같은 노드에 있는지 확인합니다. `WORKLOAD_CPU`에는 두 응용이 모두 사용할 수 있는 논리 CPU 번호를 지정합니다. `PROBE_CPU`에는 측정 Pod가 사용할 수 있는 다른 물리 코어의 논리 CPU 번호를 지정합니다. ETRI에서는 각각 2와 3이었습니다. KETI 배치 정책에 따라 두 응용이 서로 다른 노드에 있으면 `WORKLOAD_CPU=none`으로 측정하고 노드 배치를 함께 기록합니다. 서로 다른 노드에서 같은 CPU 번호를 선택해도 두 응용이 CPU를 공유하지 않습니다.

```sh
kubectl -n sdi-patrol exec patrol-probe -- python -c \
  'import os,sys; os.sched_setaffinity(0,{int(sys.argv[1])}); os.execvp(sys.argv[2],sys.argv[2:])' \
  "${PROBE_CPU:?측정 CPU 번호를 지정하세요}" python /app/measure.py \
  --clearance-url http://clearance-monitor:8080 --inventory-url http://inventory-reader:8080 \
  --shared-cpu "${WORKLOAD_CPU:?공유 CPU 번호 또는 none을 지정하세요}" \
  --repetitions 3 --samples 90 --workers 3 > measurement.json
python3 runtime/summarize.py measurement.json > measurement-summary.json
```

측정기는 회당 거리 요청 90건을 20 ms 간격으로, 재고 요청 45건을 40 ms 간격으로 계획합니다. 세 조건을 순서를 바꿔 세 번씩 실행한 뒤 응답과 재고 기록 순서를 검사합니다. 측정 후 운영자가 이 시험에서 만든 측정 Pod를 정리합니다.
