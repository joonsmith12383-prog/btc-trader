# 【抜粋についての注記（日本語）】
# 役割: 「この買い注文を出してよいか」を一か所で決める判定関数です。売買ループごとに判断が食い違っていた問題を、全ループが同じ evaluate() を呼ぶ形に統一しました。
# 注目点: evaluate() はファイルやネットワークを読まず値だけを受け取る純粋関数で、テストで振る舞いを固定できます。
# 注目点: 相場環境（レジーム）判定データがない・設定が読めない・残高照会に失敗したなど「判断できない」ときは買わない、という原則（冒頭 docstring の「원칙」）。
# 以下は原本をそのまま（無修正で）転載しています（コメント・docstring・ログ文言は韓国語）。

"""매수 승인 게이트 — '이 매수를 해도 되는가'를 한 곳에서 정하는 순수 평가기 (구조 정리 2차 · E2 → 2026-11-09 S3 공통 진입 승인).

왜: 매수를 막는 판단이 bot.py 의 진입 차단 목록(blockers)과 ensemble.py 의 진입 블록에 따로 있어 두 루프가 갈라졌다
    (통합형에 불일치·정리용 검사가 빠지고, '*' 차단이 코인 이름과 비교돼 안 걸렸다 — S3·L4).
    이제 bot.py·ensemble.py 가 이 evaluate 를 직접 부른다: 바퀴마다 모델 수준 1회(intent=None) + 신호마다 1회.
    차단 문장도 여기 R_* 만 쓴다 (두 루프에 문장 리터럴을 두지 않는다 — 문장이 갈라지면 그림자 비교·shadow 집계가 끊긴다).
    research/gate_shadow.py 는 봇이 남긴 기록과 이 평가기의 결론을 맞춰 보는 '기록 회귀 검사'로 남는다.

원칙
- evaluate(ctx, intent, state) 는 파일·네트워크를 읽지 않는다. 값만 받는다 (tests/test_risk_gate.py 가 열림 함수를 막아 확인).
- ctx·state·intent 는 make_ctx·make_state·make_intent 로 만든다. 모르는 키는 KeyError (두 루프가 다른 모양을 쓰면 시험에서 잡히게).
- 파일을 읽어 ctx·state 를 만드는 것은 collect(model, mode) 한 곳뿐이고, 읽기만 한다 (그림자·화면용 — 봇은 안 부른다).
- 기존 R_* 문장은 한 글자도 바꾸지 않는다 (옛 기록의 집계가 끊긴다). 새 문장은 추가만.
- allow = 막는 사유가 하나도 없음. scale 은 투입 배율 (0~1, 위험 축소만). 실제 매수 금액을 깎는 상한(1회 상한·계좌 잔고·현금)은
  '막는 것'이 아니라 '깎는 것'이므로 깎은 금액을 spend 로 돌려주고, 깎은 뒤에도 최소 주문에 못 미칠 때만 막는다.
  하한(MIN_BUY)은 호출자(bot.buy_amount)가 넣는다 — 여기서 올리면 하한이 두 번 들어간다 (D42).
- 모르면 막는다: 국면 자료 없음(regime_ok None)·정리용 설정 못 읽음("unread")·차단 목록 못 읽음('*')·잔고 조회 실패.
- 각 check 옆 주석: 어느 파일의 판단을 옮긴 것인지. 줄 번호는 옛 기준이라 어긋날 수 있다 — 검사는 문자열로 한다.
"""
import json
import math
import os

HERE = os.path.dirname(os.path.abspath(__file__))

