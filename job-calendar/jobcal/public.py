"""공공기관 채용공고: 잡알리오(job.alio.go.kr) 목록 또는 공공데이터포털 API → 에너지·데이터 공고만

같은 공고를 두 길로 받을 수 있고, 어느 길로 받아도 id(alio:<공고 번호>)가 같습니다.
- 키가 없을 때: 잡알리오 공개 목록 화면. 저작권정책이 자유 이용을 허용하고, 로그인 없이 보이는 목록입니다.
- DATA_GO_KR_KEY 가 있을 때: 재정경제부_공공기관 채용정보 조회서비스(data.go.kr/data/15125273).
  인사혁신처_공공취업정보 조회 서비스(data.go.kr/data/15156780, 나라일터)도 활용 신청이 돼 있으면 함께 받습니다.

공공데이터포털은 해외에서 막힐 수 있어, 한국 PC 에서 `python -m jobcal.cli public` 으로 받아 data/public.json 만
커밋하면 매일 도는 collect 가 그 파일을 합칩니다(README '한국 PC 에서 받기').
인증키는 환경변수로만 받고 기록·오류 글에 남기지 않습니다.
"""

import datetime as dt
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

from . import classify as C

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "data" / "public.json"
KEY_ENV = "DATA_GO_KR_KEY"
UA = "job-calendar/1.0 (+https://github.com/0Ju12/data-projects; daily, low volume)"
LIST = "https://job.alio.go.kr/recruit.do?pageNo={page}&pageSet=50"
VIEW = "https://job.alio.go.kr/recruitview.do?idx={idx}"
MOEF = "https://apis.data.go.kr/1051000/recruitment/list"
GOJOBS = "https://apis.data.go.kr/1760000/PblJobService/getList"
SRC, SRC_GOJOBS = "잡알리오", "나라일터"
FRESH_DAYS = 2  # public.json 이 이보다 오래되면 직접 받아 봄


class FetchError(Exception):
    pass


def api_key():
    """환경변수의 인증키. 붙여 넣다가 가운데에 들어간 줄바꿈·공백은 지움"""
    return re.sub(r"\s+", "", os.environ.get(KEY_ENV, ""))


def secrets(key=None):
    """가려야 할 글자들: 다듬은 키, 주소에 들어가는 모양, 저장된 그대로의 값과 그 줄들(긴 것부터)"""
    raw = os.environ.get(KEY_ENV, "") if key is None else key
    clean = re.sub(r"\s+", "", raw)
    base = {raw.strip(), clean, urllib.parse.unquote(clean), *(x for x in raw.split() if len(x) >= 8)} - {""}
    every = base | {urllib.parse.quote(k, safe="") for k in base} | {urllib.parse.quote_plus(k) for k in base}
    return sorted(every, key=len, reverse=True)


def mask():
    """GitHub 는 비밀 값을 저장된 글자 그대로만 가리므로, 다듬은 키와 주소용 모양도 실행 기록에서 가리게 함"""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for k in secrets():
            if "\n" not in k:
                print(f"::add-mask::{k.replace('%', '%25')}", flush=True)


def scrub(text, key=None):
    """오류 글에서 인증키(원래 값·다듬은 값·주소에 들어간 값)를 지움"""
    for k in secrets(key):
        text = text.replace(k, "***")
    return re.sub(r"(serviceKey=)[^&\s'\"]+", r"\1***", text)


