"""대화형 추천 근거 검사: 검사마다 통과 예와 실패 예를 하나 이상 둔다."""
import copy
import unittest

from libs.llm import evidence_check as ec

AT = "2019-11-20T03:00:00.000Z"


def fact(evidence_id, kind, label, shown, expressions):
    value, unit = shown
    return {"evidence_id": evidence_id, "kind": kind, "label": label,
            "datum": {"type": "number", "value": value, "unit": unit,
                      "value_num": float(value), "value_max": None},
            "source_version": "v1", "cutoff_utc": None if kind == "attribute" else AT,
            "allowed_expressions": expressions}


LIGHT = {"product_id": "1001", "category_key": "computers.notebook", "facts": [
    fact("e1", "attribute", "무게", ("1.2", "kg"), ["{값}{단위}로 가벼운", "가벼워요"]),
    fact("e2", "sales_rank", "판매 순위", ("3", "위"), ["많이 팔린"])]}
# 보고 나서 사는 비율이 낮아 서버가 "많이 사는"을 허용하지 않은 상품
LOW = {"product_id": "1002", "category_key": "computers.notebook", "facts": [
    fact("e3", "view_to_purchase", "보고 나서 사는 비율", ("0.4", "%"),
         ["본 뒤 사는 비율이 {값}{단위}예요"])]}
BARE = {"product_id": "1003", "category_key": None, "facts": []}
EVIDENCE = {"schema_version": "evidence.v1", "request_at_utc": AT, "intent": "filter",
            "products": [LIGHT, LOW, BARE]}


def change(field, value, operator="eq", **more):
    return {"field": field, "name": None, "action": "set", "operator": operator,
            "value": value, "upper": None, "unit": None, **more}


CONDITIONS = ec.describe_conditions([
    change("category", "노트북"), change("attribute", "가벼운", name="무게"),
    change("brand", "삼성", "neq"), change("price", "500", "lte")])


def reason(text, evidence_id="e1", product_id="1001"):
    return {"product_id": product_id, "evidence_id": evidence_id, "text": text}


def answer(*reasons, intro="가벼운 노트북을 골랐어요."):
    return ec.build_answer(EVIDENCE, {"intro": intro, "reasons": list(reasons)}, CONDITIONS)


