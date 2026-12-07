# 【抜粋についての注記（日本語）】
# 役割: 戦略が直近の過去検証（ウォークフォワード・試行回数に応じた基準・BTC 保有との比較・ホールドアウト・スリッページ耐性）を通過したかを、PASS（合格）／FAIL（不合格）／STALE（期限切れ・前提変更で根拠に使えない）／MISSING（報告書なし）で返します。
# 注目点: 報告書が古い、基準の版が違う、戦略コードのフィンガープリント（ハッシュ）や評価設定が変わった場合は STALE とし、判断の根拠に使いません。
# 注目点: NaN や bool が混じると比較がすべて False になり「基準未達」と区別できなくなるため、明示的に FAIL / STALE に倒しています。
# 以下は原本をそのまま（無修正で）転載しています（コメント・docstring は韓国語。STRATEGY_FILES 内のファイル名はフィンガープリント（ハッシュ）計算の対象名で、それらのコードは本抜粋に含みません）。

"""전략이 최근 과거 검증(학습→시험)을 통과했는지 — 대시보드(준비도)와 통합형 모델이 같은 기준을 쓴다.
모델 버전 구간(D36): 이 판정은 매매 기록이 아니라 최적화 보고서(reports/latest.json — 과거 데이터의 학습→시험 구간)를 본다.
모델 버전이 바뀌어도 '전략이 과거 검증을 통과했는가'는 그대로라 버전 구간으로 가르지 않는다 (모의 성적의 버전 구간은 trades_view.split_version)."""
import atomicio
import hashlib
import json
import math
import os
import time

import paths

VALIDATION_VERSION = 3          # 3 (11-13 독립 리뷰 P2-4): PASS 에 시도 횟수 기준·BTC 보유 비교·홀드아웃·스트레스를 넣음. 통과 기준(아래 strategy_validation)의 판. 기준을 바꾸면 올린다 — 다른 판으로 만든 보고서는 STALE
STALE_H = 48                    # 최적화는 6시간마다 — 이보다 오래된 보고서는 지금 전략·데이터의 근거로 보지 않는다 (STALE, 외부 리뷰 11-12)

_CODE = os.path.dirname(os.path.abspath(__file__))
HERE = _CODE                                           # 옛 시험이 validation.HERE = 작업 폴더 로 바꿔 끼운다 — 바꿨으면 그 폴더를 읽는다 (저장소의 실제 보고서를 읽지 않게)


def _root():
    return HERE if HERE != _CODE else paths.var_root()


