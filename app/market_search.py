"""실제 퇴직연금 공시 펀드 검색 (pension_market 스키마, A안 2026-12-08 추가).

hr_db ETL(pension_fetch → market_build → market_load)이 매일 금융위원회 퇴직연금기본정보 API로 채우는 표를 읽어요.
- 보험사 특별계정(생명·손해보험협회) 펀드만 있어요. 은행·증권사 상품, 위험등급·상품 유형·수수료·판매사는 없어요.
- 정해진 SQL 하나로 표를 읽고, 보험사·펀드 이름 단어·기간 수익률 조건은 코드로 걸러요 (LLM이 SQL을 쓰지 않음).
- 사실(이름·기준가·수익률·기준일)과 출처만 돌려줘요. 추천·평가는 하지 않아요.
- 가상 회사 퇴직연금(pension 스키마, 직원 보유·적립금)과는 별개예요.
"""
import logging
import re
from datetime import date, timedelta

from . import db

log = logging.getLogger(__name__)

SOURCE = "금융위원회 퇴직연금기본정보(공공데이터포털), 보험사 특별계정 펀드"
NOTICE = ("공시 자료를 조건으로 거른 사실만 보여 드려요. 특정 상품을 추천하지 않으며, 과거 수익률은 미래 수익을 보장하지 않아요. "
          "회사 퇴직연금 사업자가 판매하는 상품인지는 이 자료로 확인할 수 없어요.")
SHORT_NOTICE = "추천이 아닌 공시 사실이에요. 과거 수익률은 미래 수익을 보장하지 않고, 회사 퇴직연금 사업자가 파는 상품인지는 이 자료로 알 수 없어요."
SHOW = 10          # 답변에 넣는 최대 펀드 수
RATE_SHOW = 15     # 답변에 넣는 최대 금리 행 수 (기본 조회가 13행)
STALE_DAYS = 30    # 전체 기준일보다 이만큼 이상 오래된 펀드는 '최근 공시 없음' 표시

_SQL = ("SELECT fund_code, fund_name, company_name, first_price_date, last_price_date, last_nav, ret_1m, ret_3m, ret_1y, ret_3y "
        "FROM pension_market.market_funds")
# 원리금보장 상품 금리는 가장 최근 달만 (한국산업은행 자체 상품뿐)
_RATE_SQL = ("SELECT base_ym, rate_start, rate_end, product_name, term, set1_rate, set2_rate, set3_rate, set4_rate "
             "FROM pension_market.market_rates WHERE base_ym = (SELECT max(base_ym) FROM pension_market.market_rates)")
RATE_SOURCE = "한국산업은행 퇴직연금(원리금보장)상품 금리정보(공공데이터포털)"
RATE_NOTICE = "산업은행이 파는 상품 금리만 있어요. 회사 퇴직연금 사업자 상품인지는 이 자료로 알 수 없어요."
# set1~4: 공공데이터포털 설명의 'DB, DC, 기업형IRP, 개인형IRP' 순서. DB형에 없는 디폴트옵션 상품은 set1이 모두 0이라 순서가 맞음
_RATE_SETS = ("DB", "DC", "기업형IRP", "개인형IRP")
_RATE_WORDS = ("원리금보장", "정기예금", "금리", "이율")
_RATE_TERMS = ("3개월", "6개월", "1년", "2년", "3년", "5년")

# 기간 단어 → (칸, 표시 이름). 먼저 나온 것이 우선
_PERIODS = [(("3년", "삼년"), "ret_3y", "3년"), (("1년", "일년", "한 해", "12개월"), "ret_1y", "1년"),
            (("3개월", "석 달", "세 달"), "ret_3m", "3개월"), (("1개월", "한 달", "한달"), "ret_1m", "1개월")]