class ReasonTest(unittest.TestCase):
    def check(self, text, evidence_id="e1", product=LIGHT):
        return ec.check_reason(product, reason(text, evidence_id))

    def test_evidence_of_the_product_passes(self):
        self.assertIsNone(self.check("많이 팔린 상품이에요.", "e2"))

    def test_evidence_of_another_product_fails(self):
        self.assertEqual(self.check("가벼워요.", "e3"), ec.EVIDENCE_NOT_IN_PRODUCT)

    def test_reason_matching_the_evidence_passes(self):
        self.assertIsNone(self.check("본 뒤 사는 비율이 {값}{단위}예요.", "e3", LOW))

    def test_many_buyers_claim_with_low_ratio_fails(self):
        self.assertEqual(self.check("보고 나서 많이 사는 상품이에요.", "e3", LOW), ec.REASON_MISMATCH)

    def test_expression_of_another_evidence_fails(self):
        self.assertEqual(self.check("많이 팔린 상품이에요.", "e1"), ec.REASON_MISMATCH)

    def test_allowed_expression_passes_with_different_spacing(self):
        self.assertIsNone(self.check("많이팔린 제품입니다", "e2"))

    def test_exaggeration_outside_allowed_expression_fails(self):
        self.assertEqual(self.check("압도적으로 인기 있는 상품이에요.", "e2"), ec.EXPRESSION_NOT_ALLOWED)
        self.assertEqual(self.check("압도적으로 많이 팔린 상품이에요.", "e2"), ec.EXPRESSION_NOT_ALLOWED)

    def test_negated_expression_fails(self):
        self.assertEqual(self.check("안 가벼워요.", "e1"), ec.EXPRESSION_NOT_ALLOWED)

    def test_sentence_without_any_allowed_expression_fails(self):
        self.assertEqual(self.check("추천 상품이에요.", "e1"), ec.EXPRESSION_NOT_ALLOWED)

    def test_common_ways_to_recommend_pass(self):
        product = {**LIGHT, "facts": [
            fact("e1", "attribute", "무게", ("1.2", "kg"), ["가벼운", "무게 {값}{단위}"])]}
        for text in ("가벼운 제품이라 추천해요", "가벼운 상품이라서 추천드려요", "가벼운 상품이라 골랐어요",
                     "가벼운 모델이니 추천해요", "무게 {값}{단위}라서 추천해요",
                     "가벼운 상품들이라 추천해 드리겠습니다", "가벼운 제품이니까 소개해 드려요",
                     "가벼운 제품이므로 추천합니다", "가벼운 모델이어서 골랐습니다"):
            with self.subTest(text=text):
                self.assertIsNone(self.check(text, product=product))

    def test_recommending_with_an_unsupported_claim_fails(self):
        product = {**LIGHT, "facts": [
            fact("e1", "attribute", "무게", ("1.2", "kg"), ["가벼운", "무게 {값}{단위}"])]}
        for text, failed in (("가벼운 제품이라 최고예요", ec.EXPRESSION_NOT_ALLOWED),
                             ("가벼운 제품이라 인기예요", ec.EXPRESSION_NOT_ALLOWED),
                             ("가벼운 제품이라 저렴해요", ec.REASON_MISMATCH),
                             ("가벼운 제품이 아니라 추천해요", ec.EXPRESSION_NOT_ALLOWED),
                             ("가벼운 제품만 추천해요", ec.EXPRESSION_NOT_ALLOWED),
                             ("추천 상품이라 가벼운 제품이에요", ec.EXPRESSION_NOT_ALLOWED),
                             ("가벼운 제품이므로.", ec.EXPRESSION_NOT_ALLOWED),
                             ("가벼운 제품이라", ec.EXPRESSION_NOT_ALLOWED)):
            with self.subTest(text=text):
                self.assertEqual(self.check(text, product=product), failed)

    def test_blank_for_the_number_passes(self):
        self.assertIsNone(self.check("{값}{단위}로 가벼운 상품이에요."))

    def price_change(self, text, *expressions):
        facts = [fact("e1", "price_change", "가격 변화", ("10", "원"), list(expressions))]
        return self.check(text, product={**LIGHT, "facts": facts})

    def test_price_change_amount_passes(self):
        for text in ("가격이 {값}{단위} 내려갔어요", "가격이 {값} {단위} 내려갔어요", "가격이 내려갔어요"):
            with self.subTest(text=text):
                self.assertIsNone(self.price_change(text, "가격이", "{값} {단위}", "내려갔어요"))

    def test_price_change_amount_written_as_a_price_fails(self):
        for text in ("가격이 {값}{단위}으로 내려갔어요", "가격이 {값}{단위}에서 내려갔어요",
                     "가격이 {값}{단위}이고 내려갔어요", "{값}{단위} 상품이고 가격이 내려갔어요"):
            for expressions in (("가격이", "{값}{단위}", "내려갔어요"), ("가격이 {값}{단위}", "{값}{단위}", "가격이", "내려갔어요")):
                with self.subTest(text=text, expressions=expressions):
                    self.assertEqual(self.price_change(text, *expressions), ec.MISUSED_NUMBER)

    def test_price_change_wording_given_by_the_server_passes(self):
        self.assertIsNone(self.price_change("가격이 {값}{단위}만큼 내려갔어요", "가격이 {값}{단위}만큼 내려갔어요"))

    def test_price_change_with_the_unit_written_out_is_checked(self):
        for text, failed in (("가격이 {값}원 내려갔어요", None), ("가격이 {값}원 올랐어요", None),
                             ("가격이 {값}원만큼 내려갔어요", None),
                             ("가격이 {값}원으로 내려갔어요", ec.MISUSED_NUMBER),
                             ("가격이 {값}원으로 올랐어요", ec.MISUSED_NUMBER),
                             ("{값}원 상품이고 가격이 내려갔어요", ec.MISUSED_NUMBER)):
            with self.subTest(text=text):
                got = self.price_change(text, "가격이", "{값}원", "{값}원 상품", "만큼", "내려갔어요", "올랐어요")
                self.assertEqual(got, failed)

    def test_value_repeated_with_and_without_the_unit_fails(self):
        for text in ("{값}{값}{단위}로 가벼워요", "{값}{단위} {값} 가벼워요"):
            with self.subTest(text=text):
                product = {**LIGHT, "facts": [fact("e1", "attribute", "무게", ("1.2", "kg"), ["{값}", "{값}{단위}", "가벼워요"])]}
                self.assertEqual(self.check(text, product=product), ec.MISUSED_NUMBER)

    def test_repeated_blank_fails(self):
        self.assertEqual(self.price_change("가격이 {값}{단위}{값}{단위} 내려갔어요", "가격이", "{값}{단위}", "내려갔어요"),
                         ec.MISUSED_NUMBER)

    def test_number_written_by_llm_fails(self):
        for text in ("1.2kg로 가벼워요.", "③ 가벼워요.", "가벼워요 1001"):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), ec.DIRECT_NUMBER)

    def test_blank_outside_allowed_expression_fails(self):
        self.assertEqual(self.check("{값} 많이 팔린 상품이에요.", "e2"), ec.EXPRESSION_NOT_ALLOWED)


