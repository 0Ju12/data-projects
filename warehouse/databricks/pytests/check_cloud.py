"""대조 도구와 올리는 문장의 테스트. 계정·Spark 없이 돕니다 (이름이 test_ 가 아니라서 warehouse 의 pytest 에는 섞이지 않음).

python -m pytest -q pytests/check_cloud.py
"""

import datetime as dt
from decimal import Decimal

import pytest
from cloud import compare as C
from cloud import raw as R
from cloud import remote


def rows(*r, cols=("k", "v")):
    return list(cols), list(r)


def test_same_values_across_types():
    a = rows((dt.datetime(2025, 1, 1, 5), 3), (dt.datetime(2025, 1, 1, 6), 4))
    b = rows((dt.datetime(2025, 1, 1, 6, tzinfo=dt.timezone.utc), Decimal(4)), (dt.datetime(2025, 1, 1, 5), 3))
    assert C.diff(a, b) == ([], {})


@pytest.mark.parametrize(
    "right, word",
    [
        (rows(("a", 1.0)), "행 수"),
        (rows(("a", 1.0), ("b", 2.5)), "v: 1행 다름"),
        (rows(("a", 1.0), ("b", None)), "v: 1행 다름"),
        (rows(("a", 1.0), ("b", 2.0), cols=("k", "w")), "한쪽에만 있는 열"),
    ],
)
def test_real_differences_are_reported(right, word):
    problems, _ = C.diff(rows(("a", 1.0), ("b", 2.0)), right)
    assert word in problems[0]


def test_rounding_tie_is_counted_not_hidden():
    a, b = rows(("a", 16.82), ("b", 1.5)), rows(("a", 16.83), ("b", 1.5))
    assert C.diff(a, b) == ([], {"v": 1})
    assert C.diff(a, rows(("a", 16.84), ("b", 1.5)))[0]  # 두 단위 차이는 반올림이 아님


def test_every_source_file_is_ready(tmp_path):
    for name in R.FILES:
        path, cols, n = R.prepare(name, tmp_path)
        assert n > 0 and len(set(cols)) == len(cols) and all(c.isascii() for c in cols)
        assert path.read_text(encoding="utf-8").splitlines()[0] == ",".join(cols)


class Cursor:
    """실행된 문장을 모으고, 행 수 질문에는 정해 둔 답을 주는 가짜 연결."""

    def __init__(self, short=()):
        self.seen, self.short, self.table = [], short, None

    def execute(self, q):
        self.seen.append(q)
        self.table = q.rsplit("`", 2)[1] if q.startswith("SELECT count") else None

    def fetchone(self):
        with (R.REPO / R.FILES[self.table][0]).open(encoding="utf-8", newline="") as f:
            n = sum(1 for _ in __import__("csv").reader(f)) - 1
        return (n - (self.table in self.short),)


def test_load_uploads_every_file_and_checks_counts(tmp_path):
    cur = Cursor()
    counts = remote.load(cur, tmp_path, "workspace")
    assert set(counts) == set(R.FILES)
    assert sum(q.startswith("PUT") for q in cur.seen) == len(R.FILES)
    with pytest.raises(RuntimeError, match="raw.jobs"):
        remote.load(Cursor(short=("jobs",)), tmp_path, "workspace")


def test_without_keys_it_stops_before_connecting(monkeypatch, capsys):
    for k in remote.NEED:
        monkeypatch.delenv(k, raising=False)
    assert remote.main() == 2
    assert "DATABRICKS_TOKEN" in capsys.readouterr().out
