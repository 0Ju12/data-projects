"""python -m jobcal.cli collect    # 공고 수집 → data/postings.json 합치기 → docs/jobs.json · docs/history.json
python -m jobcal.cli public     # 공공기관 공고만 받아 data/public.json 에 (한국 PC 용, 다른 파일은 안 건드림)
python -m jobcal.cli export     # 받지 않고 화면 파일만 다시 만들기
python -m jobcal.cli backfill   # git 에 남은 날마다의 postings.json 으로 지난 공고 기록을 되살리기 (한 번만)
"""

import argparse
import datetime as dt
import json
import logging
import subprocess
import sys

from . import feed, public, sources
from .runlog import event, get_logger

log_ = get_logger("jobcal")


def log_sources(log):
    for x in log:
        if x["ok"]:
            extra = {k: x[k] for k in ("via", "scanned", "fetched", "note") if k in x}
            event(log_, "source", source=x["src"], ok=True, rows=x["n"], **extra)
        else:
            event(log_, "source", logging.WARNING, source=x["src"], ok=False, error=x["error"])


def public_postings(today, store):
    """공공 공고: 한국 PC 가 올린 파일이 새것이면 그것을, 아니면 직접 받음"""
    return public.read_file(today) or public.collect(today, known=store)


def snapshots(path="data/postings.json"):
    """git 에 남은 postings.json 을 오래된 것부터 (날짜, 공고 사전)"""
    git = lambda *a: subprocess.run(["git", *a], cwd=feed.ROOT, capture_output=True, check=True).stdout  # noqa: E731
    for line in git("log", "--reverse", "--format=%H", "--", path).decode().split():
        yield json.loads(git("show", f"{line}:./{path}").decode("utf-8"))


def backfill(arc, snaps):
    """날마다의 목록을 차례로 합침. 다음 목록에 없으면 그 공고는 마지막으로 본 날(마감이 지났으면 마감일)에 끝난 것"""
    prev = {}
    for snap in snaps:
        if not snap:
            continue
        day = max(r["last_seen"] for r in snap.values())
        today = dt.date.fromisoformat(day)
        lost = {k: r for k, r in prev.items() if k not in snap}
        feed.archive(arc, lost, today, gone=[k for k, r in lost.items() if not (r.get("end") and r["end"] < day)])
        feed.archive(arc, snap, today)
        prev = snap
    return arc


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["collect", "public", "export", "backfill"])
    ap.add_argument("--today", help="YYYY-MM-DD (테스트용)")
    a = ap.parse_args(argv)
    today = (
        dt.date.fromisoformat(a.today) if a.today else dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date()
    )  # 한국 날짜
    public.mask()
    store, log = feed.load(), []
    if a.cmd == "public":
        rows, log = public.collect(today, known=store)
        log_sources(log)
        if rows:
            public.write_file(rows, log, today)
        event(log_, "public", file="data/public.json", rows=len(rows))
        return 0 if rows else 1
    arc = feed.load_archive()
    if a.cmd == "backfill":
        backfill(arc, snapshots())
    gone = ()
    if a.cmd == "collect":
        rows, log = sources.collect()
        got, plog = public_postings(today, store)
        rows, log = rows + got, log + plog
        new, changed = feed.merge(store, rows, today)
        ok = {feed.feed_of(r["id"]) for r in rows}
        _, gone = feed.stale(store, today, ok)
        log_sources(log)
    added = feed.archive(arc, store, today, gone)
    if a.cmd == "collect":
        dropped = feed.prune(store, today, ok)
        feed.save(store)
        event(log_, "merge", new=new, changed=changed, pruned=dropped, total=len(store))
    feed.save_archive(arc)
    data = feed.export(store, log, today)
    past = feed.export_history(arc, today)
    event(log_, "export", file="docs/jobs.json", postings=data["count"], energy=data["energy"])
    event(log_, "history", file="docs/history.json", total=past["total"], past=past["count"], added=added)
    return 1 if log and not any(x["ok"] for x in log) else 0


if __name__ == "__main__":
    sys.exit(main())
