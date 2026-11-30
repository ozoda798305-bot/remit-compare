"""실패·변화 상황 점검: 상황을 일부러 만들어 run.py를 돌리고, 단계별 결과를 표로 남긴다.

  python3 tests/scenarios.py            # 결과: tests/scenario_results.md, tests/runs/<상황>/run_log.json

실제 실행 기록(data/)을 건드리지 않도록 상황마다 따로 만든 기록 폴더를 쓴다.
텔레그램은 '알림 실패' 상황에서만 일부러 틀린 토큰으로 보내 본다(다른 상황은 끈다).
"""
import csv
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "tests" / "runs"
FAST = ["--providers", "hanpass,e9pay,hana", "--amounts", "", "--no-pdf"]  # 브라우저 없이 빠르게


def run(name: str, args: list[str], env_over: dict) -> list[dict]:
    data = RUNS / name / "data"
    out = RUNS / name / "out"
    env = {**os.environ, "TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": "", **env_over}
    cmd = [sys.executable, str(ROOT / "run.py"), "--data-dir", str(data), "--out", str(out), *args]
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600)
    (RUNS / name / "stdout.txt").write_text(p.stdout + p.stderr, encoding="utf-8")
    logs = sorted(out.glob("*/run_log.json"))
    return json.loads(logs[-1].read_text(encoding="utf-8")) if logs else [{"step": "실행", "status": "CRASH", "detail": p.stderr[-300:]}]


def pick(log: list[dict], prefix: str) -> str:
    hits = [f"[{x['status']}] {x['step']} {x['detail']}" for x in log if x["step"].startswith(prefix)]
    return " / ".join(hits) or "(해당 단계 없음)"


def fake_rank_change(data: Path):
    """지난 실행 기록의 1위를 E9pay로 바꿔 둔다 → 이번 실행에서 '1위 변경'이 떠야 한다."""
    path = data / "history.csv"
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    for r in rows:
        if r["kind"] == "live":
            r["rank"] = "1" if r["provider"] == "E9pay" else ("2" if r["rank"] == "1" else r["rank"])
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)


