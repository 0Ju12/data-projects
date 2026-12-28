"""공고 제목·분류를 직무 9가지(+기타)로 나누고, 신입 여부를 추정합니다.

여러 출처의 분류 체계가 서로 달라서(점핏 jobCategory, 카카오 jobType, Greenhouse metadata) 제목과 분류 글자를
같은 규칙으로 읽습니다. 한 공고가 여러 직무에 걸칠 수 있습니다(예: '데이터 플랫폼 백엔드').
"""

import re

ROLES = ["백엔드", "프론트엔드", "모바일", "데이터·AI", "인프라·클라우드", "보안", "임베디드·하드웨어", "QA", "게임"]
OTHER = "기타"

_A = r"(?<![A-Za-z])"  # 영어 낱말 경계 (한글 바로 옆도 경계로 봄)
_Z = r"(?![A-Za-z])"
RULES = [
    (
        "데이터·AI",
        rf"데이터|머신\s?러닝|딥\s?러닝|인공지능|추천\s?시스템|자연어|컴퓨터\s?비전|{_A}(data|ML|MLOps|LLM|AI|NLP|analyst|analytics|scientist|machine learning|deep learning|vision|recommend\w*){_Z}",
    ),
    (
        "백엔드",
        rf"백엔드|서버|플랫폼\s?개발|풀\s?스택|{_A}(back-?end|server|API|Java|Spring|Kotlin|Node\.?js|Django|full-?stack|platform engineer\w*){_Z}",
    ),
    (
        "프론트엔드",
        rf"프론트|웹\s?개발|웹\s?퍼블리|퍼블리셔|{_A}(front-?end|React|Vue|web developer|web engineer|full-?stack){_Z}",
    ),
    ("모바일", rf"안드로이드|모바일|앱\s?개발|{_A}(android|iOS|mobile|flutter|react native|swift){_Z}"),
    (
        "인프라·클라우드",
        rf"인프라|클라우드|네트워크|시스템\s?엔지니어|데브옵스|{_A}(devops|SRE|infra\w*|cloud|kubernetes|k8s|DBA|network|IT infra|reliability){_Z}",
    ),
    ("보안", rf"보안|침해|취약점|{_A}(security|secops|offensive|penetration){_Z}"),
    (
        "임베디드·하드웨어",
        rf"임베디드|펌웨어|하드웨어|반도체|회로|컴파일러|{_A}(embedded|firmware|hardware|FPGA|RTL|NPU|SoC|compiler|ASIC|kernel|driver){_Z}",
    ),
    ("QA", rf"{_A}(QA|QE|SDET|test\w*){_Z}|테스트|품질"),
    ("게임", rf"게임|언리얼|유니티|클라이언트\s?개발|{_A}(game|unreal|unity|client programmer|gameplay){_Z}"),
]
_COMPILED = [(r, re.compile(p, re.I)) for r, p in RULES]

# 개발 직군이 아닌 공고 (기획·사업·디자인 등) — '기타'로 남기되 화면 기본값에서는 숨김
NON_TECH = re.compile(
    r"마케팅|영업|사업\s?개발|재무|회계|인사|HR|법무|디자이너|아트|사운드|운영\s?매니저|CS\s|고객|Business Development|Marketing|Sales|Finance|Legal|Recruit|Art|Sound|Designer",
    re.I,
)

NEWBIE = re.compile(
    rf"신입|인턴|채용\s?연계|주니어|경력\s?무관|경력\s?0|0\s?년|졸업\s?예정|{_A}(intern\w*|new grad\w*|junior|entry[- ]level|graduate){_Z}",
    re.I,
)
SENIOR = re.compile(
    rf"경력|\d+\s?년\s?이상|시니어|리드|팀장|파트\s?리더|{_A}(senior|sr\.|lead|staff|principal|head|manager|director){_Z}",
    re.I,
)


def roles(*texts):
    """제목·분류 글자들 → 직무 목록 (규칙 순서대로, 겹치면 여러 개)"""
    t = " ".join(x for x in texts if x)
    found = [r for r, rx in _COMPILED if rx.search(t)]
    return found or [OTHER]


def newbie(title, flag=None, min_career=None):
    """신입 지원 가능 여부: True(신입·인턴), False(경력), None(공고에 표시 없음)"""
    if flag is True or min_career == 0:
        return True
    if NEWBIE.search(title or ""):
        return True
    if flag is False or (min_career or 0) > 0 or SENIOR.search(title or ""):
        return False
    return None


ENGINEER = re.compile(
    rf"개발|엔지니어|연구원|분석가|{_A}(engineer\w*|developer|scientist|analyst|researcher|programmer|SRE|QA){_Z}", re.I
)


def tech(title, *cats):
    """개발·데이터 직군인지: 사업·마케팅 등 분류라도 제목에 엔지니어·개발이 있으면 개발 직군으로 봄"""
    if ENGINEER.search(title or ""):
        return True
    return not NON_TECH.search(" ".join([title or "", *[c for c in cats if c]])) and roles(title) != [OTHER]


