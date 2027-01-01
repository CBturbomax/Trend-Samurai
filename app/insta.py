"""인스타그램 공식 계정 릴스: 올린 달마다 조회수 합·업로드 수(모니드 무료 API, 시안 시험 중 2027-01-02).

- 값은 '그 달에 올린 릴스의 지금까지 누적 조회수'라 최근 달은 아직 덜 찼음.
- 한 번에 12개씩 과거로 넘김. 넘기던 자리(cursor)를 적어 두어 서버를 새로 올려도 이어 받음.
"""
import time

from . import monid as M
from .db import q, x

UNTIL = "2025-01-01"
ACC = {"medicube": ["medicube_global_official"], "rhode": ["rhode"], "casio": ["gshock_casio_official"],
       "blokees": ["blokees", "blokees.official"]}   # 후보가 여럿이면 팔로워가 가장 많은 곳


def _followers(p):
    if isinstance(p, dict):
        for k, v in p.items():
            if "follower" in k.lower() and isinstance(v, (int, float)):
                return v
            r = _followers(v)
            if r is not None:
                return r
    return None


def pick(name):
    st = M.get(f"ig2:{name}") or {}
    if st.get("handle"):
        return st
    tried = st.get("tried") or {}
    for h in ACC[name]:
        if h in tried:
            continue
        try:
            p = M.run("/free/instagram/profile", M.loc("/free/instagram/profile", {"handle": h}))
            tried[h] = {"f": _followers(p), "name": str(p)[:400]}
        except M.Quota:
            raise
        except Exception as e:
            tried[h] = {"err": str(e)[:80]}
        M.put(f"ig2:{name}", {"tried": tried})
    ok = {h: t["f"] or 0 for h, t in tried.items() if "f" in t}
    st = {"tried": tried, "handle": max(ok, key=ok.get) if ok else None, "oldest": "9999", "done": not ok}
    M.put(f"ig2:{name}", st)
    return st


def step():
    """한 장 더 받음. 가장 덜 거슬러 간 계정부터. 할 일이 없으면 False."""
    x("CREATE TABLE IF NOT EXISTS ig_reels(handle TEXT, id TEXT, day TEXT, views INTEGER, likes INTEGER, comments INTEGER, updated_at REAL, PRIMARY KEY(handle,id))")
    sts = {n: pick(n) for n in ACC}
    todo = [n for n, s in sts.items() if not s.get("done")]
    if not todo:
        return False
    n = max(todo, key=lambda n: sts[n]["oldest"])
    s = sts[n]
    ep = "/free/instagram/reels"
    try:
        o = M.run(ep, M.loc(ep, {"handle": s["handle"], "limit": 12, **({"cursor": s["cursor"]} if s.get("cursor") else {})})) or {}
    except M.Quota:
        raise
    except Exception as e:
        s["fail"] = s.get("fail", 0) + 1
        s["err"] = str(e)[:200]
        s["done"] = s["fail"] >= 4
        M.put(f"ig2:{n}", s)
        return True
    rs = [r for r in o.get("reels") or [] if r.get("postedAt")]
    for r in rs:
        x("INSERT OR REPLACE INTO ig_reels VALUES(?,?,?,?,?,?,?)", (s["handle"], r["id"], r["postedAt"][:10], r.get("views"), r.get("likes"), r.get("comments"), time.time()))
    s["cursor"] = o.get("nextCursor")
    s["pages"] = s.get("pages", 0) + 1
    s["fail"] = 0
    if rs:   # 고정 게시물(오래된 것)이 첫 장에 섞일 수 있어 그 장의 '가장 최근' 날짜로 판단
        s["oldest"] = max(r["postedAt"][:10] for r in rs)
    s["done"] = not s["cursor"] or s["oldest"] < UNTIL
    s["end"] = not s["cursor"]
    M.put(f"ig2:{n}", s)
    return True


