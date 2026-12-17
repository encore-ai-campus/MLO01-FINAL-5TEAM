# 검증·시연 절차 파일 쓰는 법

## 1. 한눈에 보기

1. **파일 두 가지를 PR로 올림**
   - 실행 절차 파일(`plan.json`)과 판정 스크립트(`judge.py`, 시험 `test_judge.py`)를 함께 올린다.
   - 병합된 절차 파일의 명령만 Hermes가 공용 환경에서 실행한다.
2. **올리기 전에 점검**
   - `python harness/verify_plan_check.py verification/<태스크 번호>/plan.json`
   - 문제가 있으면 줄마다 이유가 나온다. 문제 없음이 나올 때까지 고친다.
3. **점검은 완벽하지 않음**
   - 명령 문자열을 훑는 검사라 우회할 수 있다.
   - 실제 차단은 공용 환경에 붙는 실행 계정의 권한이 한다.

## 2. 파일 위치

1. **`verification/<태스크 번호>/`에 모아 둠**
   - 저장소 맨 위 `verification/` 폴더 아래 태스크 번호 폴더를 만든다.
   - 예: `verification/MLO-123/plan.json`
2. **한 폴더에 담는 파일**

| 파일 | 내용 |
|---|---|
| `plan.json` | 실행 절차 |
| `judge.py` | 결과값 판정 |
| `test_judge.py` | 판정 스크립트 시험 |
| 측정 스크립트 | 단계에서 쓰는 스크립트(있을 때) |

3. **폴더 이름이 태스크 번호와 같아야 함**
   - 서비스 코드 폴더와 섞이지 않고, PR 검사가 이 경로만 보면 된다.
   - 판정 스크립트 경로도 같은 폴더 아래여야 한다.

## 3. 절차 파일 칸

1. **기본 칸**

| 칸 | 값 |
|---|---|
| `task` | 태스크 번호 |
| `targets` | `cluster`, `storage_vm`, `training_ec2` 중 하나 이상 |
| `kind` | `test`(시험), `retrain`(재학습), `load`(부하 시험) |
| `affects_service` | 서비스에 영향을 주면 `true` |
| `night_only` | 밤(22시–8시)에만 실행하면 `true` |
| `reserve_minutes` | 예약 길이(분) |
| `namespace` | 시험용 공간 이름(클러스터를 쓸 때) |

2. **`steps`: 실행 단계 목록**
   - 칸은 `name`, `command`, `timeout_sec`(시간 상한, 초), `result_file`(결과 파일)이다.
   - 위에서 아래로 차례로 실행한다.
3. **`cleanup`: 정리 단계 목록**
   - 칸은 `name`, `command`, `timeout_sec`이다.
   - 실행이 실패하거나 시간 상한에 걸려도 실행한다.
4. **`judge`: 판정 설정**
   - `script`와 `test`는 판정 스크립트와 그 시험 파일의 경로다.
   - `criteria`는 완료 기준 항목별 기준값 목록이다. 칸은 `id`, `metric`, `op`, `value`다.
   - `op`는 `>=`, `<=`, `>`, `<`, `==`, `!=` 중 하나다.

예시 파일은 `harness/templates/verification_plan.example.json`이다.

1. **예시 안의 경로**
   - `infra/srcs/kubernetes/backend/`는 저장소에 있는 백엔드 배포 파일 폴더다.
   - `verification/MLO-000/measure_latency.py`는 자리표시다. 담당자가 태스크 폴더에 측정 스크립트를 직접 쓴다.

## 4. 점검 항목

1. **필수 칸과 값 종류**
   - 위 칸이 모두 있고, `targets`와 `kind`가 정해진 값인지 본다.
2. **시간 상한**
   - 모든 단계에 상한이 있고 한 단계 1800초 이하여야 한다.
   - 예약 길이는 240분 이하이고, 단계와 정리 단계 상한을 모두 더한 값 이상이어야 한다.
3. **정리 단계**
   - 정리 단계가 하나 이상 있어야 한다.
4. **금지 명령**
   - 아래 명령은 절차 파일에 쓸 수 없다.

