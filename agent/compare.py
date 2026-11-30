"""견적을 같은 기준(총 지불액 amount_krw)으로 맞추고, 검사하고, 순위·절약액·변화를 계산한다."""
from .promotions import fee_waiver_for
from .quote import Quote


def normalize(q: Quote, amount_krw: int) -> float:
    """총 amount_krw 원을 낼 때 받는 솜. 수수료 별도/포함 방식 차이를 없앤다."""
    return q.effective_rate * amount_krw


def check(q: Quote, mid: dict, prev_rate: float | None, rules: dict) -> list[str]:
    """실패·의심 기준. 빈 목록이면 통과."""
    problems = []
    if q.received_uzs <= 0 or q.total_paid_krw <= 0:
        return ["받는 금액 또는 지불액이 0"]
    gap = (q.effective_rate / mid["uzs_per_krw"] - 1) * 100
    if gap > rules["max_above_mid_pct"]:
        problems.append(f"시장 환율보다 {gap:.2f}% 높음(수집 오류 의심)")
    if gap < -rules["max_below_mid_pct"]:
        problems.append(f"시장 환율보다 {-gap:.2f}% 낮음(수집 오류 의심)")
    if prev_rate:
        change = (q.effective_rate / prev_rate - 1) * 100
        if abs(change) > rules["max_day_change_pct"]:
            problems.append(f"지난 실행 대비 {change:+.2f}% 변동")
    return problems


def over_limit(q: Quote, mid: dict, limits: dict) -> list[str]:
    """업체의 1회 송금 한도를 넘으면 이유를 돌려준다(한도는 앱에서 확인한 값)."""
    lim = limits.get(q.provider)
    if not lim:
        return []
    sent = q.total_paid_krw - q.fee_krw
    if lim.get("max_krw") and sent > lim["max_krw"]:
        return [f"1회 한도 초과({lim['max_krw']:,}원, {lim['source']})"]
    if lim.get("max_usd") and sent * mid["usd_per_krw"] > lim["max_usd"]:
        return [f"1회 한도 초과(약 {sent * mid['usd_per_krw']:,.0f}달러 > {lim['max_usd']:,}달러, {lim['source']})"]
    return []


def build_table(quotes: list[Quote], mid: dict, cfg: dict, prev: dict, promos: list[dict] | None = None) -> dict:
    amount = cfg["amount_krw"]
    rows = []
    for q in quotes:
        key = f"{q.provider}|{q.method}"
        prev_rate = prev.get("rates", {}).get(key)
        problems = check(q, mid, prev_rate, cfg["check"])
        if q.kind == "estimate":  # 추정치는 수집한 값이 아니므로 '수집 오류 의심'·변동 검사를 적용하지 않는다
            problems = [x for x in problems if "수집 오류" not in x and "변동" not in x]
        problems += over_limit(q, mid, cfg.get("send_limits", {}))
        rows.append({
            **q.to_dict(),
            "key": key,
            "exact_total": q.extra.get("exact_total", False),
            "normalized_uzs": round(normalize(q, amount)),
            "hidden_cost_pct": round((1 - q.effective_rate / mid["uzs_per_krw"]) * 100, 2),
            "change_pct": round((q.effective_rate / prev_rate - 1) * 100, 2) if prev_rate else None,
            "problems": problems,
            "ok": not problems,
        })

    # 업체마다 가장 유리한 수취 방법 하나를 대표로 순위를 매긴다.
    # 순위는 같은 방식(카드 즉시 입금, 실시간 견적)끼리만. 은행 SWIFT 추정치는 참고선으로 따로 둔다.
    best_by_provider = {}
    for r in rows:
        if r["ok"] and (r["provider"] not in best_by_provider
                        or r["normalized_uzs"] > best_by_provider[r["provider"]]["normalized_uzs"]):
            best_by_provider[r["provider"]] = r
    ranking = sorted((r for r in best_by_provider.values() if r["kind"] == "live"), key=lambda r: -r["normalized_uzs"])
    for i, r in enumerate(ranking, 1):
        r["rank"] = i
    reference = [r for r in best_by_provider.values() if r["kind"] != "live"]
    live = ranking
    best = live[0] if live else None
    for r in reference:
        r["gap_vs_best_uzs"] = (best["normalized_uzs"] - r["normalized_uzs"]) if best else None

    # AI가 찾은 혜택 중 기존 고객도 받는 수수료 무료가 있으면 '혜택 반영' 금액을 계산한다
    for r in ranking:
        waiver = fee_waiver_for(r["provider"], promos or [])
        if waiver and r["fee_krw"]:
            r["promo_uzs"] = round(r["normalized_uzs"] + r["fee_krw"] * r["effective_rate"])
            r["promo_title"] = waiver["title"]

    # 지금 쓰는 업체 대비 절약액
    saving = None
    mine = best_by_provider.get(cfg_provider_name(cfg["my_provider"]))
    if best and mine and mine is not best:
        per_send = best["normalized_uzs"] - mine["normalized_uzs"]
        # 1회 송금의 계산상 차이만 낸다. 1년 절약액 같은 추정 실적은 만들지 않는다.
        saving = {"vs": mine["provider"], "per_send_uzs": per_send,
                  "per_send_krw": round(per_send / mid["uzs_per_krw"])}

    worst_live = live[-1] if len(live) > 1 else None
    spread = (best["normalized_uzs"] - worst_live["normalized_uzs"]) if best and worst_live else 0

    return {
        "amount_krw": amount, "mid": mid, "rows": rows, "ranking": ranking, "reference": reference, "best": best,
        "saving": saving, "best_worst_gap_uzs": spread,
        "best_changed": bool(prev.get("best") and best and prev["best"] != best["provider"]),
        "prev_best": prev.get("best"), "prev_run_at": prev.get("run_at"),
    }