# ── 사유 어휘 (봇·주문 서비스가 로그에 쓰는 문장과 같다. 동적 부분은 접두사로 둔다) ──
R_SELL_ALL = "수동 매도 요청"                                  # bot.py 블로커 목록 (sell_all = SELL_NOW 파일)
R_DAILY_HALT = "하루 손실 한도 도달"                          # bot.py 블로커 목록 / ensemble.py 하루 손실 한도
R_LOSS_STOP = "모델 예산 손실 한도(새 매수 중단)"              # bot.py 블로커 목록 (모의는 virtual 일 때만)
R_OPT_PAUSE = "최적화 결과가 '신규 진입 보류'"                  # bot.py 블로커 목록 (active.pause_entries 또는 실거래 live_pause)
R_SCALE_ZERO = "자동 위험 관리로 새 매수 중단"                  # bot.py 블로커 목록 (scale <= 0)
R_REGIME_MODEL = "시장 국면 필터("                             # bot.py: f"시장 국면 필터({label})" — 모델이 정한 국면 조건
R_REGIME_RESEARCH = "연구 필터: "                              # bot.py: f"연구 필터: {label}" — 연구 모니터 필터 (모의 전용)
R_MANAGER_PAUSE = "매니저가 새 매수를 멈춤 — "                  # 11-18: 매니저가 세운 중단(이유가 '매니저:' 로 시작)은 매니저라고 적는다 — 자동 운영이 꺼져 있는데 '자동 운영이 멈춤'으로 보였다 (표시 파일을 같이 쓴다)
R_AUTOPILOT = "자동 운영이 새 매수를 멈춤 — "                   # bot.py: f"자동 운영이 새 매수를 멈춤 — {ap_reason}"
R_MISMATCH = "장부·계좌 불일치 — "                            # bot.py: f"장부·계좌 불일치 — {mismatch}"
R_PENDING = "결과를 모르는 주문이 확인될 때까지"               # bot.py 블로커 / ensemble.py 미확정 주문 (어간만 둔다)
R_CLEANUP = "보유 코인 정리용 — 새 매수 안 함"                  # bot.py 블로커 (실거래 자동 분산에서 뺀 모델)
R_UNPRICED = "보유 코인 시세 없음("                            # bot.py / ensemble.py: f"보유 코인 시세 없음({names}) — 자산을 평가할 수 없어 새 매수 안 함"
R_INSIGHT_HOUR = "분석 봇 필터: 이 시간대는 새로 사지 않음"      # bot.py 블로커 (모의 전용, 분석 봇 avoid_hours)
R_LIMIT = "보유 한도 "                                        # bot.py: f"보유 한도 {limit}개 도달" (+ 개 도달)
R_COIN_MISMATCH = "계좌·장부 수량 불일치 코인 — "               # bot.py / ensemble.py: 감사가 적은 코인 설명을 붙인다
R_FILL_HOLD = "체결가 이상 표시 코인 (24시간 새 진입 중지)"     # bot.py fill_hold / ensemble.py
R_SELL_HOLD = "반영 안 된 매도 체결 확인 대기 코인 (자동 매도 멈춤)"  # ensemble.py (sell_hold 표시 코인)
R_COOLDOWN = "재진입 냉각"                                    # bot.py: f"재진입 냉각 (판 지 {N}봉 안)" — gates.in_cooldown
R_QUIET = "변동 작음 ("                                       # bot.py: f"변동 작음 (봉당 … < 기준 …, 비용을 못 넘음)" — gates.too_quiet
R_META = "메타 보류"                                          # bot.py shadow 사유 / 이벤트 '메타 모델이 예상 수익이 낮다고 봐서 건너뜀'
R_CHASE = "급등 추격 필터"                                    # ensemble.py: f"급등 추격 필터 (3시간 {rise:+.1%})"
R_RISE_UNKNOWN = "최근 상승률 조회 실패"                       # ensemble.py: 추격 필터를 쓰는데 상승률을 못 읽음 (이 신호는 건너뜀)
R_MIN_ORDER_CASH = "남은 현금"                                # bot.py: f"남은 현금 {spend:,.0f}원이 최소 주문({MIN_ORDER:,}원)보다 작음 (예산 소진)"
R_MANUAL_BUDGET = "이 모델의 남은 예산("                       # manual_order.py: f"이 모델의 남은 예산({cash:,.0f}원)보다 큽니다"
R_MANUAL_CAP = "1회 상한("                                    # manual_order.py: f"1회 상한({cap:,.0f}원)을 넘습니다"
R_MANUAL_FREE = "계좌의 쓸 수 있는 원화("                      # manual_order.py: f"계좌의 쓸 수 있는 원화({free:,.0f}원)보다 큽니다"
R_ORDER_UNKNOWN = "이 코인에 결과를 모르는 주문이 있어 새로 내지 않음"   # orders.py _execute: unknown_pending
R_ORDER_COIN = "계좌와 장부의 수량이 안 맞는 코인이라 새로 사지 않음"    # orders.py _execute: coin_blocked (수동 요청은 봇 쪽 차단이 없어 여기서 막힌다)
R_SRC_UNREAD = "소스 상태를 못 읽어 이번 바퀴 따라 사지 않음"           # ensemble.py: src_ok — 로그 문장은 없다 (조건만 있음)
R_WEIGHT = "가중치가 낮아 따라 사지 않음"                      # ensemble.py: MIN_WEIGHT 미만 — 로그 문장은 없다 (조건만 있음)
R_INSIGHT_TIER = "분석 봇 필터: 거래대금 구간"                  # bot.py 신호 루프: 분석 봇 avoid_tiers (모의 전용)

# 2026-11-09 추가 (감사 결함 수정 — 새 검사의 사유. 위 문장은 그대로 두고 추가만)
R_PENDING_ROUND = "결과를 모르는 주문이 생겨 이번 바퀴 새 매수 중단"     # BOT-1: 이번 바퀴에 결과 모르는 매수가 나왔다 → 같은 바퀴의 다음 후보를 사지 않는다
R_BLOCKLIST_UNREAD = "차단 목록을 읽을 수 없음"                          # L4: orders.blocked_coins() 의 '*' 문장 어간 (실제 사유는 그 문장 전체)
R_SYNC_FAILED = "잔고 조회 실패 — 새 매수 안 함"                         # 잔고(broker.sync)를 못 읽은 바퀴: 계좌를 모르는 채 사지 않는다
R_EXIT_ERROR = "보유 코인 청산 처리 오류 — 이번 바퀴는 새 매수 없음 (다른 코인의 손절·매도는 계속)"   # bot.phase_protect: 코인별 청산 예외 (11-12 2차 검토)
R_REGIME_UNKNOWN = "시장 국면 자료 없음("                               # MD-15: f"시장 국면 자료 없음({why})" — 모름 = 매수 보류 (모의·실거래 공통, D6)
R_CLEANUP_UNREAD = "보유 코인 정리용 — 새 매수 안 함 (설정을 읽을 수 없어 보류)"   # BOT-12: settings.json 을 못 읽으면 정리용으로 본다 (fail-closed)
R_SCALE_MIN = "위험 축소로 금액이 최소 매수 하한 미만"                   # R7·D3: 축소한 금액이 MIN_BUY 아래면 하한으로 올리지 않고 이 신호를 건너뛴다
R_BUDGET_SMALL = "예산이 작아 코인당 비율을 지킬 수 없음 — 새 매수 안 함 (예산을 늘리면 풀려요)"   # 11-17: 모의=실거래(mirror) 모델의 실거래 예산 × 비율 < 최소 매수 금액
R_FREE_UNREAD = "계좌 원화 조회 실패 — 이 신호는 건너뜀"                    # 11-16: 실거래 예산 칸막이 모델이 주문 직전 계좌 원화를 못 읽었다 (전에는 기록 없이 넘겼다)
R_NEW_LISTING = "봉 이력이 7일 미만인 코인(신규 상장이거나 자료가 짧음) — 실거래에서는 사지 않음"   # 11-22: gates.new_listing (실거래만 — 모의는 기록에 표시만). 실제 상장일이 아니라 관측 이력이다
R_ENTRY_UNKNOWN = "신규 상장·급등 봉 여부를 판단할 자료가 없음 — 실거래에서는 보류"            # 11-22: 표시가 None (Codex 4차 6-3 — 모르는 것을 통과시키지 않는다)
R_SURGE_BAR = "거래량이 터지며 급등한 봉 — 실거래에서는 따라 사지 않음"   # 11-22: gates.surge_bar (실거래만, 급등을 사는 것이 전략인 모델은 제외 — models surge_ok)
R_LATE = "늦은 신호"                                                    # L13: 소스가 오래전에 연 포지션을 지금 가격에 늦게 따라 사지 않는다
# 이벤트 문장 전체 (어간 R_PENDING·R_CLEANUP 은 VOCAB 앞부분 일치용으로 그대로 두고, evaluate 는 지금 bot.py 문장 전체를 낸다)
R_PENDING_FULL = R_PENDING + " 새 매수 안 함"
R_CLEANUP_FULL = R_CLEANUP + " (실거래 자동 분산에서 뺀 모델)"
_BLOCK_ALL = "*"                                                        # orders.BLOCK_ALL 과 같다 (여기서 orders 를 import 하지 않으려고 값을 둔다)