_RET_LABEL = {"ret_1m": "1개월", "ret_3m": "3개월", "ret_1y": "1년", "ret_3y": "3년"}
_PERIOD_DAYS = {"1개월": 30, "3개월": 91, "1년": 365, "3년": 1095}   # 수익률 계산에 필요한 이력 (ETL pension_build.returns와 같음)
# 펀드 이름에서 찾는 단어 (질문에 있으면 이름에 모두 들어 있어야 함). 긴 단어가 짧은 단어를 품으면 긴 것만 씀
NAME_WORDS = ("TDF", "MMF", "채권혼합", "주식혼합", "채권", "주식", "혼합", "자산배분", "인덱스", "글로벌", "달러", "미국", "중국",
              "국내", "해외", "디폴트옵션", "안정", "적극", "성장", "가치", "배당", "실적배당", "그룹주")
_VINTAGE = re.compile(r"(?<!\d)20[3-6]\d(?!\d)")          # TDF2045 같은 목표 연도
_THRESHOLD = re.compile(r"(-?\d+(?:\.\d+)?)\s*%\s*(이상|넘|초과|이하|미만|아래|밑)")
_DESC = ("높은", "많이 오른", "상위", "좋은", "잘 나온")
_ASC = ("낮은", "하위", "적게 오른", "많이 떨어진")
_RECOMMEND = re.compile(r"추천|좋은|괜찮은|나은|유망|사야|살까|사도\s*돼|가입할까|갈아탈까|어디에\s*넣|뭐가\s*나")

# 질문 판단용 단어
_PENSION = ("퇴직연금", "연금 펀드", "연금펀드", "연금 상품", "연금상품", "DC형", "IRP")
_FUND = ("펀드", "TDF", "MMF", "기준가", "수익률", "실적배당")
# 이런 말이 있으면 상품 검색이 아니라 제도·절차 질문 (규정 검색으로)
_RULE_TALK = ("규정", "절차", "방법", "어떻게", "신청", "변경", "교체", "해지", "중도인출", "담보", "제도", "세금", "과세",
              "퇴직금", "지급", "정산")
# 표에 있는 보험사 이름 (hr_db 적재 기준 16곳). 줄임말은 _insurers()가 만들어요
INSURERS = ("미래에셋생명", "현대해상", "삼성생명", "삼성화재", "KB손보", "흥국생명", "IBK연금보험", "동양생명", "DB생명", "DB손보",
            "푸본현대생명", "교보생명", "한화생명", "롯데손보", "신한라이프생명", "한화손보")
_SUFFIX = re.compile(r"(생명|손보|화재|해상|연금보험)$")
# 본인 퇴직연금(가입 제도·적립금·보유 상품)을 묻는 말. 이러면 공시 펀드 검색이 아니라 본인 조회(pension)
_OWN = re.compile(r"(?<![가-힣A-Za-z0-9])(?:내|나의|제|저의|내가|제가)\s|들고\s?있|보유|가입한|가입해\s?있")


def _aliases(name: str) -> tuple[str, ...]:
    full = {name, name.replace("손보", "손해보험"), name.replace("생명", "생명보험")}
    if name == "신한라이프생명":
        full.add("신한라이프")
    return tuple(full)


def _insurers(q: str) -> list[str]:
    """질문에 나온 보험사. '삼성생명'처럼 정확히 쓰면 그곳만, '삼성'처럼 앞부분만 쓰면 그 이름의 보험사 모두"""
    exact = [c for c in INSURERS if any(a in q for a in _aliases(c))]
    if exact:
        return exact
    return [c for c in INSURERS if len(_SUFFIX.sub("", c)) >= 2 and re.search(
        rf"(?<![가-힣A-Za-z]){re.escape(_SUFFIX.sub('', c))}", q)]


def is_market_question(question: str) -> bool:
    """실제 퇴직연금 공시 펀드를 찾는 질문인지. 제도·절차를 묻거나 국민연금 이야기면 아님"""
    q = question.upper()
    if "국민연금" in q or any(w in q for w in _RULE_TALK):
        return False
    pension = any(w in q for w in _PENSION)
    fund = any(w in q for w in _FUND)
    return ((pension and (fund or "상품" in q)) or (fund and bool(_insurers(q))) or "TDF" in q or "펀드" in q
            or is_rate_question(question))