def main():
    shutil.rmtree(RUNS, ignore_errors=True)
    results = []

    # 1·2 변경 없음 → 같은 조건으로 두 번 돌린다. 두 번째에 '1위 변경=False'
    run("1_변경없음", [*FAST, "--no-ai"], {})
    log = run("1_변경없음", [*FAST, "--no-ai"], {})
    results.append(("변경 없음", "같은 조건으로 두 번 실행", "두 번째 실행에서 1위 변경=False, 알림 문구에 ⚠ 없음",
                    pick(log, "6 기록"), "1위 변경=False" in pick(log, "6 기록")))

    # 2 순위 바뀜 → 지난 기록의 1위를 E9pay로 바꿔 두고 다시 실행
    shutil.copytree(RUNS / "1_변경없음" / "data", RUNS / "2_순위변경" / "data")
    fake_rank_change(RUNS / "2_순위변경" / "data")
    log = run("2_순위변경", [*FAST, "--no-ai"], {})
    msg = next((RUNS / "2_순위변경" / "out").glob("*/message_ko.txt")).read_text(encoding="utf-8")
    results.append(("순위 바뀜", "지난 기록의 1위를 E9pay로 바꾼 뒤 실행", "1위 변경=True, 알림에 '⚠ 1위가 바뀜'",
                    pick(log, "6 기록") + " / 알림: " + next((l for l in msg.splitlines() if "⚠" in l), "없음"),
                    "1위 변경=True" in pick(log, "6 기록") and "⚠" in msg))

    # 3 수집 실패 → E9pay 수집기가 고장 났다고 가정, AI 끔
    log = run("3_수집실패", [*FAST, "--no-ai", "--simulate-break", "e9pay"], {})
    ok = "[FAIL] 3 견적·e9pay" in pick(log, "3 견적·e9pay") and "[OK] 7 보고서" in pick(log, "7 보고서")
    results.append(("수집 실패", "--simulate-break e9pay (AI 끔)", "E9pay만 FAIL로 기록, 나머지로 보고서까지 진행",
                    pick(log, "3 견적·e9pay") + " / " + pick(log, "5 검사"), ok))

    # 4 AI 실패 → 수집기 고장 + 틀린 Gemini 키 → AI 복구가 FAIL로 기록되고 계속 진행
    log = run("4_AI실패", ["--providers", "hanpass,gmoney", "--amounts", "", "--no-pdf", "--simulate-break", "gmoney"],
              {"GEMINI_API_KEY": "invalid-key-for-test"})
    ok = "[FAIL] 3 AI 복구·gmoney" in pick(log, "3 AI 복구") and "[OK] 7 보고서" in pick(log, "7 보고서")
    results.append(("AI 실패", "--simulate-break gmoney + 틀린 GEMINI_API_KEY", "AI 복구 FAIL 기록, G-Money만 빠지고 진행",
                    pick(log, "3 AI 복구"), ok))

    # 5 알림 실패 → 틀린 텔레그램 토큰
    log = run("5_알림실패", [*FAST, "--no-ai"], {"TELEGRAM_BOT_TOKEN": "123:invalid", "TELEGRAM_CHAT_ID": "1"})
    results.append(("알림 실패", "틀린 TELEGRAM_BOT_TOKEN", "8 알림이 FAIL과 응답 코드로 기록",
                    pick(log, "8 알림"), "[FAIL] 8 알림" in pick(log, "8 알림")))

    # 6 AI 복구 성공(키가 있을 때만) → 수집기 고장을 가정하고 진짜 키로 화면에서 견적을 찾는다
    if os.getenv("GEMINI_API_KEY") or (ROOT / ".env").exists():
        log = run("6_AI복구", ["--providers", "hanpass,gmoney", "--amounts", "", "--no-pdf", "--simulate-break", "gmoney"], {})
        r = pick(log, "3 AI 복구")
        results.append(("AI 복구 성공/거부", "--simulate-break gmoney + 실제 키",
                        "화면 견적이 요청(우즈베키스탄·UZS·금액·카드)과 맞으면 OK, 안 맞으면 이유와 함께 거부",
                        r, "[OK] 3 AI 복구" in r or "AI 복구 거부" in r))
        # 7 AI 복구 거부 → 30만 원을 요청했는데 화면 계산기는 기본값(100만 원) 견적만 보여 준다 → 금액이 달라 거부해야 한다
        log = run("7_AI거부_금액", ["--providers", "hanpass,gmoney", "--amount", "300000", "--amounts", "", "--no-pdf",
                                  "--simulate-break", "gmoney"], {})
        r = pick(log, "3 AI 복구")
        results.append(("AI 복구 거부(요청과 다른 견적)", "--amount 300000 --simulate-break gmoney + 실제 키",
                        "화면 견적(기본 100만 원)이 요청 30만 원과 달라 거부", r, "요청 300,000원과 다름" in r))

    # 8 사건·사고 검사 → AI가 지어낸 기사, 오래된 기사, 중단이라 했지만 제목에 근거가 없는 경우를 거르는지
    sys.path.insert(0, str(ROOT))
    from datetime import date, timedelta
    from agent import incidents
    today = date.today()
    items = [{"title": "이나인페이 해킹, 25억원 탈취", "date": today.isoformat(), "link": "", "source": "시험"},
             {"title": "옛 기사: 송금 서비스 장애", "date": (today - timedelta(days=30)).isoformat(), "link": "", "source": "시험"}]
    checks = [
        ("실제 기사", {"type": "security", "evidence_title": "이나인페이 해킹, 25억원 탈취"}, None),
        ("지어낸 기사", {"type": "security", "evidence_title": "이나인페이 송금 전면 중단 발표"}, "뉴스 목록에 없음"),
        ("오래된 기사", {"type": "outage", "evidence_title": "옛 기사: 송금 서비스 장애"}, "오래된 기사"),
    ]
    got = []
    for name, inc, want in checks:
        reason, _ = incidents._validate(inc, items, today)
        got.append(f"{name}: {reason or '채택'}")
        ok = (reason is None) if want is None else (reason is not None and want in reason)
        if not ok:
            break
    stop_ok = not incidents.STOP_WORDS.search("이나인페이 해킹, 25억원 탈취") and bool(incidents.STOP_WORDS.search("송금 서비스 중단"))
    results.append(("사건·사고 근거 검사", "가짜 뉴스 목록으로 검사 함수 호출",
                    "실제 기사만 채택, 지어낸·오래된 기사 거부, 제목에 중단이란 말이 없으면 '중단' 불인정",
                    " / ".join(got) + f" / 중단 판정 규칙 {'정상' if stop_ok else '오류'}", ok and stop_ok))

    when = datetime.now().isoformat(timespec="minutes").replace("T", " ")
    lines = [f"# 실패·변화 상황 점검 결과 ({when})", "",
             "| 상황 | 만든 방법 | 기대 | 실제 로그 | 판정 |", "|---|---|---|---|---|"]
    for name, how, expect, actual, ok in results:
        lines.append(f"| {name} | {how} | {expect} | {actual.replace('|', '/')} | {'통과' if ok else '불통과'} |")
    lines += ["", "상황마다 run.py가 남긴 단계별 기록은 tests/runs/<상황>/out/*/run_log.json 에 있다."]
    (ROOT / "tests" / "scenario_results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