# 사유 문장 → 검사 이름 (그림자 비교가 로그 문장을 검사 결과로 되돌릴 때 쓴다). 앞에서부터 맞는 것이 이긴다.
VOCAB = [
    (R_SELL_ALL, "sell_all"), (R_DAILY_HALT, "daily_halt"), (R_LOSS_STOP, "loss_stop"), (R_OPT_PAUSE, "opt_pause"),
    (R_SCALE_ZERO, "size_scale"), (R_REGIME_MODEL, "regime"), (R_REGIME_RESEARCH, "regime"), (R_AUTOPILOT, "autopilot"), (R_MANAGER_PAUSE, "autopilot"),
    (R_MISMATCH, "mismatch"),
    (R_PENDING_ROUND, "pending_round"),                                         # '결과를 모르는 주문' 으로 같이 시작하는 R_PENDING 보다 먼저 (긴 것 먼저)
    (R_PENDING, "pending"), (R_CLEANUP_UNREAD, "cleanup"), (R_CLEANUP, "cleanup"), (R_UNPRICED, "unpriced"), (R_INSIGHT_HOUR, "insight_hour"),
    (R_LIMIT, "position_limit"), (R_COIN_MISMATCH, "coin_mismatch"), (R_FILL_HOLD, "fill_hold"), (R_SELL_HOLD, "sell_hold"),
    (R_COOLDOWN, "cooldown"), (R_QUIET, "too_quiet"), (R_META, "meta_veto"), (R_CHASE, "chase"), (R_RISE_UNKNOWN, "chase"),
    ("추격 필터", "chase"), ("상승률을 못 읽어", "chase"),                       # ensemble 이벤트 문장 (거래 기록 사유와 말투가 다르다)
    (R_INSIGHT_TIER, "insight_tier"),
    ("쓸 수 있는 금액", "min_order"),                                          # 옛 봇 문장 (현재 코드에는 없음 — 예전 기록에만 남아 있다)
    ("최소 주문금액 미달", "order_min"), ("계좌 원화 부족", "order_krw"),       # 주문 서비스 최종 검사 문장
    (R_MIN_ORDER_CASH, "min_order"), (R_MANUAL_BUDGET, "manual_budget"), (R_MANUAL_CAP, "manual_cap"), (R_MANUAL_FREE, "manual_free"),
    (R_ORDER_UNKNOWN, "order_unknown"), (R_ORDER_COIN, "order_coin_blocked"),
    (R_BLOCKLIST_UNREAD, "coin_block_all"), (R_SYNC_FAILED, "sync_failed"), (R_EXIT_ERROR, "exit_error"), (R_REGIME_UNKNOWN, "regime"),
    ("국면 자료 없음", "regime"),                                               # 통합형 이벤트 문장 (말투가 달라도 국면 검사로)
    (R_SCALE_MIN, "scale_min"), (R_LATE, "late"), (R_FREE_UNREAD, "free_unread"), (R_BUDGET_SMALL, "budget_small"),
    (R_SRC_UNREAD, "source_read"), (R_WEIGHT, "weight"),
    (R_NEW_LISTING, "new_listing"), (R_SURGE_BAR, "surge_bar"), (R_ENTRY_UNKNOWN, "entry_unknown"),   # 2026-11-22
]

# 넘긴 신호 기록(shadow)의 짧은 사유 — 첫 막힌 검사 이름 → 지금 bot.py 가 shadow.record 에 쓰는 문장 (shadow 집계·기준 문서 9절 이름이 바뀌지 않게)
SHORT = {
    "position_limit": "보유 한도", "coin_mismatch": "수량 불일치 차단", "fill_hold": "체결가 이상", "insight_tier": "분석 봇 필터",
    "cooldown": "재진입 냉각", "too_quiet": "변동 작음", "meta_veto": "메타 보류", "min_order": "최소 주문 미달", "order_min": "최소 주문 미달",
    # 2026-11-09 추가
    "pending_round": "미확정 발생 중단", "scale_min": "위험 축소 최소 주문 미달", "late": "늦은 신호",
    "free_unread": "계좌 원화 조회 실패",                                           # 2026-11-16 추가
    "new_listing": "봉 이력 7일 미만", "surge_bar": "급등 봉", "entry_unknown": "진입 표시 모름",    # 2026-11-22 추가
}
SHORT_REGIME_UNKNOWN = "국면 자료 없음"
# 모델 수준 검사 (intent 없이도 보는 것). short() 가 이 검사로 막힌 신호를 bot.py 의 '막힘: …' 갈래와 같은 문장으로 적는다
MODEL_CHECKS = ("sell_all", "daily_halt", "loss_stop", "opt_pause", "size_scale", "regime", "autopilot", "mismatch", "pending", "cleanup",
                "unpriced", "insight_hour", "source_read", "pending_round", "coin_block_all", "sync_failed", "exit_error", "budget_small")

# make_ctx·make_state·make_intent 의 키와 기본값 (기본값 = 막는 것 없음). 키를 더할 때는 여기와 evaluate 를 같이 바꾼다
CTX_DEFAULTS = {
    "kind": "bot", "paper_free": False, "sell_all": False, "day_halted": False, "loss_stopped": False, "pause_entries": False,
    "size_scale": 1.0, "regime_kind": None, "regime_ok": True, "regime_label": "", "regime_source": "model", "regime_why": "",
    "autopilot_reason": None, "mismatch": None, "pending_orders": False, "pending_round": False, "cleanup": False, "unpriced": (),
    "insight_hour_block": False, "src_ok": True, "chase_limit": None, "min_weight": 0.05, "reentry_bars": None, "min_order": None,
    "order_cap": None, "order_cap_unknown": False, "coin_block_all": False, "sync_failed": False, "exit_error": False,
    "budget_small": False,
}
STATE_DEFAULTS = {"cash": None, "budget": None, "positions_count": 0, "max_positions": 0, "coin_block": None, "unknown_coins": (), "free_krw": None}
INTENT_EXTRA = ("already_held", "tier_blocked", "cooldown", "quiet", "quiet_detail", "meta_veto", "rise", "weight", "fill_hold", "sell_hold",
                "dust", "add", "late", "scaled_floor", "free_failed", "new_listing", "surge_bar", "entry_unknown")


