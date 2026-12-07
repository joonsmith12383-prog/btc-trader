# 【抜粋についての注記（日本語）】
# 役割: 設定・帳簿などのファイルを「書き込み中にプロセスが落ちても壊れたファイルが残らない」ように書く共通モジュールです。
# 注目点: 一時ファイル → fsync → os.replace → ディレクトリ fsync の順序と、正常な旧版だけを .bak として残し、壊れた版は .broken に退避する点。
# 注目点: read_json_or_bak() は本体も .bak も読めなければ黙って既定値に戻さず例外にします（設定が意図せず変わったまま動くより、止まる方が安全）。
# 以下は原本をそのまま（無修正で）転載しています（コメント・docstring は韓国語）。

"""공통 내구 쓰기 (2026-11-08 구조 정리): 설정·채택·의도 장부·대사·매니저 파일을 '쓰다 끊겨도 깨진 파일이 남지 않게' 쓴다.

왜: 프로젝트 전체에 fsync 가 한 곳도 없었고, 설정(settings.json)·채택(active.json) 같은 파일은 임시 파일 없이 바로 덮어썼다.
    쓰는 도중 프로세스가 죽거나 전원이 나가면 반쯤 쓰인 파일이 남아 다음 기동이 실패하거나(설정) 옛 값으로 조용히 돌아갈 수 있었다(11-07 외부 리뷰 P1 #8, 11-08 평가).
규칙:
- write_json_atomic: 같은 폴더의 임시 파일에 쓰고 flush → fsync → os.replace → 폴더 fsync. 끊겨도 '이전 완전본' 아니면 '새 완전본' 둘 중 하나만 남는다.
  임시 파일 이름에 pid·스레드·일련번호가 들어가고, 같은 경로의 쓰기는 프로세스 안에서 잠금으로 직렬화한다 (대시보드는 요청마다 스레드라 같은 파일을 동시에 쓸 수 있다 — 11-08 검토 F5).
  bak=True 면 교체 직전 완전본을 <파일>.bak 로 남긴다 — 읽는 쪽이 깨진 파일 대신 .bak 로 복구할 수 있게. 단 '지금 파일이 정상(JSON 으로 읽히고 검사 통과)'일 때만 .bak 로 승격한다.
  깨진 파일은 .bak 를 덮지 않고 <파일>.broken 으로 치워 둔다 (11-08 검토 F2: 복구 뒤 다음 저장이 마지막 정상본을 깨진 파일로 덮던 결함). 새 .bak 를 먼저 만든 뒤 옛 것을 바꾼다 (F7: 링크 실패 때 .bak 가 사라지지 않게).
- append_line: 덧붙이기 기록(의도 장부·체결·자산 줄)은 flush+fsync 까지 한다. 기본은 fsync 하지만 자주 쓰는 로그는 fsync=False 로 끌 수 있다.
  파일 끝에 개행이 없으면(정전으로 잘린 줄) 먼저 개행을 붙여 새 줄이 잘린 조각과 붙지 않게 한다 (11-08 검토 F1).
- durable=False: 다시 만들 수 있는 캐시(ml_cache, 보고서, 상태 표시)는 임시 파일+교체만 하고 fsync 는 생략한다 (불필요한 디스크 동기화를 줄인다). 설정·장부·채택 파일은 기본값(durable=True).
- validate: 쓰기 전에 값을 검사한다 (필수 키 목록 또는 검사 함수). 검사에 걸리면 아무것도 쓰지 않고 예외 — 깨진 값으로 정상 파일을 덮지 않게. 읽을 때도 같은 검사를 .bak 에 적용해 '정상 JSON 이지만 내용이 깨진' 백업으로 복구하지 않는다.
- 파일 여러 개를 각각 원자적으로 써도 파일 사이의 트랜잭션은 보장되지 않는다. 묶어서 맞아야 하는 상태(채택 start→적용→end)는 explog 처럼 시작·끝 기록으로 복구한다.
- 이 모듈은 version.CORE_FILES 밖이다. CORE 파일(statefile.py, bot.py 등)은 자료 수집 기간(~2027-01-28)에 바꾸지 않으므로 여기서는 비CORE 쓰기만 바꾼다.
- 실패는 숨기지 않는다: 쓰기 예외는 그대로 올린다(호출자가 처리). 임시 파일은 실패 시 지운다. 원본은 어떤 실패에도 그대로 남는다.
"""
import itertools
import json
import os
import shutil
import threading

