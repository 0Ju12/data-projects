import datetime as dt
import json
from pathlib import Path

import pytest
from jobcal import classify as C
from jobcal import cli, feed
from jobcal import public as P

FX = Path(__file__).parent / "fixtures"
TODAY = dt.date(2026, 12, 28)
LIST, VIEW = ((FX / f).read_text(encoding="utf-8") for f in ("alio_list.html", "alio_view.html"))


def site(calls=None, pages=1):
    """저장한 화면을 돌려주는 가짜 fetch. 목록은 pages 쪽까지만 있고, 그 뒤는 빈 화면"""

    def fetch(url):
        if calls is not None:
            calls.append(url)
        if "recruitview" in url:
            return VIEW
        return LIST if int(url.split("pageNo=")[1].split("&")[0]) <= pages else "<table></table>"

    return fetch


def test_energy_by_org_company_and_title():
    assert C.energy("한전KDN") and C.energy("한국서부발전(주)") and C.energy("한국가스공사")
    assert C.energy("가나다", "태양광 발전량 예측 데이터 엔지니어")
    assert C.energy("OO에너지솔루션", "백엔드 개발자")
    assert not C.energy("쿠팡", "[쿠팡] 전기·전자제품·2차전지 Product Compliance 매니저")
    assert not C.energy("쿠팡", "Senior Business Analyst (Process Excellence)")  # ESS 가 Business 안에서 잡히면 안 됨
    assert not C.energy("동남권원자력의학원", "간호직 채용")  # 병원


def test_public_posting_filter():
    assert P.wanted("한국남동발전(주)", "2027년 한국남동발전(주) 신입사원 채용공고")
    assert P.wanted("국토연구원", "2026년 3급행정원(정보보안·개인정보보호) 공개채용")
    assert not P.wanted("한전KPS(주)", "한전KPS(주) 대구경북전력지사 단기노무원 채용(영주지점)")
    assert not P.wanted("한국남동발전(주)", "2027년 한국남동발전(주) 별정직(펜싱 감독 및 선수) 채용공고")
    assert not P.wanted("한국연구재단", "한국연구재단 PM(ICT·융합연구단장) 초빙 재공고")
    assert not P.wanted("경북대학교병원", "임시직원 채용공고(방사선사, 업무보조 보안, 청소)")  # 여기서 보안은 경비
    assert C.public_roles("온라인 저작권 침해 AI 모니터링") == ["데이터·AI"]
    assert C.public_roles("보안관제 프로젝트 계약근로자 모집") == ["보안"]


def test_dates():
    assert P.ymd("27.01.11 D-13") == "2027-01-11" and P.ymd("2026.12.28") == "2026-12-28"
    assert P.ymd("20270111") == "2027-01-11" and P.ymd("채용시까지") is None and P.ymd("2026.13.40") is None


def test_alio_pages_to_rows():
    calls = []
    rows, scanned = P.from_alio(TODAY, fetch=site(calls), pause=0)
    assert scanned == 7 and {r["co"] for r in rows} == {"한전KDN", "국토연구원"}
    r = next(r for r in rows if r["co"] == "한전KDN")
    assert r["id"] == "alio:308425" and r["url"].endswith("recruitview.do?idx=308425")
    assert (r["start"], r["end"], r["newbie"], r["tech"]) == ("2026-12-28", "2027-01-15", True, True)
    assert set(r) == set(P.ROW_KEYS)
    assert sum("recruitview" in u for u in calls) == 2  # 고른 공고만 상세를 봄


def test_alio_skips_known_details_and_short_window():
    calls, first = [], P.from_alio(TODAY, fetch=site(), pause=0)[0]
    known = {r["id"]: dict(r, newbie=False) for r in first}
    rows, _ = P.from_alio(TODAY, known=known, fetch=site(calls), pause=0)
    assert not any("recruitview" in u for u in calls) and all(r["newbie"] is False for r in rows)
    tue = dt.date(2026, 12, 29)
    assert (P.window(tue, known), P.window(tue, {}), P.window(TODAY, known)) == (10, 60, 60)  # 월요일은 전부


def test_changed_page_is_an_error_not_zero_postings():
    with pytest.raises(P.FetchError):
        P.from_alio(TODAY, fetch=lambda u: "<html>점검 중</html>", pause=0)