def vocab_check_name(text):
    """로그 문장 하나 → 검사 이름 (없으면 None). 그림자 비교에서 '평가기가 모르는 사유'를 세는 데 쓴다."""
    t = str(text or "")
    for lit, name in VOCAB:
        if lit in t:
            return name
    return None


def _f(v, default=0.0):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return x if math.isfinite(x) else default


def evaluate(ctx, intent, state):
    """매수 승인 판단. 값만 받는다.
    ctx    : 모델·모드의 상태 (make_ctx 가 만든다 — 키 목록은 CTX_DEFAULTS). kind = 'bot' | 'ensemble'(통합형·집중형)
    intent : 이번 매수 요청 (make_intent). kind = 'signal'(봇·통합형이 낸 신호) | 'manual'(대시보드 수동 매수). coin, spend(원), 나머지는 신호 상세.
             None 이면 모델 수준 검사만 (바퀴마다 1회 — 코인·금액·주문 서비스 검사는 보지 않고 spend 는 None).
             add=True(불타기)면 보유 한도·재진입 냉각·변동 작음·메타 보류·추격·가중치·분석 봇 구간은 보지 않는다 (가진 코인을 같은 금액 더 사는 것)
    state  : 장부·주문 상태 (make_state). cash, budget, positions_count, max_positions, coin_block, unknown_coins, free_krw
    반환   : {"allow": bool, "reasons": [사유 문자열], "scale": 투입 배율 0~1, "checks": {검사 이름: 통과 여부},
              "spend": 1회 상한 → 계좌 잔고×0.995 → 현금 순으로 깎은 금액 (intent 없으면 None). 호출자는 이 금액으로 주문한다. 하한은 올리지 않는다}
    """
    ctx = dict(ctx or {})
    has_intent = intent is not None                     # None = 모델 수준 검사만 (봇·통합형이 바퀴마다 한 번)
    intent = dict(intent or {})
    state = dict(state or {})
    bot = ctx.get("kind", "bot") != "ensemble"            # 봇 쪽 판단 전부 / 통합형은 자기가 보는 부분만 (ensemble.py 진입 블록)
    sig = intent.get("kind", "signal") == "signal"
    man = has_intent and not sig
    coin = has_intent and sig                             # 신호의 코인·금액 검사
    add = coin and bool(intent.get("add"))                # 불타기 (BOT-9): 진입 전용 검사는 보지 않는다
    entry = coin and not add                              # 새 진입
    checks, reasons, order = {}, [], []

    def put(name, blocked, reason, applies=True):
        checks[name] = not (applies and blocked)
        if applies and blocked:
            reasons.append(reason)
            order.append(name)                             # short() 가 '첫 막힌 검사'를 찾는 순서

    # 투입 배율: review.load_control 의 size_scale 을 0~1 로 (위험 축소만). 모의 연습 모델은 배율을 1 로 (bot.py paper_free)
    if ctx.get("paper_free"):
        scale = 1.0
    else:
        scale = min(max(_f(ctx.get("size_scale", 1.0), 0.0), 0.0), 1.0)

    # ── 모델 수준 (bot.py 진입 차단 목록 · ensemble.py 진입 블록) ──
    # 순서 = 지금 bot.py 블로커 목록의 순서 (이벤트 문장 '새 매수 막힘: …' 이 바뀌지 않게). 새 검사는 끝에.
    put("sell_all", bool(ctx.get("sell_all")), R_SELL_ALL, sig)                       # bot.py sell_all / ensemble 'sell_all' 같은 조건
    put("daily_halt", bool(ctx.get("day_halted")) and not ctx.get("loss_stopped"), R_DAILY_HALT, sig)   # bot.py 'halted and not loss_stopped'; ensemble.py 하루 손실 한도
    put("loss_stop", bool(ctx.get("loss_stopped")), R_LOSS_STOP, sig)                 # bot.update_loss_stop (끈적, virtual 일 때만 참) — 봇·통합형 공통
    put("opt_pause", bool(ctx.get("pause_entries")), R_OPT_PAUSE, sig and bot)        # bot.py active.pause_entries 또는 live_pause (통합형은 이 조건을 보지 않음)
    put("size_scale", scale <= 0, R_SCALE_ZERO, sig)                                  # bot.py scale <= 0 · ensemble.py 'scale <= 0'
    reg_kind = ctx.get("regime_kind")
    reg_ok = ctx.get("regime_ok", True)
    reg_label = ctx.get("regime_label") or ""
    if reg_ok is None:                                                                # MD-15·D6: 국면 자료를 모르면 막는다 (모의·실거래 공통 — 자료가 끊긴 채 필터 없이 사지 않게)
        reg_blocked, reg_reason = True, R_REGIME_UNKNOWN + str(ctx.get("regime_why") or reg_label or "?") + ")"
    else:
        reg_blocked = bool(reg_kind) and not reg_ok
        if ctx.get("regime_source") == "research":                                     # bot.py 연구 필터는 이름을 나눠 센다 (기준 문서 9절)
            reg_reason = R_REGIME_RESEARCH + reg_label
        else:
            reg_reason = R_REGIME_MODEL + reg_label + ")"
    put("regime", reg_blocked, reg_reason, sig)                                       # bot.regime_gate · ensemble 국면 조건 (같은 판단)
    ap_ = str(ctx.get("autopilot_reason"))
    put("autopilot", ctx.get("autopilot_reason") is not None,
        (R_MANAGER_PAUSE + ap_[len("매니저:"):].strip()) if ap_.startswith("매니저:") else (R_AUTOPILOT + ap_), sig)                            # bot.py ap_reason = autopilot.paused() (flag 또는 자료 부족 보류) · ensemble.py 같은 조건
    put("mismatch", ctx.get("mismatch") is not None, R_MISMATCH + str(ctx.get("mismatch")), sig)   # reconcile.blocked() (실거래 가상 모델 — 통합형도, S3·L4)
    put("pending", bool(ctx.get("pending_orders")), R_PENDING_FULL, sig)              # bot.py pend_block · ensemble.py pend_block (문장은 지금 bot.py 문장 전체)
    cleanup = ctx.get("cleanup")
    if cleanup == "unread":                                                           # BOT-12: 설정을 못 읽어 정리용인지 모름 → 보류 (fail-closed)
        put("cleanup", True, R_CLEANUP_UNREAD, sig)
    else:
        put("cleanup", bool(cleanup), R_CLEANUP_FULL, sig)                            # bot.cleanup_status (실거래 자동 분산에서 뺀 모델 — 통합형도, S3·L4)
    unpriced = list(ctx.get("unpriced") or [])
    put("unpriced", bool(unpriced),
        R_UNPRICED + ", ".join(str(c).split("/")[0] for c in unpriced[:4]) + ") — 자산을 평가할 수 없어 새 매수 안 함", sig)   # bot.py · ensemble.py unpriced
    put("insight_hour", bool(ctx.get("insight_hour_block")), R_INSIGHT_HOUR, sig and bot)    # bot.py 분석 봇 avoid_hours (모의 전용)
    put("source_read", not ctx.get("src_ok", True), R_SRC_UNREAD, sig and not bot)    # ensemble.py src_ok — 소스 상태 하나라도 못 읽으면 따라 사기 쉼
    # 2026-11-09 새 모델 수준 검사 (끝에 둔다 — 위 문장 순서를 바꾸지 않게)
    put("pending_round", bool(ctx.get("pending_round")), R_PENDING_ROUND, sig)        # BOT-1: 이번 바퀴에 결과 모르는 매수가 나왔다 (bot.stop_buys · ensemble 같은 규칙)
    coin_block = state.get("coin_block") or {}
    block_all = bool(ctx.get("coin_block_all")) or _BLOCK_ALL in coin_block           # L4: 차단 목록을 못 읽음 ('*') — 코인 이름과 비교하면 안 걸리므로 모델 수준에서 막는다. state 에 '*' 만 있어도 막는다 (fail-closed)
    put("coin_block_all", block_all, str(coin_block.get(_BLOCK_ALL) or R_BLOCKLIST_UNREAD), sig)
    put("sync_failed", bool(ctx.get("sync_failed")), R_SYNC_FAILED, sig)              # 잔고 조회(broker.sync) 실패: 계좌를 모르는 채 사지 않는다 (모의·실거래 공통, D56)
    put("exit_error", bool(ctx.get("exit_error")), R_EXIT_ERROR, sig)                # 보호 청산에서 코인 하나라도 오류: 그 바퀴는 새 매수 없음 (11-12 2차 검토 — 전에는 예외로 구간 3 전체를 건너뛰었다)
    put("budget_small", bool(ctx.get("budget_small")), R_BUDGET_SMALL, sig and bot)   # 11-17: 모의=실거래 모델의 실거래 예산이 작아 코인당 비율을 못 지킴 (bot.budget_small) — 끝에 둔다

    # ── 코인·장부 단위 (bot.py 신호 루프 · ensemble.py 신호 루프) — intent 가 있을 때만 ──
    # 순서 = 지금 bot.py 신호 루프의 if 사슬 순서 (skipped 의 첫 사유·shadow 짧은 사유가 바뀌지 않게)
    base = str(intent.get("coin", "")).split("/")[0]
    npos, mpos = int(_f(state.get("positions_count"), 0)), int(_f(state.get("max_positions"), 0))
    put("late", bool(intent.get("late")), R_LATE, coin)                               # L13 ensemble: 소스가 연 지 오래된 신호 (봇은 값을 넣지 않는다)
    put("position_limit", (not intent.get("already_held")) and mpos > 0 and npos >= mpos,
        f"{R_LIMIT}{mpos}개 도달", entry)                                             # bot.py '보유 한도 {limit}개 도달' · ensemble.py len(positions) >= max_pos. already_held 는 이 면제에만 쓴다 ('이미 가진 코인' 은 호출자가 건너뜀)
    put("coin_mismatch", bool(base) and base in coin_block, R_COIN_MISMATCH + str(coin_block.get(base)), coin)   # bot.py coin_block · ensemble.py coin_block (실거래)
    put("fill_hold", bool(intent.get("fill_hold")), R_FILL_HOLD, coin)                # bot.py fill_hold(s) · ensemble.py _bot.fill_hold (실거래)
    put("sell_hold", bool(intent.get("sell_hold")), R_SELL_HOLD, coin and not bot)    # ensemble.py: 반영 안 된 매도 체결로 멈춘 코인
    put("insight_tier", bool(intent.get("tier_blocked")), R_INSIGHT_TIER, entry and bot)   # bot.py 분석 봇 avoid_tiers (거래대금 구간, 모의 전용)
    put("cooldown", bool(intent.get("cooldown")), f"{R_COOLDOWN} (판 지 {ctx.get('reentry_bars')}봉 안)", entry and bot)   # bot.py gates.in_cooldown (회전율 관문 2)
    put("too_quiet", bool(intent.get("quiet")),
        R_QUIET + str(intent.get("quiet_detail") or "비용을 못 넘음") + ")", entry and bot)   # bot.py gates.too_quiet (회전율 관문 1)
    put("meta_veto", bool(intent.get("meta_veto")), R_META + " — 메타 모델이 예상 수익이 낮다고 봐서 건너뜀", entry and bot)   # bot.py metafeed.veto_at
    # 2026-11-22 사지 말아야 할 자리 (끝에 둔다 — 위 검사들의 '첫 사유'가 바뀌지 않게). 값은 부르는 쪽이 '막을 때만' 참으로 넣는다 (실거래·제외 모델 판단은 decide.entry_steps)
    # 봇과 통합형 모두 (통합형은 소스 포지션에 적힌 표시를 넘긴다 — Codex 4차 6-1: 소스가 막혔어야 할 자리를 통합형이 복제하지 않게). 불타기·수동에는 적용하지 않는다.
    put("new_listing", bool(intent.get("new_listing")), R_NEW_LISTING, entry)
    put("surge_bar", bool(intent.get("surge_bar")), R_SURGE_BAR, entry)
    put("entry_unknown", bool(intent.get("entry_unknown")), R_ENTRY_UNKNOWN, entry)
    chase = ctx.get("chase_limit")
    rise = intent.get("rise")
    if entry and not bot and chase is not None:                                       # ensemble.py 급등 추격 필터 (chase_limit 이 None 인 모델은 안 거른다)
        if rise is None or isinstance(rise, bool) or not isinstance(rise, (int, float)) or rise != rise or rise in (float("inf"), float("-inf")):   # 숫자가 아니거나 NaN·무한대도 '모름' (11-17 감사: _f 가 NaN 을 0 으로 바꿔 필터를 통과했다)
            put("chase", True, R_RISE_UNKNOWN, True)                                  # 조회 실패 = 모름 → 필터를 끈 채 사지 않는다
        else:
            put("chase", _f(rise) >= _f(chase), f"{R_CHASE} (3시간 {_f(rise):+.1%})", True)
    else:
        put("chase", False, "", False)
    w = intent.get("weight")
    put("weight", w is not None and _f(w) < _f(ctx.get("min_weight", 0.05)), R_WEIGHT, entry and not bot)   # ensemble.py MIN_WEIGHT (0.05) 미만이면 그 몫은 안 따라 산다

    # 매수 금액: 호출자가 bot.buy_amount 로 정한 '원하는 금액'(하한·배율 반영)을 1회 상한 → 계좌 잔고 → 현금 순으로 깎는다 (D42 — 금액 규칙은 여기 한 곳)
    min_order = _f(ctx.get("min_order"), 5000)
    amt = _f(intent.get("spend"), 0.0)
    spend = amt
    cap = ctx.get("order_cap")                                                        # 실거래 1회 상한 (LIVE_MAX_ORDER, 0 이면 예산의 비율). 모의는 None. 0 은 '상한 0' 그대로 (예산 없음 = 사지 않음)
    if coin and cap is not None:
        spend = min(spend, _f(cap, 0.0))
    free = state.get("free_krw")                                                      # 실거래 가상 모델은 계좌의 쓸 수 있는 원화 (주문 직전 조회)
    if coin and free is not None:
        spend = min(spend, _f(free) * 0.995)                                          # 수수료 몫 0.5% 를 남긴다 (bot.py · orders.py 같은 비율)
    cash = state.get("cash")
    if coin and cash is not None:
        spend = min(spend, _f(cash))                                                  # 모델 장부의 현금
    scaled_floor = bool(intent.get("scaled_floor"))
    put("scale_min", scaled_floor, R_SCALE_MIN, coin)                                 # R7·D3: 위험 축소 금액이 하한 미만 → 하한으로 올리지 않고 이 신호를 건너뜀 (금액과 무관)
    put("min_order", spend < min_order,
        f"{R_MIN_ORDER_CASH} {spend:,.0f}원이 최소 주문({min_order:,.0f}원)보다 작음 (예산 소진)", coin and not scaled_floor)   # bot.py 신호 루프 '최소 주문 미달'
    put("free_unread", bool(intent.get("free_failed")), R_FREE_UNREAD, coin)          # 11-16: 계좌 원화를 못 읽은 신호 — 얼마가 있는지 모르는 채 주문하지 않고, 넘긴 신호로 남긴다 (끝에 둔다 — 위 순서를 바꾸지 않게)

    # ── 수동 매수 (manual_order.py apply_to_ledger · 봇은 수동 요청을 블로커 없이 처리) ──
    put("manual_amount", amt <= 0, "매수 금액이 올바르지 않습니다", man)
    put("manual_min", man and amt > 0 and amt < min_order, f"최소 주문금액은 {min_order:,.0f}원입니다", man)   # manual_order.py 최소 주문
    put("manual_budget", man and cash is not None and amt > _f(cash), f"{R_MANUAL_BUDGET}{_f(cash):,.0f}원)보다 큽니다", man)   # manual_order.py 남은 예산
    if man and ctx.get("order_cap_unknown"):                                          # manual_order.py 상한을 계산할 수 없으면 사지 않는다
        put("manual_cap", True, "1회 상한을 계산할 수 없어 매수하지 않았어요 (모델 예산·자산 기록 없음)", True)
    else:
        capv = _f(cap, 0.0) if cap is not None else None
        put("manual_cap", man and capv is not None and amt > capv, f"{R_MANUAL_CAP}{_f(capv):,.0f}원)을 넘습니다", man)   # manual_order.py 1회 상한
    put("manual_free", man and free is not None and amt > _f(free), f"{R_MANUAL_FREE}{_f(free):,.0f}원)보다 큽니다", man)   # manual_order.py 계좌 원화

    # ── 주문 서비스 최종 검사 (orders.py _execute: 신호든 수동이든 매수 주문마다) — intent 가 있을 때만 ──
    put("order_unknown", bool(base) and base in set(state.get("unknown_coins") or []), R_ORDER_UNKNOWN, has_intent)   # orders.py has_unknown (계좌 전체, 모든 모델)
    if man and _BLOCK_ALL in coin_block:                                              # orders.py: '*'(차단 목록 못 읽음)는 먼지 정리 매수도 막는다
        put("order_coin_blocked", True, str(coin_block.get(_BLOCK_ALL)), True)
    else:
        put("order_coin_blocked", bool(base) and base in coin_block and not intent.get("dust"), R_ORDER_COIN, man)   # orders.py coin_blocked — 신호 경로는 위 coin_mismatch 가 이미 막는다
    order_amt = spend if sig else amt                                                 # 주문 서비스는 요청 금액을 본다 (수동은 깎지 않은 금액)
    put("order_min", order_amt < min_order, "주문 서비스: 최소 주문금액 미달 (min_order)", has_intent)   # orders.py (봇이 이미 깎은 금액을 한 번 더 본다)
    krw_block = False
    if free is not None:                                                              # orders.py 원화 잔고 — 0.5% 남기고도 최소 주문이 안 되면 거절
        krw_block = order_amt > _f(free) * 0.995 + 1 and int(_f(free) * 0.995) < min_order
    put("order_krw", krw_block, "주문 서비스: 계좌 원화 부족 (insufficient_krw)", has_intent)

    if not has_intent:                                                                # 모델 수준 평가: 코인·금액·주문 서비스 검사는 결과에 넣지 않는다 (보지 않은 검사를 '통과'로 적지 않게)
        checks = {k: v for k, v in checks.items() if k in MODEL_CHECKS}
    allow = not reasons
    return {"allow": allow, "reasons": reasons, "scale": scale, "checks": checks,
            "spend": (order_amt if has_intent else None), "first": (order[0] if order else None)}


