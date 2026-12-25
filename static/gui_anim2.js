// RhythmSync GUI 2.24.0: the second set of animations:
// the Working page pipeline (a dot carries a song from box to box when its state really changes, the counts roll,
// the row glows), search results (cards deal in; nothing moves
// while the pointer is over the list), the listen queue (the card slides right with a tick or left with a cross; the
// next clip is already there underneath), the batch finish (songs drop into their verdict piles, then fold into one
// bar), the same-recording strips and the delay curve drawing itself after a check.
// Real data only. Nothing waits for an animation. The Animations switch (AN.on) turns all of it off; nothing is
// drawn while the tab is hidden; nothing runs when nothing changes.
(function(){
const on=()=>typeof AN==='undefined'?true:!!AN.on;
const vis=()=>document.visibilityState==='visible';
const C={teal:'#4fc4b5',amber:'#e39c35',purple:'#b48cff',green:'#5fd17a',red:'#ef6a62',warn:'#f0c04a',ink:'#e6e9ef',dim:'#98a0b0',bg:'#14161e'};
const FB='"IBM Plex Sans",system-ui,sans-serif',FM='"IBM Plex Mono",ui-monospace,monospace';
const clamp=(x,a=0,b=1)=>Math.max(a,Math.min(b,x)),mix=(a,b,k)=>a+(b-a)*k,seg=(t,a,d)=>clamp((t-a)/d);
const io=x=>{x=clamp(x);return x*x*(3-2*x)},out=x=>1-(1-clamp(x))**3,back=x=>{x=clamp(x);const c=1.9;return 1+(c+1)*(x-1)**3+c*(x-1)**2};
const rgba=(h,a)=>{const n=parseInt(h.slice(1),16);return `rgba(${n>>16},${(n>>8)&255},${n&255},${a})`};
const srvNow=()=>(typeof S!=='undefined'&&S.now)||Date.now()/1000;
const G2={buckets:null,counts:null,sum:{},search:{},local:{},pos:null,fp:{},curve:{}};
const COL={needs:C.amber,novideo:C.dim,ear:C.warn,ready:C.green,done:C.teal,locked:'#6b7280'};
const BOX={needs:1,novideo:3,ear:4,ready:5,done:6};     // the boxes on the Working page, left to right

// ---- 1. Pipeline: every Working page render compares each song's bucket with the last render
window.gaWork=function(sg,summary){let pipe=document.querySelector('#main .pipe'),boxes=pipe?[...pipe.children]:[],NS='.n';
 if(!pipe){const nv=document.querySelector('#navlinks');if(nv&&nv.querySelector('[data-bx]')){pipe=nv;NS='.nc';boxes=[];for(const e of nv.querySelectorAll('[data-bx]'))boxes[BOX[e.dataset.bx]]=e}}     // 3.0: the left menu's counts are the boxes
 const nb={};for(const s of sg)nb[s.name]=s.bucket;const nc=[];boxes.forEach((b,i)=>{const n=b.querySelector(NS);nc[i]=n?n.textContent:''});
 const ob=G2.buckets,oc=G2.counts;G2.buckets=nb;G2.counts=nc;
 if(summary)batchFinish(summary);
 if(!ob||!on()||!vis()||!pipe)return;
 boxes.forEach((b,i)=>{if(oc[i]==null||oc[i]===nc[i]||nc[i]==='')return;const n=b.querySelector(NS),up=(+nc[i])>(+oc[i]);
  n.animate([{transform:`translateY(${up?60:-60}%)`,opacity:0},{transform:'none',opacity:1}],{duration:380,easing:'cubic-bezier(.2,.8,.2,1)'})});
 const moves=[];for(const n in nb){const a=ob[n],b=nb[n];if(a&&b&&a!==b)moves.push([n,a,b])}
 moves.slice(0,6).forEach(([n,a,b],k)=>setTimeout(()=>fly(n,a,b,boxes),k*140));     // at most six dots; the counts are always the real ones
 for(const [n,,b] of moves){const tr=document.querySelector(`#main tr[data-name="${CSS.escape(n)}"],#main .srow[data-name="${CSS.escape(n)}"]`);
  if(tr)tr.animate([{background:rgba(COL[b]||C.teal,.3)},{background:rgba(COL[b]||C.teal,0)}],{duration:1500,easing:'ease-out'})}};
function mid(el){const r=el.getBoundingClientRect();return [r.left+Math.min(70,r.width/2),r.top+Math.min(r.height/2,36)]}
function fly(n,a,b,boxes){const A=boxes[BOX[a]],B=boxes[BOX[b]];if(!A||!B||!A.isConnected||!vis())return;const [x0,y0]=mid(A),[x1,y1]=mid(B),c=COL[b]||C.teal;
 const d=document.createElement('div');d.className='gadot';d.style.left=x0+'px';d.style.top=y0+'px';d.style.setProperty('--c',c);
 const s=(S.songs||[]).find(x=>x.name===n);d.innerHTML='<i></i><span></span>';d.querySelector('span').textContent=s?s.title:n;document.body.appendChild(d);
 const K=[];for(let i=0;i<=12;i++){const e=i/12,q=io(e);K.push({transform:`translate(${(x1-x0)*q}px,${(y1-y0)*q-Math.sin(Math.PI*q)*34}px)`,opacity:i===12?0:1,offset:e})}
 d.animate(K,{duration:850}).onfinish=()=>{d.remove();if(B.isConnected)B.animate([{boxShadow:`inset 0 0 0 2px ${c}`},{boxShadow:'inset 0 0 0 2px transparent'}],{duration:900})}}

// ---- 2. Search: app.js asks for the order (held while the pointer is over the list), then the render animates
window.gaPick=function(s,list){if(!list)return list;const key=x=>x.clean_url||x.webpage_url||x.title;const st=G2.search[s.name];
 const old=document.querySelector('#pick .cands'),held=old&&old.matches(':hover')&&st&&st.at===(s.search_meta||{}).searched_at&&st.order;
 if(held){const idx=new Map(st.order.map((k,i)=>[k,i]));const out=list.slice().sort((a,b)=>(idx.has(key(a))?idx.get(key(a)):1e9)-(idx.has(key(b))?idx.get(key(b)):1e9));G2.pend=true;return out}
 return list};
window.gaHoldEnd=function(){if(G2.pend){G2.pend=false;if(typeof renderPanel==='function')renderPanel()}};
window.gaPre=function(){G2.pos=null;const l=document.querySelector('#pick .cands');if(!l)return;G2.pos={};for(const e of l.querySelectorAll('.cand[data-k]'))G2.pos[e.dataset.k]=e.offsetTop};
function pickAnim(s){const list=document.querySelector('#pick .cands');const m=s.search_meta||{},at=m.searched_at||null;
 const st=G2.search[s.name],first=!st;const cards=list?[...list.querySelectorAll('.cand[data-k]')]:[];
 G2.search[s.name]={at,order:cards.map(e=>e.dataset.k)};
 if(first||!list||!on()||!vis()){G2.pos=null;return}
 const hover=list.matches(':hover');
 if(at!==st.at&&!hover){cards.forEach((e,i)=>e.animate([{transform:'translateX(110%) rotate(4deg)',opacity:0},{transform:'translateX(-1.5%)',opacity:1,offset:.75},{transform:'none',opacity:1}],{duration:480,delay:i*70,easing:'ease-out',fill:'backwards'}));G2.pos=null;return}
 // rise and sink: each card starts where it was and moves to its new place
 if(G2.pos&&!hover){for(const e of cards){const y0=G2.pos[e.dataset.k];if(y0==null)continue;const dy=y0-e.offsetTop;if(Math.abs(dy)<2)continue;
   e.animate([{transform:`translateY(${dy}px)`},{transform:'none'}],{duration:600,easing:'ease-in-out'})}}
 G2.pos=null}

// ---- 3. Listen queue: a picture of the card slides away; the next song is already drawn underneath it
window.gaLq=function(ok){if(!on()||!vis())return;const c=document.querySelector('#main .lq > .card');if(!c)return;const r=c.getBoundingClientRect();
 const gh=c.cloneNode(true);gh.removeAttribute('id');for(const e of gh.querySelectorAll('[id]'))e.removeAttribute('id');
 const vs=c.querySelectorAll('video'),gs=gh.querySelectorAll('video');gs.forEach((gv,i)=>{const v=vs[i],cv=document.createElement('canvas');const w=v.clientWidth||320,h=v.clientHeight||180;
  cv.width=w;cv.height=h;cv.style.cssText=`width:${w}px;height:${h}px;display:block;background:#000;border-radius:8px`;try{cv.getContext('2d').drawImage(v,0,0,w,h)}catch(e){}gv.replaceWith(cv)});
 for(const e of gh.querySelectorAll('audio,iframe'))e.remove();
 const w=document.createElement('div');w.className='galq';w.style.cssText=`left:${r.left}px;top:${r.top}px;width:${r.width}px;height:${r.height}px`;w.appendChild(gh);
 const b=document.createElement('div');b.className='galqb '+(ok?'ok':'no');b.textContent=ok?'✓':'✕';w.appendChild(b);document.body.appendChild(w);
 const dir=ok?1:-1;b.animate([{transform:'translate(-50%,-50%) scale(.2)',opacity:0},{transform:'translate(-50%,-50%) scale(1.1)',opacity:1,offset:.6},{transform:'translate(-50%,-50%) scale(1)',opacity:1}],{duration:260,fill:'both'});
 w.animate([{transform:'none',opacity:1},{transform:'none',opacity:1,offset:.3},{transform:`translateX(${dir*65}vw) rotate(${dir*9}deg)`,opacity:0}],{duration:720,easing:'cubic-bezier(.5,0,.75,0)'}).onfinish=()=>w.remove()};

// ---- 4. Batch finish: each song drops into its verdict pile (in the order they finished), then the piles fold
// into one bar with the counts and the time; the real buttons are right under it in the summary card
// 3.2.0: six star piles plus Anchored and Unverified (the score comes from the server; old summaries get one there too)
const PILES=[['5 gold ★','#ffd45c'],['5 ★',C.green],['4 ★',C.teal],['3 ★',C.warn],['2 ★','#ff9a6b'],['1 ★',C.red],['Anchored','#7fb2ff'],['Refused','#c46bd6'],['Unverified ?','#6b7280']];
function pileOf(r){if(r.stuck_tag==='refused')return 7;const sc=r.after_score;if(!sc)return 8;if(sc.kind==='anchored')return 6;if(sc.kind!=='stars')return 8;return sc.gold?0:5-sc.stars+1}
function batchFinish(sm){if(G2.sum[sm.id])return;G2.sum[sm.id]=1;if(!on()||!vis()||!['sync','verify','check'].includes(sm.kind)||srvNow()-sm.at>90)return;
 const card=document.querySelector('#main .card.summary');if(!card||!sm.rows||!sm.rows.length)return;
 const rows=sm.rows.slice().sort((a,b)=>(a.order==null?1e9:a.order)-(b.order==null?1e9:b.order));
 const piles=[...new Set(rows.map(pileOf))].sort((a,b)=>a-b);const d=document.createElement('div');d.className='gabatch';d.title='Click to skip to the end';
 d.innerHTML='<canvas></canvas>';card.insertBefore(d,card.children[1]||null);const cv=d.querySelector('canvas');const H=170;
 const n=rows.length,dt=Math.min(.15,2.2/n),drop=.3+n*dt+.45,T=drop+1.3;let t0=performance.now()/1000,raf=0;d.onclick=()=>{t0-=99};
 const cnt=piles.map(p=>rows.filter(r=>pileOf(r)===p).length),maxc=Math.max(...cnt);
 function fr(){raf=0;if(!d.isConnected||!on()){d.remove();return}if(!vis()){document.addEventListener('visibilitychange',()=>{if(!raf)raf=requestAnimationFrame(fr)},{once:true});return}
  const t=performance.now()/1000-t0,W=cv.clientWidth||600,dp=devicePixelRatio||1;if(cv.width!==Math.round(W*dp)){cv.width=Math.round(W*dp);cv.height=Math.round(H*dp)}
  const g=cv.getContext('2d');g.setTransform(dp,0,0,dp,0,0);g.fillStyle=C.bg;g.fillRect(0,0,W,H);
  const np=piles.length,cw=(W-20)/np,tw=Math.min(150,cw-14),fl=118,th=Math.max(3,Math.min(15,(fl-26)/maxc-2)),m=io(seg(t,drop+.15,.8));
  const bars=[];let acc=0;piles.forEach((p,i)=>{bars.push([10+acc/n*(W-20),cnt[i]/n*(W-20)]);acc+=cnt[i]});
  const seen=piles.map(()=>0);let done=0;
  rows.forEach((r,j)=>{const p=pileOf(r),pi=piles.indexOf(p),k=seg(t,.3+j*dt,.42);if(k<=0)return;const st=seen[pi]++;if(k>=1)done++;
   const x0=10+cw*pi+(cw-tw)/2,yT=fl-(st+1)*(th+2),y0=mix(-th,yT,k*k),[bx,bw]=bars[pi],c=cnt[pi],x1=bx+st*bw/c,w1=bw/c;
   const x=mix(x0,x1,m),y=mix(y0,76,m),w=mix(tw,w1+.6,m),h=mix(th,22,m);g.fillStyle=PILES[p][1];g.beginPath();g.roundRect(x,y,Math.max(1,w),h,mix(3,0,m));g.fill();
   if(m<.3&&th>=12&&tw>60){g.globalAlpha=1-m/.3;g.font='600 10.5px '+FB;g.fillStyle='#10131a';g.textAlign='left';let s=r.title||r.name;while(s.length>3&&g.measureText(s).width>w-12)s=s.slice(0,-2);g.fillText(s,x+6,y+th-3.5);g.globalAlpha=1}});
  g.globalAlpha=1-m;g.fillStyle='#363b4a';g.fillRect(10,fl+1,W-20,2);g.globalAlpha=1;
  piles.forEach((p,i)=>{const[bx,bw]=bars[i],x=mix(10+cw*(i+.5),bx+bw/2,m),y=mix(fl+26,124,m),have=rows.filter((r,j)=>pileOf(r)===p&&t>=.3+j*dt+.42).length;
   g.textAlign='center';g.font='700 '+(bw<40&&m>.5?16:22)+'px '+FB;g.fillStyle=have?PILES[p][1]:'#4a5060';g.fillText(have,x,y);g.font='12px '+FB;g.fillStyle=C.dim;if(!(m>.5&&bw<46))g.fillText(PILES[p][0],x,y+16)});
  g.textAlign='left';g.font='600 13px '+FB;g.fillStyle=C.ink;g.fillText(done<n?`${done} of ${n}`:`${n} song${n===1?'':'s'} in ${typeof dur==='function'?dur(sm.secs):sm.secs+' s'}`,10,18);
  const s2=seg(t,drop+.8,.5);if(s2){const c=sm.counts||{},parts=[c.ready?`${c.ready} ready to finish`:'',c.ear?`${c.ear} to listen to`:'',c.needs?`${c.needs} need work`:''].filter(Boolean).join(', ');
   g.globalAlpha=s2;g.font='600 14px '+FB;g.fillStyle=C.green;g.fillText(parts,10,40);g.globalAlpha=1}
  if(t<T)raf=requestAnimationFrame(fr)}
 raf=requestAnimationFrame(fr)}

// ---- 5. Same-recording strips: the song and the video, green where the saved fingerprint parts match
window.gaFpStrips=function(s){const f=s.fp;if(!f||!f.verdict||String(f.verdict).startsWith('n/a'))return'';const sp=s.fp_strip,MATCH=.32;
 let parts=sp&&sp.parts&&sp.parts.length?sp.parts.map(p=>({t0:p[0],t1:p[1],m:p[2]<=MATCH,lag:(p[3]||0)/1000})):null;
 const sl=(sp&&sp.song_len_s)||(s.facts||{}).song_len||0,vl=(sp&&sp.video_len_s)||((s.facts||{}).resolution||{}).dur||0;
 if(!parts){if(!sl||!f.no_match_ranges)return'';parts=[];let a=0;for(const [x,y] of f.no_match_ranges.slice().sort((p,q)=>p[0]-q[0])){if(x>a)parts.push({t0:a,t1:x,m:true,lag:null});parts.push({t0:x,t1:y,m:false,lag:null});a=y}if(a<sl)parts.push({t0:a,t1:sl,m:true,lag:null})}
 const LW=window.__luW,L=LW&&sl?sl:Math.max(sl,vl,...parts.map(p=>p.t1))||1,W=LW||520,XA=LW?46:8,XB=LW?10:8,X=t=>XA+(W-XA-XB)*clamp(t/L),N=sp&&sp.parts?parts.length:null,ok=parts.filter(p=>p.m).length,vid=parts.some(p=>p.lag!=null);
 let r='';parts.forEach(p=>{const c=p.m?C.green:'#2b2f3b',d=(1.4*p.t0/L).toFixed(2);
  r+=`<rect x="${X(p.t0)+.5}" y="20" width="${Math.max(1,X(p.t1)-X(p.t0)-1)}" height="14" rx="2" fill="${c}" style="--d:${d}s"><title>song ${mmss(p.t0)}–${mmss(p.t1)}: ${p.m?'same recording':'does not match'}</title></rect>`;
  if(p.m&&p.lag!=null)r+=`<rect x="${X(p.t0+p.lag)+.5}" y="56" width="${Math.max(1,X(p.t1+p.lag)-X(p.t0+p.lag)-1)}" height="14" rx="2" fill="${c}" style="--d:${d}s"><title>video ${mmss(p.t0+p.lag)}–${mmss(p.t1+p.lag)}: the same as the song at ${mmss(p.t0)}</title></rect>`});
 const pc=Math.round((f.match_share||0)*100),of=N?`${ok} of ${N} parts`:`${pc} % of the song`;
 const line=f.verdict==='same recording'?`<b>Same recording</b> in ${of}: the video plays this exact recording, so a miss is a timing error that Repair or Fix can correct.`:
  f.verdict==='partly the same'?`<b>Partly the same recording</b> (${of}). Dark parts don't match: an edit, an added section or another take. Judge those by ear.`:
  f.verdict==='uncertain'?'Too short to tell.':`<b>Another recording</b>: only ${of} match. The video carries another performance or mix, so the check can't confirm it: judge by ear.`;
 const H=vid?78:42;return `<div class="sec"><h3>Same recording?</h3><svg class="fpstrip" viewBox="0 0 ${W} ${H}" width="100%" style="max-width:${LW?'none':'620px'};display:block">
<rect x="${XA}" y="20" width="${X(sl||L)-XA}" height="14" rx="2" fill="#1b1c27"/>${vid?`<rect x="${XA}" y="56" width="${X(vl||L)-XA}" height="14" rx="2" fill="#1b1c27"/><text x="${XA}" y="50">Video (green where it plays the same part)</text>`:''}
<text x="${XA}" y="14">Song (green: the same recording as the video)</text><text x="${W-8}" y="14" text-anchor="end">${mmss(L)}</text>${r}</svg><div class="cap">${line}</div></div>`};

// ---- 6. Delay curve: after a check, the saved curve draws itself left to right (the chart in the panel itself)
function drawIn(map,key,at,el){if(!el)return;if(!(key in map)){map[key]={at,t:null};return}const m=map[key];
 if(at&&at!==m.at){m.at=at;m.t=srvNow()-at<60&&on()&&vis()?performance.now():null}
 if(m.t==null)return el.classList.remove('gadraw');const e=(performance.now()-m.t)/1000;if(e>2.6){m.t=null;return el.classList.remove('gadraw')}
 el.classList.add('gadraw');el.style.setProperty('--gae',(-e).toFixed(2)+'s')}
window.gaPanel2=function(s){if(!s)return;const c=s.check_full;drawIn(G2.curve,s.name,c&&c.at,document.querySelector('#panel svg.dcurve'));
 const fs=document.querySelector('#panel svg.fpstrip');drawIn(G2.fp,s.name,(s.fp||{}).at,fs);
 if(document.querySelector('#pick'))pickAnim(s);else G2.pos=null};
window.__ga2=G2;   // for the headless tests
})();
