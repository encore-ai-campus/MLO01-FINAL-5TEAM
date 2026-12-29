"""가정과 정책마다 모의 실험을 반복해 표와 그림을 만든다.

사용법: python run.py <모의 사용자 csv> <결과 폴더> [반복 횟수, 기본 20]
"""
import csv
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

import simulation as sim

COLORS = {"맥락 밴딧": "#257de0", "구간을 찾는 밴딧": "#0b8f6a", "지금 쿠폰 규칙": "#f47230", "무작위 배분": "#8a8a8a", "모두 10%": "#b0489b"}
COUPONS = (("쿠폰 없음", "#d9d9d9"), ("5%", "#8fbdf0"), ("10%", "#1f5fae"))
BINS = [f"{low:.0%}–{high:.0%}".replace("%–", "–") for low, high in zip((0.02, *sim.FINE_EDGES), (*sim.FINE_EDGES, 0.74))]


def one_run(job):
    """한 가정, 한 번의 반복. 구매 판정용 난수와 정책의 탐색용 난수를 따로 둔다."""
    source, scenario, seed = job
    probability, price = np.loadtxt(source, delimiter=",", skiprows=1).T
    users = sim.Users(probability, price, sim.SCENARIOS[scenario], np.random.default_rng([1, seed]))
    result = {}
    for name, policy in sim.POLICIES.items():
        action = policy(users, np.random.default_rng([2, seed]))
        bought, net = users.outcome(action)
        steps = np.add.reduceat(net, np.arange(0, len(net), sim.BATCH))
        late = slice(len(net) * 9 // 10, None)
        share, fine = shares(action[late], users.group[late], 3), shares(action[late], users.fine[late], len(BINS))
        result[name] = {"bought": bought.sum(), "net": net.sum(), "coupons": (action > 0).sum(),
                        "discount": (bought * price).sum() - net.sum(), "steps": np.cumsum(steps), "share": share, "fine": fine}
    return scenario, result


def shares(action, bins, size):
    """칸마다 쿠폰 없음, 5%, 10%를 고른 비율."""
    return np.array([[np.mean(action[bins == b] == a) for a in range(3)] for b in range(size)])


def write(path, header, rows):
    with open(path, "w", encoding="utf-8", newline="") as file:
        csv.writer(file, lineterminator="\n").writerows([header, *rows])


def policy_rows(scenario, runs):
    base_net = np.array([r["쿠폰 없음"]["net"] for r in runs])
    base_bought = np.array([r["쿠폰 없음"]["bought"] for r in runs])
    for name in sim.POLICIES:
        value = {key: np.array([r[name][key] for r in runs]) for key in ("bought", "net", "coupons", "discount")}
        gain = (value["net"] / base_net - 1) * 100
        yield [scenario, name, round(value["bought"].mean()), round(value["net"].mean()), round(value["discount"].mean()),
               round(value["coupons"].mean()), f"{(value['bought'] / base_bought - 1).mean() * 100:+.2f}",
               f"{gain.mean():+.2f}", f"{gain.min():+.2f}", f"{gain.max():+.2f}"]


def draw_curve(path, runs):
    """순매출의 누적 값은 정책끼리 거의 겹치므로, 쿠폰 없음과의 차이도 함께 그린다."""
    plt.rcParams.update({"font.family": "Malgun Gothic", "axes.unicode_minus": False, "font.size": 9})
    mean = {name: np.mean([r[name]["steps"] for r in runs], axis=0) / 1e6 for name in sim.POLICIES}
    rounds = np.arange(1, len(mean["쿠폰 없음"]) + 1)
    figure, axes = plt.subplots(1, 2, figsize=(9, 3.6), dpi=200)
    for name, color in COLORS.items():
        axes[0].plot(rounds, mean[name], color=color, linewidth=1.6, label=name)
        axes[1].plot(rounds, mean[name] - mean["쿠폰 없음"], color=color, linewidth=1.8, label=name)
    axes[0].set_title("누적 순매출(백만)", loc="left", fontsize=10)
    axes[1].set_title("쿠폰 없음과 비교한 누적 순매출 차이(백만)", loc="left", fontsize=10)
    axes[1].axhline(0, color="#444444", linewidth=0.8)
    for ax in axes:
        ax.set_xlabel(f"학습 회차(한 회차 = 세션 {sim.BATCH:,}개)")
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(axis="y", color="#e7e7e7")
    axes[0].legend(frameon=False, fontsize=8)
    figure.text(0.01, 0.005, "정한 가정 아래의 시뮬레이션이며 실제 쿠폰 효과가 아니다.", fontsize=7.5, color="#666666")
    figure.tight_layout(rect=(0, 0.03, 1, 1))
    figure.savefig(path)


def found_rows(scenario, runs):
    """칸마다 구간을 찾는 밴딧의 선택과 정답. 맞힌 횟수는 가장 많이 고른 쿠폰이 정답과 같은 반복의 수이고, 한 칸에 정답이 둘이거나 세션이 없으면 비운다."""
    picked = np.array([r["구간을 찾는 밴딧"]["fine"] for r in runs])
    best = runs[0]["정답을 아는 최선"]["fine"]
    right = (picked.argmax(axis=2) == best.argmax(axis=1)).sum(axis=0)
    for b, name in enumerate(BINS):
        answer = " / ".join(COUPONS[a][0] for a in range(3) if best[b, a] > 0)
        yield [scenario, name, *(f"{100 * v:.1f}" for v in picked[:, b].mean(axis=0)), answer, right[b] if (best[b] > 0).sum() == 1 else ""]


def draw_range(path, runs, scenarios):
    """구간을 찾는 밴딧이 마지막 10% 세션에서 칸마다 고른 쿠폰의 비율."""
    figure, axes = plt.subplots(1, len(scenarios), figsize=(9, 3.8), dpi=200, sharey=True)
    for ax, (scenario, title) in zip(axes, scenarios.items()):
        share = 100 * np.mean([r["구간을 찾는 밴딧"]["fine"] for r in runs[scenario]], axis=0)
        bottom = np.zeros(len(BINS))
        for a, (name, color) in enumerate(COUPONS):
            ax.bar(BINS, share[:, a], bottom=bottom, color=color, label=name, width=0.82, edgecolor="white", linewidth=0.8)
            bottom += share[:, a]
        ax.set_title(title, loc="left", fontsize=10)
        ax.set_xlabel("구매 확률")
        ax.tick_params(axis="x", rotation=55, labelsize=8)
        ax.spines[["top", "right"]].set_visible(False)
    axes[0].set_ylabel("고른 비율(%)")
    figure.legend(*axes[0].get_legend_handles_labels(), loc="upper right", ncols=3, frameon=False, fontsize=8)
    figure.text(0.01, 0.005, "정한 가정 아래의 시뮬레이션이며 실제 쿠폰 효과가 아니다.", fontsize=7.5, color="#666666")
    figure.tight_layout(rect=(0, 0.03, 1, 0.94))
    figure.savefig(path)


def main():
    source, out, repeat = sys.argv[1], Path(sys.argv[2]), int((sys.argv[3:] or [20])[0])
    out.mkdir(parents=True, exist_ok=True)
    jobs = [(source, scenario, seed) for scenario in sim.SCENARIOS for seed in range(repeat)]
    runs = {scenario: [] for scenario in sim.SCENARIOS}
    with ProcessPoolExecutor(6) as pool:
        for scenario, result in pool.map(one_run, jobs):
            runs[scenario].append(result)
    write(out / "policies.csv", ["가정", "정책", "구매 수", "순매출", "할인액", "쿠폰 수", "구매 수 증감(%)", "순매출 증감(%)",
                                 "순매출 증감 최소(%)", "순매출 증감 최대(%)"],
          [row for scenario in runs for row in policy_rows(scenario, runs[scenario])])
    write(out / "bandit_choice.csv", ["가정", "사용자 묶음", "쿠폰 없음(%)", "5%(%)", "10%(%)"],
          [[scenario, sim.GROUPS[g], *(f"{100 * np.mean([r['맥락 밴딧']['share'][g, a] for r in rs]):.1f}" for a in range(3))]
           for scenario, rs in runs.items() for g in range(3)])
    write(out / "found_range.csv", ["가정", "구매 확률", "쿠폰 없음(%)", "5%(%)", "10%(%)", "정답", f"맞힌 횟수({repeat}번 중)"],
          [row for scenario in runs for row in found_rows(scenario, runs[scenario])])
    names = list(sim.POLICIES)
    write(out / "learning_curve.csv", ["학습 회차", *names],
          [[i + 1, *(round(v) for v in step)] for i, step in enumerate(
              np.column_stack([np.mean([r[n]["steps"] for r in runs["기준 가정"]], axis=0) for n in names]))])
    draw_curve(out / "learning_curve.png", runs["기준 가정"])
    draw_range(out / "found_range.png", runs, {"기준 가정": "쿠폰이 잘 듣는 구간을 10–30%로 가정",
                                               "잘 듣는 구간이 6–15%": "쿠폰이 잘 듣는 구간을 6–15%로 가정"})
    probability, price = np.loadtxt(source, delimiter=",", skiprows=1).T
    group = sim.groups_of(probability)
    write(out / "users.csv", ["사용자 묶음", "세션 수", "평균 구매 확률(%)", "평균 가격"],
          [[name, (group == g).sum(), f"{100 * probability[group == g].mean():.2f}", f"{price[group == g].mean():.1f}"]
           for g, name in enumerate(sim.GROUPS)])


if __name__ == "__main__":
    main()
