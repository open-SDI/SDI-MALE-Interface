# 재고 Pod 이관 전후의 태그 보존 시험

ETRI는 한 서버의 2노드 minikube에서 재고 Pod를 다른 노드로 수동 재배치했습니다. 통로 감시 Pod, 측정 Pod, 재고 기록을 저장하는 저널 Pod는 첫 번째 노드에 유지했습니다. 두 차례 모두 새 재고 Pod에서 이관 전 태그 5건을 먼저 조회했습니다. 태그 5건을 더 기록한 뒤에는 10건이 입력 순서대로 조회됐고 누락과 중복은 각각 0건이었습니다. [두 차례의 조회 결과](results.json)

## 재현

Linux 호스트에서 Docker, minikube, kubectl, Bash, Python 3.9 이상을 사용합니다. ETRI가 사용한 환경은 Linux x86_64, minikube v1.35.0, Kubernetes v1.32.0이며, 노드당 CPU 2개와 메모리 3400 MB를 할당했습니다. 처음 실행할 때는 Docker 기본 이미지와 minikube 이미지를 받을 수 있어야 합니다. minikube 기본 스토리지 프로비저너와 클러스터 내부 Service 통신을 사용합니다.

이 디렉터리에서 다음 명령을 실행합니다. 인수는 아직 존재하지 않는 결과 디렉터리입니다.

```bash
bash replay.sh "/tmp/patrol-durable-$(date +%s)"
```

[실행 스크립트](replay.sh)는 [통로 감시 코드](../runtime/server.py)와 [저널을 사용하는 재고 코드](journal_server.py)로 두 이미지를 빌드합니다. 임시 Docker 태그와 전용 2노드 minikube 클러스터를 사용합니다. 실행이 끝나면 클러스터와 임시 태그를 정리하고 결과 디렉터리에 측정 기록을 남깁니다.

## 배치와 판정

- [이관 시험용 번들](male-bundle.json)은 통로 감시와 재고 기록의 Deployment와 Service를 담습니다. [시험 코드](run_trial.py)는 Kubernetes 리소스를 직접 적용하고 통로 감시를 첫 번째 노드에 고정합니다. 두 번째 노드를 스케줄링 가능 상태로 전환한 뒤 첫 번째 노드를 cordon하고 재고 Pod를 퇴거시킵니다.
- 재고 Pod는 [저널 Service](journal-storage.yaml)를 통해 태그를 기록합니다. 저널 Pod는 첫 번째 노드에서 전용 PVC에 SQLite 파일을 저장합니다. 시험은 이관 전후에 같은 저널 Pod, PVC와 볼륨을 사용했는지 확인합니다.
- [측정 코드](probe.py)는 재고 Service를 통해 태그를 기록하고 읽습니다. [태그 검증 코드](durability.py)는 새 Pod에 쓰기 요청을 보내기 전에 이전 태그를 조회합니다. 같은 순번과 태그를 재전송하면 HTTP 200, 이미 사용한 순번에 다른 태그를 보내면 HTTP 409가 반환되는지 확인합니다. 마지막에는 전체 10개 `(순번, 태그)` 쌍을 입력 목록과 대조합니다.
- [배치 검증 코드](verify.py)는 이관 전후의 노드, Pod UID 및 Service 엔드포인트를 대조합니다. 결과 디렉터리의 `evidence/summary.json`에는 배치 판정, `evidence/durability-summary.json`에는 태그 판정이 기록됩니다.

이 결과는 저장 노드가 계속 동작하고 재고 Pod가 저널 Service에 접근할 수 있는 조건에서 얻었습니다. KETI 정책에 따른 자동 이관과 저장 노드 장애 복구는 이 시험의 검증 범위에 포함되지 않습니다. KETI 장치 Pod에서 같은 구성을 사용하려면 저장 서비스까지 접근 가능한 경로가 필요합니다.
