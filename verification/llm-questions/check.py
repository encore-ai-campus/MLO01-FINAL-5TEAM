"""시험 질문의 정답 형식, 분류 이름, 중복을 검사한다. 사용법: README.md 3장."""
import csv
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
FOLLOWS = ("follow_up", "compare")  # 바로 앞 질문이 있어야 하는 종류
SOURCES = ("llm_draft", "llm_draft_edited", "human")
sys.path.insert(0, str(HERE.parents[1]))

from ml.llm.generation import Interpretation
from ml.llm.scoring import score_categories


def check_file(contract, questions):
    """형식이 틀리면 예외로 멈춘다. 정답으로 채점한 전체 정답 비율을 돌려준다."""
    answers = {q["id"]: json.dumps(q["expected"], ensure_ascii=False) for q in questions}
    for answer in answers.values():
        contract.validate(answer)
    situations = [q for q in questions if q["kind"] == "situation"]
    batch = {
        "questions": {q["id"]: {"required": q["required"], "optional": q["optional"]} for q in situations},
        "models": {"expected": {q["id"]: answers[q["id"]] for q in situations}},
    }
    return score_categories(contract, json.dumps(batch, ensure_ascii=False))["models"]["expected"]["exact_match_rate"]


def question_problems(question, category_names):
    if question["kind"] != question["expected"]["intent"]:
        yield "종류와 정답의 의도가 다름"
    if question["kind"] in FOLLOWS and not question.get("previous_question"):
        yield "바로 앞 질문이 없음"
    if question["source"] not in SOURCES:
        yield "작성 출처가 정한 값이 아님"
    if question["human_checked"] is not True:
        yield "사람이 확인하지 않음"
    for change in question["expected"]["changes"]:
        if change["field"] == "category" and change["value"] and change["value"] not in category_names:
            yield f"분류표에 없는 이름: {change['value']}"


def find_problems(name, questions, score, category_names):
    if len({q["id"] for q in questions}) != len(questions):
        yield f"{name}: 번호가 겹침"
    if score["value"] != 1:
        yield f"{name}: 정답이 채점에서 만점이 아님 {score}"
    for q in questions:
        for problem in question_problems(q, category_names):
            yield f"{name} {q['id']}: {problem}"


def main():
    contract = Interpretation(catalog_path=sys.argv[1])
    with open(sys.argv[1], encoding="utf-8-sig", newline="") as file:
        category_names = {row["category_ko"] for row in csv.DictReader(file)}
    problems, texts = [], Counter()
    for path in sorted(HERE.glob("*.json")):
        questions = json.loads(path.read_text(encoding="utf-8"))["questions"]
        problems += find_problems(path.name, questions, check_file(contract, questions), category_names)
        texts.update(q["question"] for q in questions)
        print(path.name, dict(Counter(q["kind"] for q in questions)), dict(Counter(q["source"] for q in questions)))
    problems += [f"같은 질문이 두 번 있음: {text}" for text, count in texts.items() if count > 1]
    print("\n".join(problems) or "문제 없음")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