def test_api_rows_match_page_ids():
    item = {
        "recrutPblntSn": 308425,
        "instNm": "한전KDN",
        "recrutPbancTtl": "2027년 신입사원 공개채용",
        "pbancBgngYmd": "20261228",
        "pbancEndYmd": "20270115",
        "ncsCdNmLst": "정보통신,전기.전자",
        "recrutSeNm": "신입",
        "hireTypeNmLst": "정규직",
        "workRgnNmLst": "전남광주",
    }
    other = dict(item, recrutPblntSn=1, instNm="어느병원", recrutPbancTtl="간호사 모집", ncsCdNmLst="보건.의료")
    (r,) = P.moef_rows({"result": [item, other]}, TODAY)
    assert r["id"] == "alio:308425" and r["tech"] is True and r["newbie"] is True and r["end"] == "2027-01-15"


def test_key_never_leaks_and_page_is_the_fallback(monkeypatch):
    key = "ab+c/d=="
    monkeypatch.setenv(P.KEY_ENV, key)

    def fetch(url):
        if "apis.data.go.kr" in url:
            return "<OpenAPI_ServiceResponse><returnAuthMsg>등록되지 않은 키 ab+c/d==</returnAuthMsg></OpenAPI_ServiceResponse>"
        return site()(url)

    rows, log = P.collect(TODAY, fetch=fetch, pause=0)
    assert len(rows) == 2 and log[0]["via"] == "page" and "API 실패" in log[0]["note"]
    assert log[1]["src"] == "나라일터" and log[1]["ok"] is False
    assert key not in json.dumps(log, ensure_ascii=False) and "ab%2Bc" not in P.scrub(
        "x?serviceKey=ab%2Bc%2Fd%3D%3D&a=1"
    )


def test_gojobs_keeps_it_jobs_only():
    x = "<r><items>{}</items></r>".format(
        "".join(
            f"<item><idx>{i}</idx><title>{t}</title><insttname>{o}</insttname><regdate>2026-12-20</regdate><enddate>{e}</enddate></item>"
            for i, t, o, e in [
                (1, "빅데이터 분석 임기제 채용", "어느시", "2027-01-08"),
                (2, "주차 단속 기간제", "어느시", "2027-01-08"),
                (3, "데이터 분석관", "어느부", "2026-12-20"),
            ]
        )
    )
    rows, n = P.gojobs_rows(x, TODAY)
    assert n == 3 and [r["id"] for r in rows] == ["gojobs:1"] and rows[0]["roles"] == ["데이터·AI"]


def test_public_file_roundtrip_and_age(tmp_path):
    f = tmp_path / "public.json"
    rows, log = P.from_alio(TODAY, fetch=site(), pause=0)[0], [{"src": "잡알리오", "n": 2, "ok": True}]
    P.write_file(rows, log, TODAY, f)
    got, glog = P.read_file(TODAY + dt.timedelta(days=1), f)
    assert sorted(got, key=lambda r: r["id"]) == sorted(rows, key=lambda r: r["id"])
    assert glog[0]["fetched"] == "2026-12-28"
    assert P.read_file(TODAY + dt.timedelta(days=9), f) is None  # 오래된 파일은 안 씀
    f.write_text("{깨짐", encoding="utf-8")
    assert P.read_file(TODAY, f) is None


def post(i, src="jumpit", **kw):
    return {
        "id": f"{src}:{i}",
        "src": src,
        "co": "한전KDN",
        "title": f"데이터 공고 {i}",
        "url": "u",
        "roles": ["데이터·AI"],
        "stacks": [],
        "loc": "",
        "newbie": True,
        "start": None,
        "end": None,
        "tech": True,
        **kw,
    }


def test_public_postings_stay_until_deadline():
    st = {}
    feed.merge(st, [post(1, "alio", end="2027-01-20"), post(2)], dt.date(2026, 12, 20))
    drop, gone = feed.stale(st, TODAY, {"alio", "jumpit"})
    assert drop == gone == ["jumpit:2"]  # 잡알리오 공고는 최근 목록에 없어도 마감일까지 남김


