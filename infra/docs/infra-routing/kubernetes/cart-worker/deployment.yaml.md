# 장바구니 워커 Deployment

| 항목 | 내용 |
|---|---|
| 경로 | [deployment.yaml](../../../../srcs/kubernetes/cart-worker/deployment.yaml) |
| 시그니처 | `Deployment/cart-worker` |
| 파라미터 | 파드 1개, `Recreate`, CPU `250m`, 메모리 `100Mi`, Secret `frontend-env`, 이미지 다운로드 Secret `team5-dockerhub` · 종료 유예 90초 |
| 호출 | Django 이미지에서 `python manage.py run_cart_worker` 실행 |
| 기능 | PostgreSQL에 커밋된 장바구니 행동을 읽어 Redis에 반영한다. 단일 복제본을 Recreate로 교체하며 워커 종료에 시간을 준다. |
