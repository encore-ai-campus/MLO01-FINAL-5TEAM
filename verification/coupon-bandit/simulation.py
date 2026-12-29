"""쿠폰에 반응하는 모의 사용자와 쿠폰 정책. 계산만 하고 파일은 읽거나 쓰지 않는다."""
import numpy as np

DISCOUNTS = np.array([0.0, 0.05, 0.10])  # 쿠폰 없음, 5%, 10%
EDGES = (0.10, 0.30)  # 서비스의 쿠폰 구간: 10% 이상 30% 미만
GROUPS = ("구경만 함(10% 미만)", "망설임(10% 이상 30% 미만)", "어차피 살 사람(30% 이상)")
# 구간을 찾는 밴딧이 보는 칸. 가정한 경계 15%는 일부러 칸의 경계와 어긋나게 두었다.
FINE_EDGES = (0.05, 0.06, 0.07, 0.08, 0.10, 0.12, 0.14, 0.16, 0.20, 0.25, 0.30, 0.40)
BATCH = 1000  # 학습 한 회차의 세션 수

# 쿠폰을 받았을 때 오르는 구매 확률. 줄은 GROUPS, 칸은 DISCOUNTS 순서다. 측정값이 아니라 가정이다.
BASE = np.array([[0, 0.003, 0.005], [0, 0.02, 0.04], [0, 0.005, 0.01]])
# 가정마다 (상승 폭, 상승 폭이 갈리는 구매 확률)
SCENARIOS = {
    "기준 가정": (BASE, EDGES),
    "쿠폰 효과 0": (BASE * 0, EDGES),
    "효과 절반": (BASE * 0.5, EDGES),
    "효과 두 배": (BASE * 2, EDGES),
    "구경만 하는 사용자가 반응": (BASE[[1, 0, 2]], EDGES),
    "잘 듣는 구간이 6–15%": (BASE, (0.06, 0.15)),
}


def groups_of(probability):
    return np.digitize(probability, EDGES)


class Users:
    """세션 하나가 사용자 한 명이다. 같은 사용자가 같은 쿠폰을 받으면 어떤 정책에서도 결과가 같다."""

    def __init__(self, probability, price, assumption, purchase_rng):
        lift, edges = assumption
        self.price = price
        self.group = groups_of(probability)
        self.fine = np.digitize(probability, FINE_EDGES)
        self.chance = np.clip(probability[:, None] + lift[np.digitize(probability, edges)], 0, 1)
        self.bought = purchase_rng.random(len(price))[:, None] < self.chance
        self.net = self.bought * price[:, None] * (1 - DISCOUNTS)

    def outcome(self, action):
        rows = np.arange(len(action))
        return self.bought[rows, action], self.net[rows, action]


def no_coupon(users, _rng):
    return np.zeros(len(users.price), dtype=int)


def always_ten(users, _rng):
    return np.full(len(users.price), 2)


def current_rule(users, _rng):
    return np.where(users.group == 1, 2, 0)


def uniform(users, rng):
    return rng.integers(0, 3, len(users.price))


def bandit(users, rng):
    """구매 확률 구간마다 쿠폰별 평균 순매출을 배우는 톰프슨 샘플링. 고른 쿠폰의 결과만 본다."""
    count, total, square = np.zeros((3, 3)), np.zeros((3, 3)), np.zeros((3, 3))
    action = np.empty(len(users.price), dtype=int)
    for start in range(0, len(action), BATCH):
        part = slice(start, start + BATCH)
        group = users.group[part]
        action[part] = _sample(count, total, square, group, rng)
        reward = users.net[part][np.arange(len(group)), action[part]]
        for table, value in ((count, 1), (total, reward), (square, reward**2)):
            np.add.at(table, (group, action[part]), value)
    return action


def bandit_by_purchase(users, rng):
    """세 구간은 그대로 두고, 순매출 대신 구매 확률을 배우는 밴딧."""
    return _learn_purchase(users, users.group, rng)


def bandit_finding_range(users, rng):
    """잘게 나눈 칸마다 쿠폰을 골라, 쿠폰을 줄 구간을 스스로 찾는 밴딧."""
    return _learn_purchase(users, users.fine, rng)


def best_known(users, _rng):
    """가정한 상승 폭을 모두 아는 경우의 최선. 밴딧이 넘을 수 없는 기준이다."""
    return (users.chance * (1 - DISCOUNTS)).argmax(axis=1)


def _learn_purchase(users, bins, rng):
    """칸과 쿠폰마다 구매 확률을 배우고, 할인율을 곱해 가장 큰 쿠폰을 고른다. 가격이 흔들어도 배움이 흔들리지 않는다."""
    bought, missed = np.ones((2, bins.max() + 1, 3))
    action = np.empty(len(bins), dtype=int)
    for start in range(0, len(bins), BATCH):
        part = slice(start, start + BATCH)
        seen = bins[part]
        action[part] = (rng.beta(bought[seen], missed[seen]) * (1 - DISCOUNTS)).argmax(axis=1)
        result = users.bought[part][np.arange(len(seen)), action[part]]
        np.add.at(bought, (seen, action[part]), result)
        np.add.at(missed, (seen, action[part]), ~result)
    return action


def _sample(count, total, square, group, rng):
    """평균의 불확실한 정도만큼 흔들어 가장 큰 쿠폰을 고른다. 자료가 적거나 구매가 없던 구간은 무작위로 고른다."""
    choice = rng.integers(0, 3, len(group))
    ready = ((count >= 100) & (total > 0)).all(axis=1)
    n = np.maximum(count, 1)
    mean = total / n
    error = np.sqrt(np.maximum(square / n - mean**2, 0) / n)
    draw = mean[group] + error[group] * rng.standard_normal((len(group), 3))
    return np.where(ready[group], draw.argmax(axis=1), choice)


POLICIES = {"맥락 밴딧": bandit, "밴딧(구매 확률 학습)": bandit_by_purchase, "구간을 찾는 밴딧": bandit_finding_range,
            "지금 쿠폰 규칙": current_rule, "무작위 배분": uniform,
            "쿠폰 없음": no_coupon, "모두 10%": always_ten,
            "정답을 아는 최선": best_known}