# ---------- 에너지 분야 ----------
# 공공기관은 이름으로 정확히 찾습니다(이름에 '에너지'가 없는 곳이 많음: 한전KDN·한국가스공사 등).
ENERGY_ORGS = [
    "한국전력공사",
    "한국수력원자력",
    "한국남동발전",
    "한국남부발전",
    "한국동서발전",
    "한국서부발전",
    "한국중부발전",
    "한전KDN",
    "한전KPS",
    "한전원자력연료",
    "한국전력기술",
    "한국전력거래소",
    "한국전기안전공사",
    "한국전기연구원",
    "한국가스공사",
    "한국가스기술공사",
    "한국가스안전공사",
    "한국지역난방공사",
    "한국석유공사",
    "한국석유관리원",
    "한국광해광업공단",
    "대한석탄공사",
    "에너지경제연구원",
    "한국지질자원연구원",
    "한국에너지공단",
    "한국에너지기술연구원",
    "한국에너지기술평가원",
    "한국에너지재단",
    "한국에너지정보문화재단",
    "한국에너지공과대학교",
    "한국원자력연구원",
    "한국원자력환경공단",
    "한국원자력안전기술원",
    "한국원자력안전재단",
    "한국원자력통제기술원",
    "한국핵융합에너지연구원",
]
ENERGY_CO = re.compile(
    r"에너지|전력|태양광|풍력|수소|솔라|배터리|원자력|가스|발전소|"
    rf"{_A}(energy|solar|power grid|KEPCO|KHNP|KOGAS){_Z}",
    re.I,
)
ENERGY_TITLE = re.compile(
    r"에너지|전력\s?(수요|시장|거래|계통|망|IT|데이터|설비|중개|예측)|태양광|풍력|신재생|발전소|스마트\s?그리드|가상\s?발전|"
    rf"{_A}(energy|ESS|VPP|EMS|smart grid|solar){_Z}",
    re.I,
)

# 공공기관 공고 중 이 달력과 거리가 먼 자리 (데이터·IT 가 아니면 모으지 않음)
OFF_TOPIC = re.compile(
    r"단기\s?노무|일용|노무원|미화|청소|경비|조리|영양사|간호|의사|전공의|전임의|보건직|요양|운전원|주차|검침|세탁|"
    r"임원|이사장|사외이사|비상임|감사\s?(공개)?\s?모집|시설\s?관리원|보육|어린이집|감독|선수"
)
INVITED = re.compile(r"초빙|단장|본부장")  # 신입·경력 채용이 아니라 특정 직위를 모시는 공고
RESULT = re.compile(r"합격자|면접\s?시험\s?(계획|일정)|임용\s?후보자")  # 나라일터에는 채용 결과 알림도 섞여 있음
NOT_IT_JOB = re.compile(r"디지털\s?(소통|홍보)|교사|교원|에디터|작가|미화|운전")  # IT 낱말이 있어도 다른 일


def _norm(s):
    return re.sub(r"\(주\)|㈜|주식회사|\s", "", s or "")


_ORGS = {_norm(o) for o in ENERGY_ORGS}


def energy(co, title=""):
    """에너지 분야 공고인지: 에너지 공공기관이거나, 회사 이름·제목에 에너지 사업을 뜻하는 말이 있음"""
    if "의학원" in (co or ""):  # 원자력의학원은 병원
        return False
    return _norm(co) in _ORGS or bool(ENERGY_CO.search(co or "")) or bool(ENERGY_TITLE.search(title or ""))


# 공공기관 공고는 '보안'이 경비, '침해'가 저작권 침해일 수 있어 민간 공고보다 좁게 봅니다.
PUBLIC_IT = re.compile(
    r"데이터|전산|정보\s?(기술|시스템|화|보안|보호|통신|전략)|개인정보|보안\s?관제|사이버|소프트웨어|디지털|인공지능|머신\s?러닝|"
    r"프로그래머|개발자|클라우드|네트워크|서버|스마트\s?그리드|배전자동화|"
    rf"{_A}(IT|ICT|SW|DX|AX|AI|GIS|AMI|DB|LLM){_Z}",
    re.I,
)


def public_it(title, ncs="", field=""):
    """공공기관 공고가 데이터·IT 자리인지. 제목, 표준직무(NCS)의 정보통신, 근무분야의 전산직으로 봄"""
    return bool(PUBLIC_IT.search(title or "")) or "정보통신" in (ncs or "") or "전산직" in (field or "")


def public_roles(title):
    """공공기관 공고의 직무. 제목이 데이터·IT 를 뜻할 때만 나누고, 직군을 묶은 공채는 '기타'"""
    if not PUBLIC_IT.search(title or ""):
        return [OTHER]
    found = roles(title)
    if "보안" in found and not re.search(r"정보\s?(보안|보호)|보안\s?관제|사이버|security", title, re.I):
        found = [r for r in found if r != "보안"] or [OTHER]
    return found
