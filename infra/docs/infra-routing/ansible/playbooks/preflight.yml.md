# VM 접속·사양 점검

| 항목 | 내용 |
|---|---|
| 경로 | [preflight.yml](../../../../srcs/ansible/playbooks/preflight.yml) |
| 시그니처 | 선택한 인벤토리의 `all` 호스트를 점검한다. `--limit`로 그룹이나 호스트를 지정할 수 있다. |
| 파라미터 | `expected_vcpus`, `expected_memory_gib`는 필수다. 실제 짧은 호스트명이 인벤토리 이름과 다르면 `expected_hostname`을 지정한다. `preflight_memory_tolerance_pct`는 OS에 표시되는 RAM의 하향 허용 오차이며 기본값은 5다. |
| 호출 | `ansible.builtin.setup`으로 사양을 조회하고 `df`와 `sudo id -u`를 실행한다. |
| 기능 | 실제 호스트명·vCPU·메모리를 기대값과 비교하고 루트 디스크 전체·사용 가능 용량을 GiB로 출력한다. 접속 실패와 권한 상승 실패는 각각 해당 단계에 표시된다. |
