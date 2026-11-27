# 통로 감시 주기 20 ms, 마감 30 ms 부하 시험

ETRI는 [영어 요구사항](requirement.txt)에서 [MALE 번들](male-bundle.json)을 생성해 단일 노드 minikube에 배포했습니다. 통로 감시 주기는 20 ms, 마감은 30 ms이고 번들에 기재한 WCET는 11 ms입니다. 재고 기록의 지연 예산은 40 ms입니다. 배포 시 대상 장치와 이미지 설정은 [기준 예제의 전송 절차](../README.md#번들-준비-및-적용)에 따라 시험망용 복사본에서 변경합니다.

## 조건별 결과

표의 각 칸은 기준을 넘긴 요청 수입니다. 조건마다 통로 감시 요청은 270건, 재고 기록 요청은 135건입니다. 시간은 측정기가 요청을 보내기로 한 시각부터 HTTP 응답을 받을 때까지입니다. 10 ms는 원래 예제와 비교하기 위한 기준입니다.

| 조건 | ETRI 통로 감시 > 10 ms | KETI 통로 감시 > 10 ms | ETRI 통로 감시 > 30 ms | KETI 통로 감시 > 30 ms | ETRI 재고 기록 > 40 ms | KETI 재고 기록 > 40 ms |
|---|---:|---:|---:|---:|---:|---:|
| 무부하 | 0 | 0 | 0 | 0 | 0 | 1 |
| 일반 부하 | 1 | 0 | 0 | 0 | 0 | 1 |
| 같은 부하 작업에 nice +10 | 0 | 0 | 0 | 0 | 0 | 0 |

ETRI는 통로 감시와 측정 프로세스를 논리 CPU 3에, 재고 프로세스를 CPU 0, 1, 2에 수동으로 지정했습니다. 일반 Linux 스케줄링을 유지했고 Pod IP로 측정했습니다. KETI는 두 작업을 같은 장치에 배치한 D판에서 장치 실측에 따른 예측값(cHi 약 10.1 ms)을 예측표에 반영한 뒤, 통로 감시에 FIFO 우선순위 45와 격리 코어를 적용했습니다. KETI 표의 30 ms 초과 0건은 각 조건에서 보고한 최댓값이 모두 30 ms 미만이어서 확인할 수 있습니다. [양측 조건별 집계값 CSV](comparison.csv) / [KETI D판 원문](https://github.com/open-SDI/SDI-MALE-Interface/issues/1#issuecomment-7210393136)

## 측정 및 재집계

양측은 [기준 예제의 측정기](../runtime/measure.py)를 사용했습니다. ETRI의 위 결과는 측정 Pod에서 각 Pod IP를 지정하고 `--shared-cpu none --repetitions 3 --samples 90 --workers 3`으로 측정한 값입니다. `--shared-cpu none`은 기존 CPU 설정을 유지합니다. ETRI는 측정 전에 [시험용 워크로드](../runtime/server.py)의 `POST /test/affinity`로 통로 감시에 `{"cpus":[3]}`, 재고 기록에 `{"cpus":[0,1,2]}`를 지정하고 측정이 끝난 뒤 원래 설정을 복원했습니다. 일반 부하에서는 재고 Pod에 CPU 부하 작업 3개를 추가했습니다. nice +10 조건에서는 이 작업 3개의 nice 값만 10 높였습니다.

[ETRI 요청별 기록](etri-requests.csv)에는 세 조건을 합친 요청 1,215건이 있습니다. 아래 명령은 각 조건의 초과 건수, 95백분위수와 최댓값을 출력합니다. 통로 감시 10 ms와 재고 기록 40 ms는 측정기가 반올림 전에 판정한 값을 사용합니다. 통로 감시 30 ms는 요청별 응답 시간으로 집계합니다. 95백분위수는 세 번의 반복에서 얻은 요청을 합쳐 순위로 계산합니다.

```sh
python3 summarize.py etri-requests.csv
```

같은 측정기가 출력한 새 결과 파일도 직접 집계할 수 있습니다.

```sh
python3 summarize.py measurement.json
```
