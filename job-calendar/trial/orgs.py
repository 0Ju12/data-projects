"""진행 중인 공고 전체의 기관 이름 중 에너지로 안 잡힌 곳(놓친 에너지 기관이 있나 보려고)"""
import json, sys, urllib.parse
sys.path.insert(0, ".")
from jobcal import public as P, classify as C
P.mask()
s = set()
try:
    for page in range(1, 8):
        t = P.get(P.MOEF + "?" + urllib.parse.urlencode({"serviceKey": P.api_key(), "resultType": "json", "ongoingYn": "Y", "numOfRows": 100, "pageNo": page}))
        r = json.loads(t).get("result") or []
        s |= {x["instNm"] for x in r}
        if len(r) < 100: break
except Exception as e:
    print(type(e).__name__)
json.dump({"에너지": sorted(o for o in s if C.energy(o)), "아님": sorted(o for o in s if not C.energy(o))}, open("trial/orgs.json", "w", encoding="utf-8"), ensure_ascii=False)