def test_archive_never_forgets(tmp_path):
    arc, st, f = {}, {}, tmp_path / "archive.csv"
    d1, d2 = dt.date(2026, 12, 1), dt.date(2026, 12, 5)
    feed.merge(st, [post(1), post(2, end="2026-12-03")], d1)
    assert feed.archive(arc, st, d1) == 2 and not any(r["closed"] for r in arc.values())
    _, gone = feed.stale(st, d2, {"jumpit"})
    feed.archive(arc, st, d2, gone)
    feed.prune(st, d2, {"jumpit"})
    feed.save_archive(arc, f)
    arc = feed.load_archive(f)
    assert "jumpit:1" not in st and arc["jumpit:1"]["closed"] == "2026-12-01"  # 사라진 공고: 마지막으로 본 날
    assert arc["jumpit:2"]["closed"] == "2026-12-03"  # 마감 지난 공고: 마감일
    h = feed.export_history(arc, d2, tmp_path / "history.json")
    assert h["count"] == 2 and h["since"] == "2026-12-01" and h["weeks"][0]["energy"] == 2
    st2 = {}
    feed.merge(st2, [post(1)], dt.date(2026, 12, 9))  # 다시 올라오면 열린 공고로 되돌리고, 처음 본 날은 지킴
    feed.archive(arc, st2, dt.date(2026, 12, 9))
    assert arc["jumpit:1"]["closed"] == "" and arc["jumpit:1"]["first_seen"] == "2026-12-01"


def test_backfill_from_daily_snapshots():
    snap = lambda day, *rows: {r["id"]: dict(r, first_seen="2026-12-01", last_seen=day) for r in rows}  # noqa: E731
    arc = cli.backfill(
        {},
        [snap("2026-12-01", post(1), post(2)), {}, snap("2026-12-02", post(2)), snap("2026-12-03", post(2), post(3))],
    )
    assert arc["jumpit:1"]["closed"] == "2026-12-01" and arc["jumpit:2"]["closed"] == "" and len(arc) == 3


def test_key_with_a_line_break_is_cleaned_and_masked(monkeypatch, capsys):
    monkeypatch.setenv(P.KEY_ENV, "abcdefgh+12/\nijklmnop34==\n")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert P.api_key() == "abcdefgh+12/ijklmnop34=="
    for leak in ("abcdefgh+12/ijklmnop34==", "abcdefgh%2B12%2Fijklmnop34%3D%3D", "ijklmnop34==", "abcdefgh+12/"):
        assert "***" in P.scrub(f"오류 {leak} 끝") and leak not in P.scrub(f"오류 {leak} 끝")
    P.mask()
    assert capsys.readouterr().out == ""  # GitHub 밖에서는 아무것도 찍지 않음
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    P.mask()
    lines = capsys.readouterr().out.splitlines()
    assert "::add-mask::abcdefgh+12/ijklmnop34==" in lines and all(x.startswith("::add-mask::") for x in lines)


def test_real_postings_that_were_picked_wrongly():
    """2026-12-28 에 키로 처음 받아 보고 잘못 고른 공고들"""
    assert not P.wanted("국가데이터처 경인지방데이터청", "경인지방데이터청 한시임기제 운전9호 모집 공고")
    assert not P.wanted(
        "국가데이터처 동남지방데이터청", "[동남지방데이터청] 공무직근로자 (통계조사관) 신규 채용 최종합격자 공고"
    )
    assert not P.wanted("개인정보보호위원회", "개인정보보호위원회 일반임기제 6급 경력채용 공고")
    assert not P.wanted("재정경제부", "재정경제부 공무직 근로자(연구원 나급) 채용공고문_디지털소통팀")
    water = "[한국수자원공사] 청주산업용수관리단 단기계약근로자(산업용수 시설운영) 채용 공고"
    assert not P.wanted("한국수자원공사", water, "전기.전자,정보통신", "", "비정규직")
    assert P.wanted("국방기술진흥연구소", "2026년 하반기 채용형인턴 모집 공고", "연구,정보통신", "", "청년인턴(채용형)")
    assert P.wanted("서울특별시 은평구", "서울특별시 은평구 시간선택제임기제공무원(AI빅데이터 분야) 채용 공고")
    assert C.energy("대한석탄공사")


def test_place_and_duplicates_across_sources():
    assert P.place("서울,대전,경남") == "서울 외 2" and P.place("경기") == "경기" and P.place("") == ""
    a = P.row("alio:1", P.SRC, "인증원", " 2026년 IT/전산분야 채용 ", "u", "충북", "정규직", None, None)
    b = P.row("gojobs:2", P.SRC_GOJOBS, "인증원", "2026년 IT/전산분야 채용", "u", "", "", None, None)
    c = P.row("gojobs:3", P.SRC_GOJOBS, "다른 곳", "2026년 IT/전산분야 채용", "u", "", "", None, None)
    assert [r["id"] for r in P.dedupe([a, b, c])] == ["alio:1", "gojobs:3"] and a["title"][0] != " "