class ConditionTest(unittest.TestCase):
    def test_intro_with_applied_conditions_passes(self):
        for text in ("가벼운 노트북을 골랐어요.", "삼성 말고 500 이하 노트북을 찾았어요."):
            with self.subTest(text=text):
                self.assertIsNone(ec.check_intro(text, CONDITIONS))

    def test_intro_that_reverses_an_exclusion_fails(self):
        self.assertEqual(ec.check_intro("삼성 노트북을 골랐어요.", CONDITIONS), ec.EXPRESSION_NOT_ALLOWED)

    def test_intro_that_changes_the_price_reference_fails(self):
        conditions = ec.describe_conditions([
            change("brand", "삼성"), change("price", None, "lower_than_reference")])
        self.assertIsNone(ec.check_intro("기준 상품보다 저렴한 삼성 상품을 골랐어요.", conditions))
        for text in ("삼성보다 저렴한 상품을 골랐어요.", "삼성보다 더 싼 상품이에요."):
            with self.subTest(text=text):
                self.assertEqual(ec.check_intro(text, conditions), ec.EXPRESSION_NOT_ALLOWED)

    def test_intro_that_makes_one_condition_the_cause_of_another_fails(self):
        conditions = ec.describe_conditions([
            change("category", "노트북"), change("brand", "삼성"), change("brand", "LG", "neq"),
            change("price", None, "lower_than_reference")])
        self.assertIsNone(ec.check_intro("더 저렴한 삼성 노트북이라 골랐어요.", conditions))
        for text in ("삼성이라 더 싼 상품이에요.", "노트북이라 더 저렴한 상품을 추천해요.", "삼성이라 LG 제외예요."):
            with self.subTest(text=text):
                self.assertEqual(ec.check_intro(text, conditions), ec.EXPRESSION_NOT_ALLOWED)

    def test_intro_without_a_sentence_fails(self):
        for text in ("...", "!~", "노트북"):
            with self.subTest(text=text):
                self.assertEqual(ec.check_intro(text, CONDITIONS), ec.EXPRESSION_NOT_ALLOWED)

    def test_common_polite_endings_pass(self):
        for text in ("가벼운 노트북을 골랐습니다.", "가벼운 노트북 상품들을 모았어요", "노트북을 추천드립니다!",
                     "조건에 맞는 노트북들을 추천해 드려요.", "노트북을 추천해 드릴게요.",
                     "찾으시는 조건에 맞는 노트북을 소개해요."):
            with self.subTest(text=text):
                self.assertIsNone(ec.check_intro(text, CONDITIONS))

    def test_intro_with_different_number_fails(self):
        self.assertEqual(ec.check_intro("1500 이하 노트북이에요.", CONDITIONS), ec.DIRECT_NUMBER)

    def test_cleared_and_removed_conditions_are_not_described(self):
        gone = [change("price", None, None, action="clear"), change("brand", "LG", action="remove")]
        self.assertEqual(ec.describe_conditions(gone, ["캠핑 텐트"]), [("캠핑 텐트",)])

    def test_reference_and_range_conditions_are_described(self):
        got = ec.describe_conditions([
            change("price", None, "lower_than_reference"),
            change("attribute", "55", "between", name="화면 크기", upper="65", unit="인치")])
        self.assertEqual([c[0] for c in got],
                         ["기준 상품보다 저렴한", "화면 크기 55인치 이상 65인치 이하"])