def _read(name):
    """기록 루트(paths.var_root) 기준 JSON. 보고서·active.json 은 런타임 기록이라 코드 폴더가 아니라 기록 루트에서 읽는다 (S13 — BT_VAR 기본 = 코드 폴더라 서버에서는 같은 파일)."""
    try:
        with open(os.path.join(_root(), name)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


# 백테스트 결과를 바꾸는 코드 (전략 신호·지표·자동 생성 전략·이식 전략·머신러닝 신호·체결 시뮬레이션). 이 파일들이 보고서 뒤에 바뀌면 그 보고서는 STALE.
# 매매 로직 지문(version.logic)은 주문·장부 코드까지 담아, 백테스트와 상관없는 수정마다 모든 전략을 STALE 로 만든다 — 그래서 따로 둔다 (외부 리뷰 2차 11-12)
STRATEGY_FILES = ("strategy.py", "indicators.py", "evolve.py", "ft_ports.py", "ml.py", "engine.py", "optimize.py")
_fp_cache = {"key": None, "fp": None}


def strategy_fp():
    """STRATEGY_FILES 내용의 지문 (파일 시각이 그대로면 다시 읽지 않는다). 못 읽으면 None."""
    try:
        paths_ = [os.path.join(_CODE, f) for f in STRATEGY_FILES]
        key = tuple(atomicio.file_sig(p) for p in paths_)
        if _fp_cache["key"] != key:
            h = hashlib.sha1()
            for p in paths_:
                with open(p, "rb") as f:
                    h.update(f.read())
            _fp_cache.update(key=key, fp=h.hexdigest()[:10])
        return _fp_cache["fp"]
    except OSError:
        return None


def _num(v):
    """보고서의 숫자 칸을 읽는다 — 없으면(None) None, bool 은 숫자가 아니라 TypeError(JSON true 가 1.0 이 되지 않게), 문자열 숫자('3')는 읽는다."""
    if v is None:
        return None
    if isinstance(v, bool):
        raise TypeError("bool 은 숫자가 아니다")
    return float(v)


def strategy_validation(strategy, now=None):
    """(상태, 이유). 상태: PASS | FAIL | STALE | MISSING — PASS 만 통과다.
    PASS = 최적화가 채택 후보에게 요구하는 것 전부: 구간 검증(수익·점수·거래 수·낙폭·플러스 구간) + 시도 횟수에 따른 수익 기준(hurdle) + 같은 기간 BTC 보유보다 나음
      + 홀드아웃 확인 + 슬리피지 스트레스. 11-13 독립 리뷰 P2-4: 전에는 앞의 구간 검증만 보고 PASS 라 했다 — 'BTC 보다 못하고 홀드아웃도 안 본' 계열이 통과로 읽혔다.
      홀드아웃은 한 실행에 가장 좋은 계열의 후보 하나만 보므로(optimize.main), 규칙 전략 계열은 그 계열이 아니면 '확인 전'이라 PASS 가 아니다.
    STALE: 다음 중 하나 — 지금 설정·코드·데이터의 근거로 쓰지 않는다 (외부 리뷰 1·2차 11-12)
      · 보고서가 STALE_H 시간보다 오래됨 (보고서 ts, 없으면 파일 시각) · 다른 판의 기준(validation_version)
      · 전략 계산 코드 지문(strategy_fp)이 지금 코드와 다름 · 평가 설정 지문(eval_cfg: 기간·수수료·슬리피지·통과 기준)이 지금과 다름
      · 검증 자료의 마지막 봉(data_end)이 STALE_H 시간보다 오래됨
    지문 칸이 없는 옛 보고서는 그 항목만 건너뛴다 (배포 직후 모든 전략이 한꺼번에 STALE 이 되지 않게 — 다음 최적화가 지문을 적는다).
    전략군 단위 판정이다: 최적화는 전략군마다 파라미터를 다시 고르므로, 모델 프로필의 파라미터와 보고서의 파라미터는 원래 다르다 (모듈 설명)."""
    import optimize
    now = time.time() if now is None else now
    path = os.path.join(_root(), "reports/latest.json")
    rep = _read("reports/latest.json")
    if not rep:
        return "MISSING", "최적화 보고서가 없어요"
    fm = (rep.get("families") or {}).get(strategy)
    if not fm:
        return "MISSING", f"보고서에 {strategy} 검증 결과가 없어요"
    try:
        if isinstance(rep.get("ts"), bool):
            raise TypeError("ts 가 bool")
        ts = float(rep.get("ts") or os.path.getmtime(path))
    except (OSError, TypeError, ValueError):
        return "STALE", "보고서 시각을 알 수 없어요"
    if not (math.isfinite(ts) and math.isfinite(now)):          # NaN 은 '오래됨' 비교가 전부 False 라 영원히 신선해 보인다 — 시각을 모르면 STALE
        return "STALE", "보고서 시각이 유한한 숫자가 아니라 알 수 없어요"
    if now - ts > STALE_H * 3600:
        return "STALE", f"보고서가 {(now - ts) / 3600:.0f}시간 전 것이라 지금 근거로 쓰지 않아요 ({STALE_H}시간 기준)"
    ver = rep.get("validation_version", 1)
    if ver not in (1, VALIDATION_VERSION):                      # 판 표시가 없는 옛 보고서(= 1)는 이 관문만 건너뛴다 — 그런 보고서에는 기준·홀드아웃·스트레스 칸이 없어 아래에서 FAIL 이 된다 (PASS 가 될 수 없다)
        return "STALE", f"다른 판의 검증 기준({ver})으로 만든 보고서예요 (지금 {VALIDATION_VERSION})"
    if rep.get("strategy_fp") and strategy_fp() and rep["strategy_fp"] != strategy_fp():
        return "STALE", "전략 계산 코드가 보고서를 만든 뒤에 바뀌었어요 (다음 최적화에서 다시 검증)"
    if rep.get("eval_cfg") and rep["eval_cfg"] != optimize.eval_cfg():
        return "STALE", "평가 설정(기간·수수료·슬리피지·통과 기준)이 보고서를 만든 뒤에 바뀌었어요"
    try:
        de = _num(rep["data_end"]) if rep.get("data_end") is not None else None
    except (TypeError, ValueError):
        return "STALE", "검증 자료의 마지막 봉 시각을 읽을 수 없어요"
    if de is not None and not math.isfinite(de):
        return "STALE", "검증 자료의 마지막 봉 시각이 유한한 숫자가 아니라 알 수 없어요"
    if de is not None and now - de > STALE_H * 3600:
        return "STALE", f"검증 자료의 마지막 봉이 {(now - de) / 3600:.0f}시간 전이라 지금 근거로 쓰지 않아요"
    try:                                              # 값이 문자열로 저장돼 있어도('3') 숫자로 읽는다
        oos, score, blend = _num(fm["oos"]), _num(fm["score"]), _num(fm.get("blend", fm["score"]))        # bool(true)은 숫자가 아니다
        trades, mdd, pos = _num(fm["trades"]), abs(_num(fm["worst_mdd"])), _num(fm["positive_folds"])
        if None in (oos, score, blend, trades, pos):
            raise TypeError("값이 없다")
        n_folds = len(fm.get("folds") or [])          # folds 가 없는 옛 보고서도 예외 없이 '미통과'
    except (KeyError, TypeError, ValueError):
        return "FAIL", "검증 결과 항목이 빠졌거나 숫자가 아니에요"
    if not all(math.isfinite(x) for x in (oos, score, blend, trades, mdd, pos)):      # NaN 은 아래 비교를 전부 False 로 만들어 '기준 미달'과 구분되지 않는다 — 읽을 수 없는 값으로 분명히 FAIL
        return "FAIL", "검증 결과 항목이 빠졌거나 숫자가 아니에요"
    ok = (oos > 0 and score > 0 and blend > 0 and trades >= optimize.MIN_OOS_TRADES
          and mdd <= optimize.MAX_WORST_MDD and pos >= max(optimize.MIN_POSITIVE_FOLDS, 0.5 * n_folds))
    if not ok:
        return "FAIL", "검증 기준 미달"
    num = lambda v: float(v) if v is not None and not isinstance(v, bool) else None      # 없거나 bool 이면 None (아래에서 '확인 못 함 = 통과 아님')
    try:
        hurdle = num(fm.get("hurdle", rep.get("hurdle")))
        btc = num(fm.get("btc_hold", rep.get("btc_hold")))
        ho, st = fm.get("holdout"), fm.get("stress")
        if isinstance(ho, dict):
            ho = tuple(_num(ho[k]) for k in ("ret", "mdd", "n"))      # bool·없음은 TypeError → 아래 FAIL. 거래 수는 int 로 깎지 않고 그대로 holdout_ok 의 정수 검사에 넘긴다
            if None in ho:
                raise TypeError("홀드아웃 값이 없다")
        else:
            ho = None
        s_oos = num(st.get("oos")) if isinstance(st, dict) else None
    except (KeyError, TypeError, ValueError):
        return "FAIL", "기준·홀드아웃·스트레스 항목이 숫자가 아니에요"
    if hurdle is None or btc is None:
        return "FAIL", "시도 횟수 기준이나 BTC 보유 수익이 보고서에 없어 비교할 수 없어요"
    fin = lambda x: x is not None and math.isfinite(x)
    if not (fin(hurdle) and fin(btc) and fin(oos) and fin(score) and fin(blend) and fin(mdd) and fin(trades) and fin(pos)):
        return "FAIL", "기준·BTC 보유·검증 수치 가운데 유한한 숫자가 아닌 값이 있어 비교할 수 없어요"
    if s_oos is not None and not math.isfinite(s_oos):
        return "FAIL", "슬리피지 스트레스 값이 유한한 숫자가 아니라 확인할 수 없어요"
    if not oos > max(0.0, hurdle):
        return "FAIL", f"시험 구간 수익 {oos:+.1%} 가 시도 횟수 기준 {hurdle:+.1%} 에 못 미쳐요"
    if not oos > btc:
        return "FAIL", f"같은 기간 BTC 보유({btc:+.1%})보다 못해요"
    if s_oos is None or ho is None:
        return "FAIL", "구간 검증은 넘었지만 홀드아웃·스트레스 확인을 받지 않았어요 (채택 후보가 아님)"
    if not s_oos > 0:
        return "FAIL", f"슬리피지 스트레스에서 시험 구간 합이 {s_oos:+.1%} 예요"
    if not all(math.isfinite(x) for x in ho):
        return "FAIL", "홀드아웃 수익·낙폭·거래 수가 유한한 숫자가 아니라 확인할 수 없어요"
    n_ho = int(ho[2]) if ho[2] == int(ho[2]) else ho[2]          # 5.0 → 5 (문구 그대로), 2.5 는 그대로 넘겨 holdout_ok 가 '정수가 아니다'로 거른다
    ok_h, why_h = optimize.holdout_ok(ho[0], ho[1], n_ho)
    if not ok_h:
        return "FAIL", f"홀드아웃에서 {why_h}"
    return "PASS", ""


def strategy_passed_validation(strategy, now=None):
    return strategy_validation(strategy, now)[0] == "PASS"


def strategy_validated(strategy, model="main"):
    """모델의 전략이 검증을 통과했는지. 자동(main) 모델은 최적화가 '신규 진입 보류'가 아니면 통과로 본다."""
    if model == "main":
        act = _read("active.json") or {}
        return bool(act) and not act.get("pause_entries")
    return strategy_passed_validation(strategy)