| 금지 | 이유 |
|---|---|
| `DROP`, `TRUNCATE` | 데이터 삭제 |
| `kubectl drain`, `cordon`, `taint`, 노드 삭제 | 노드 설정 변경 |
| `aws ec2 terminate-instances` | EC2는 켜기·끄기만 허용 |
| `aws s3 rm`, `rb` | 저장소 데이터 삭제 |
| `rm -r` (`/tmp/verify-` 밖) | 데이터 경로 삭제 |
| `bash -c`, `eval`, `$(…)` | 검사로 내용을 볼 수 없음 |

5. **시험용 공간 밖은 바꾸지 않음**
   - 클러스터를 바꾸는 `kubectl`·`helm` 명령은 `-n`으로 시험용 공간을 적어야 한다.
   - 시험용 공간 이름은 `verify-`로 시작하며, `plan.json`의 `namespace`와 같아야 한다.
   - 서비스 공간은 `get`, `describe`, `logs`, `top` 같은 읽기만 쓴다.
6. **서비스 영향은 밤에만**
   - `affects_service`가 `true`이면 `night_only`도 `true`여야 한다.
   - 부하 시험(`load`)은 항상 서비스 영향으로 쓴다.
7. **판정 스크립트와 시험 파일**
   - 두 파일이 실제로 있어야 하고, `criteria`가 비어 있으면 안 된다.

## 5. 판정 스크립트 쓰는 법

1. **입력과 출력**
   - 입력은 결과 파일이 모인 폴더 경로 하나다. 실행 인자로 받는다.
   - 출력은 기준 항목 `id`마다 결과를 담은 JSON이다.
2. **세 가지 판정**
   - `충족`: 결과값이 기준을 만족한다.
   - `미충족`: 결과값이 기준을 만족하지 않는다.
   - `미확인`: 결과 파일이 없거나 값을 읽을 수 없다.
   - 하나라도 미충족·미확인이면 완료로 바꾸지 않고 담당자에게 넘긴다.
3. **계산과 파일 읽기 분리**
   - 값과 기준을 비교하는 함수는 파일을 읽지 않는 순수 함수로 둔다.
   - 파일 읽기는 바깥 함수가 한다.
4. **가짜 결과로 시험**
   - `test_judge.py`에 충족, 미충족, 미확인 경우를 각각 가짜 결과로 시험한다.
   - PR 검사는 이 시험을 돌리지 않는다. 담당자가 준비 PR을 올리기 전에 직접 돌린다.
   - 실행: `python -m pytest verification/<태스크 번호>/test_judge.py`
   - 통과한 결과(통과 개수)를 PR 설명에 붙여 검토자가 확인할 수 있게 한다.

```python
import operator


def judge(values, criteria):
    """values: {지표 이름: 값}. 기준 항목마다 충족·미충족·미확인을 돌려준다."""
    ops = {"<=": operator.le, ">=": operator.ge, "<": operator.lt,
           ">": operator.gt, "==": operator.eq, "!=": operator.ne}
    out = {}
    for c in criteria:
        got = values.get(c["metric"])
        if got is None:
            out[c["id"]] = {"status": "미확인", "value": None}
        else:
            ok = ops[c["op"]](got, c["value"])
            out[c["id"]] = {"status": "충족" if ok else "미충족", "value": got}
    return out
```

## 6. 쓸 때 지킬 것

1. **주소와 비밀값은 적지 않음**
   - 클러스터 주소, 토큰, 비밀번호는 명령에 직접 쓰지 않는다.
   - 환경 변수 이름만 적는다. 예: `--token-env RECOMMEND_API_TOKEN`
2. **막히면 절차를 고쳐 다시 PR**
   - 실행 중 막혀도 Hermes가 파일에 없는 명령을 임의로 쓰지 않는다.
   - 절차 파일을 고쳐 다시 PR로 올린다.
3. **예약 길이는 넉넉하게**
   - 단계 상한의 합이 곧 최소 길이다.
   - 시간이 지나면 예약은 자동으로 풀린다.
