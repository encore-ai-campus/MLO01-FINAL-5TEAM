"""추천 이유 문장 검사: 검사마다 통과 예와 실패 예를 하나 이상 둔다."""
import unittest

from libs.llm import reason_check as rc


class ReasonTextTest(unittest.TestCase):
    def test_name_from_the_input_passes(self):
        self.assertIsNone(rc.check_reason_text("viewed_category", "자주 보신 노트북이에요", names=["노트북"]))

    def test_name_missing_from_the_input_fails(self):
        got = rc.check_reason_text("viewed_brand", "자주 보신 애플 상품이에요", names=["삼성"])
        self.assertEqual(got, rc.UNKNOWN_WORD)

    def test_name_that_only_starts_like_the_input_fails(self):
        got = rc.check_reason_text("viewed_brand", "자주 보신 LGD 상품이에요", names=["LG"])
        self.assertEqual(got, rc.UNKNOWN_WORD)

    def test_number_from_the_input_passes(self):
        got = rc.check_reason_text("view_to_purchase", "본 사람 중 12%가 보고 샀어요", numbers=["12%"])
        self.assertIsNone(got)

    def test_number_different_from_the_input_fails(self):
        for text, numbers in (("본 사람 중 15%가 보고 샀어요", ["12%"]),
                              ("본 사람 중 112%가 보고 샀어요", ["12%"]),
                              ("가격이 3.3 내렸어요", ["3"])):
            with self.subTest(text=text):
                kind = "price_drop" if "내렸" in text else "view_to_purchase"
                self.assertEqual(rc.check_reason_text(kind, text, numbers=numbers), rc.DIFFERENT_NUMBER)

    def test_enlarged_number_fails(self):
        got = rc.check_reason_text("price_drop", "최근 가격이 30만 내렸어요", numbers=["30"])
        self.assertEqual(got, rc.UNKNOWN_WORD)

    def test_dropped_amount_passes(self):
        for text in ("가격이 10원 내렸어요", "최근 가격이 10원 내려갔어요", "전보다 10원이 내렸어요", "가격이 10원도 내렸어요", "최근 가격이 내려갔어요"):
            with self.subTest(text=text):
                self.assertIsNone(rc.check_reason_text("price_drop", text, numbers=["10원"]))

    def test_dropped_percentage_is_checked_the_same_way(self):
        self.assertIsNone(rc.check_reason_text("price_drop", "가격이 10%가 내려갔어요", numbers=["10%"]))
        self.assertEqual(rc.check_reason_text("price_drop", "가격이 10%로 내려갔어요", numbers=["10%"]), rc.MISUSED_NUMBER)

    def test_numbers_that_can_be_read_only_once_are_still_checked(self):
        got = rc.check_reason_text("price_drop", "가격이 10원으로 내려갔어요", numbers=iter(["10원"]))
        self.assertEqual(got, rc.MISUSED_NUMBER)

    def test_dropped_amount_written_as_a_price_fails(self):
        for text in ("가격이 10원으로 내려갔어요", "가격이 10원에서 내려갔어요", "가격이 10원에 내렸어요",
                     "가격이 10원이고 최근 내렸어요", "10원 상품이고 가격이 내렸어요", "가격이 내렸어요 10원"):
            with self.subTest(text=text):
                self.assertEqual(rc.check_reason_text("price_drop", text, numbers=["10원"]), rc.MISUSED_NUMBER)

    def test_repeated_number_fails(self):
        for kind, text, number in (("price_drop", "가격이 10원10원 내렸어요", "10원"),
                                   ("price_drop", "가격이 10원 10원 내렸어요", "10원"),
                                   ("view_to_purchase", "본 사람 중 12%12%가 보고 샀어요", "12%")):
            with self.subTest(text=text):
                self.assertEqual(rc.check_reason_text(kind, text, numbers=[number]), rc.MISUSED_NUMBER)

    def test_each_reason_kind_has_a_passing_sentence(self):
        for kind, text in {
            "viewed_brand": "자주 보신 {브랜드} 상품이에요",
            "viewed_category": "자주 보신 {카테고리} 종류예요",
            "co_purchase": "방금 본 상품과 함께 산 상품이에요",
            "view_to_purchase": "보고 나서 많이 사는 상품이에요",
            "low_price": "이 종류에서 저렴한 편이에요",
            "price_drop": "최근 가격이 내려갔어요",
        }.items():
            with self.subTest(kind=kind):
                self.assertIsNone(rc.check_reason_text(kind, text))

    def test_claim_of_another_reason_kind_fails(self):
        for kind, text in (("viewed_brand", "자주 보신 {브랜드}의 인기 상품이에요"),
                           ("low_price", "저렴한 편이고 많이 팔린 상품이에요"),
                           ("co_purchase", "이 종류에서 저렴한 편이에요")):
            with self.subTest(text=text):
                self.assertEqual(rc.check_reason_text(kind, text), rc.OUTSIDE_REASON)

    def test_reason_that_leads_to_a_recommendation_passes(self):
        for kind, text in (("low_price", "이 종류에서 저렴한 편이라 추천해요"),
                           ("viewed_brand", "자주 보신 {브랜드}라서 추천해 드려요")):
            with self.subTest(text=text):
                self.assertIsNone(rc.check_reason_text(kind, text))

    def test_cause_that_is_not_in_the_input_fails(self):
        for kind, text in (("low_price", "삼성이라 저렴해요"), ("price_drop", "삼성이라 최근 가격이 내렸어요"),
                           ("low_price", "저렴한 편이므로.")):
            with self.subTest(text=text):
                self.assertEqual(rc.check_reason_text(kind, text, names=["삼성"]), rc.UNKNOWN_WORD)

    def test_sentence_without_the_reason_fails(self):
        self.assertEqual(rc.check_reason_text("low_price", "추천 상품이에요"), rc.OUTSIDE_REASON)

    def test_forty_characters_pass_and_forty_one_fail(self):
        text = "이 종류에서 저렴한 편이에요"
        name = "가" * (40 - len(text) - 1)
        self.assertIsNone(rc.check_reason_text("low_price", f"{name} {text}", names=[name]))
        self.assertEqual(rc.check_reason_text("low_price", f"{name}가 {text}", names=[name]), rc.TOO_LONG)

    def test_trailing_spaces_count_toward_the_length(self):
        self.assertEqual(rc.check_reason_text("low_price", "저렴한 편이에요" + " " * 40), rc.TOO_LONG)

    def test_blank_of_another_reason_kind_fails(self):
        got = rc.check_reason_text("low_price", "{브랜드}에서 저렴한 편이에요")
        self.assertEqual(got, rc.UNKNOWN_WORD)

    def test_empty_or_non_text_fails(self):
        for text in ("", "  ", None):
            with self.subTest(text=text):
                self.assertEqual(rc.check_reason_text("low_price", text), rc.EMPTY)


if __name__ == "__main__":
    unittest.main()
