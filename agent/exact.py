"""총지출을 정확히 맞춘 견적.

계산기에는 '보내는 금액'을 넣고 수수료는 따로 붙는 업체가 많다. 그래서 100만 원을 넣으면 총지출이 100만 2,500원이 된다.
예전에는 이것을 '1원당 받는 솜 × 100만 원'으로 비례 환산했는데, 수수료가 고정이면 비례 환산은 정확하지 않다.
여기서는 (총지출 − 수수료)를 다시 계산기에 넣어 총지출이 정확히 그 금액이 되는 견적을 받는다.
다시 넣은 금액에서 수수료 구간이 바뀌면 한 번 더 고친다. 그래도 안 맞으면 비례 환산값을 쓰고 표시한다.
"""
from .quote import Quote

TOL_KRW = 1  # 총지출이 이 범위 안이면 '정확히 맞춤'


def fetch_exact(fetch, amount: int, ctx: dict, estimate: bool = False) -> list[Quote]:
    first = fetch(amount, ctx)
    if estimate:  # 하나은행 추정치는 총지출 기준으로 계산되어 다시 조회할 필요가 없다
        for q in first:
            q.extra.update(exact_total=True, requery=False)
        return first

    out, todo = [], {}
    for q in first:
        if abs(q.total_paid_krw - amount) <= TOL_KRW:
            q.extra.update(exact_total=True, requery=False)
            out.append(q)
        else:
            todo.setdefault(round(amount - (q.total_paid_krw - q.send_krw)), []).append(q)

    for send, qs in todo.items():
        again = {}
        for attempt in range(2):
            got = {x.method: x for x in fetch(send, ctx)}
            again.update(got)
            # 수수료 구간이 바뀌어 총지출이 또 어긋나면 새 수수료로 한 번 더 맞춘다
            off = [x for x in got.values() if abs(x.total_paid_krw - amount) > TOL_KRW]
            if not off or attempt:
                break
            send = round(amount - (off[0].total_paid_krw - off[0].send_krw))
        for q in qs:
            prop = q.effective_rate * amount
            q2 = again.get(q.method)
            if q2 and abs(q2.total_paid_krw - amount) <= TOL_KRW:
                q2.extra.update(exact_total=True, requery=True, first_send_krw=q.send_krw,
                                proportional_uzs=round(prop), proportional_error_uzs=round(prop - q2.received_uzs))
                out.append(q2)
            else:
                q.extra.update(exact_total=False, requery=True, proportional_uzs=round(prop))
                q.note = (q.note + " " if q.note else "") + "총지출을 정확히 맞추지 못해 비례 환산"
                out.append(q)
    return out