def is_rate_question(question: str) -> bool:
    """원리금보장 상품 금리를 묻는지 ('산업은행 퇴직연금 정기예금 금리', '디폴트옵션 금리 얼마야')"""
    q = question.upper()
    if "국민연금" in q or any(w in q for w in _RULE_TALK):
        return False
    return any(w in q for w in _RATE_WORDS) and (
        "원리금보장" in q or "산업은행" in q or "KDB" in q or "디폴트옵션" in q or any(w in q for w in _PENSION))


def is_own_pension(question: str) -> bool:
    """'내 DC형 펀드 수익률', '제 퇴직연금 펀드 뭐 들고 있어?'처럼 본인 퇴직연금을 묻는지"""
    return bool(_OWN.search(question))


def parse(question: str) -> dict:
    """질문 → 검색 조건 (보험사, 이름 단어, 기간, 수익률 기준, 정렬, 추천 요청 여부)"""
    q = question.upper()
    words = [w for w in NAME_WORDS if w in q]
    words = [w for w in words if not any(w != o and w in o for o in words)]
    words += _VINTAGE.findall(q)
    col, label = next(((c, lb) for keys, c, lb in _PERIODS if any(k in q for k in keys)), ("ret_1y", "1년"))
    m = _THRESHOLD.search(q)
    threshold = (float(m.group(1)), "min" if m.group(2) in ("이상", "넘", "초과") else "max") if m else None
    order = "desc" if any(w in q for w in _DESC) else "asc" if any(w in q for w in _ASC) else None
    return {"insurers": _insurers(q), "words": words, "col": col, "period": label, "threshold": threshold,
            "order": order, "recommend": bool(_RECOMMEND.search(question))}


def _pct(v):
    return None if v is None else round(float(v) * 100, 2)


def _day(v) -> str:
    return v.isoformat() if isinstance(v, date) else str(v)[:10]


def search(question: str) -> dict:
    """조건에 맞는 실제 공시 펀드. 표가 없거나 읽기에 실패하면 '오류' 칸만 채워 돌려줘요"""
    if is_rate_question(question):
        return rate_search(question)
    c = parse(question)
    try:
        rows = db.fetch_all(_SQL)
    except Exception as e:      # 표 미적재(pension_market 없음) 등: 다른 조회는 그대로 진행
        log.warning("실제 퇴직연금 상품 표를 읽지 못했습니다: %s", type(e).__name__)
        return {"출처": SOURCE, "오류": "실제 퇴직연금 상품 자료를 지금 불러올 수 없어요. 잠시 뒤 다시 물어봐 주세요."}
    if not rows:
        return {"출처": SOURCE, "오류": "실제 퇴직연금 상품 자료가 아직 적재되지 않았어요."}
    asof = max(_day(r["last_price_date"]) for r in rows)
    hits = [r for r in rows
            if (not c["insurers"] or r["company_name"] in c["insurers"])
            and all(w in r["fund_name"].upper() for w in c["words"])]
    col = c["col"]
    stale = (date.fromisoformat(asof) - timedelta(days=STALE_DAYS)).isoformat()
    if c["threshold"]:
        v, side = c["threshold"]
        hits = [r for r in hits if r[col] is not None and (_pct(r[col]) >= v if side == "min" else _pct(r[col]) <= v)]
    if c["order"]:
        with_v = sorted((r for r in hits if r[col] is not None), key=lambda r: float(r[col]), reverse=c["order"] == "desc")
        hits = with_v + [r for r in hits if r[col] is None]
    else:
        hits = sorted(hits, key=lambda r: (r["company_name"], r["fund_name"], r["fund_code"]))
    # 최근 공시가 없는 펀드는 수익률이 예전 날짜 기준이라 맨 뒤로 (정렬 안에서 순서는 유지)
    hits = sorted(hits, key=lambda r: _day(r["last_price_date"]) < stale)
    cond = {"보험사": c["insurers"], "이름 단어": c["words"], "수익률 기간": c["period"]}
    if c["threshold"]:
        cond["수익률 기준"] = f"{c['period']} {c['threshold'][0]:g}% {'이상' if c['threshold'][1] == 'min' else '이하'}"
    if c["order"]:
        cond["정렬"] = f"{c['period']} 수익률 {'높은' if c['order'] == 'desc' else '낮은'} 순"
    funds = []
    for r in hits[:SHOW]:
        f = {"펀드코드": r["fund_code"], "펀드명": r["fund_name"], "보험사": r["company_name"],
             "기준일": _day(r["last_price_date"]), "기준가": float(r["last_nav"]) if r["last_nav"] is not None else None,
             "수익률(%)": {_RET_LABEL[k]: _pct(r[k]) for k in ("ret_1m", "ret_3m", "ret_1y", "ret_3y") if r[k] is not None}}
        if r.get("first_price_date") is not None:
            f["첫 공시일"] = _day(r["first_price_date"])
        if f["기준일"] < stale:
            f["비고"] = "최근 공시 없음"
        funds.append(f)
    out = {"출처": SOURCE, "기준일": asof, "검색조건": cond, "검색건수": len(hits), "보여준건수": len(funds),
           "상품": funds, "안내": NOTICE}
    if c["recommend"]:
        out["추천요청"] = "추천은 하지 않아요. 조건에 맞는 공시 사실만 알려 드려요."
    return out


