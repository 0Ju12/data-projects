"""매일 받은 공고를 누적 목록(data/postings.json)에 합치고, 달력 화면용 docs/jobs.json 을 만듭니다.

- first_seen: 처음 본 날. 등록일을 주지 않는 출처(점핏)는 이 날을 등록일로 씀
- last_seen: 마지막으로 목록에 있던 날. 마감 전인데 목록에서 사라지면 조기 마감으로 보고 이틀 뒤 뺌
- 마감이 지난 공고는 달력에서 지난 날을 볼 수 있게 30일 동안 남김
- 달력에서 빠진 공고도 data/archive.csv 에는 계속 남음(지운 적 없음) → docs/history.json 으로 '지난 공고' 화면에 보임
"""

import csv
import datetime as dt
import json
from pathlib import Path

from . import classify as C

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "data" / "postings.json"
OUT = ROOT / "docs" / "jobs.json"
ARCHIVE = ROOT / "data" / "archive.csv"
HISTORY = ROOT / "docs" / "history.json"
KEEP_PAST = 30  # 마감 지난 공고를 남기는 날 수
GONE_AFTER = 2  # 목록에서 사라진 뒤 빼기까지 기다리는 날 수
DEADLINE_ONLY = {"alio", "gojobs"}  # 최근 등록분만 받아 오는 출처: 목록에 없어도 마감일까지 둠
FIELDS = ["id", "src", "co", "title", "roles", "newbie", "tech", "loc", "start", "end", "first_seen", "closed", "url"]


def load(path=STORE):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def merge(store, rows, today):
    """store(dict id→공고)에 오늘 받은 rows 를 합침. 새 공고 수와 바뀐 공고 수를 돌려줌"""
    new = changed = 0
    t = today.isoformat()
    for r in rows:
        old = store.get(r["id"])
        if old is None:
            store[r["id"]] = dict(r, first_seen=t, last_seen=t)
            new += 1
            continue
        keep = {k: old[k] for k in ("first_seen",) if k in old}
        if any(old.get(k) != r.get(k) for k in ("title", "end", "roles", "newbie", "loc")):
            changed += 1
        store[r["id"]] = dict(old, **r, **keep, last_seen=t)
    return new, changed


def feed_of(pid):
    """공고 id → 수집 단위 (jumpit · kakao · gh:<공고판>) — 실패한 단위의 공고는 '사라짐'으로 보지 않으려고"""
    return pid.rsplit(":", 1)[0]


def stale(store, today, fetched_srcs):
    """(달력에서 뺄 공고 id 목록, 그중 마감 전에 '사라진' id 목록). fetched_srcs = 오늘 수집에 성공한 수집 단위(feed_of). 그 단위의 공고만 '사라짐'으로 판단(실패한 출처는 그대로 둠)"""
    drop, gone = [], []
    for k, r in store.items():
        end = dt.date.fromisoformat(r["end"]) if r.get("end") else None
        seen = dt.date.fromisoformat(r["last_seen"])
        if end and (today - end).days > KEEP_PAST:
            drop.append(k)
        elif feed_of(k) in DEADLINE_ONLY:
            continue
        elif feed_of(k) in fetched_srcs and (today - seen).days > GONE_AFTER and (not end or end >= today):
            drop.append(k)
            gone.append(k)
    return drop, gone


def prune(store, today, fetched_srcs):
    """오래된 공고를 달력 목록에서 뺌(기록에는 남음). 뺀 수를 돌려줌"""
    drop, _ = stale(store, today, fetched_srcs)
    for k in drop:
        del store[k]
    return len(drop)


SHOWN = ("id", "src", "co", "title", "url", "roles", "stacks", "loc", "newbie", "start", "end", "tech", "first_seen")


def closed(r, today):
    """마감이 지난 공고면 True (아니면 None: 화면 파일을 작게)"""
    return True if r.get("end") and r["end"] < today.isoformat() else None