def get(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            if i == tries - 1:
                raise FetchError(scrub(f"{type(e).__name__}: {e}")) from None
            time.sleep(2 * (i + 1))


def ymd(s):
    """'2026.12.28' · '27.01.11 D-13' · '20270111' · '2027-01-11' → '2027-01-11'"""
    m = re.search(r"(\d{4}|\d{2})[.\-/](\d{1,2})[.\-/](\d{1,2})", s or "") or re.search(
        r"\b(\d{4})(\d{2})(\d{2})\b", s or ""
    )
    if not m:
        return None
    y, mo, d = (int(x) for x in m.groups())
    try:
        return dt.date(y + 2000 if y < 100 else y, mo, d).isoformat()
    except ValueError:
        return None


# ---------- 잡알리오 화면 ----------


class _Cells(HTMLParser):
    """표의 줄마다 [(칸 종류, 글자, 링크들)] 을 모음"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.row, self.cell = [], None, None

    def _end_cell(self):
        if self.cell is not None and self.row is not None:
            tag, text, links = self.cell
            self.row.append((tag, re.sub(r"\s+", " ", "".join(text)).strip(), links))
        self.cell = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            self._end_cell()
            self.cell = (tag, [], [])
        elif self.cell is not None:
            if tag == "a" and a.get("href"):
                self.cell[2].append(a["href"])
            if tag in ("br", "span", "p", "li", "div"):
                self.cell[1].append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self._end_cell()
        elif tag == "tr" and self.row is not None:
            self._end_cell()
            self.rows.append(self.row)
            self.row = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell[1].append(data)


def cells(html):
    p = _Cells()
    p.feed(html)
    return p.rows


def alio_list(html):
    """목록 화면 → [{idx, title, org, loc, hire, start, end}]"""
    out = []
    for row in cells(html):
        for i, (_, title, links) in enumerate(row):
            m = next((m for h in links if (m := re.search(r"recruitview\.do\?(?:.*&)?idx=(\d+)", h))), None)
            if m:
                rest = [t for _, t, _ in row[i + 1 :]]
                if title and len(rest) >= 5:
                    org, loc, hire, start, end = rest[:5]
                    out.append(
                        {
                            "idx": m.group(1),
                            "title": title,
                            "org": org,
                            "loc": loc,
                            "hire": hire,
                            "start": ymd(start),
                            "end": ymd(end),
                        }
                    )
                break
    return out


LABELS = ("표준직무(NCS)", "근무분야", "채용구분", "고용형태", "근무지", "학력정보")


def alio_detail(html):
    """상세 화면 표의 '이름 칸 → 값 칸' 중 필요한 것만"""
    out = {}
    for row in cells(html):
        for (t1, name, _), (t2, value, _) in zip(row, row[1:]):
            if t1 == "th" and t2 == "td" and name.replace(" ", "") in LABELS:
                out.setdefault(name.replace(" ", ""), value)
    return out


# ---------- 한 모양으로 ----------


def newbie(kind, title=""):
    """채용구분(신입 · 경력 · 신입+경력) → 신입이 낼 수 있는지"""
    if "신입" in (kind or ""):
        return True
    if (kind or "").strip() == "경력":
        return False
    return C.newbie(title)


def bare(org, title):
    """제목에서 기관 이름을 뺌. '국가데이터처'나 '개인정보보호위원회'의 모든 공고가 데이터 직무로 보이지 않게"""
    for w in sorted((w for w in (org or "").split() if len(w) >= 4), key=len, reverse=True):
        title = title.replace(w, " ")
    return re.sub(r"\s+", " ", title).strip()


def place(names):
    """'서울,대전,경남' → '서울 외 2' (잡알리오 화면과 같은 모양)"""
    xs = [x for x in re.split(r"\s*,\s*", (names or "").strip()) if x]
    return "" if not xs else xs[0] if len(xs) == 1 else f"{xs[0]} 외 {len(xs) - 1}"


def row(pid, src, org, title, url, loc, hire, start, end, kind="", ncs="", field=""):
    return {
        "id": pid,
        "src": src,
        "co": org,
        "title": title.strip(),
        "url": url,
        "roles": C.public_roles(bare(org, title)),
        "stacks": [x for x in re.split(r"\s*,\s*", hire or "") if x][:3],  # 공공 공고는 기술 대신 고용형태를 보여 줌
        "loc": loc or "",
        "newbie": newbie(kind, title),
        "start": start,
        "end": end,
        "tech": C.public_it(bare(org, title), ncs, field),
    }


def wanted(org, title, ncs="", field="", hire=""):
    """모을 공고: 데이터·IT 자리이거나, 에너지 분야이면서 이 달력과 거리가 먼 자리가 아닌 것"""
    if C.INVITED.search(title) or C.RESULT.search(title):
        return False
    t = bare(org, title)
    if C.public_it(t):
        return not re.search(r"일용|단기\s?노무", t) and not C.NOT_IT_JOB.search(t)
    if C.OFF_TOPIC.search(title):
        return False
    if C.energy(org, title):
        return True
    # 제목에 IT 가 없고 표준직무만 정보통신인 공고: 여러 직군을 묶은 공채는 남기고, 기간제·대체인력은 직무를 넓게 적는 일이 많아 뺌
    return C.public_it("", ncs, field) and any(
        "비정규직" not in h and "체험형" not in h for h in (hire or "").split(",") if h
    )


# ---------- 받기 ----------


FULL_DAYS, DAILY_DAYS = 60, 10


def window(today, known, prefix="alio:"):
    """처음과 월요일에는 60일치를 다(마감 연장 확인), 다른 날은 최근 10일치만 봄. 전에 받은 공고는 마감일까지 남음"""
    first = not any(k.startswith(prefix) for k in known or {})
    return FULL_DAYS if first or today.weekday() == 0 else DAILY_DAYS


def from_alio(today, days=None, max_pages=60, known=None, fetch=get, pause=1.0):
    """잡알리오 목록을 최근 등록 순으로 days 일 전까지(기본: window) → 마감 전 공고. 고른 공고만 상세 화면을 한 번 더 봄.

    known = {id: 전에 받은 공고}: 이미 상세까지 본 공고는 다시 받지 않음.
    """
    known = known or {}
    days = days or window(today, known)
    since = (today - dt.timedelta(days=days)).isoformat()
    rows, seen, scanned = [], set(), 0
    for page in range(1, max_pages + 1):
        got = [r for r in alio_list(fetch(LIST.format(page=page))) if r["idx"] not in seen]
        if not got:
            if page == 1:
                raise FetchError("잡알리오 목록에서 공고를 찾지 못했습니다(화면이 바뀌었을 수 있음)")
            break
        for r in got:
            seen.add(r["idx"])
            scanned += 1
            if (r["end"] and r["end"] < today.isoformat()) or not wanted(r["org"], r["title"]):
                continue
            pid = f"alio:{r['idx']}"
            old = known.get(pid)
            if old and old.get("title") == r["title"]:
                rows.append(dict({k: old[k] for k in ROW_KEYS if k in old}, end=r["end"], loc=r["loc"]))
                continue
            try:
                time.sleep(pause)
                d = alio_detail(fetch(VIEW.format(idx=r["idx"])))
            except FetchError:
                d = {}  # 상세가 안 열려도 목록 정보로 남김
            ncs, field = d.get("표준직무(NCS)", ""), d.get("근무분야", "")
            rows.append(
                row(
                    pid,
                    SRC,
                    r["org"],
                    r["title"],
                    VIEW.format(idx=r["idx"]),
                    r["loc"],
                    r["hire"],
                    r["start"],
                    r["end"],
                    d.get("채용구분", ""),
                    ncs,
                    field,
                )
            )
        if all((r["start"] or "9999") < since for r in got):
            break
        time.sleep(pause)
    return rows, scanned


ROW_KEYS = ("id", "src", "co", "title", "url", "roles", "stacks", "loc", "newbie", "start", "end", "tech")


def _check_api(text):
    """공공데이터포털 오류 응답(정상 응답과 모양이 다름)을 알아보고 멈춤"""
    m = re.search(r"<returnAuthMsg>(.*?)</returnAuthMsg>|<errMsg>(.*?)</errMsg>", text, re.S)
    if m:
        raise FetchError(scrub(f"공공데이터포털: {(m.group(1) or m.group(2)).strip()}"))


def moef_rows(payload, today):
    out = []
    for p in payload.get("result") or []:
        g = lambda *ks, p=p: next((str(p[k]) for k in ks if p.get(k)), "")  # noqa: E731
        sn, title, org = g("recrutPblntSn"), g("recrutPbancTtl"), g("instNm")
        ncs, end = g("ncsCdNmLst"), ymd(g("pbancEndYmd"))
        if (
            not (sn and title)
            or (end and end < today.isoformat())
            or not wanted(org, title, ncs, "", g("hireTypeNmLst"))
        ):
            continue
        out.append(
            row(
                f"alio:{sn}",
                SRC,
                org,
                title,
                VIEW.format(idx=sn),
                place(g("workRgnNmLst")),
                g("hireTypeNmLst"),
                ymd(g("pbancBgngYmd")),
                end,
                g("recrutSeNm"),
                ncs,
            )
        )
    return out


def from_moef(today, key, fetch=get, pause=0.5, max_pages=60):
    rows, scanned = [], 0
    for page in range(1, max_pages + 1):
        q = {"serviceKey": key, "resultType": "json", "ongoingYn": "Y", "numOfRows": 100, "pageNo": page}
        text = fetch(MOEF + "?" + urllib.parse.urlencode(q))
        _check_api(text)
        try:
            d = json.loads(text)
        except json.JSONDecodeError:
            raise FetchError("공공기관 채용정보 API 응답을 읽지 못했습니다") from None
        n = len(d.get("result") or [])
        scanned += n
        rows += moef_rows(d, today)
        if n == 0 or scanned >= int(d.get("totalCount") or 0):
            break
        time.sleep(pause)
    return rows, scanned


# 행정구역 코드 앞 두 자리
AREA = dict(
    zip(
        "11 26 27 28 29 30 31 36 41 42 43 44 45 46 47 48 50 51 52".split(),
        "서울 부산 대구 인천 광주 대전 울산 세종 경기 강원 충북 충남 전북 전남 경북 경남 제주 강원 전북".split(),
    )
)


def gojobs_rows(text, today):
    """나라일터 API(XML) → 데이터·IT 공고만. 에너지 공공기관 공고는 잡알리오와 겹쳐 넣지 않음"""
    _check_api(text)
    out = []
    items = list(ET.fromstring(text).iter("item"))
    for it in items:
        g = lambda k, it=it: (it.findtext(k) or "").strip()  # noqa: E731
        end, title = ymd(g("enddate")), g("title")
        if not g("idx") or (end and end < today.isoformat()) or not wanted(g("insttname"), title):
            continue
        if C.energy(g("insttname")):
            continue
        out.append(
            row(
                f"gojobs:{g('idx')}",
                SRC_GOJOBS,
                g("insttname"),
                title,
                "https://www.gojobs.go.kr/apmView.do?empmnsn=" + g("idx"),
                AREA.get(g("areacode")[:2], ""),
                "",
                ymd(g("regdate")),
                end,
            )
        )
    return out, len(items)


def from_gojobs(today, key, fetch=get, pause=0.5, days=30, max_pages=40):
    rows, scanned = [], 0
    for page in range(1, max_pages + 1):
        q = {
            "serviceKey": key,
            "Pblanc_ty": "",
            "Instt_se": "",
            "Sort_order": "1",
            "Begin_de": (today - dt.timedelta(days=days)).isoformat(),
            "End_de": today.isoformat(),
            "numOfRows": 100,
            "pageNo": page,
        }
        got, n = gojobs_rows(fetch(GOJOBS + "?" + urllib.parse.urlencode(q)), today)
        rows += got
        scanned += n
        if n < 100:
            break
        time.sleep(pause)
    return rows, scanned


def dedupe(rows):
    """두 곳에 함께 올라온 같은 공고(기관·제목이 같음)는 앞에 온 잡알리오 것만 남김"""
    seen, out = set(), []
    for r in rows:
        k = re.sub(r"\W", "", r["co"] + r["title"].replace(r["co"], ""))
        if r["src"] == SRC_GOJOBS and k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def collect(today, known=None, fetch=get, pause=1.0):
    """공공 공고 → (공고 목록, 출처별 기록). 키가 있으면 API 먼저, 안 되면 잡알리오 화면."""
    key = api_key()
    rows, log = [], []

    def run(name, fn, via):
        t0 = time.time()
        try:
            got, scanned = fn()
        except Exception as e:
            msg = e if isinstance(e, FetchError) else f"{type(e).__name__}: {e}"
            log.append({"src": name, "n": 0, "ok": False, "via": via, "error": scrub(str(msg))[:160]})
            return False
        rows.extend(got)
        sec = round(time.time() - t0, 1)
        log.append({"src": name, "n": len(got), "ok": True, "via": via, "scanned": scanned, "sec": sec})
        return True

    done = bool(key) and run(SRC, lambda: from_moef(today, key, fetch, min(pause, 0.5)), "api")
    if not done:
        failed = [log.pop()] if log else []
        if not run(SRC, lambda: from_alio(today, known=known, fetch=fetch, pause=pause), "page"):
            log[-1]["error"] = " / ".join([*(x["error"] for x in failed), log[-1]["error"]])
        elif failed:
            log[-1]["note"] = "API 실패 → 화면으로 받음: " + failed[0]["error"]
    if key:
        days = 30 if window(today, known, "gojobs:") == FULL_DAYS else DAILY_DAYS
        run(SRC_GOJOBS, lambda: from_gojobs(today, key, fetch, min(pause, 0.5), days), "api")
        rows = dedupe(rows)
        log[-1]["n"] = sum(r["src"] == SRC_GOJOBS for r in rows) if log[-1]["ok"] else 0
    return rows, log


# ---------- 한국 PC 와 주고받는 파일 ----------


def write_file(rows, log, today, path=FILE):
    data = {"fetched": today.isoformat(), "sources": log, "rows": sorted(rows, key=lambda r: r["id"])}
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=0), encoding="utf-8")


def read_file(today, path=FILE, fresh=FRESH_DAYS):
    """새로 받은 지 fresh 일 안의 파일만 (공고 목록, 기록)으로. 없거나 오래됐거나 깨졌으면 None"""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        age = (today - dt.date.fromisoformat(d["fetched"])).days
        rows = [{k: r[k] for k in ROW_KEYS} for r in d["rows"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not 0 <= age <= fresh or not rows:
        return None
    return rows, [dict(x, fetched=d["fetched"]) for x in d.get("sources") or []]