def rate_search(question: str) -> dict:
    """가장 최근 달의 원리금보장 상품 금리. '디폴트옵션', '만기일지정', 기간('1년')이 있으면 그것만"""
    q = question.upper()
    try:
        rows = db.fetch_all(_RATE_SQL)
    except Exception as e:
        log.warning("원리금보장 금리 표를 읽지 못했습니다: %s", type(e).__name__)
        return {"종류": "금리", "출처": RATE_SOURCE, "오류": "원리금보장 상품 금리 자료를 지금 불러올 수 없어요. 잠시 뒤 다시 물어봐 주세요."}
    if not rows:
        return {"종류": "금리", "출처": RATE_SOURCE, "오류": "원리금보장 상품 금리 자료가 아직 적재되지 않았어요."}
    hits = rows
    if "디폴트옵션" in q:
        hits = [r for r in hits if "디폴트옵션" in r["product_name"]]
    elif "만기일" in q:
        hits = [r for r in hits if "만기일지정" in r["product_name"]]
    else:   # 기본은 정기예금만. 디폴트옵션(7개)·만기일지정식(기간 11가지)은 물을 때만
        hits = [r for r in hits if "만기일지정" not in r["product_name"] and "디폴트옵션" not in r["product_name"]]
    terms = [w for w in _RATE_TERMS if w in q]
    if terms:
        hits = [r for r in hits if any((r["term"] or "").startswith(w) for w in terms)]
    month = lambda term: int(re.match(r"\d+", term).group()) * (12 if "년" in term else 1) if re.match(r"\d+", term or "") else 999
    hits = sorted(hits, key=lambda r: (r["product_name"], month(r["term"])))
    items = []
    for r in hits[:RATE_SHOW]:
        rates = {k: float(r[f"set{i}_rate"]) for i, k in enumerate(_RATE_SETS, 1) if r[f"set{i}_rate"] not in (None, 0)}
        items.append({"상품명": re.sub(r"^산업은행\s*/?\s*", "", r["product_name"]), "기간": r["term"], "금리(연%)": rates})
    r0 = rows[0]
    out = {"종류": "금리", "출처": RATE_SOURCE, "기준월": f"{r0['base_ym'][:4]}-{r0['base_ym'][4:]}",
            "적용기간": f"{_day(r0['rate_start'])}~{_day(r0['rate_end'])}", "검색건수": len(hits), "보여준건수": len(items),
            "상품": items, "안내": RATE_NOTICE}
    if "디폴트옵션" not in q:
        out["더보기"] = "디폴트옵션 상품 금리는 '디폴트옵션 금리'로 물어보세요."
    return out


