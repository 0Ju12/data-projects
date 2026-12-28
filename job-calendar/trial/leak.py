"""키의 모든 모양이 (1) 키를 넣은 뒤의 실행 기록 (2) 모든 브랜치의 파일에 있는지 셈. 찾은 글자는 출력하지 않고 개수만."""
import io, json, os, subprocess, sys, urllib.request, zipfile
sys.path.insert(0, ".")
from jobcal import public as P
P.mask()
pats = [p.encode() for p in P.secrets() if "\n" not in p]
H = {"Authorization": "Bearer " + os.environ["GH_TOKEN"], "Accept": "application/vnd.github+json"}
api = "https://api.github.com/repos/0Ju12/data-projects/actions/runs"
class NoAuth(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return urllib.request.Request(newurl)  # 저장소 밖 주소로는 토큰을 보내지 않음
op = urllib.request.build_opener(NoAuth)
runs = json.load(urllib.request.urlopen(urllib.request.Request(api + "?per_page=60", headers=H)))["workflow_runs"]
out = {"모양 수": len(pats), "실행": [], "브랜치": {}}
for r in runs:
    if r["created_at"] < "2026-12-28T14:10:00Z" or r["status"] != "completed":
        continue
    try:
        z = zipfile.ZipFile(io.BytesIO(op.open(urllib.request.Request(f"{api}/{r['id']}/logs", headers=H), timeout=40).read()))
        body = b"\n".join(z.read(n) for n in z.namelist())
        out["실행"].append([r["id"], r["name"], r["head_branch"], len(body), sum(p in body for p in pats)])
    except Exception as e:
        out["실행"].append([r["id"], r["name"], r["head_branch"], type(e).__name__, None])
open("/tmp/pats", "wb").write(b"\n".join(pats))
for b in subprocess.check_output(["git", "for-each-ref", "--format=%(refname)", "refs/remotes/origin"], text=True).split():
    n = subprocess.run(["git", "grep", "-lF", "-f", "/tmp/pats", b, "--", ":/"], capture_output=True).stdout.count(b"\n")
    out["브랜치"][b.replace("refs/remotes/origin/", "")] = n
h = subprocess.run(["git", "log", "--remotes", "--since=2026-12-28T14:10:00Z", "-p", "--no-color"], capture_output=True).stdout
out["커밋 이력에서 찾은 모양"] = sum(p in h for p in pats)
os.remove("/tmp/pats")
json.dump(out, open("trial/leak.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("ok")
