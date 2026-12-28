"""전력거래소 '오늘 전력수급현황'(5분 단위) → 시간별 실제 수요. 표준 라이브러리만 씁니다. 매일 받는 일은 GitHub Actions 가 합니다(powerfc.nightly).

    python -m powerfc.collect --dir power-live                    # 지금까지의 오늘 자료 받기
    python -m powerfc.collect --dir power-live --file 받은파일.csv --push   # 전력거래소에서 받은 지난 자료 넣기

- 자료: 공공데이터포털 '한국전력거래소_오늘전력수급현황조회_GW'(15158703). 그날 0시부터 지금까지의 5분 값을 줍니다.
  지난 날짜는 다시 받을 수 없어서, 하루가 끝나기 직전(23시대)에 받아야 그날이 온전히 남습니다.
- 인증키: 환경변수 DATA_GO_KR_KEY 로만 받습니다. 붙여 넣을 때 섞인 줄바꿈·공백은 지우고, 화면·파일·오류 문구 어디에도 쓰지 않습니다.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

URL = "https://apis.data.go.kr/B552115/Sukub5mToday/getSukub5mToday"
KEY_ENV = "DATA_GO_KR_KEY"
ACTUAL = "actual_hourly.csv"
MIN_SAMPLES = 10  # 5분 자료 12개 중 10개 이상이 있는 시간만 '확정'
PAGE_ROWS = 300  # 하루 5분 자료는 288개
TIME_KEYS = ("baseDatetime", "기준일시")
LOAD_KEYS = ("currPwrTot", "현재수요")


class PortalError(RuntimeError):
    pass


def _pick(row: dict, names: tuple[str, ...]):
    """'현재수요(MW)' 처럼 단위가 붙은 이름도 찾음"""
    for k, v in row.items():
        if k and any(k.strip().lower().startswith(n.lower()) for n in names):
            return v
    return None


def parse_items(body: bytes) -> list[dict]:
    """공공데이터포털 응답(JSON 또는 XML) → 시각과 수요가 있는 행. 포털이 오류를 돌려주면 PortalError."""
    text = body.decode("utf-8-sig", "replace").strip()
    rows: list[dict] = []
    codes: list[tuple[str, str]] = []

    def walk(v):
        if isinstance(v, dict):
            code = v.get("resultCode", v.get("returnReasonCode"))
            if code is not None:
                codes.append((str(code), str(v.get("resultMsg") or v.get("returnAuthMsg") or "")))
            if _pick(v, TIME_KEYS) is not None and _pick(v, LOAD_KEYS) is not None:
                rows.append(v)
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    if text[:1] in ("{", "["):
        walk(json.loads(text))
    else:
        root = ET.fromstring(text)
        code = root.findtext(".//resultCode") or root.findtext(".//returnReasonCode")
        if code:
            codes.append((code, root.findtext(".//resultMsg") or root.findtext(".//returnAuthMsg") or ""))
        rows = [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")]
    for code, msg in codes:
        if code.strip("0"):
            raise PortalError(f"포털 오류 {code}: {msg}")
    return rows


def parse_time(v) -> datetime | None:
    digits = re.sub(r"\D", "", str(v))
    for fmt, n in (("%Y%m%d%H%M%S", 14), ("%Y%m%d%H%M", 12)):
        if len(digits) == n:
            try:
                return datetime.strptime(digits, fmt)
            except ValueError:
                return None
    return None


def to_hourly(items: list[dict]) -> dict[datetime, tuple[float, int]]:
    """5분 자료 → {시간 시작: (평균 MW, 표본 수)}. 'HH:05~(HH+1):00' 표본이 HH시 구간(전력거래소 'N시' = N-1~N시와 같은 규칙).
    같은 시각이 두 번 오면(페이지가 겹칠 때) 한 번만 셉니다."""
    samples: dict[datetime, float] = {}
    for it in items:
        t, v = parse_time(_pick(it, TIME_KEYS)), _pick(it, LOAD_KEYS)
        try:
            mw = float(str(v).replace(",", ""))
        except ValueError:
            continue
        if t is not None and mw > 0:
            samples[t] = mw
    hours: dict[datetime, list[float]] = {}
    for t, mw in samples.items():
        hours.setdefault((t - timedelta(minutes=1)).replace(minute=0, second=0), []).append(mw)
    return {h: (sum(v) / len(v), len(v)) for h, v in hours.items()}


def load_actual(path: Path) -> dict[datetime, tuple[float, int]]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        return {datetime.fromisoformat(r["ts"]): (float(r["demand_mw"]), int(r["samples"])) for r in csv.DictReader(f)}


def merge_actual(new: dict[datetime, tuple[float, int]], path: Path) -> int:
    """표본이 더 많은 값으로만 바꿈 (늦게 받은 온전한 시간이 앞서 받은 일부를 덮음)"""
    cur = load_actual(path)
    changed = 0
    for h, (v, n) in new.items():
        if h not in cur or n > cur[h][1]:
            cur[h] = (v, n)
            changed += 1
    if changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(["ts", "demand_mw", "samples"])
            for h in sorted(cur):
                w.writerow([h.strftime("%Y-%m-%d %H:%M"), round(cur[h][0], 1), cur[h][1]])
    return changed


def read_key() -> str:
    """환경변수의 인증키. 섞인 줄바꿈·공백을 지우고 Encoding 키는 풀어 줌.
    GitHub 는 저장된 비밀값 그대로만 가리므로, 다듬은 키와 주소에 들어가는 꼴도 가리게 함."""
    key = urllib.parse.unquote("".join(os.environ.get(KEY_ENV, "").split()))
    if not key:
        raise SystemExit(f"환경변수 {KEY_ENV} 이 없습니다.")
    if "GITHUB_ACTIONS" in os.environ:
        for k in sorted({key, urllib.parse.quote(key, safe=""), urllib.parse.quote_plus(key)}):
            print(f"::add-mask::{k}", flush=True)
    return key


def fetch(key: str, opener=urllib.request.urlopen) -> list[dict]:
    """오늘 0시부터 지금까지의 5분 자료. 한 번에 다 오지 않으면 다음 쪽을 이어 받음."""
    rows: list[dict] = []
    for page in range(1, 8):
        q = urllib.parse.urlencode({"serviceKey": key, "pageNo": page, "numOfRows": PAGE_ROWS, "dataType": "xml"})
        req = urllib.request.Request(f"{URL}?{q}", headers={"User-Agent": "power-demand-live"})
        try:
            with opener(req, timeout=60) as r:
                got = parse_items(r.read())
        except urllib.error.HTTPError as e:
            raise PortalError(f"HTTP {e.code} (401·403 이면 키나 활용신청을 확인)") from None
        except PortalError as e:
            raise PortalError(str(e).replace(key, "***")) from None
        except Exception as e:  # 오류 글에 요청 주소(키 포함)가 섞일 수 있어 종류만 남김
            raise PortalError(f"연결 실패 {type(getattr(e, 'reason', e)).__name__}") from None
        seen = {str(_pick(r, TIME_KEYS)) for r in rows}
        fresh = [r for r in got if str(_pick(r, TIME_KEYS)) not in seen]
        rows += fresh
        if not fresh or len(rows) >= 288:
            break
    return rows


def read_file(path: Path) -> list[dict]:
    """전력거래소에서 내려받은 지난 5분 자료(CSV). 첫머리에 제목 줄이 있어도 '기준일시' 줄부터 읽음."""
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp949")
    lines = text.splitlines()
    head = next((i for i, ln in enumerate(lines) if "기준일시" in ln and "현재수요" in ln), None)
    if head is None:
        raise SystemExit(f"{path.name}: '기준일시'와 '현재수요' 열을 찾지 못했습니다. CSV 로 받은 파일인지 확인하세요.")
    return list(csv.DictReader(io.StringIO("\n".join(lines[head:]))))


# ---------- git ----------


def git(d: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(d), *args], capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise RuntimeError(f"git {args[0]} 실패: {r.stderr.strip()[-300:]}")
    return r.stdout


def commit_push(d: Path, message: str, files: tuple[str, ...] = (ACTUAL,), tries: int = 3, wait: float = 5) -> bool:
    """files 만 커밋해서 올림. 그 사이 올라온 커밋이 있으면 그 위에 다시 얹음. 바뀐 게 없으면 False."""
    git(d, "add", *(f for f in files if (d / f).exists()))
    if git(d, "diff", "--cached", "--name-only").strip():
        git(d, "commit", "-q", "-m", message)
    for i in range(tries):
        git(d, "pull", "--rebase", "--autostash", "-q")
        if not git(d, "log", "--oneline", "@{u}..").strip():
            return False
        try:
            git(d, "push", "-q")
            return True
        except RuntimeError:
            if i == tries - 1:
                raise
            time.sleep(wait)
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="전력거래소 5분 수요 → 시간별 실제 수요")
    ap.add_argument("--dir", type=Path, required=True, help="power-live 브랜치를 받아 둔 폴더")
    ap.add_argument("--file", type=Path, nargs="*", help="포털 대신 내려받은 CSV 에서 읽기")
    ap.add_argument("--push", action="store_true", help="커밋하고 올리기")
    a = ap.parse_args(argv)
    if a.file:
        rows = [r for p in a.file for r in read_file(p)]
    else:
        key = read_key()
        try:
            rows = fetch(key)
        except PortalError as e:
            raise SystemExit(str(e)) from None
    hourly = to_hourly(rows)
    if not hourly:
        raise SystemExit("응답에서 시각·수요를 찾지 못했습니다. 포털 페이지에서 항목 이름이 바뀌었는지 확인하세요.")
    if a.push:
        git(a.dir, "pull", "--rebase", "--autostash", "-q")
    n = merge_actual(hourly, a.dir / ACTUAL)
    last = max(hourly)
    print(f"5분 자료 {len(rows)}개 · 바뀐 시간 {n}개 · 마지막 {last:%Y-%m-%d %H}시", file=sys.stderr)
    if a.push:
        print("올림" if commit_push(a.dir, f"actual: {last:%Y-%m-%d %H}시까지") else "올릴 것 없음", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
