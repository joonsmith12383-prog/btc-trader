# 【抜粋についての注記（日本語）】
# 役割: 少額の実取引が動いている間、自動チューナーや研究機能がペーパートレード（模擬売買）側の設定を自動で書き換えないよう「凍結」（自動変更を止める）する判定です。
# 注目点: 設定ファイルや状態ファイルが読めないときは「判断できない＝凍結」とする fail-closed 設計（frozen() の except 節）。
# 注目点: 凍結対象の一覧が取得できなくても空集合にせず、凍結が気付かないうちに外れる経路を塞いでいます（_sources のフォールバック）。
# 以下は原本をそのまま（無修正で）転載しています（コメント・docstring は韓国語）。

"""자동 적용 동결 (S6·D33·D63). 실거래 통합형이 따라 하는 소스 모델(ensemble.SOURCES)의 모의 설정을, 실거래 통합형이 도는 동안 자동으로 바꾸지 않는다.
왜: 통합형 실거래는 소스 모델의 모의 상태를 읽어 따라 산다. 그 사이 튜너·연구·분석 봇·최적화가 소스 설정을 바꾸면
    판정 기간 동안 '돌고 있는 규칙'이 사람 모르게 바뀐다 (기준 문서 11-05 결정 3 '소스 규칙 v1.2 그대로').
- 동결 판정 (읽기만):
  a) settings.json 을 지금 다시 읽어 LIVE_BUDGETS.ensemble > 0 (감독은 오래 떠 있는 프로세스라 import 때 값만 보면 예산을 켠 직후를 놓친다)
  b) 또는 실거래 통합형 상태 파일이 virtual·budget > 0·beat 2시간 안 (예산을 지웠어도 아직 돌고 있음)
  c) 설정 파일을 못 읽으면 전부 동결 (모름은 동결 — fail-closed)
- 막는 것은 채택·교체다. 취소·되돌림은 위험을 줄이는 방향이라 막지 않는다 (D33 — 막는 쪽은 각 build 가 정한다).
- pinned: 동결 중인 소스의 가중치 배율(holding 신뢰 배율)을 동결 시작 때 값으로 고정한다 (D63). 같은 파일 data/freeze.json 의 pins.
동결은 실거래 통합형 예산이 있을 때만 걸리므로 지금(예산 없음) 비용은 0 이다."""
import fcntl
import json
import math
import os
from contextlib import contextmanager

import atomicio
import clock
import config
import models
import paths

LIVE_BEAT_S = 2 * 3600            # 실거래 상태 파일의 beat 가 이 안이면 '돌고 있음' (review·feed 와 같은 2시간)
_FALLBACK_SOURCES = ("aggressive", "trend", "momentum", "reversion", "surge", "main")   # ensemble 을 못 읽을 때 (dash_supervisor 와 같은 사본)


def path():
    """동결 기록 파일 (since·pins). 기록 루트 기준 — 감독과 통합형 봇이 같은 파일을 본다."""
    return paths.data("freeze.json")


def _sources():
    """동결 대상 = 실거래 통합형이 따라 하는 소스. 함수 안 import — ensemble 은 models 를 import 하므로 모듈 수준 순환을 피한다."""
    try:
        import ensemble
        return set(ensemble.SOURCES)
    except Exception:              # 못 읽어도 대상이 비면 안 된다 (동결이 조용히 풀림)
        return set(_FALLBACK_SOURCES)


def _won(v):
    try:
        return f"{float(v):,.0f}원"
    except (TypeError, ValueError):
        return str(v)


def _budget(src):
    """LIVE_BUDGETS 사전에서 ensemble 예산. 값이 숫자가 아니거나 NaN 이면 ValueError (모름 — 호출자가 동결로 본다)."""
    if src is None:
        return 0.0
    if not isinstance(src, dict):
        raise ValueError("LIVE_BUDGETS 가 사전이 아니에요")
    v = src.get("ensemble")
    if v is None:
        return 0.0
    b = float(v)
    if not math.isfinite(b):
        raise ValueError("LIVE_BUDGETS.ensemble 이 유한한 수가 아니에요")
    return b