def _rate_text(rates: dict) -> str:
    """{'DB': 3.6, 'DC': 3.5, ...} → 'DC·IRP 3.5% · DB 3.6%'. DC·기업형IRP·개인형IRP가 같으면 묶어요"""
    rest = [rates.get(k) for k in _RATE_SETS[1:]]
    if rest[0] is not None and len(set(rest)) == 1:
        parts = [f"DC·IRP {rest[0]:.2f}%"]
    else:
        parts = [f"{k} {rates[k]:.2f}%" for k in _RATE_SETS[1:] if k in rates]
    parts += [f"DB {rates['DB']:.2f}%"] if "DB" in rates else []   # 디폴트옵션은 DC·IRP 전용이라 DB 금리가 없음
    return " · ".join(parts)


def rate_sentence(m: dict) -> str:
    if m.get("오류"):
        return m["오류"]
    tail = f"출처: 한국산업은행 퇴직연금 원리금보장 상품 금리 · {m['적용기간']} 적용 (연 %)\n{m['안내']}"
    if m.get("더보기"):
        tail += " " + m["더보기"]
    if not m["검색건수"]:
        return f"조건에 맞는 원리금보장 상품 금리가 없어요.\n\n{tail}"
    lines = [f"{i}. {p['상품명']} · {p['기간']} · {_rate_text(p['금리(연%)'])}" for i, p in enumerate(m["상품"], 1)]
    more = f" {m['보여준건수']}개만 보여 드려요." if m["보여준건수"] < m["검색건수"] else ""
    return f"한국산업은행 원리금보장 상품 금리는 {m['검색건수']}개예요.{more}\n\n" + "\n".join(lines) + f"\n\n{tail}"


def _missing_ret(p: dict, period: str, asof: str) -> str:
    """수익률이 없는 이유: 첫 공시가 기간보다 늦으면 아직 그만큼 안 됨"""
    first = p.get("첫 공시일")
    if first and first > (date.fromisoformat(asof) - timedelta(days=_PERIOD_DAYS[period])).isoformat():
        return f"{period} 수익률 없음({first[:7]} 첫 공시)"
    return f"{period} 수익률 계산 불가"


def sentence(m: dict) -> str:
    """검색 결과를 답으로 (가짜 LLM용, 그리고 LLM 답에 추천 표현이 섞였을 때 대신 쓰는 답).
    화면은 줄바꿈을 그대로 보여 줘서, 펀드는 한 줄에 하나씩 번호를 붙여요"""
    if m.get("종류") == "금리":
        return rate_sentence(m)
    if m.get("오류"):
        return m["오류"]
    tail = f"출처: 금융위원회 퇴직연금기본정보 · {m['기준일']} 기준\n{SHORT_NOTICE}"
    head = (m["추천요청"] + "\n\n") if m.get("추천요청") else ""
    if not m["검색건수"]:
        return f"{head}조건에 맞는 실제 퇴직연금 펀드가 없어요.\n\n{tail}"
    period = m["검색조건"]["수익률 기간"]
    lines = []
    for i, p in enumerate(m["상품"], 1):
        name = p["펀드명"] if p["펀드명"].startswith(p["보험사"]) else f"{p['보험사']} {p['펀드명']}"
        ret = f"{period} {p['수익률(%)'][period]:.2f}%" if period in p["수익률(%)"] else _missing_ret(p, period, m["기준일"])
        nav = f" · 기준가 {p['기준가']:,g}" if p["기준가"] is not None else ""
        lines.append(f"{i}. {name} · {ret}{nav}" + (f" ({p['비고']})" if p.get("비고") else ""))
    order = m["검색조건"].get("정렬")
    more = f" {order}으로 {m['보여준건수']}개만 보여 드려요." if order and m["보여준건수"] < m["검색건수"] else (
        f" {m['보여준건수']}개만 보여 드려요." if m["보여준건수"] < m["검색건수"] else "")
    return f"{head}조건에 맞는 실제 퇴직연금 펀드는 {m['검색건수']}개예요.{more}\n\n" + "\n".join(lines) + f"\n\n{tail}"


# LLM 답에 이런 말이 있으면 추천으로 읽힐 수 있어 고정 문장으로 바꿔요
BANNED = re.compile(r"추천(?:해|드|합니|할\s*만|하는\s*상품|\s*상품)|유망|가입하세요|가입하시|사세요|매수하|갈아타세요|유리해요|유리합니다|좋은\s*선택")