def data():
    out = {}
    for n in ACC:
        s = M.get(f"ig2:{n}") or {}
        rows = q("SELECT substr(day,1,7) m, COUNT(*) n, SUM(views) v, SUM(views IS NULL) nul FROM ig_reels WHERE handle=? GROUP BY 1 ORDER BY 1", (s.get("handle"),)) if s.get("handle") else []
        out[n] = {**{k: s.get(k) for k in ("handle", "oldest", "done", "end", "pages", "err", "tried")}, "months": " ".join(f"{r['m']}:{r['n']}:{r['v'] or 0}:{r['nul']}" for r in rows)}
    return out


NAMES = {"medicube": "메디큐브", "rhode": "로드", "casio": "지샥(카시오)", "blokees": "블로키"}


def series():
    """화면용: {이름: {달: [업로드 수, 조회수 합]}}. 아직 다 못 받은 가장 오래된 달은 뺌(덜 센 값이 낮게 보이지 않게)."""
    out = {}
    for n, name in NAMES.items():
        s = M.get(f"ig2:{n}") or {}
        if not s.get("handle") or not s.get("pages"):
            continue
        edge = "0000-00" if s.get("end") else s["oldest"][:7]
        out[name] = {"id": s["handle"], "m": {r["m"]: [r["n"], r["v"] or 0] for r in q(
            "SELECT substr(day,1,7) m, COUNT(*) n, SUM(views) v FROM ig_reels WHERE handle=? AND day>=? GROUP BY 1 ORDER BY 1", (s["handle"], max(edge, UNTIL[:7]))) if r["m"] > edge}}
    return out


