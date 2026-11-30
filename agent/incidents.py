"""AI 단계 ③: 업체별 최근 14일 뉴스에서 해킹·보안 사고, 서비스 중단, 금융당국 조치를 찾는다.

견적이 가장 좋아도 지금 보내기 위험하거나 송금이 안 되는 곳이면 사용자가 알아야 한다.
뉴스는 Google 뉴스 공개 RSS로 받는다. AI가 고른 근거 기사 제목이 RSS에 그대로 있어야 하고,
날짜가 14일 안이어야 남긴다. '서비스 중단'은 근거 제목에 중단·중지·불가·장애 같은 말이 있을 때만 인정한다.
"""
import html
import json
import re
import urllib.parse
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

from . import llm

NAMES = {  # 업체별 검색어(회사 이름·브랜드 이름)
    "한패스": ["한패스"],
    "E9pay": ["이나인페이", "E9pay"],
    "GME": ["글로벌머니익스프레스", "GME 해외송금"],
    "G-Money": ["지머니트랜스"],
}
DAYS = 14
STOP_WORDS = re.compile(r"중단|중지|불가|장애|먹통|차단|정지|멈춤|마비")

PROMPT = """너는 한국에서 우즈베키스탄으로 돈을 보내는 근로자를 돕는 비서다. 오늘은 {today}이다.
아래는 송금 업체 '{provider}'에 관한 최근 {days}일 뉴스 제목 목록이다.

송금하려는 사람이 알아야 할 사건만 골라라:
- security: 해킹, 개인정보 유출, 무단 이체, 자금 탈취
- outage: 송금 서비스 중단·지연·장애
- regulator: 금융감독원·금융위원회 등의 검사, 제재, 영업 정지
상장, 실적, 투자, 이벤트, 인터뷰, 다른 회사 이야기는 넣지 않는다. 없으면 빈 목록을 낸다.

JSON으로만 답한다:
{{"incidents": [{{
  "type": "security | outage | regulator",
  "summary": "무슨 일인지 한 문장(한국어, 기사에 있는 사실만)",
  "summary_uz": "같은 내용을 우즈벡어(라틴 문자) 한 문장으로. 회사 이름은 E9pay·Hanpass처럼 라틴 문자로",
  "service_stopped": true | false | null,
  "evidence_title": "근거 기사 제목을 목록에서 글자 그대로 복사",
  "date": "YYYY-MM-DD (그 기사 날짜)"
}}]}}
기사 제목 안의 큰따옴표는 JSON 문자열 안에서 \\" 로 적는다.
service_stopped 는 기사 제목에 송금 서비스가 멈췄다고 적혀 있을 때만 true, 아니라고 적혀 있으면 false, 모르면 null.

[뉴스 목록]
{items}"""


def news(query: str, days: int = DAYS) -> list[dict]:
    url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(f"{query} when:{days}d")
           + "&hl=ko&gl=KR&ceid=KR:ko")
    xml = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"}).text
    out = []
    for item in re.findall(r"<item>(.*?)</item>", xml, re.S):
        title = re.search(r"<title>(.*?)</title>", item, re.S)
        link = re.search(r"<link>(.*?)</link>", item, re.S)
        pub = re.search(r"<pubDate>(.*?)</pubDate>", item, re.S)
        src = re.search(r"<source[^>]*>(.*?)</source>", item, re.S)
        if not (title and pub):
            continue
        out.append({"title": html.unescape(title.group(1)).strip(), "link": link.group(1).strip() if link else "",
                    "date": parsedate_to_datetime(pub.group(1)).astimezone().date().isoformat(),
                    "source": html.unescape(src.group(1)).strip() if src else ""})
    return out


def _validate(inc: dict, items: list[dict], today: date) -> tuple[str | None, dict | None]:
    """문제가 있으면 (이유, None), 없으면 (None, 근거 기사)."""
    ev = llm.squash(inc.get("evidence_title", ""))
    hit = next((it for it in items if ev and (ev == llm.squash(it["title"]) or ev in llm.squash(it["title"]))), None)
    if not hit or len(ev) < 8:
        return "근거 기사 제목이 뉴스 목록에 없음(AI가 지어냈을 수 있음)", None
    if date.fromisoformat(hit["date"]) < today - timedelta(days=DAYS):
        return f"{DAYS}일보다 오래된 기사", None
    if inc.get("type") not in ("security", "outage", "regulator"):
        return "송금 이용자와 관계없는 기사", None
    return None, hit


def scan(data_dir: Path, refresh_hours: int = 24, force: bool = False, providers: list[str] | None = None) -> dict:
    cache = data_dir / "incidents.json"
    prev = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    if prev and not force:
        age = datetime.now() - datetime.fromisoformat(prev["scanned_at"])
        if age < timedelta(hours=refresh_hours):
            return {**prev, "from_cache": True}

    today = date.today()
    kept, rejected, errors, model = [], [], [], None
    for provider, queries in NAMES.items():
        if providers and provider not in providers:
            continue
        try:
            items, seen = [], set()
            for q in queries:
                for it in news(q):
                    if it["title"] not in seen:
                        seen.add(it["title"])
                        items.append(it)
            if not items:
                continue
            listing = "\n".join(f"- [{it['date']}] {it['title']}" for it in items[:40])
            out, model = llm.ask_json(PROMPT.format(today=today.isoformat(), provider=provider, days=DAYS, items=listing))
        except Exception as e:
            errors.append({"provider": provider, "error": f"{type(e).__name__}: {e}"[:200]})
            continue
        for inc in out.get("incidents", []):
            reason, hit = _validate(inc, items, today)
            inc["provider"] = provider
            if reason:
                rejected.append({**inc, "reason": reason})
                continue
            # '서비스 중단'은 근거 제목에 그런 말이 있을 때만 인정한다
            if inc.get("service_stopped") and not STOP_WORDS.search(hit["title"]):
                inc["service_stopped"] = None
                inc["note"] = "AI는 중단이라 했지만 기사 제목에서 확인되지 않음"
            inc.update(evidence_title=hit["title"], date=hit["date"], link=hit["link"], source=hit["source"])
            kept.append(inc)

    result = {"scanned_at": datetime.now().isoformat(timespec="seconds"), "model": model, "days": DAYS,
              "incidents": kept, "rejected": rejected, "errors": errors, "from_cache": False}
    data_dir.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def for_provider(provider: str, incidents: list[dict]) -> list[dict]:
    return [i for i in incidents if i["provider"] == provider]
