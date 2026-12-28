"""LLM 문장에서 허용한 말을 지우고 남은 말을 찾는 공용 계산.

허용한 말과 조사, 뜻을 더하지 않는 연결 말만 통과시킨다. 처음 보는 말은 모두 남은 말로 돌려준다.
"""
import re
import unicodedata

# 붙어도 사실을 바꾸지 않는 조사와 끝말. 수를 키우는 "만"과 뜻을 뒤집는 "안"은 넣지 않는다.
_ENDINGS = ("은|는|이|가|을|를|의|에|에서|로|으로|와|과|도|이고|이며|인|"
            "들|들은|들을|들이|들이에요|들입니다|이에요|예요|이예요|입니다|이랍니다")
# 이유를 잇는 끝말. "삼성이라 저렴해요"처럼 근거 없는 까닭을 만들 수 있어 바로 뒤에 고르거나 권하는 말이 올 때만 허용한다.
_BECAUSE = "이라|라|이라서|라서|이니|이니까|니까|이므로|이어서|여서"
_NOUNS = "편|상품|제품|모델|추천|조건|요청|결과|목록"
_LINKS = ("조건에|맞는|맞춰|맞게|요청하신|찾으시는|찾으신|말씀하신|원하신|이|그|중|중에|중에서|안에서|"
          "골랐어요|골랐습니다|골라봤어요|골라봤습니다|골라|봤어요|찾았어요|찾았습니다|찾아봤어요|모았어요|모았습니다|모아봤어요|보여드려요|보여드립니다|보여|드려요|드렸어요|드립니다|드릴게요|드리겠습니다|"
          "추천해|추천해요|추천해드려요|추천해드립니다|추천해드릴게요|추천해드리겠습니다|추천드려요|추천드립니다|추천드릴게요|추천합니다|"
          "소개해|소개해요|소개해드려요|소개해드립니다|소개해드릴게요|소개드려요|소개드립니다|소개합니다|"
          "비교했어요|비교해|비교해봤어요|있어요|있는")
_PLAIN = re.compile(rf"(?:{_LINKS}|(?:{_NOUNS})?(?:{_ENDINGS})?)")
_REASON = re.compile(rf"(?:{_NOUNS})?들?(?:{_BECAUSE})")
_RECOMMEND = re.compile(r"추천(?:해|드|합)|소개|골랐|골라")
# 가격 변화의 숫자 바로 뒤에 와야 하는 말. "10원으로 내려갔어요"는 바뀐 뒤 가격이 10원이라는 뜻이 된다.
CHANGE = "내려|내렸|내린|올라|올랐|오른"
_CHANGED = re.compile(rf"\s*(?:이|가|을|를|은|는|도|만큼)?\s*(?:{CHANGE})")
_REMOVED = "\0"  # 허용한 말을 지운 자리
_SPLIT = re.compile(r"[\s.,!~]+")


def normalize(text):
    return unicodedata.normalize("NFC", text).strip()


def _pattern(phrase):
    body = r"\s*".join(re.escape(part) for part in normalize(phrase).split())
    before = r"(?<![\d.,])" if phrase[0].isdigit() else ""
    after = r"(?![.,]?\d)" if phrase[-1].isdigit() else ""
    return before + body + after


def find_phrases(phrases):
    """긴 말부터 찾는 정규식. 찾을 말이 없으면 아무것도 맞지 않는다."""
    ordered = sorted({normalize(p) for p in phrases if p and p.strip()}, key=len, reverse=True)
    return re.compile("|".join(map(_pattern, ordered)) or r"(?!)")


def leftover(text, phrases):
    """허용한 말, 조사, 연결 말을 지운 뒤 남은 말의 목록."""
    rest = find_phrases(phrases).sub(f" {_REMOVED} ", normalize(text))
    words = [word for word in _SPLIT.split(rest) if word]
    return [word for word, after in zip(words, [*words[1:], ""])
            if word != _REMOVED and not _is_plain(word, after)]


def is_change_amount(text, numbers):
    """가격 변화 문장의 숫자가 모두 변화한 금액으로 쓰였는지 본다. 숫자가 없으면 참이다."""
    text = normalize(text)
    return all(_CHANGED.match(text, found.end()) for found in find_phrases(numbers).finditer(text))


def is_repeated(text, numbers):
    """같은 숫자가 한 문장에 두 번 이상 나오는지 본다."""
    found = find_phrases(numbers).findall(normalize(text))
    return len(found) > len(set(found))


def _is_plain(word, after):
    if _REASON.fullmatch(word):
        return bool(_RECOMMEND.match(after))
    return bool(_PLAIN.fullmatch(word))


def has_number(words):
    """1, ②, 三, ½처럼 수를 나타내는 글자가 있는지 본다. 한글로 쓴 수는 남은 말로 떨어진다."""
    return any(ch.isnumeric() for word in words for ch in word)
