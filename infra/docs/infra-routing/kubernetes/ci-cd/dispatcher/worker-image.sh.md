# kubernetes/ci-cd/dispatcher/worker-image.sh

| 항목 | 내용 |
|---|---|
| 경로 | [worker-image.sh](../../../../../srcs/kubernetes/ci-cd/dispatcher/worker-image.sh) |
| 시그니처 | `<module>` |
| 파라미터 | `$1` · `$2` · `$file` · `$source_file` |
| 호출 | `docker run` · `python3` · `exit` |
| 기능 | 배포 후보의 이미지 ID로 격리된 컨테이너에서 워커 코드 한 파일을 읽는다. 체크아웃 원본과 줄바꿈 정규화 후 비교하며 비어 있거나 다른 파일은 거부한다. |