_seq = itertools.count()
_locks_guard = threading.Lock()
_locks = {}


def _path_lock(path):
    """같은 경로의 쓰기를 프로세스 안에서 직렬화하는 잠금 (경로마다 하나)."""
    key = os.path.abspath(path)
    with _locks_guard:
        lk = _locks.get(key)
        if lk is None:
            lk = _locks[key] = threading.Lock()
        return lk


def _tmp_name(path):
    return f"{path}.{os.getpid()}.{threading.get_ident()}.{next(_seq)}.tmp"


def _fsync_dir(path):
    """폴더 항목(이름 교체)까지 디스크에 내려보낸다. 지원하지 않는 파일시스템이면 조용히 넘어간다."""
    try:
        fd = os.open(os.path.dirname(os.path.abspath(path)) or ".", os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class ValidationError(ValueError):
    """쓰려는(또는 읽은) 값이 검사에 걸렸다 — 정상 파일을 깨진 값으로 덮지 않으려고 멈춘 것."""


def file_sig(path):
    """'파일이 바뀌었나' 판정 열쇠 (mtime 나노초, 크기, inode). 없으면 OSError (os.path.getmtime 과 같게).
    파일 시각만 보면 리눅스(서버)에서 몇 ms 안의 두 번 쓰기가 같은 시각이 되어 바뀐 내용을 놓친다 — 원자적 교체는 inode 가, 덧붙이기는 크기가 바뀐다
    (11-12 서버 전체 시험: 맥에서는 통과·리눅스에서 '파일이 바뀌면 새로 읽는다' 시험 실패)."""
    st = os.stat(path)
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def check(obj, validate):
    """validate 가 키 목록이면 dict 에 그 키가 모두 있어야 하고, 함수면 False·문자열(실패 이유)을 돌려주거나 예외를 내면 실패. None 이면 검사 없음.
    문자열도 실패로 본다 (외부 리뷰 2차 11-12: 실패 이유를 문자열로 돌려준 검사 함수가 참으로 평가돼 잘못된 장부를 통과시켰다)."""
    if validate is None:
        return
    if callable(validate):
        try:
            ok = validate(obj)
        except Exception as e:
            raise ValidationError(f"검사 함수 실패: {e!r}") from e
        if ok is False or isinstance(ok, str):
            raise ValidationError(ok if isinstance(ok, str) and ok else "검사 함수가 False")
        return
    if not isinstance(obj, dict):
        raise ValidationError(f"dict 가 아님: {type(obj).__name__}")
    missing = [k for k in validate if k not in obj]
    if missing:
        raise ValidationError(f"필수 키 없음: {missing}")


def _promote_bak(path, current_ok, encoding):
    """교체 직전의 현재 파일을 .bak 로 승격한다 — 현재 파일이 정상일 때만. 깨진 파일은 .broken 으로 치운다.
    새 .bak 를 임시 이름으로 먼저 만든 뒤 바꿔치기해서, 링크·복사가 실패해도 옛 .bak 가 사라지지 않는다."""
    if not os.path.exists(path):
        return
    b = path + ".bak"
    try:
        with open(path, encoding=encoding) as f:
            ok = current_ok(f.read())
    except (OSError, ValueError):
        ok = False
    if not ok:
        bt = _tmp_name(path + ".broken")
        try:                                               # 진단용으로 한 벌만 남긴다 (덮어씀). .bak 는 건드리지 않는다 → 마지막 정상본이 살아남는다
            try:                                           # 이름을 옮기지 않고 한 이름 더 — 새 본문으로 바꾸기 전에 죽어도 본문 자리가 비지 않는다 (비면 '파일 없음 = 초기화'로 읽힌다)
                os.link(path, bt)
            except OSError:
                shutil.copyfile(path, bt)
            os.replace(bt, path + ".broken")
        except OSError:
            try:
                os.remove(bt)
            except OSError:
                pass
        return
    bt = _tmp_name(b)
    try:
        try:
            os.link(path, bt)                                # 하드링크: 복사 없이 완전본을 한 이름 더 (끊겨도 둘 다 완전본)
        except OSError:
            shutil.copyfile(path, bt)                        # 링크를 못 쓰는 파일시스템이면 복사
        os.replace(bt, b)
    except OSError:
        try:
            os.remove(bt)
        except OSError:
            pass


def write_text_atomic(path, text, bak=False, encoding="utf-8", durable=True, current_ok=None):
    """문자열을 원자적으로 쓴다 (임시 파일 → fsync → 교체 → 폴더 fsync). bak=True 면 직전 완전본을 path+'.bak' 로 남긴다.
    current_ok(text)->bool 은 .bak 로 승격할 현재 파일의 검사 (없으면 '읽히면 정상'). durable=False 면 fsync 를 생략한다 (다시 만들 수 있는 캐시용).
    디스크 부족·권한 오류 등 어떤 실패에도 원본은 그대로 남고 임시 파일은 지운다."""
    with _path_lock(path):
        tmp = _tmp_name(path)
        try:
            with open(tmp, "w", encoding=encoding) as f:
                f.write(text)
                f.flush()
                if durable:
                    os.fsync(f.fileno())
            if bak:
                _promote_bak(path, current_ok or (lambda _t: True), encoding)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        if durable:
            _fsync_dir(path)


def write_json_atomic(path, obj, bak=False, validate=None, durable=True, **kw):
    """json.dump 대신 쓴다. kw 는 json.dumps 인자(indent, ensure_ascii, default, sort_keys). ensure_ascii 기본 False.
    validate: 필수 키 목록 또는 검사 함수 — 걸리면 ValidationError, 파일은 건드리지 않는다. durable=False 는 캐시용(fsync 생략).
    bak=True 일 때 현재 파일은 'JSON 으로 읽히고 validate 를 통과'해야 .bak 로 승격된다."""
    kw.setdefault("ensure_ascii", False)
    check(obj, validate)
    text = json.dumps(obj, **kw)                       # 직렬화 실패도 파일을 건드리기 전에 난다

    def _ok(t):
        try:
            check(json.loads(t), validate)
            return True
        except (ValueError, TypeError):
            return False
    write_text_atomic(path, text, bak=bak, durable=durable, current_ok=_ok)


def append_line(path, line, fsync=True, encoding="utf-8"):
    """한 줄을 덧붙이고 (기본) 디스크까지 내려보낸다. line 끝에 개행이 없으면 붙인다.
    파일 끝이 개행으로 끝나지 않으면(앞 줄이 잘렸다면) 개행을 먼저 넣어 새 줄이 잘린 조각과 한 줄로 붙지 않게 한다."""
    if not line.endswith("\n"):
        line += "\n"
    data = line.encode(encoding)
    with _path_lock(path):
        with open(path, "a+b") as f:                      # a+b: 덧붙이기지만 읽기도 된다 (마지막 바이트 확인용; 쓰기는 항상 끝에 붙는다)
            f.seek(0, os.SEEK_END)
            if f.tell() > 0:
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    f.write(b"\n")
            f.write(data)
            f.flush()
            if fsync:
                os.fsync(f.fileno())


def append_json_line(path, obj, fsync=True, **kw):
    kw.setdefault("ensure_ascii", False)
    append_line(path, json.dumps(obj, **kw), fsync=fsync)


def read_json_or_bak(path, default=None, validate=None, bak_if_missing=False):
    """깨진 JSON(또는 validate 에 걸리는 내용)이면 .bak(마지막 완전본)으로 복구해 읽는다 → (값, 출처: 'file'|'bak'|'missing').
    .bak 도 같은 검사를 통과해야 한다. 둘 다 못 읽으면 예외 (조용히 기본값으로 넘기지 않는다 — 설정이 바뀐 채 도는 것보다 멈추는 쪽이 안전).
    bak_if_missing=True: 본문이 없어도 .bak 이 있으면 그것으로 (자동 운영 상태·시험 횟수처럼 '없어짐 = 초기화'가 아닌 파일). 기본은 False —
    사람이 지워 초기화하는 파일(수동 주문 결과·모의 설정 덧씌우기)에서 옛 .bak 이 되살아나지 않게."""
    try:
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
        check(obj, validate)
        return obj, "file"
    except FileNotFoundError:
        if bak_if_missing and os.path.exists(path + ".bak"):
            with open(path + ".bak", encoding="utf-8") as f:          # 깨졌으면 예외 그대로 (본문도 없고 .bak 도 못 읽음 = 복구 실패)
                obj = json.load(f)
            check(obj, validate)
            return obj, "bak"
        return default, "missing"
    except (OSError, ValueError) as e:                 # ValidationError 도 ValueError
        try:
            with open(path + ".bak", encoding="utf-8") as f:
                obj = json.load(f)
            check(obj, validate)
            return obj, "bak"
        except (OSError, ValueError):
            raise e
