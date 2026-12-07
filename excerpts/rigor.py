# 【抜粋についての注記（日本語）】
# 役割: 「何回試したか」を台帳（reports/trials.json）に累積し、試行が増えるほど合格基準を厳しくする多重検定の補正です。
# 注目点: add_trials() は負数・bool・小数を拒否し、ファイルロック下で読み書きします（回数を減らして基準を甘くする操作ができない）。
# 注目点: 台帳の本体・バックアップ（.bak）がどちらも読めない場合は TrialsUnreadable を投げ、その回の採用を見送ります（0 から数え直して基準が甘くなるのを防ぐ）。
# 以下は原本をそのまま（無修正で）転載しています（コメント・docstring は韓国語）。

"""평가의 엄격함을 한곳에서: 위험 조정 성과(샤프·최대 낙폭)와 '얼마나 많이 시험했는가'(시험 횟수)에 따른 통과 기준.

- 수익률만 보면 변동이 큰 전략이 유리해 보인다. 같은 기간 BTC 보유와 샤프지수·최대 낙폭을 나란히 놓고 본다.
- 설정·전략을 많이 시험할수록 우연히 좋아 보이는 것이 반드시 나온다(다중 비교). 시험 횟수를 장부(reports/trials.json)에 누적하고,
  횟수가 늘수록 통과 기준을 올린다.
  · scale: 처음 보정한 시험 횟수 n0 대비 sqrt(ln n / ln n0) 배 (최대 2배) — 튜너·분석(insights)이 쓴다. 상한이 있고 시도 간 분산과 무관해서 약한 보정이다
    (11-13 독립 리뷰 P2-4: 10만 번 시도해도 2% → 2.65%). 주력 최적화(optimize)는 이것을 바닥으로만 쓰고 아래 null_hurdle 을 기준으로 삼는다.
  · null_hurdle: 실력 없는 전략 n 개 중 최고가 우연히 낼 수 있는 수익의 상한 sigma × sqrt(2 ln n) — 상한(캡) 없음.
"""
import fcntl
import time
import math
import numbers
import os

import pandas as pd

import atomicio
import paths

LEDGER = paths.reports("trials.json")
MAX_SCALE = 2.0
MIN_DAYS = 30


def curve_stats(curve):
    """curve: [(unix 초, 자산)] → {"ret","mdd","sharpe","days"}. 하루 한 번(마지막 값)으로 줄여 샤프(연환산, 무위험수익률 0)를 구한다. 30일 미만이면 sharpe 는 None."""
    pts = [(t, v) for t, v in curve if v and v > 0]
    if len(pts) < 2:
        return {"ret": 0.0, "mdd": 0.0, "sharpe": None, "days": 0}
    s = pd.Series([v for _, v in pts], index=pd.to_datetime([t for t, _ in pts], unit="s"))
    d = s.resample("D").last().ffill()                    # 거래가 없는 날은 자산이 그대로 (빈 날을 빼면 일수가 줄어 샤프가 왜곡된다)
    return _stats(d)


def _stats(d):
    if len(d) < 2:
        return {"ret": 0.0, "mdd": 0.0, "sharpe": None, "days": 0}
    r = d.pct_change().dropna()
    peak = d.cummax()
    sd = float(r.std())
    sharpe = (float(r.mean() / sd * math.sqrt(365)) if sd > 0 else 0.0) if len(r) >= MIN_DAYS else None       # 자산이 한 번도 안 움직였으면(쉬었으면) 샤프 0
    return {"ret": float(d.iloc[-1] / d.iloc[0] - 1), "mdd": float((d / peak - 1).min()), "sharpe": sharpe, "days": int(len(r))}


def btc_stats(t0, t1=None):
    """t0~t1 구간에 BTC 를 들고 있었다면의 {"ret","mdd","sharpe","days"}. 못 구하면 None."""
    import benchmark
    df = benchmark._btc_series()
    if df is None or not t0:
        return None
    a = pd.Timestamp(int(t0), unit="s")
    z = pd.Timestamp(int(t1), unit="s") if t1 else df.index[-1]
    d = df["close"][(df.index >= a) & (df.index <= z)].resample("D").last().dropna()
    return _stats(d) if len(d) >= 2 else None


class TrialsUnreadable(RuntimeError):
    """시험 횟수 장부(본문·.bak)를 읽을 수 없다 — 채택 판단을 보류해야 한다."""


def _valid_ledger(d):
    """시험 횟수 장부 모양: {키: 0 이상 정수}. 어긋나면 ValidationError (문자열을 돌려주면 안 된다 — 외부 리뷰 2차 11-12)."""
    if not isinstance(d, dict):
        raise atomicio.ValidationError(f"dict 아님: {type(d).__name__}")
    for k, v in d.items():
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise atomicio.ValidationError(f"{k} 의 값이 0 이상 정수가 아님: {v!r}")
    return True