def short(result):
    """첫 막힌 검사 → 넘긴 신호 기록(shadow)의 짧은 사유 (지금 bot.py 가 쓰는 문장 표 SHORT). 허용이면 빈 문자열.
    모델 수준 검사로 막힌 것은 bot.py 의 막힌 봉 갈래와 같은 '막힘: …' 문장 (국면 자료 없음·미확정 발생만 따로 이름이 있다)."""
    r = result or {}
    if r.get("allow", True) and not r.get("reasons"):
        return ""
    reasons = list(r.get("reasons") or [])
    first = r.get("first")
    if first is None:                                                                 # 옛 결과(first 없음): 사유 문장으로 되돌린다
        first = vocab_check_name(reasons[0]) if reasons else None
    if first == "regime" and reasons and reasons[0].startswith(R_REGIME_UNKNOWN):
        return SHORT_REGIME_UNKNOWN
    if first in SHORT:
        return SHORT[first]
    if first in MODEL_CHECKS or first is None:
        return "막힘: " + (", ".join(reasons)[:40] or "조건 불충족")
    return (reasons[0] if reasons else "조건 불충족")[:40]


def _check_keys(kind, kw, allowed):
    bad = sorted(k for k in kw if k not in allowed)
    if bad:
        raise KeyError(f"risk_gate.{kind}: 모르는 키 {bad}")      # 두 루프가 다른 모양(옛 이름 held= 등)을 쓰면 여기서 바로 드러나게


