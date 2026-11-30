"""구조화 실행 로그 — 한 줄에 JSON 하나 (시각·실행 ID·단계·건수·소요 시간).

print 대신 이 로그를 표준 오류로 남겨, Actions 로그에서 `jq 'select(.event=="collect")'`처럼 바로 걸러 보고
pipeline-status 같은 관제에서 건수·소요 시간을 그대로 집계할 수 있게 합니다. 실행 ID는 GitHub Actions의
GITHUB_RUN_ID(없으면 무작위 12자리)라 같은 실행의 줄을 묶어 볼 수 있습니다. 결과 JSON(표준 출력)은 그대로 둡니다.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

RUN_ID = os.environ.get("GITHUB_RUN_ID") or uuid.uuid4().hex[:12]


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z",
            "level": record.levelname.lower(),
            "run_id": RUN_ID,
            "logger": record.name,
            "event": record.getMessage(),
        }
        out.update(getattr(record, "fields", {}))
        if record.exc_info:
            out["error"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False, default=str)


def get_logger(name: str) -> logging.Logger:
    log = logging.getLogger(name)
    if not log.handlers:
        h = logging.StreamHandler(sys.stderr)
        h.setFormatter(JsonFormatter())
        log.addHandler(h)
        log.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
        log.propagate = False
    return log


def event(log: logging.Logger, name: str, level: int = logging.INFO, **fields) -> None:
    log.log(level, name, extra={"fields": fields})


@contextmanager
def step(log: logging.Logger, name: str, **fields):
    """with step(log, "dbt_build") as s: ...; s["rows"] = 10  → 끝날 때 seconds·ok 와 함께 한 줄."""
    t0 = time.perf_counter()
    extra: dict = {}
    try:
        yield extra
    except Exception as e:
        event(
            log,
            name,
            logging.ERROR,
            ok=False,
            seconds=round(time.perf_counter() - t0, 3),
            error=f"{type(e).__name__}: {e}",
            **fields,
            **extra,
        )
        raise
    event(log, name, ok=extra.pop("ok", True), seconds=round(time.perf_counter() - t0, 3), **fields, **extra)
