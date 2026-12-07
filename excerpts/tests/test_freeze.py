# 【抜粋についての注記（日本語）】
# 役割: freeze.py の自動テストです。予算が設定されている場合は凍結、設定ファイルが破損している場合は全面凍結（fail-closed）、凍結解除時の記録の削除などを確認します。
# 注目点: tests/_common.isolate() で一時フォルダに隔離し、本番データや API キーに触れずに実行します（_common.py は本抜粋に含めていません）。
# 単体では動きません（他モジュールが必要）。テストの書き方と確認範囲を示すための抜粋です。
# 以下は原本をそのまま（無修正で）転載しています（コメント・出力メッセージは韓国語）。

"""freeze — 실거래 통합형이 따라 하는 소스의 자동 적용 동결 (S6·D33·D63) 시험.
확인하는 것
  1) settings.json LIVE_BUDGETS.ensemble > 0 → ensemble.SOURCES 전부 동결·이유에 예산
  2) 설정 파일을 못 읽음(본 파일·.bak 둘 다 깨짐) → 전부 동결 (fail-closed)
  3) 예산 0·실거래 통합형 상태 없음 → 빈 집합·이유 None. 상태 파일(virtual·budget>0·beat 2시간 안)만 있어도 동결, beat 3시간 전이면 아님
  4) is_frozen, status() 의 since 기록(data/freeze.json)·해제 때 지움
  5) pinned: 동결 중이면 처음 계산한 값을 고정(fn 을 다시 부르지 않음), 풀리면 지우고 fn() 그대로
  6) exit_ml.policy_on(동결 모델) False, 동결 아닌 모델·인자 없음은 그대로
  7) optimize: _main_frozen(동결 → 이유, 아님 → None, freeze 예외 → 동결), _frozen_active(진입 보류만 허용, 나머지 보류) — 3-3 요청
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
import _common  # noqa: E402  (제품 모듈 import 보다 먼저 — 격리)
WORK = _common.isolate()

import config  # noqa: E402
import ensemble  # noqa: E402
import models  # noqa: E402
import paths  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f" — {detail}"))
    if not ok:
        fails.append(name)


SETTINGS = config.SETTINGS_FILE
LIVE_ENS = models.live_files("ensemble")["state"]
SOURCES = set(ensemble.SOURCES)


def settings(obj=None, raw=None):
    for p in (SETTINGS, SETTINGS + ".bak"):
        if os.path.exists(p):
            os.remove(p)
    if raw is not None:
        for p in (SETTINGS, SETTINGS + ".bak"):
            open(p, "w").write(raw)
    elif obj is not None:
        json.dump(obj, open(SETTINGS, "w"))


def live_state(obj=None):
    if obj is None:
        if os.path.exists(LIVE_ENS):
            os.remove(LIVE_ENS)
        return
    json.dump(obj, open(LIVE_ENS, "w"))


config.LIVE_BUDGETS = {}                     # import 때 값은 비워 둔다 — freeze 는 settings.json 을 지금 읽어야 한다
try:
    import freeze
except Exception as e:                       # 1-16 이 아직 없으면 여기서 실패를 알리고, optimize 의 '모름은 동결' 만 확인한다
    freeze = None
    check("freeze 모듈 import", False, f"{type(e).__name__}: {e}")

NOW = time.time()
if freeze is not None:
    # 3) 예산 없음
    settings({})
    live_state(None)
    fz, why = freeze.frozen(NOW)
    check("예산 없음·상태 없음 → 빈 집합·이유 None", fz == set() and why is None, (fz, why))
    settings({"LIVE_BUDGETS": {"ensemble": 0, "trend": 500000}})
    fz, why = freeze.frozen(NOW)
    check("통합형 예산 0 (다른 모델 예산만) → 빈 집합", fz == set(), (fz, why))
    check("is_frozen: 동결 아님 → False", freeze.is_frozen("trend", NOW) is False)

    # 1) 통합형 예산
    settings({"LIVE_BUDGETS": {"ensemble": 100000}})
    fz, why = freeze.frozen(NOW)
    check("LIVE_BUDGETS.ensemble > 0 → SOURCES 전부 동결", fz == SOURCES, (fz, SOURCES))
    check("이유에 예산이 보임", bool(why) and "100" in str(why), why)
    check("is_frozen: SOURCES 안 모델 True, 밖(breakout) False", freeze.is_frozen("main", NOW) and freeze.is_frozen("surge", NOW) and not freeze.is_frozen("breakout", NOW))
    check("import 때 값(config.LIVE_BUDGETS)이 비어도 settings.json 을 지금 읽음", config.LIVE_BUDGETS == {} and fz == SOURCES)

    # 4) status since
    st = freeze.status(NOW)
    check("status: frozen 정렬 목록·why·since", st.get("frozen") == sorted(SOURCES) and st.get("why") and st.get("since") is not None, st)
    since0 = st.get("since")
    fpath = paths.data("freeze.json")
    check("status 가 data/freeze.json 에 since 를 남김", os.path.exists(fpath) and json.load(open(fpath)).get("since") == since0,
          open(fpath).read() if os.path.exists(fpath) else "없음")
    st2 = freeze.status(NOW + 600)
    check("동결이 이어지면 since 는 처음 값 그대로", st2.get("since") == since0, (since0, st2.get("since")))

    # 5) pinned (D63)
    n = {"calls": 0}

    def fn():
        n["calls"] += 1
        return 1.0 + n["calls"] / 10           # 부를 때마다 다른 값 (감독의 holding 작업이 배율을 바꾸는 것 흉내)

    v1 = freeze.pinned("hold_trust:donchian", fn, "trend", NOW)
    v2 = freeze.pinned("hold_trust:donchian", fn, "trend", NOW + 60)
    check("pinned: 동결 중이면 처음 값을 고정 (두 번째에 fn 을 부르지 않음)", v1 == v2 == 1.1 and n["calls"] == 1, (v1, v2, n))
    v3 = freeze.pinned("hold_trust:donchian", fn, "breakout", NOW)
    check("pinned: 동결 아닌 모델은 fn() 그대로", v3 == 1.2 and n["calls"] == 2, (v3, n))

    # 2) 설정을 못 읽음
    settings(raw="{깨짐")
    fz, why = freeze.frozen(NOW)
    check("설정 파일·.bak 둘 다 깨짐 → 전부 동결 (모름은 동결)", fz == SOURCES and bool(why), (fz, why))

    # 해제
    settings({})
    fz, _ = freeze.frozen(NOW)
    st3 = freeze.status(NOW + 1200)
    check("예산을 끄면 동결 해제·status since 지움", fz == set() and st3.get("frozen") == [] and not st3.get("since"), st3)
    v4 = freeze.pinned("hold_trust:donchian", fn, "trend", NOW + 1300)
    check("pinned: 풀리면 고정값을 지우고 fn() 그대로", v4 == 1.3 and n["calls"] == 3, (v4, n))
    try:
        pins = json.load(open(fpath)).get("pins") or {}
    except (OSError, ValueError):
        pins = {}
    check("pinned: 풀린 뒤 data/freeze.json 의 pins 에서 그 키가 지워짐", "hold_trust:donchian" not in pins, pins)

    # 3') 실거래 통합형 상태 파일만으로 동결
    live_state({"virtual": True, "budget": 300000, "beat": NOW - 600})
    fz, why = freeze.frozen(NOW)
    check("실거래 통합형 상태(virtual·budget>0·beat 10분 전) → 동결", fz == SOURCES, (fz, why))
    live_state({"virtual": True, "budget": 300000, "beat": NOW - 3 * 3600})
    fz, _ = freeze.frozen(NOW)
    check("beat 3시간 전(꺼짐) → 동결 아님", fz == set(), fz)
    live_state({"virtual": True, "budget": 0, "beat": NOW - 60})
    fz, _ = freeze.frozen(NOW)
    check("budget 0 → 동결 아님", fz == set(), fz)
    live_state(None)

# 6) exit_ml.policy_on(model)
import exit_ml  # noqa: E402
real_active = exit_ml.active
exit_ml.active = lambda: True              # 검증 통과 상태 흉내 (모델 파일 없이)
try:
    settings({"LIVE_BUDGETS": {"ensemble": 100000}})
    try:
        on_frozen = exit_ml.policy_on("trend")
        on_free = exit_ml.policy_on("breakout")
        on_none = exit_ml.policy_on()
        check("exit_ml.policy_on(동결 모델) False", on_frozen is False, on_frozen)
        check("exit_ml.policy_on(동결 아닌 모델) True", on_free is True, on_free)
        check("exit_ml.policy_on() (모델 없음) 은 예전 그대로 True", on_none is True, on_none)
    except TypeError as e:
        check("exit_ml.policy_on(model) 인자 지원 (1-11)", False, f"TypeError: {e}")
finally:
    exit_ml.active = real_active
    settings({})

# 7) optimize 의 동결 보조 함수 (3-3 요청)
import optimize as op  # noqa: E402
cur = {"strategy": "donchian", "timeframe": "4h", "params": {"entry_n": 20}, "risk": {"stop_loss": 0.05, "roi": {"0": 0.1}}, "pause_entries": False, "updated": 1.0}
k, h = op._frozen_active({**cur, "strategy": "trend", "updated": 2.0}, cur)
check("_frozen_active: 새 전략 채택 보류", k is None and h.startswith("trend"), (k, h))
k, h = op._frozen_active({**cur, "pause_entries": True, "updated": 2.0}, cur)
check("_frozen_active: 진입 보류만은 씀", k == {**cur, "pause_entries": True, "updated": 2.0} and h is None, (k, h))
k, h = op._frozen_active({**cur, "pause_entries": True, "updated": 2.0, "explore": {"strategy": "trend", "timeframe": "1h"}}, cur)
check("_frozen_active: 진입 보류 + 새 탐색 → 보류만 쓰고 탐색은 안 씀", k == {**cur, "pause_entries": True, "updated": 2.0} and "탐색 후보 trend" in (h or ""), (k, h))
pc = {**cur, "pause_entries": True}
k, h = op._frozen_active({**pc, "pause_entries": False, "updated": 3.0}, pc)
check("_frozen_active: 진입 재개는 보류", k is None, k)
k, h = op._frozen_active({**cur, "params": {"entry_n": 30}, "updated": 3.0}, cur)
check("_frozen_active: 설정 변경은 보류", k is None, k)
k, h = op._frozen_active({**cur, "pause_entries": True, "risk": {"stop_loss": 0.08, "roi": {}}}, cur)
check("_frozen_active: 진입 보류 + 위험 변경 → 전체 보류", k is None, k)
k, h = op._frozen_active({**cur, "pause_entries": True, "explore": {"strategy": "x"}}, None)
check("_frozen_active: 채택 파일 없음 + 보류 기본값 → 탐색 빼고 씀", k is not None and "explore" not in k and k["pause_entries"], k)
if freeze is None:
    check("_main_frozen: freeze 모듈 없음 → 동결 (fail-closed)", "모름은 동결" in (op._main_frozen() or ""), op._main_frozen())
else:
    settings({})
    check("_main_frozen: 동결 아님 → None", op._main_frozen() is None, op._main_frozen())
    settings({"LIVE_BUDGETS": {"ensemble": 100000}})
    w = op._main_frozen()
    check("_main_frozen: 통합형 예산 → 이유 문자열", bool(w) and "모름" not in w, w)
    real_is = freeze.is_frozen

    def boom(m, now=None):
        raise OSError("x")

    freeze.is_frozen = boom
    try:
        check("_main_frozen: freeze 예외 → 동결 (이유에 예외 이름)", "OSError" in (op._main_frozen() or ""), op._main_frozen())
    finally:
        freeze.is_frozen = real_is
        settings({})

print("\nFAILS:", fails if fails else "none")
sys.exit(1 if fails else 0)