def make_ctx(**kw):
    """evaluate 의 ctx 를 만든다. 기본값 = 막는 것 없음. 모르는 키는 KeyError (bot.py·ensemble.py 가 같은 모양을 쓰게)."""
    _check_keys("make_ctx", kw, CTX_DEFAULTS)
    ctx = dict(CTX_DEFAULTS)
    ctx.update(kw)
    ctx["unpriced"] = list(ctx.get("unpriced") or [])
    if ctx["reentry_bars"] is None or ctx["min_order"] is None:                       # 설정값 기본 (함수 안 import — 이 모듈 import 를 가볍게)
        try:
            import config
            bars, mo = int(getattr(config, "REENTRY_COOLDOWN_BARS", 3)), float(getattr(config, "MIN_ORDER", 5000))
        except Exception:
            bars, mo = 3, 5000.0
        if ctx["reentry_bars"] is None:
            ctx["reentry_bars"] = bars
        if ctx["min_order"] is None:
            ctx["min_order"] = mo
    return ctx


def make_state(**kw):
    """evaluate 의 state 를 만든다. 기본값 = 막는 것 없음 (현금·잔고 모름 = 깎지 않음). 모르는 키는 KeyError."""
    _check_keys("make_state", kw, STATE_DEFAULTS)
    st = dict(STATE_DEFAULTS)
    st.update(kw)
    st["coin_block"] = dict(st.get("coin_block") or {})
    st["unknown_coins"] = list(st.get("unknown_coins") or [])
    return st


