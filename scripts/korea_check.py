"""한국 PC 에서만 할 수 있는 일(공공데이터포털은 해외 IP 를 막음)의 준비 상태를 보고, 다음에 칠 명령을 알려 줍니다.

    python scripts/korea_check.py

표준 라이브러리만 씁니다. 아무것도 바꾸지 않고 확인만 합니다. 인증키 값은 출력하지 않습니다.
"""

from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OK, TODO, NO = "✅", "⬜", "❌"


def portal_reachable(timeout: float = 10) -> tuple[bool, str]:
    """공공데이터포털 API 서버에 닿는지 (해외 IP 면 연결이 끊김). 응답 코드는 상관없음."""
    try:
        urllib.request.urlopen("https://apis.data.go.kr/", timeout=timeout)
    except urllib.error.HTTPError as e:
        return True, f"HTTP {e.code}"
    except Exception as e:  # 연결 끊김·시간 초과 = 해외 IP 이거나 네트워크 문제
        return False, type(e).__name__
    return True, "연결됨"


def checks(reach: tuple[bool, str] | None = None) -> list[tuple[str, list[tuple[str, str]], str | None]]:
    """[(작업, [(상태, 설명)], 다음 명령 또는 None)]"""
    reach = reach or portal_reachable()
    er, crash = ROOT / "er-access", ROOT / "crash-hotspots"
    out = []

    items = [
        (OK if reach[0] else NO, f"공공데이터포털 연결 ({reach[1]}) — 안 되면 한국 PC 에서 실행"),
        (
            OK if os.environ.get("ER_API_KEY") else TODO,
            "ER_API_KEY (국립중앙의료원 응급의료기관 정보 조회 서비스 인증키, Decoding)",
        ),
        (
            OK if (er / "raw" / "worldpop_kor_2020_1km.zip").exists() else TODO,
            "인구 격자 raw/worldpop_kor_2020_1km.zip",
        ),
        (OK if (er / "raw" / "hotosm" / "roads.gpkg").exists() else TODO, "도로 raw/hotosm/roads.gpkg (약 380 MB)"),
        (OK if (er / "data" / "er_list.csv").exists() else TODO, "공식 응급실 목록 data/er_list.csv"),
    ]
    nxt = None
    if not (er / "data" / "er_list.csv").exists():
        if not (er / "raw" / "worldpop_kor_2020_1km.zip").exists():
            nxt = "cd er-access && python -m eraccess.cli fetch-pop"
        elif not (er / "raw" / "hotosm" / "roads.gpkg").exists():
            nxt = "cd er-access && python -m eraccess.cli fetch-roads"
        elif not os.environ.get("ER_API_KEY"):
            nxt = "setx ER_API_KEY 발급받은키   (새 명령 프롬프트를 열어야 반영)"
        else:
            nxt = "scripts\\korea_run.cmd er"
    out.append(("응급실 접근성(er-access) + 가까운 응급실(er-finder)", items, nxt))

    crashes = sorted((crash / "data").glob("crashes_*.csv"))
    official = sorted((crash / "data").glob("official_*.csv"))
    items = [
        (OK if crashes else TODO, f"사망 교통사고 자료 data/crashes_<연도>.csv ({len(crashes)}개)"),
        (
            OK if official else TODO,
            f"공식 사고 다발 지역 data/official_<연도>.csv ({len(official)}개, 없어도 계산은 됨)",
        ),
        (OK if (crash / "docs" / "data.json").exists() else TODO, "결과 docs/data.json"),
    ]
    if not crashes:
        nxt = "공공데이터포털에 로그인해 '도로교통공단 사망 교통사고' 연도별 파일을 받아 crash-hotspots/data/crashes_<연도>.csv 로 저장"
    elif not (crash / "docs" / "data.json").exists():
        nxt = "scripts\\korea_run.cmd crash"
    else:
        nxt = None
    out.append(("교통사고 핫스팟(crash-hotspots)", items, nxt))

    live = ROOT.parent / "power-live" / "actual_hourly.csv"
    has_key = bool(os.environ.get("DATA_GO_KR_KEY"))
    items = [
        (OK if has_key else TODO, "DATA_GO_KR_KEY (전력거래소 오늘전력수급현황조회_GW 를 신청한 인증키)"),
        (OK if live.exists() else TODO, "모은 수요 ..\\power-live\\actual_hourly.csv"),
    ]
    nxt = None
    if not has_key:
        nxt = "Windows '계정의 환경 변수 편집'에서 사용자 변수 DATA_GO_KR_KEY 추가"
    elif not live.exists():
        nxt = "power-demand\\live_daily.cmd   (그다음 README 의 작업 스케줄러 등록)"
    out.append(("전력 수요 매일 실전 채점(power-demand)", items, nxt))
    return out


def main() -> int:
    for title, items, nxt in checks():
        print(f"\n■ {title}")
        for mark, text in items:
            print(f"  {mark} {text}")
        print(f"  → 다음: {nxt}" if nxt else "  → 끝. 결과를 커밋했는지만 확인하세요.")
    print("\n자세한 순서: KOREA.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