def page(data=None):
    """시안 화면: 본 화면의 차트 코드를 그대로 빌려 씀(data 를 주면 그 값이 박힌 파일)."""
    import json
    import re
    from . import config as C
    h = (C.ROOT / "static" / "index.html").read_text(encoding="utf-8")

    def sub(a, b, flags=re.S):
        nonlocal h
        h, n = re.subn(a, lambda m: b, h, count=1, flags=flags)
        assert n, a
    sub(r'<link rel="preload" href="/api/keywords".*?\n', "")
    sub(r'<section class="panel" id="add">', '<section class="panel" id="add" style="display:none">')
    sub(r'  <a href="/cands".*?</a>\n', "")
    sub(r"setInterval\(\(\)=>\{if\(!document\.hidden\)loadAlerts\(\)\},600000\);", "")
    sub(r"const fmtS=.*?\n", "const fmtS=v=>v==null?'':num(v).toLocaleString();\n")   # '1.2k' 대신 숫자 그대로(만 단위)
    sub(r"k>4\?680:k>1\?580:500", "k>4?680:k>1?470:420")
    sub(r"all=tight\|\|per0>=wA\*\.72,side=k>2&&!all", "all=!mob||tight||per0>=wA*.72,side=false")   # 점마다 숫자, 선 끝에는 이름만
    sub(r"/\* 화면 틀 저장.*?render\(\);loadSaved\(\);", """
let IG=__DATA__;
const IGC={'메디큐브':'#FFCB05','로드':'#5B9BD5','지샥(카시오)':'#70C1B3','블로키':'#ED7D31'};
render=function(){zc=0;if(!IG)return;S.tab='ig';
  const ms=[...new Set(Object.values(IG).flatMap(b=>Object.keys(b.m)))].sort(),a=[];
  if(!ms.length){setH($('#result'),'<div class="box dim">수집 중</div>');return}
  for(let y=+ms[0].slice(0,4),m=+ms[0].slice(5),e=ms[ms.length-1];;m++){if(m>12){m=1;y++}const k=y+'-'+String(m).padStart(2,'0');a.push(k);if(k>=e)break}
  const now=new Date().toISOString().slice(0,7),s=f=>Object.entries(IG).map(([n,b])=>{const ks=Object.keys(b.m).sort();
    return{name:n,color:IGC[n],pts:Object.fromEntries(a.filter(k=>k>=ks[0]).map(k=>[k,b.m[k]?f(b.m[k]):f([0,0])]).filter(e=>e[1]!=null&&(e[0]!==now)))}});
  const mm=a.filter(k=>k!==now),o={daily:true,months:mm,cur:null,source:'인스타그램 공식 계정'};
  const ic='<svg class="ico" viewBox="0 0 20 20"><rect width="20" height="20" rx="5" fill="#D62976"/><rect x="4.5" y="4.5" width="11" height="11" rx="3.4" fill="none" stroke="#fff" stroke-width="1.7"/><circle cx="10" cy="10" r="2.7" fill="none" stroke="#fff" stroke-width="1.7"/><circle cx="13.3" cy="6.7" r="1" fill="#fff"/></svg>';
  const C=(id,t,u,f)=>chart(id,{...o,title:t,desc:u,series:s(f)}).replace('<h2>','<h2>'+ic);
  setH($('#result'),C('ig-v','인스타그램 · 월별 릴스 조회수','(단위: 만 회)',x=>x[1]/1e4)
   +C('ig-a','인스타그램 · 릴스 1개당 조회수','(단위: 만 회)',x=>x[0]?x[1]/x[0]/1e4:null)
   +C('ig-n','인스타그램 · 월별 릴스 업로드 수','(단위: 개)',x=>x[0])
   +`<div class="cnote">그 달에 올린 릴스가 지금까지 쌓은 조회수 · 계정: ${Object.values(IG).map(b=>'@'+esc(b.id)).join(', ')}</div>`)};
/* 숫자: 달마다 값이 큰 것부터 위에서 아래로 줄 세워 겹치지도 빠지지도 않게 */
const draw0=render;render=function(){draw0();
  ['ig-v','ig-a','ig-n'].forEach((id,k)=>{const g=(REG[id]||{}).g,svg=document.querySelectorAll('#result .ccard')[k]?.querySelector('.chart-box svg');if(!g||!svg)return;
    const {months:ms,series:ss}=REG[id],cs=new Set(ss.map(s=>s.color)),mob=oMobile(),pw=g.W-g.L-g.R,ph=g.H-g.T-g.B,per=pw/Math.max(1,ms.length-1);
    svg.querySelectorAll('text').forEach(t=>{if((cs.has(t.getAttribute('fill'))||t.dataset.v)&&!t.closest('.enm')&&!t.classList.contains('enm'))t.remove()});
    const top=Math.max(...ss.flatMap(s=>ms.map(m=>s.pts[m]||0))),len=txW(fmtS(top),1),fs=Math.max(mob?8.5:12,Math.min(mob?13:18,(per-3)/len));let h='';
    ms.forEach((m,i)=>{if(mob&&(per-1)/len<8.5&&(ms.length-1-i)%2)return;
      const l=ss.filter(s=>s.pts[m]!=null).map(s=>({c:s.color,v:s.pts[m],y:g.T+ph-s.pts[m]/g.ym*ph})).sort((a,b)=>b.y-a.y||a.v-b.v);let lim=g.T+ph-3;
      l.forEach(e=>{e.ly=Math.min(e.y-fs*.6,lim);lim=e.ly-fs*.98});
      const x=Math.max(g.L+txW(fmtS(top),fs)*.3,g.L+i*per);
      l.forEach(e=>h+=`<text data-v="1" x="${x}" y="${e.ly}" text-anchor="middle" fill="${e.c}" font-size="${fs}" font-weight="800" stroke="#161d25" stroke-width="${mob?2.5:4}" paint-order="stroke" stroke-linejoin="round">${fmtS(e.v)}</text>`)});
    svg.insertAdjacentHTML('beforeend',h)})};
if(IG)render();else api('/api/insta/series').then(r=>{IG=r;render()});
addEventListener('resize',()=>render());""")
    return h.replace("__DATA__", json.dumps(data, ensure_ascii=False) if data else "null")
