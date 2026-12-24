/* 화면 틀을 브라우저에 저장해 두고 바로 띄움(12/24). 서버를 새로 올리는 몇 초 동안에도 열림.
   - '/' : 저장분을 먼저 보여 주고 뒤에서 새것을 받음. 달라졌으면 저장하고 화면에 알림('new') → 아직 아무것도 안 눌렀으면 저절로 새로 고침
   - /static(이름에 판 번호가 붙음)·구글 글꼴: 저장분 그대로(구글 글꼴 목록만 뒤에서 새로 받음)
   - /api 는 건드리지 않음(자료 저장은 index.html 의 apiC 가 함) */
const C='ts-app',FIRST=['/','/static/42dot-ui-1.woff2','/static/mark-204.webp','/static/icon-64.png'];
const tag=r=>(r.headers.get('etag')||'').replace(/^W\//,'');
self.addEventListener('install',e=>{self.skipWaiting();e.waitUntil(caches.open(C).then(c=>c.addAll(FIRST)).catch(()=>{}))});
self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));
async function page(e){
  const c=await caches.open(C),old=await c.match('/');
  const get=async()=>{const r=await fetch('/',{cache:'no-cache'});
    if(r.ok&&(!old||tag(old)!==tag(r))){await c.put('/',r.clone());if(old){const w=await self.clients.get(e.resultingClientId);if(w)w.postMessage('new')}}
    return r};
  if(!old)return get();
  e.waitUntil(get().catch(()=>{}));return old}
async function kept(e,renew){
  const q=e.request,c=await caches.open(C),o=await c.match(q);
  const get=async()=>{const r=await fetch(q);if(r.ok||r.type==='opaque')await c.put(q,r.clone()).catch(()=>{});return r};
  if(!o)return get();
  if(renew)e.waitUntil(get().catch(()=>{}));return o}
self.addEventListener('fetch',e=>{const q=e.request,u=new URL(q.url);if(q.method!=='GET')return;
  if(q.mode==='navigate'&&u.origin===location.origin&&u.pathname==='/')e.respondWith(page(e));
  else if((u.origin===location.origin&&/^\/static\/.+\.(woff2|webp|png)$/.test(u.pathname))||u.host==='fonts.gstatic.com')e.respondWith(kept(e));
  else if(u.host==='fonts.googleapis.com')e.respondWith(kept(e,1))});
