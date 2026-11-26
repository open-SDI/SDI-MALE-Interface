# check-18 창고 점검 미션 연동 시험

`check-18.json`은 NGINX 워크로드 두 개가 어떻게 변환되고 어디에 배치되는지, Pod가 기동하는지 확인하는 예시 번들입니다. 네임스페이스 `sdi-lab`과 장치 `cart-17`은 예시 값입니다.

## 이미지 참조와 최종 번들

두 워크로드는 같은 이미지를 사용합니다.

```text
docker.io/library/nginx@sha256:8eb2b5540eae779603cc3db84b3986a15ecb5308b54303146eee9837c137b51a
```

이번 공개망 시험에서는 위 Docker Hub 참조를 사용합니다. 이 이미지 참조의 amd64 및 arm64 버전은 NGINX 1.30.8입니다. riscv64 버전은 1.30.7입니다.

폐쇄망 통합 시에는 같은 이미지를 내부 레지스트리에 등록해 사용합니다. KETI가 내부 이미지 경로를 알려주면 ETRI가 그 경로와 같은 이미지 digest를 최종 번들에 반영합니다. 반입용 이미지 파일이 필요하면 ETRI가 별도로 전달합니다.

KETI가 시험 네임스페이스와 사용 가능한 장치 ID를 알려주시면 ETRI가 최종 번들에 반영합니다. 네임스페이스가 바뀌면 ETRI는 해당 네임스페이스와 대상 이름으로 기본 `bundleId`를 다시 생성합니다.

## 검증 후 적용

KETI 운영자는 시험망의 브리지에 접근할 수 있는 호스트에서 실행합니다. 전송에는 `ansible-playbook`(ansible-core 2.14 이상)이 필요합니다. 아래 예시는 플레이북이 있는 이 디렉터리에서 실행합니다. ETRI가 보낸 최종 번들을 `check-18.final.json`으로 저장하고 `API_BASE_URL`에 브리지 주소와 포트를 설정합니다.

먼저 검증만 호출합니다.

```sh
ansible-playbook ./send_bundle.yml -e sdi_bundle_path=check-18.final.json \
  -e "sdi_bridge_url=${API_BASE_URL:?브리지 주소를 지정하세요}" -e sdi_render_only=true
```

양측이 검증 결과와 경고를 확인하고 적용에 동의하면, 같은 최종 파일로 위 명령에서 `-e sdi_render_only=true`를 빼고 실행합니다. 플레이북은 다시 검증한 뒤 성공한 경우에만 적용합니다. 적용 요청이 타임아웃되거나 일부만 적용됐으면 시험망의 리소스 상태부터 확인합니다.

| 대상 | 요청 | KETI에서 확인할 결과 |
|---|---|---|
| `rack-reader` | C 등급, 지정 장치 고정 | 유효 등급과 실제 장치, Pod Ready 여부 |
| `lane-reader` | B 등급을 하한으로 요청, 유연 배치 | 유효 등급과 플랫폼이 선택한 위치, Pod Ready 여부 |

렌더 응답이 리소스 요약만 제공하면 `missionType`, `missionAtomicity`, `placement`, `targetDevice`, `missionRequirements`를 변환 리소스나 배치 기록에서 확인할 수 있는 범위로 공유해 주시면 됩니다. 플랫폼 내부에서만 사용하거나 관찰할 수 없는 항목은 그렇게 표시해 주시면 됩니다. ETRI가 이를 원본 요청과 대조합니다. 상태 비교에는 `MaleWorkload.status.conditions`를 사용하며, Pod Ready 여부는 해당 Deployment의 준비된 복제본 수로도 확인할 수 있습니다.