def frozen(now=None):
    """(자동 적용을 멈출 모델 집합, 이유). 동결이 아니면 (set(), None)."""
    now = clock.now() if now is None else float(now)
    src = _sources()
    try:
        st, _ = config.read_settings_file()
        b = max(_budget(st.get("LIVE_BUDGETS")), _budget(getattr(config, "LIVE_BUDGETS", None)))
    except Exception as e:          # 깨진 설정·.bak 도 깨짐·이상한 값: 예산을 모른다 → 동결
        return src, f"설정을 읽을 수 없음 — 모름은 동결 ({type(e).__name__})"
    if b > 0:
        return src, f"실거래 통합형 예산 {_won(b)}"
    sp = models.live_files("ensemble")["state"]
    try:
        s, _ = atomicio.read_json_or_bak(sp, default=None)
    except Exception as e:          # 상태 파일이 있는데 못 읽음: 돌고 있는지 모른다 → 동결
        return src, f"실거래 통합형 상태를 읽을 수 없음 — 모름은 동결 ({type(e).__name__})"
    if isinstance(s, dict) and s.get("virtual"):
        try:
            budget = float(s.get("budget") or 0)
            beat = float(s.get("beat"))
        except (TypeError, ValueError):
            budget, beat = 0.0, float("nan")
        if budget > 0 and math.isfinite(beat) and now - beat <= LIVE_BEAT_S:
            return src, f"실거래 통합형이 돌고 있음 (예산 {_won(budget)})"
    return set(), None


def is_frozen(model, now=None):
    return model in frozen(now)[0]


def mirror_frozen(now=None):
    """(자동 적용을 멈출 모의=실거래(mirror) 모델 집합, 이유) — 2026-11-17.
    mirror 모델은 실거래가 모의 설정을 그대로 쓴다. 그 모델의 실거래 봇이 도는 동안 튜너·연구·분석 봇이 설정을 바꾸면 돌고 있는 진짜 돈의 규칙이
    사람 모르게 바뀌므로(또는 모의만 바뀌어 둘이 달라지므로), 그 모델 자신의 실거래 예산이 있거나 실거래 봇이 돌고 있으면 채택·교체를 멈춘다.
    실거래가 꺼져 있는 동안의 자동 개선은 그대로 — 다음에 실거래를 켤 때 그 설정으로 시작한다. 판정은 frozen() 과 같은 규칙 (모름은 동결).
    frozen() 과 따로 둔다: frozen 은 통합형의 가중치 고정(pinned)에도 쓰여 대상이 달라지면 안 된다."""
    now = clock.now() if now is None else float(now)
    mirrors = sorted(m for m, p in models.MODELS.items() if p.get("mirror"))
    if not mirrors:
        return set(), None
    try:
        st, _ = config.read_settings_file()
        b_file, b_mem = st.get("LIVE_BUDGETS"), getattr(config, "LIVE_BUDGETS", None)
        for src in (b_file, b_mem):
            if src is not None and not isinstance(src, dict):
                raise ValueError("LIVE_BUDGETS 가 사전이 아니에요")
    except Exception as e:
        return set(mirrors), f"설정을 읽을 수 없음 — 모름은 동결 ({type(e).__name__})"
    out, why = set(), []
    for m in mirrors:
        try:
            b = max(float((b_file or {}).get(m) or 0), float((b_mem or {}).get(m) or 0))
            if not math.isfinite(b):
                raise ValueError("예산이 유한한 수가 아니에요")
        except (TypeError, ValueError) as e:
            out.add(m); why.append(f"{m} 예산을 읽을 수 없음 ({type(e).__name__})")
            continue
        if b > 0:
            out.add(m); why.append(f"{m} 실거래 예산 {_won(b)}")
            continue
        try:
            s, _ = atomicio.read_json_or_bak(models.live_files(m)["state"], default=None)
        except Exception as e:
            out.add(m); why.append(f"{m} 실거래 상태를 읽을 수 없음 ({type(e).__name__})")
            continue
        if isinstance(s, dict) and s.get("virtual"):
            try:
                budget, beat = float(s.get("budget") or 0), float(s.get("beat"))
            except (TypeError, ValueError):
                budget, beat = 0.0, float("nan")
            if budget > 0 and math.isfinite(beat) and now - beat <= LIVE_BEAT_S:
                out.add(m); why.append(f"{m} 실거래 봇이 돌고 있음 (예산 {_won(budget)})")
    return out, ("; ".join(why) if why else None)


