"""AI 단계 ②: 수집기가 실패하면(사이트 구조 변경 등) 공개 페이지의 화면 글자 전체를 Gemini에게 주고 견적을 뽑게 한다.

AI가 낸 숫자는 화면 글자에 실제로 있어야 받아들이고, 그 숫자가 요청(받는 나라·통화·보낸 금액·수취 방법)과 맞아야 한다.
이후 시장 환율 검사(compare.check)도 똑같이 통과해야 한다.
"""
import re

from . import llm
from .browser import new_page
from .compare import cfg_provider_name
from .quote import Quote, ProviderError

PAGES = {
    "hanpass": "https://www.hanpass.com/uz",
    "e9pay": "https://www.e9pay.co.kr/",
    "gme": "https://www.gmeremit.com/",
    "gmoney": "https://gmoneytrans.com/send-money-from-korea-to-uzbekistan/",
}

PROMPT = """아래는 송금 업체 '{provider}' 공개 웹페이지의 화면 글자다(계산기 틀 안의 글자 포함).
한국 원화(KRW)를 보내 우즈베키스탄 솜(UZS)으로 받는 견적이 화면에 있으면 그 숫자를 뽑아라.
다른 나라·다른 통화(USD 등) 견적이면 found=false 로 답한다. 숫자를 계산하거나 추측하지 말고 화면에 있는 숫자만 쓴다.

요청: 보내는 금액 {amount} 원, 받는 나라 우즈베키스탄, 받는 통화 UZS, 수취 방법 카드(UZCARD·HUMO).
화면의 견적이 이 요청과 다르면(다른 금액, 다른 나라, 다른 통화, 계좌 입금 등) 고치지 말고 화면에 있는 그대로 적는다.

JSON으로만 답한다:
{{"found": true|false, "sent_krw": 숫자, "fee_krw": 숫자, "fee_included": true|false,
  "received_uzs": 숫자, "received_currency": "화면에 적힌 받는 통화(UZS 등)", "country": "화면에 적힌 받는 나라",
  "method": "화면에 적힌 수취 방법",
  "evidence": "받는 금액과 통화가 적힌 부분을 화면에서 그대로 복사"}}

[화면 글자]
{text}"""


def _screen_text(ctx, url: str) -> str:
    page = new_page(ctx)
    try:
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(6000)
        parts = []
        for f in page.frames:
            try:
                parts.append(f.evaluate("""() => {
                  const vals = [...document.querySelectorAll('input')].map(i => i.value).filter(Boolean);
                  return (document.body ? document.body.innerText : '') + '\\n[입력칸 값] ' + vals.join(' | ');
                }"""))
            except Exception:
                pass
        return "\n".join(parts)[:12000]
    finally:
        page.close()


COUNTRY = re.compile(r"우즈베키스탄|uzbekistan|o.?zbekiston|узбекистан|ўзбекистон", re.I)
UZS = re.compile(r"\bUZS\b|솜|so.?m\b|сўм|сум", re.I)
CARD = re.compile(r"card|카드|uzcard|humo|karta|карта", re.I)


def match_request(out: dict, text: str, amount: int) -> list[str]:
    """AI가 낸 견적이 요청과 같은 견적인지. 문제가 없으면 빈 목록."""
    problems = []
    sent, fee, got = float(out.get("sent_krw") or 0), float(out.get("fee_krw") or 0), float(out.get("received_uzs") or 0)
    if not (llm.digits_in(got, text) and llm.digits_in(sent, text)):
        problems.append(f"숫자({sent:,.0f}→{got:,.0f})가 화면에 없음")
    # 근거 글자: 계산기 숫자는 입력칸 안에 있어 이름표와 떨어져 있을 수 있으므로, 낱말마다 화면에 있는지 본다
    ev = llm.squash(out.get("evidence", ""))
    screen = llm.squash(text)
    missing = [w for w in ev.split() if not (w in screen or (re.fullmatch(r"[\d,.]+", w) and llm.digits_in(float(w.replace(",", "")), text)))]
    if len(ev) < 4 or missing:
        problems.append(f"근거 글자가 화면에 없음({' '.join(missing)[:40]})")
    elif not llm.digits_in(got, ev):
        problems.append("근거 글자에 받는 금액이 없음")
    # 화면에 '1 KRW = x UZS' 환율이 있으면, 받는 금액이 그 환율로 계산한 값과 맞는지(이 숫자가 이 견적의 숫자인지) 본다
    m = re.search(r"1\s*KRW\s*=\s*([\d.]+)\s*UZS", text)
    if m and sent:
        rate = float(m.group(1))
        cands = [sent * rate, (sent - fee) * rate]
        if min(abs(got - c) / c for c in cands) > 0.005:
            problems.append(f"받는 금액이 화면 환율({rate})로 계산한 값과 맞지 않음")
    if not UZS.search(str(out.get("received_currency", ""))):
        problems.append(f"받는 통화가 UZS가 아님({out.get('received_currency')})")
    elif not (UZS.search(ev) or UZS.search(text)):
        problems.append("화면에 받는 통화 UZS 표시가 없음")
    if not COUNTRY.search(str(out.get("country", ""))) or not COUNTRY.search(text):
        problems.append(f"받는 나라가 우즈베키스탄으로 확인되지 않음({out.get('country')})")
    total = sent if out.get("fee_included") else sent + fee
    if not (abs(sent - amount) <= amount * 0.01 or abs(total - amount) <= amount * 0.01):
        problems.append(f"화면의 보낸 금액 {sent:,.0f}원이 요청 {amount:,}원과 다름")
    if not CARD.search(str(out.get("method", ""))):
        problems.append(f"수취 방법이 카드가 아님({out.get('method')})")
    return problems


def recover(code: str, ctx: dict, amount: int) -> Quote:
    if not llm.has_key():
        raise ProviderError("AI 복구 불가: GEMINI_API_KEY 없음")
    if "browser" not in ctx or code not in PAGES:
        raise ProviderError("AI 복구 불가: 대상 페이지 없음")
    name = cfg_provider_name(code)
    text = _screen_text(ctx, PAGES[code])
    out, model = llm.ask_json(PROMPT.format(provider=name, text=text, amount=f"{amount:,}"))
    if not out.get("found"):
        raise ProviderError("AI 복구 실패: 화면에 우즈베키스탄 견적 없음")
    problems = match_request(out, text, amount)
    if problems:
        raise ProviderError("AI 복구 거부: " + "; ".join(problems))
    sent, fee, got = float(out["sent_krw"]), float(out.get("fee_krw") or 0), float(out["received_uzs"])
    return Quote(
        provider=name, method=out.get("method") or "card", send_krw=sent, fee_krw=fee,
        total_paid_krw=sent if out.get("fee_included") else sent + fee, received_uzs=got,
        source=f"AI 복구({model}, 공개 페이지 화면 글자에서 추출)", note="AI 복구",
        extra={"ai_checks": "숫자·근거·통화·나라·금액·수취 방법 모두 일치", "evidence": out.get("evidence")},
    )