def _log_path():
    return os.path.join(os.path.dirname(LEDGER), "trials_log.jsonl")


def _ledger():
    """누적 시험 횟수 {키: 횟수}. 파일이 없으면 {} (처음 시작). 깨졌으면 .bak(마지막 완전본)으로.
    둘 다 못 읽으면 TrialsUnreadable — 0 부터 다시 세면 다중 비교 보정이 약해져 과최적화 후보가 통과한다 (외부 리뷰 11-12). 부르는 쪽(튜너·연구·최적화)은 그 판을 채택하지 않는다."""
    try:
        d, _src = atomicio.read_json_or_bak(LEDGER, default={}, validate=_valid_ledger, bak_if_missing=True)   # 본문이 사라져도 .bak 이 있으면 (0 부터 세지 않게)
    except (OSError, ValueError) as e:
        raise TrialsUnreadable(f"시험 횟수 장부를 읽을 수 없어요 ({type(e).__name__}: {str(e)[:80]}) — 이번 판은 채택하지 않아요. {LEDGER} 와 trials_log.jsonl 로 복구하세요") from e
    return d


def add_trials(key, n):
    """시험 횟수 n 을 key 에 더하고 누적 횟수를 돌려준다. 튜너와 연구 모니터가 따로 동시에 돌 수 있어서 파일 잠금으로 읽고-쓰기를 묶는다."""
    if isinstance(n, bool) or not isinstance(n, numbers.Integral) or n < 0:              # 넘파이 정수(np.int64)도 정수로 받는다
        # 누적 횟수는 줄어들 수 없다 — 음수·참거짓·소수를 받으면 다중 비교 보정이 약해진다 (외부 리뷰 3차 11-12: add_trials(k, -9) 로 10 → 1)
        raise ValueError(f"시험 횟수 n 은 0 이상 정수여야 해요: {n!r}")
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
    with open(LEDGER + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        L = _ledger()
        before = int(L.get(key, 0))
        L[key] = before + int(n)
        atomicio.write_json_atomic(LEDGER, L, bak=True, ensure_ascii=False, validate=_valid_ledger)   # 임시 파일 → fsync → 교체, 직전 완전본은 .bak
        try:                                                               # 변경 이력 (장부가 깨지면 이걸로 다시 셀 수 있다) — 이력 쓰기 실패는 누적을 막지 않는다
            atomicio.append_json_line(_log_path(), {"ts": time.time(), "key": key, "n": int(n), "before": before, "total": L[key]}, ensure_ascii=False)
        except OSError:
            pass
        return L[key]


def trials(key=None):
    L = _ledger()
    return int(L.get(key, 0)) if key else L


def scale(n, n0):
    """시험 횟수가 보정 때(n0)보다 늘어난 만큼 통과 기준에 곱할 배율 (1 ~ MAX_SCALE)."""
    if n <= n0 or n0 < 2:
        return 1.0
    return float(min(MAX_SCALE, max(1.0, math.sqrt(math.log(n) / math.log(n0)))))


def null_hurdle(n, sigma):
    """실력 없는(가짜) 전략을 n 번 시험했을 때, 그중 가장 좋아 보이는 것이 우연만으로 낼 수 있는 수익의 기대 상한: sigma × sqrt(2 ln n).
    sigma: 가짜 전략 하나의 시험 구간 수익이 흩어지는 정도(표준편차) — 부르는 쪽이 가짜 전략 실험이나 이번 실행의 계열 간 분산에서 구해 준다.
    근거: 평균 0·표준편차 sigma 인 값 n 개의 최댓값 기대치는 값들이 서로 얼마나 닮았든(같은 자료를 다시 보는 것이라 닮아 있다) sigma × sqrt(2 ln n) 을 넘지 않는다.
    닮은 만큼 실제 기대치는 이보다 낮다 — 즉 이 기준은 보수적인(엄격한) 쪽이다. scale 과 달리 상한이 없다: 시도가 늘면 계속 올라간다 (11-13 독립 리뷰 P2-4)."""
    n = max(int(n), 2)
    return float(sigma) * math.sqrt(2 * math.log(n))


def sharpe_hurdle(k):
    """k 개 가설 중 최선이 '우연히' 나을 수 있는 샤프 차이의 기준. 가설이 많을수록 높아진다 (0.3 × sqrt(2 ln(k+1)))."""
    return 0.3 * math.sqrt(2 * math.log(max(int(k), 1) + 1))