@contextmanager
def _locked():
    """감독(status)과 통합형 봇(pinned)이 같은 파일을 고쳐 쓰므로 프로세스 사이 잠금. 잠금 파일을 못 만들면 잠금 없이 (기록만 겹칠 수 있다)."""
    fd = None
    try:
        d = paths.data("locks")
        os.makedirs(d, exist_ok=True)
        fd = os.open(os.path.join(d, "freeze.lock"), os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        if fd is not None:
            os.close(fd)
        fd = None
    try:
        yield
    finally:
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def _read():
    """기록 파일 → dict. 없으면 {}. 못 읽으면 예외 (호출자가 정한다)."""
    d, _ = atomicio.read_json_or_bak(path(), default={})
    if not isinstance(d, dict):
        raise ValueError("freeze.json 이 객체(dict)가 아니에요")
    return d


def _write(d):
    os.makedirs(os.path.dirname(path()), exist_ok=True)
    atomicio.write_json_atomic(path(), d, bak=True)


def status(now=None):
    """{"frozen": [정렬 목록], "why", "since"}. 처음 동결된 시각을 data/freeze.json 에 남기고, 풀리면 since·pins 를 지운다.
    파일을 못 읽거나 못 써도 판정 자체는 돌려준다 (since 만 이번 시각으로)."""
    now = clock.now() if now is None else float(now)
    fz, why = frozen(now)
    since = None
    try:
        with _locked():
            try:
                d = _read()
            except Exception:
                d = {}                     # 깨진 기록: 새로 시작 (판정은 설정에서 다시 하므로 잃는 것은 since·고정값뿐)
            old = dict(d)
            if fz:
                since = d.get("since") or now
                d.update(since=since, frozen=sorted(fz), why=why)
            else:
                d.pop("since", None)
                d.pop("pins", None)        # 동결이 풀리면 고정값도 푼다 (다음 동결은 그때 값으로 다시 고정)
                d.update(frozen=[], why=None)
            if d != old:
                d["ts"] = now
                _write(d)
    except Exception:
        since = since or (now if fz else None)
    return {"frozen": sorted(fz), "why": why, "since": since}


def pinned(key, fn, model, now=None):
    """D63: model 이 동결이면 pins[key] (없으면 fn() 을 계산해 저장 후 반환), 동결이 아니면 pins[key] 를 지우고 fn().
    파일을 못 읽거나 못 쓰면 fn() — 이 값은 가중치 배율이라 막는 쪽(진입 승인·예산)이 따로 있다."""
    if not is_frozen(model, now):
        try:
            with _locked():
                d = _read()
                pins = d.get("pins")
                if isinstance(pins, dict) and key in pins:
                    del pins[key]
                    _write(d)
        except Exception:
            pass
        return fn()
    v = missing = object()
    try:
        with _locked():
            d = _read()
            pins = d.get("pins") if isinstance(d.get("pins"), dict) else {}
            if key in pins:
                return pins[key]
            v = fn()
            json.dumps(v)                 # JSON 으로 못 남기는 값은 고정하지 않는다 (아래 except)
            pins[key] = v
            d["pins"] = pins
            _write(d)
            return v
    except Exception:
        return fn() if v is missing else v