class AnswerTest(unittest.TestCase):
    def test_shown_product_gets_the_sentence_with_server_values(self):
        got = answer(reason("{값}{단위}로 가벼운 상품이에요."))["products"][0]
        self.assertEqual(got, {"product_id": "1001", "evidence_id": "e1", "failed": None,
                               "text": "1.2kg로 가벼운 상품이에요."})

    def test_product_that_was_not_shown_is_ignored(self):
        got = answer(reason("가벼워요.", product_id="9999"))
        self.assertEqual(got["ignored"], [{"product_id": "9999", "failed": ec.UNKNOWN_PRODUCT}])
        self.assertEqual([p["product_id"] for p in got["products"]], ["1001", "1002", "1003"])

    def test_failed_sentence_becomes_the_fixed_text_of_that_product_only(self):
        got = answer(reason("압도적으로 가벼워요."),
                     reason("본 뒤 사는 비율이 {값}{단위}예요.", "e3", "1002"))["products"]
        self.assertEqual((got[0]["text"], got[0]["failed"]), ("무게: 1.2kg", ec.EXPRESSION_NOT_ALLOWED))
        self.assertEqual((got[1]["text"], got[1]["failed"]), ("본 뒤 사는 비율이 0.4%예요.", None))

    def test_product_without_evidence_gets_text_without_a_claim(self):
        self.assertEqual(answer()["products"][2]["text"], ec.NO_FACT_TEXT)

    def test_failed_intro_becomes_fixed_text_with_conditions(self):
        got = answer(intro="최고의 노트북이에요!")["intro"]
        self.assertEqual(got["failed"], ec.EXPRESSION_NOT_ALLOWED)
        self.assertEqual(got["text"], "요청하신 조건(노트북, 무게 가벼운, 삼성 제외, 가격 500 이하)에 맞는 상품이에요.")

    def test_failed_explanation_call_keeps_products_with_fixed_text(self):
        for broken in (None, [], {"reasons": "x"}, {"reasons": [None, {"product_id": 1001}]}):
            with self.subTest(broken=broken):
                got = ec.build_answer(EVIDENCE, broken, CONDITIONS)
                self.assertEqual([p["failed"] for p in got["products"]], [ec.MISSING] * 3)
                self.assertEqual(got["intro"]["text"], ec.fixed_intro(CONDITIONS))

    def test_empty_result_never_says_products_were_found(self):
        got = ec.build_answer({**EVIDENCE, "products": []}, {"intro": "노트북을 찾았어요."}, CONDITIONS)
        self.assertEqual(got["intro"]["text"], ec.NO_PRODUCT_TEXT)

    def test_second_reason_for_the_same_product_is_ignored(self):
        got = answer(reason("가벼워요."), reason("많이 팔린 상품이에요.", "e2"))
        self.assertEqual(got["ignored"], [{"product_id": "1001", "failed": ec.DUPLICATE_PRODUCT}])

    def test_inputs_are_not_changed(self):
        before = copy.deepcopy(EVIDENCE)
        answer(reason("{값}{단위}로 가벼운 상품이에요."))
        self.assertEqual(EVIDENCE, before)


if __name__ == "__main__":
    unittest.main()