def _parts(r: dict, mid_rate: float) -> dict:
    """숨은 비용을 수수료 몫과 환율 몫으로 나눈다.
    총지출 = 환전되는 원화 + 수수료.  환율 몫 = 1 − 받은 솜 / (환전되는 원화 × 시장 환율)."""
    net = r["total_paid_krw"] - r["fee_krw"]
    fee_pct = r["fee_krw"] / r["total_paid_krw"] * 100
    rate_pct = (1 - r["received_uzs"] / (net * mid_rate)) * 100 if net > 0 else None
    return {"fee_part_pct": round(fee_pct, 2), "rate_part_pct": round(rate_pct, 2) if rate_pct is not None else None}


def amount_matrix(tables: dict, mid: dict) -> dict:
    """금액별 표(tables={금액: build_table 결과})를 업체별로 모아, 순위가 금액에 따라 바뀌는지와 그 이유를 정리한다."""
    amounts = sorted(tables)
    providers = []
    for a in amounts:
        for r in tables[a]["ranking"] + tables[a]["reference"] + tables[a].get("failures", []):
            if r["provider"] not in providers:
                providers.append(r["provider"])
    cells = {}
    for p in providers:
        for a in amounts:
            t = tables[a]
            r = next((x for x in t["ranking"] + t["reference"] if x["provider"] == p), None)
            fail = next((f for f in t.get("failures", []) if f["provider"] == p), None)
            if r is None:
                bad = next((x for x in t["rows"] if x["provider"] == p and x["problems"]), None)
                reason = (fail or {}).get("error") or ("검사 탈락: " + "; ".join(bad["problems"]) if bad else "견적 없음")
                cells[(p, a)] = {"missing": True, "reason": reason}
                continue
            cells[(p, a)] = {
                "rank": r.get("rank"), "kind": r["kind"], "method": r["method"],
                "normalized_uzs": r["normalized_uzs"], "fee_krw": r["fee_krw"],
                "hidden_cost_pct": r["hidden_cost_pct"], **_parts(r, mid["uzs_per_krw"]),
                "exact_total": r.get("exact_total", False),
                "proportional_error_uzs": r.get("extra", {}).get("proportional_error_uzs"),
                "promo_uzs": r.get("promo_uzs"),
            }
    # 순위가 금액에 따라 바뀐 업체와 그 이유
    notes = []
    best = {a: (tables[a]["best"] or {}).get("provider") for a in amounts}
    if len(set(best.values())) > 1:
        notes.append("1위가 금액에 따라 바뀜: " + ", ".join(f"{a:,}원 {best[a]}" for a in amounts))
    for p in providers:
        ranks = [cells[(p, a)].get("rank") for a in amounts if not cells[(p, a)].get("missing")]
        if len(set(r for r in ranks if r)) > 1:
            lo, hi = amounts[0], amounts[-1]
            c_lo, c_hi = cells[(p, lo)], cells[(p, hi)]
            if not c_lo.get("missing") and not c_hi.get("missing"):
                notes.append(f"{p}: 순위 {c_lo.get('rank')}위({lo:,}원) → {c_hi.get('rank')}위({hi:,}원). "
                             f"수수료 몫 {c_lo['fee_part_pct']}% → {c_hi['fee_part_pct']}%, "
                             f"환율 몫 {c_lo['rate_part_pct']}% → {c_hi['rate_part_pct']}%")
    if not notes:
        notes.append("비교한 금액 모두에서 순위가 같음")
    return {"amounts": amounts, "providers": providers,
            "cells": {f"{p}|{a}": v for (p, a), v in cells.items()}, "best": best, "notes": notes}


def apply_incidents(table: dict, incidents: list[dict]) -> None:
    """뉴스에서 확인한 사건을 순위 줄에 붙인다. 서비스 중단이 확인된 곳은 순위는 두되 1위 추천에서 뺀다."""
    table["incidents"] = incidents
    for r in table["ranking"]:
        r["incidents"] = [i for i in incidents if i["provider"] == r["provider"]]
        r["stopped"] = any(i.get("service_stopped") is True for i in r["incidents"])
    usable = [r for r in table["ranking"] if not r["stopped"]]
    if table["best"] and table["best"].get("stopped") and usable:
        table["best_note"] = f"{table['best']['provider']}는 견적이 가장 좋지만 서비스 중단이 보도되어 추천에서 뺌"
        table["best"] = usable[0]


_NAMES = {"hanpass": "한패스", "e9pay": "E9pay", "gme": "GME", "gmoney": "G-Money", "hana": "하나은행"}


def cfg_provider_name(code: str) -> str:
    return _NAMES.get(code.lower(), code)