def make_intent(coin, spend, kind="signal", **extra):
    """매수 요청 하나를 만든다 (호출하는 쪽이 신호 상세를 채운다). 기본값은 '막는 것 없음'. 모르는 키는 KeyError (예: 옛 이름 held=)."""
    _check_keys("make_intent", extra, INTENT_EXTRA)
    return {"kind": kind, "coin": coin, "spend": float(spend), **extra}


def _rt(name):
    """기록 파일 이름 → 절대 경로. models.files 가 절대 경로를 주면 그대로, 옛 상대 이름이면 기록 루트(paths.var) 기준 (S13 — HERE 가 아니라)."""
    if os.path.isabs(name):
        return name
    try:
        import paths
        return paths.var(name)
    except Exception:
        return os.path.join(HERE, name)


def collect(model, mode, now=None):
    """(ctx, state) 를 파일에서 읽어 만든다. 읽기만 한다 (쓰기·네트워크·주문 없음). 그림자 비교·화면용 — 봇·통합형은 부르지 않는다.
    못 읽은 항목은 ctx['missing'] 에 이름을 적는다 — 그림자 비교에서 '비교 불가'로 세는 근거.
    근사 (그대로 옮기지 못한 것): 미평가 보유 코인(unpriced)·계좌 원화(free_krw)·잔고 조회 실패(sync_failed)·이번 바퀴 미확정(pending_round)은
    시세·잔고 조회(네트워크)나 바퀴 안 상태가 필요해 비운다. 미확정 주문은 장부의 마지막 상태만 본다 (제출 뒤 끝 상태가 오래 없는 규칙 제외)."""
    import config
    import models
    import review
    import autopilot
    import reconcile
    import orders
    import regime

    live = mode == "live"
    missing, errors = [], []
    try:
        prof = models.effective(model)
    except Exception:
        prof = dict(models.MODELS.get(model, {}))
        errors.append("profile")
    follower = bool(models.is_follower(model))                                        # 통합형·집중형(focus) 모두 ensemble.run 으로 돈다 (E-5 — 예전엔 focus 를 봇으로 셌다)
    fo = prof.get("follow") or {}
    fl = models.live_files(model) if live else models.files(model)
    try:
        with open(_rt(fl["state"])) as fh:
            s = json.load(fh)
    except (OSError, ValueError):
        s = {}
        missing.append("state")
    try:
        import paths
        act_path = paths.file("active")
    except Exception:
        act_path = os.path.join(HERE, "active.json")
    try:
        with open(act_path) as fh:
            act = json.load(fh)
    except (OSError, ValueError):
        act = {}
        missing.append("active")
    fixed = None if model == "main" else prof.get("strategy")                       # bot.py load_active (main 은 자동 전략 — 고정 아님)
    virtual = live and bool(s.get("budget"))                                          # bot.py 'virtual': 실거래 계좌 안에서 모델 예산을 쓰는 모델
    ctl = review.load_control()
    if follower:
        regime_kind = fo.get("regime")                                                # ensemble.run: 국면 조건은 follow.regime (모의·실거래 공통)
    else:
        regime_kind = prof.get("regime") or (prof.get("paper_regime") if (not live or prof.get("mirror")) else None)   # bot.trade_entries 의 paper_rules 와 같은 식
    r_ok, r_why = True, ""
    if regime_kind:
        try:
            r_ok, r_why = regime.status(regime_kind)                                  # True/False/None (None = 모름 → evaluate 가 막는다, MD-15)
        except Exception as e:
            r_ok, r_why = None, f"국면 조회 오류({type(e).__name__})"                 # 봇의 regime_gate 와 같게: 모름 = 막음
            missing.append("regime")
    insight = prof.get("paper_insight") if ((not live or prof.get("mirror")) and not follower) else None
    insight_block = bool(insight and dt_hour(now) in (insight.get("avoid_hours") or []))
    try:
        import bot as _bot
        if live and virtual:
            fn = getattr(_bot, "cleanup_status", None)                                # True/False/"unread" 삼항 그대로 (D41 — 봇과 같은 값을 봐야 비교가 맞다)
            cleanup = fn(model) if fn else bool(_bot.cleanup_only(model))
        else:
            cleanup = False
    except Exception:
        cleanup = False
        missing.append("cleanup")
    try:                                                                              # 장부를 읽기만 한다 (orders.unknown_entries 는 색인을 쓰므로 여기서 부르지 않는다)
        last = orders.last_states() if live else {}
        unknown_coins = sorted({str(r.get("symbol", "")).split("/")[0] for r in last.values()
                                if r.get("state") in orders.OPEN_STATES and r.get("symbol")})
    except Exception:
        unknown_coins = []
        missing.append("unknown_orders")                                              # 마지막 상태만 본다 (제출 뒤 끝 상태가 오래 없는 주문 규칙은 빠짐 — 기록 쓰기 없이는 재현 못 함)
    try:
        coin_block = orders.blocked_coins() if live else {}
    except Exception:
        coin_block = {}
        missing.append("coin_block")
    ens = None
    if follower:
        try:
            import ensemble as ens                                                     # 통합형 기본값 (CHASE_LIMIT·MIN_WEIGHT·MAX_POSITIONS) — 함수 안 import
        except Exception:
            missing.append("ensemble")
    if follower:
        chase_limit = fo.get("chase_limit", getattr(ens, "CHASE_LIMIT", 0.08))        # ensemble.run 과 같은 규칙: 키가 없으면 기본, focus 처럼 None 이면 필터 없음
        min_weight = float(getattr(ens, "MIN_WEIGHT", 0.05))
        max_positions = int(fo.get("max_positions", getattr(ens, "MAX_POSITIONS", 12)) or 0)
    else:
        chase_limit, min_weight = None, 0.05
        max_positions = int(prof.get("paper_max_positions" if not live else "max_positions", getattr(config, "MAX_POSITIONS", 0)) or 0)
    order_cap, cap_unknown = None, False
    if live:
        cap_cfg = float(getattr(config, "LIVE_MAX_ORDER", 0) or 0)
        if cap_cfg > 0:
            order_cap = cap_cfg
        elif virtual:
            order_cap = float(s.get("budget") or 0) * float(config.LIVE_MAX_ORDER_SHARE)
        else:
            cap_unknown = True                                                        # 예산이 없는 실거래 — 상한을 계산할 수 없다 (봇은 이 경우 시작 자체를 거절, D2)
            missing.append("order_cap")
    ctx = make_ctx(
        kind="ensemble" if follower else "bot",
        paper_free=(not live) and (model != "main") and not prof.get("twin") and not prof.get("mirror"),
        sell_all=os.path.exists(_rt(fl["sell"])),
        day_halted=bool(s.get("day_halted")),
        loss_stopped=bool(s.get("loss_stopped")) and virtual,                         # bot.update_loss_stop: virtual 일 때만 참
        pause_entries=bool(act.get("pause_entries")) and not fixed and not follower,  # bot.py load_active: 자기 전략을 고정한 모델은 최적화 보류를 보지 않는다 (탐색 모드는 옮기지 않음)
        size_scale=_f(ctl.get("size_scale", 1.0), 0.0),
        regime_kind=regime_kind,
        regime_ok=r_ok,
        regime_label=(regime.KINDS.get(regime_kind, regime_kind) if regime_kind else ""),
        regime_source="model" if (follower or prof.get("regime")) else "research",
        regime_why=r_why or "",
        autopilot_reason=autopilot.paused(model) if live else None,
        mismatch=(reconcile.blocked() if virtual else None),
        pending_orders=bool(live and s.get("pending_orders")),
        cleanup=cleanup,
        unpriced=[],                                                                  # 시세는 네트워크라 읽기 전용 수집에서는 안 본다
        insight_hour_block=insight_block,
        src_ok=True,
        chase_limit=chase_limit,
        min_weight=min_weight,
        reentry_bars=int(getattr(config, "REENTRY_COOLDOWN_BARS", 3)),
        min_order=float(config.MIN_ORDER),
        order_cap=order_cap,
        order_cap_unknown=cap_unknown,
        coin_block_all=_BLOCK_ALL in coin_block,
        budget_small=bool(virtual and not follower and prof.get("mirror")              # bot.budget_small 과 같은 식 (모의=실거래 모델의 실거래 예산 × 코인당 비율 < 최소 매수 금액, 11-17)
                          and _f(s.get("budget"), 0.0) * _f(prof.get("fraction", getattr(config, "POSITION_FRACTION", 0.0)), 0.0) < _f(getattr(config, "MIN_BUY", 0), 0.0)),
    )
    positions = s.get("positions") or {}
    state = make_state(
        cash=_f(s["cash"]) if s.get("cash") is not None else None,
        budget=s.get("budget"),
        positions_count=len(positions),
        max_positions=max_positions,
        coin_block=coin_block,
        unknown_coins=unknown_coins,
        free_krw=None,                                                                # 계좌 잔고는 주문 직전에만 조회 (네트워크) — 여기서는 모름
    )
    if live:
        missing.append("free_krw")
    ctx["missing"] = missing                                                          # make_ctx 키 밖의 진단 값 (evaluate 는 읽지 않는다)
    ctx["read_errors"] = errors
    return ctx, state


def dt_hour(now=None):
    """봇의 분석 봇 시간대 필터와 같은 시(로컬 0~23). now 가 없으면 clock.hour() (시험의 모의 시계를 따른다)."""
    import datetime
    if now is None:
        try:
            import clock
            return clock.hour()
        except Exception:
            import time as _t
            now = _t.time()
    return datetime.datetime.fromtimestamp(now).hour
