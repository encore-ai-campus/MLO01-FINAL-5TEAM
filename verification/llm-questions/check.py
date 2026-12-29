"""시험 질문의 정답 형식, 분류 이름, 용도별 질문 수, 중복을 검사한다. 사용법: README.md 3장."""
import csv
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
FOLLOWS = ("follow_up", "compare")  # 바로 앞 질문이 있어야 하는 종류
SOURCES = ("llm_draft", "llm_draft_edited", "human")
TRAINING = "training"  # 사람이 표본만 확인하는 용도
MINIMUM = {
    "model_selection": dict.fromkeys(("situation", "filter", *FOLLOWS), 10),
    "final_evaluation": dict.fromkeys(("situation", "filter", *FOLLOWS), 20),
    TRAINING: {"situation": 30},
}
PARAPHRASES = 10  # 학습용 상황마다 말투만 바꾼 문장의 최소 개수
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


def paraphrase_problems(paraphrases):
    if not isinstance(paraphrases, list):
        yield "말투를 바꾼 문장이 목록이 아님"
        return
    if len(paraphrases) < PARAPHRASES:
        yield f"말투를 바꾼 문장이 {PARAPHRASES}개보다 적음"
    if not all(isinstance(text, str) and text.strip() for text in paraphrases):
        yield "말투를 바꾼 문장이 비었거나 글이 아님"


def paraphrases_of(question):
    """중복을 셀 문장. 형식이 틀린 것은 paraphrase_problems가 알린다."""
    paraphrases = question.get("paraphrases")
    return [text for text in paraphrases if isinstance(text, str)] if isinstance(paraphrases, list) else []


def question_problems(question, purpose, category_names):
    if question["kind"] != question["expected"]["intent"]:
        yield "종류와 정답의 의도가 다름"
    if question["kind"] in FOLLOWS and not question.get("previous_question"):
        yield "바로 앞 질문이 없음"
    if question["source"] not in SOURCES:
        yield "작성 출처가 정한 값이 아님"
    if purpose != TRAINING and question["human_checked"] is not True:
        yield "사람이 확인하지 않음"
    if question["kind"] not in MINIMUM.get(purpose, {}):
        yield "이 용도에 없는 종류"
    if purpose == TRAINING:
        yield from paraphrase_problems(question.get("paraphrases"))
        checked = question.get("checked_paraphrases")
        if not checked or not set(checked) <= set(range(1, len(paraphrases_of(question)) + 1)):
            yield "사람이 확인한 문장의 번호가 없거나 맞지 않음"
    elif "paraphrases" in question:
        yield "학습용이 아닌데 말투를 바꾼 문장이 있음"
    for change in question["expected"]["changes"]:
        if change["field"] == "category" and change["value"] and change["value"] not in category_names:
            yield f"분류표에 없는 이름: {change['value']}"


def find_problems(name, purpose, questions, score, category_names):
    if name != f"{purpose}.json" or purpose not in MINIMUM:
        yield f"{name}: 파일 이름과 용도가 맞지 않음"
    kinds = Counter(q["kind"] for q in questions)
    for kind, count in MINIMUM.get(purpose, {}).items():
        if kinds[kind] < count:
            yield f"{name}: {kind} 질문이 {count}개보다 적음"
    if score["value"] != 1:
        yield f"{name}: 정답이 채점에서 만점이 아님 {score}"
    for q in questions:
        for problem in question_problems(q, purpose, category_names):
            yield f"{name} {q['id']}: {problem}"


def main():
    contract = Interpretation(catalog_path=sys.argv[1])
    with open(sys.argv[1], encoding="utf-8-sig", newline="") as file:
        category_names = {row["category_ko"] for row in csv.DictReader(file)}
    problems = [f"{purpose}.json: 파일이 없음" for purpose in MINIMUM if not (HERE / f"{purpose}.json").is_file()]
    ids, texts = Counter(), Counter()
    for path in sorted(HERE.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        questions = data["questions"]
        problems += find_problems(path.name, data["purpose"], questions, check_file(contract, questions), category_names)
        ids.update(q["id"] for q in questions)
        texts.update("".join(text.split()) for q in questions for text in (q["question"], *paraphrases_of(q)))
        print(path.name, dict(Counter(q["kind"] for q in questions)), dict(Counter(q["source"] for q in questions)),
              "말투를 바꾼 문장", sum(len(paraphrases_of(q)) for q in questions))
    problems += [f"같은 번호가 두 번 있음: {qid}" for qid, count in ids.items() if count > 1]
    problems += [f"같은 질문이 두 번 있음: {text}" for text, count in texts.items() if count > 1]
    print("\n".join(problems) or "문제 없음")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