def export(store, log, today, path=OUT):
    rows = sorted(store.values(), key=lambda r: (r.get("end") or "9999", r.get("co") or ""))
    for r in rows:
        r.setdefault("start", None)
        if not r.get("start"):
            r["start"] = r.get("first_seen")
        if r.get("end") is None and r.get("last_seen") != today.isoformat():
            r["gone"] = True  # 상시 공고가 오늘 목록에 없었음 (곧 정리됨)
    postings = [
        dict({k: r.get(k) for k in SHOWN}, energy=C.energy(r.get("co"), r.get("title")) or None, past=closed(r, today))
        for r in rows
    ]
    data = {
        "updated": today.isoformat(),
        "sources": log,
        "count": len(rows),
        "energy": sum(1 for p in postings if p["energy"] and not p["past"]),
        "postings": [{k: v for k, v in p.items() if v is not None} for p in postings],
    }
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return data


def save(store, path=STORE):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(dict(sorted(store.items())), ensure_ascii=False, indent=0), encoding="utf-8")


# ---------- 지난 공고 (지우지 않는 기록) ----------

_BOOL = {True: "1", False: "0", None: ""}


def load_archive(path=ARCHIVE):
    try:
        with Path(path).open(encoding="utf-8", newline="") as f:
            return {r["id"]: r for r in csv.DictReader(f)}
    except FileNotFoundError:
        return {}


def archive(arc, store, today, gone=()):
    """store 의 공고를 기록에 합침. closed = 끝난 날: 마감일이 지났으면 마감일, 마감 전에 사라졌으면 마지막으로 본 날.

    gone = 이번에 '사라짐'으로 달력에서 빠지는 공고 id. 다시 나타난 공고는 closed 를 비움.
    새 공고 수를 돌려줌. 아직 열린 공고 줄은 날마다 바뀌지 않아, 커밋에는 새로 생기거나 끝난 공고만 보임.
    """
    new, gone = 0, set(gone)
    for k, r in store.items():
        end = r.get("end") or ""
        done = r["last_seen"] if k in gone else (end if end and end < today.isoformat() else "")
        new += k not in arc
        first = min(filter(None, (arc.get(k, {}).get("first_seen"), r["first_seen"])))
        arc[k] = {
            "id": k,
            "src": r["src"],
            "co": r["co"],
            "title": r["title"],
            "roles": "|".join(r["roles"]),
            "newbie": _BOOL[r.get("newbie")],
            "tech": _BOOL[bool(r.get("tech"))],
            "loc": r.get("loc") or "",
            "start": r.get("start") or first,
            "end": end,
            "first_seen": first,
            "closed": done,
            "url": r["url"],
        }
    return new


def save_archive(arc, path=ARCHIVE):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with Path(path).open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(sorted(arc.values(), key=lambda r: (r["first_seen"], r["id"])))


def export_history(arc, today, path=HISTORY):
    """'지난 공고' 화면 파일: 끝난 공고(최근 것부터)와 주마다 새로 나온 공고 수"""
    past, weeks = [], {}
    for r in arc.values():
        tech, en = r["tech"] == "1", C.energy(r["co"], r["title"])
        d = dt.date.fromisoformat(r["first_seen"])
        w = weeks.setdefault((d - dt.timedelta(days=d.weekday())).isoformat(), {"all": 0, "data": 0, "energy": 0})
        w["all"] += 1
        w["data"] += tech and "데이터·AI" in r["roles"]
        w["energy"] += en
        if r["closed"]:
            p = {k: r[k] for k in ("id", "src", "co", "title", "url", "loc", "start", "end", "closed") if r[k]}
            p |= {"roles": r["roles"].split("|"), "stacks": [], "tech": tech}
            if r["newbie"]:
                p["newbie"] = r["newbie"] == "1"
            if en:
                p["energy"] = True
            past.append(p)
    past.sort(key=lambda p: (p["closed"], p["id"]), reverse=True)
    data = {
        "updated": today.isoformat(),
        "since": min((r["first_seen"] for r in arc.values()), default=None),
        "count": len(past),
        "total": len(arc),
        "weeks": [dict(week=k, **v) for k, v in sorted(weeks.items())],
        "postings": past,
    }
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return data
