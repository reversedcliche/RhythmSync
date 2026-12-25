// RhythmSync GUI 2.23.0 / 2.24.0: animations outside the anchor editor: Verify, Sync
// and Repair in the open song panel (Repair with anchors inside the editor).
// Real data only: the check's saved windows, the tool's 7 sync points, the repair plan and its encode progress, nothing
// is made up. Nothing waits on an animation; a click on it skips to the end. The Animations switch
// (the same one as in the editor, localStorage yargAeAnim) turns all of it off. One requestAnimationFrame loop runs
// only while something moves; nothing is drawn while the tab is hidden.
(function(){
const C={teal:'#4fc4b5',amber:'#e39c35',purple:'#b48cff',green:'#5fd17a',gold:'#d2ab45',red:'#ef6a62',warn:'#f0c04a',ink:'#e6e9ef',dim:'#98a0b0',lane:'#1b1c27',bg:'#14161e'};
const clamp=(x,a=0,b=1)=>Math.max(a,Math.min(b,x)),mix=(a,b,k)=>a+(b-a)*k,seg=(t,a,d)=>clamp((t-a)/d);
const io=x=>{x=clamp(x);return x*x*(3-2*x)},out=x=>1-(1-clamp(x))**3,back=x=>{x=clamp(x);const c=1.9;return 1+(c+1)*(x-1)**3+c*(x-1)**2};
const mmss=s=>{s=Math.max(0,s);return Math.floor(s/60)+':'+String(Math.floor(s%60)).padStart(2,'0')};
const FB='"IBM Plex Sans",system-ui,sans-serif',FM='"IBM Plex Mono",ui-monospace,monospace';
const GA={el:null,cv:null,g:null,W:600,H:244,sc:null,next:null,raf:0,seen:{},vseen:{},peaks:{},init:false};
function on(){return typeof AN==='undefined'?true:!!AN.on}
const now=()=>performance.now()/1000;

// ---- drawing helpers (the mockup's)
let g=null,W=600;
function txt(s,x,y,c,f,al){g.font=f||('13px '+FB);g.fillStyle=c||C.ink;g.textAlign=al||'left';g.fillText(s,x,y);return g.measureText(s).width}
function rr(x,y,w,h,r){g.beginPath();g.roundRect(x,y,Math.max(0,w),h,r)}
function box(x,y,w,h,r,f,s){rr(x,y,w,h,r);if(f){g.fillStyle=f;g.fill()}if(s){g.strokeStyle=s;g.stroke()}}
function alpha(a,f){const o=g.globalAlpha;g.globalAlpha=o*clamp(a);f();g.globalAlpha=o}
function ring(x,y,k,c,r){if(k<=0||k>=1)return;alpha(1-k,()=>{g.strokeStyle=c;g.lineWidth=.5+2.5*(1-k);g.beginPath();g.arc(x,y,5+(r||34)*out(k),0,7);g.stroke()})}
function pillC(s,x,y,c,al){g.font='600 12px '+FB;const w=g.measureText(s).width+18;const l=al==='right'?x-w:x;alpha(.18,()=>box(l,y,w,22,11,c));txt(s,l+9,y+15,c,'600 12px '+FB);return w}
function head(t,status,c){txt(t,12,22,C.ink,'700 14px '+FB);if(status)pillC(status,W-10,7,c,'right')}
// a light waveform from a peaks file: bars every 3 px; tAt(x) gives the track time at x (null: nothing there)
function wave(P,x0,x1,tAt,cy,h,col){if(!P||!P.p)return;const p=P.p,r=P.rate;for(let x=Math.max(0,Math.floor(x0));x<Math.min(W,x1);x+=3){const a=tAt(x),b=tAt(x+3);if(a==null||b==null)continue;
  let i0=Math.floor(Math.min(a,b)*r),i1=Math.ceil(Math.max(a,b)*r);if(i1<=i0)i1=i0+1;let m=0;for(let i=Math.max(0,i0);i<Math.min(p.length,i1);i++)if(p[i]>m)m=p[i];
  const q=Math.max(.7,m/255*h);g.fillStyle=typeof col==='function'?col(x,a):col;g.fillRect(x,cy-q,2,q*2)}}
function lane(y,h,label){g.fillStyle=C.lane;g.fillRect(0,y,W,h);if(label)txt(label,8,y+14,'#c9d1dc','11px '+FB)}

// ---- peaks: fetched once per song and file (the server caches them; it builds them in the background)
function peaks(name,src){const k=name+'|'+src;const P=GA.peaks[k];if(P&&P.ready)return P;if(P&&P.busy)return null;
 GA.peaks[k]={busy:true};const ask=n=>api('/api/peaks?name='+enc(name)+'&src='+src).then(r=>{if(r.ready){GA.peaks[k]=r.none?{ready:true,p:null}:Object.assign(r,{ready:true});if(GA.sc&&GA.sc.song===name)paint()}
  else if(n<90)setTimeout(()=>ask(n+1),1000);else GA.peaks[k]=null}).catch(()=>{GA.peaks[k]=null});ask(0);return null}
function warm(name){peaks(name,'song');peaks(name,'video')}

// ---- the stage: one canvas, in the open song panel (or the anchor editor for Repair with anchors)
function stage(){if(GA.el)return GA.el;const d=document.createElement('div');d.className='gastage';d.title='Click to skip to the end';
 d.innerHTML='<canvas></canvas><button class="gax" title="Hide">✕</button>';d.querySelector('.gax').onclick=e=>{e.stopPropagation();hide()};
 d.onclick=()=>{const s=GA.sc;if(s&&s.t0!=null){s.t0=now()-999;paint()}};GA.el=d;GA.cv=d.querySelector('canvas');return d}
function size(){const c=GA.cv,w=c.clientWidth||600,d=devicePixelRatio||1;if(c.width!==Math.round(w*d)||c.height!==Math.round(GA.H*d)){c.width=Math.round(w*d);c.height=Math.round(GA.H*d)}GA.W=w}
function mount(){const s=GA.sc;if(!s)return false;const el=stage();
 if(s.kind==='repair'&&typeof AE!=='undefined'&&AE.open&&AE.name===s.song&&document.getElementById('aeOv')){
  const o=document.getElementById('aeOv');el.classList.add('gafloat');if(el.parentNode!==o)o.appendChild(el);return true}
 el.classList.remove('gafloat');const p=document.getElementById('panel');if(!p||S.view!=='work'||S.sel!==s.song){if(el.parentNode)el.remove();return false}
 const ph=p.querySelector('.stepbar')||p.querySelector('.ph');if(!ph)return false;if(el.previousSibling!==ph)ph.after(el);return true}
function hide(){GA.sc=null;GA.next=null;if(GA.el&&GA.el.parentNode)GA.el.remove();if(GA.raf){cancelAnimationFrame(GA.raf);GA.raf=0}}
function begin(kind,song,d,extra){if(!on())return;const sc=Object.assign({kind,song,d,t0:now()},extra||{});
 if(GA.sc&&GA.sc.song===song&&GA.sc.t0!=null&&now()-GA.sc.t0<GA.sc.dur&&GA.sc.kind!==kind){GA.next=sc;return}GA.sc=sc;warm(song);paint()}
function paint(){if(!GA.sc||!on()){if(!on())hide();return}if(!mount())return;if(!GA.raf)GA.raf=requestAnimationFrame(frame)}
function frame(){GA.raf=0;const s=GA.sc;if(!s||!on())return;if(document.visibilityState!=='visible'){document.addEventListener('visibilitychange',()=>paint(),{once:true});return}
 if(!mount())return;size();const t=now()-s.t0;g=GA.cv.getContext('2d');W=GA.W;const d=devicePixelRatio||1;g.setTransform(d,0,0,d,0,0);g.globalAlpha=1;g.setLineDash([]);g.lineCap='butt';
 g.fillStyle=C.bg;g.fillRect(0,0,W,GA.H);let more=false;try{more=SCENES[s.kind](s,t)}catch(e){console.error(e)}
 if(more||t<s.dur){GA.raf=requestAnimationFrame(frame);return}
 if(GA.next){GA.sc=GA.next;GA.next=null;GA.sc.t0=now();paint();return}
 // the end: the last frame stays; hidden again a while later (Repair: once its job has ended)
 clearTimeout(s.hideT);if(!((s.kind==='repair'||s.kind==='dl')&&s.live))s.hideT=setTimeout(()=>{if(GA.sc===s)hide()},s.keep||15000)}

// ---- Verify: a scan across the song from the check's saved windows; each goes green or a taller red bar, then the
// count, the weakest spot and the verdict stamp
function verify(s,t){const v=s.d,rows=v.rows,N=rows.length,L=s.len||((rows[N-1]||[0])[0]+10),a=.2,dd=2,y=34,h=96,X=u=>10+u/L*(W-20);
 const k=seg(t,a,dd),scanX=X(L*k),done=k>=1,ok=rows.filter(r=>r[3]).length,cnt=rows.filter(r=>X(r[0])<=scanX).length;
 const vc=/Excellent|Good/.test(v.verdict)?C.green:/Fair/.test(v.verdict)?C.warn:C.red;
 head('Check',done?null:`Checking ${cnt} of ${N}`,C.amber);lane(y,h,'Song');
 const P=peaks(s.song,'song'),edge=i=>i<0?0:i>=N?L:(rows[i][0]+rows[i+1>=N?i:i+1][0])/2;
 const cellOf=u=>{let lo=0,hi=N-1;while(lo<hi){const m=(lo+hi)>>1;if(edge(m)<u)lo=m+1;else hi=m}return lo};
 for(let i=0;i<N;i++){const x0=X(i?edge(i-1):0),x1=X(i===N-1?L:edge(i)),bad=!rows[i][3],p=seg(t,a+rows[i][0]/L*dd,.35),col=bad?C.red:C.green;
  if(p>0){alpha(.1+.35*(1-p),()=>{g.fillStyle=col;g.fillRect(x0+.5,y,x1-x0-1,h)});const bh=(bad?24:11)*back(p);box(x0+1,y+h+28-bh,Math.max(1,x1-x0-2),bh,2,col)}
  else box(x0+1,y+h+22,Math.max(1,x1-x0-2),6,2,'#2b2f3b')}
 wave(P,10,W-10,x=>(x-10)/(W-20)*L,y+h/2+4,38,(x,u)=>x>scanX?'#5d6474':(rows[cellOf(u)]&&!rows[cellOf(u)][3]?C.red:C.teal));
 if(!done&&k>0){const gr=g.createLinearGradient(scanX-80,0,scanX,0);gr.addColorStop(0,'rgba(255,255,255,0)');gr.addColorStop(1,'rgba(255,255,255,.2)');g.fillStyle=gr;g.fillRect(scanX-80,y,80,h);g.fillStyle='#fff';g.fillRect(scanX-1,y-4,2,h+8)}
 txt(mmss(L),W-10,y-6,C.dim,'11px '+FM,'right');
 const okNow=rows.filter(r=>X(r[0])<=scanX&&r[3]).length;txt((done?ok:okNow)+' of '+N,14,y+h+62,C.ink,'500 24px '+FM);txt('checks line up',14,y+h+80,C.dim,'12px '+FB);
 const nt=seg(t,a+dd+.25,.4);if(nt&&s.weak){alpha(nt,()=>{const lb=(s.weak[3]?'Weakest spot ':'Weak spot at ')+mmss(s.weak[0])+` (${Math.abs(s.weak[1]).toFixed(0)} ms off)`;g.font='600 11px '+FB;
  const tw=g.measureText(lb).width,x=clamp(X(s.weak[0]),tw/2+60,W-tw/2-10);box(x-tw/2-7,y+3,tw+14,17,8,'rgba(20,22,30,.85)',s.weak[3]?'#3a3f4e':C.red);txt(lb,x,y+15,s.weak[3]?C.dim:C.red,'600 11px '+FB,'center')})}
 const st=seg(t,a+dd+.1,.3);if(st>0){const sc=mix(2.3,1,out(st)),jig=st>=1?Math.sin((t-a-dd)*60)*3*(1-seg(t,a+dd+.4,.25)):0,sx=W*.66,sy=y+h+62;
  g.save();g.translate(sx+jig,sy);g.rotate(-.06);g.scale(sc,sc);alpha(st,()=>{const w=Math.min(200,W*.4),q=48;box(-w/2,-q/2,w,q,9,C.bg);g.lineWidth=3.5;box(-w/2,-q/2,w,q,9,null,vc);txt(v.verdict||'?',0,9,vc,'700 26px '+FB,'center')});g.restore();ring(sx,sy,seg(t,a+dd+.37,.8),vc,120)}
 return false}

// ---- Sync: the 7 measured spots arrive in one batch, so this plays at the end: the video's waveform slides from its
// old delay (or 0) to the measured one, a tick for each spot that agrees and a cross for the others, then the snap
function sync(s,t){const v=s.d,pts=v.points||[],L=v.song_len||Math.max(60,...pts.map(p=>p[0]+20)),from=(v.old_ms!=null?v.old_ms:0)/1000,to=v.offset_ms/1000;
 const unsure=!!v.unsure,n=pts.length,p0=.15,dt=Math.min(.18,1.1/Math.max(1,n)),lock=p0+n*dt+.35,done=t>=lock;
 // the zoomed window: 20 s around the agreeing spot nearest the middle
 const ag=pts.filter(p=>p[2]),c=(ag.length?ag:pts).reduce((b,p)=>Math.abs(p[0]-L/2)<Math.abs(b-L/2)?p[0]:b,((ag.length?ag:pts)[0]||[L/2])[0]),span=Math.min(20,L),u0=clamp(c-span/2,0,Math.max(0,L-span));
 const sl=io(seg(t,p0,lock-p0-.1)),k=unsure?0:back(seg(t,lock,.45)),D=mix(from,to,sl);
 const y0=50,h=58,gap=done&&!unsure?mix(16,4,k):16,y1=y0+h+gap;
 head('Sync',done?(unsure?'Not sure':'Measured'):'Measuring',done?(unsure?C.warn:C.green):C.amber);
 // the whole song with the spots
 g.fillStyle='#232735';g.fillRect(10,34,W-20,3);
 pts.forEach((p,i)=>{const x=10+p[0]/L*(W-20),q=seg(t,p0+i*dt,.3);if(q<=0){g.fillStyle='#4a5060';g.fillRect(x-1,30,2,11);return}
  const e=back(q),col=p[2]?C.green:C.red;g.strokeStyle=col;g.lineWidth=2.2;g.lineCap='round';g.beginPath();
  if(p[2]){g.moveTo(x-5*e,35);g.lineTo(x-1*e,39*e+35*(1-e));g.lineTo(x+6*e,30*e+35*(1-e))}else{g.moveTo(x-4*e,31);g.lineTo(x+4*e,39);g.moveTo(x+4*e,31);g.lineTo(x-4*e,39)}g.stroke();g.lineCap='butt'});
 const zx=10+u0/L*(W-20),zw=span/L*(W-20);g.strokeStyle='rgba(255,255,255,.25)';g.strokeRect(zx+.5,28.5,zw,14);
 lane(y0,h,'Song');lane(y1,h,'Video');const X=x=>u0+x/W*span;
 wave(peaks(s.song,'song'),0,W,X,y0+h/2+5,24,C.teal);
 wave(peaks(s.song,'video'),0,W,x=>{const q=X(x)+D;return q<0?null:q},y1+h/2+5,24,unsure&&done?'rgba(227,156,53,.55)':C.amber);
 if(done&&!unsure){const f=1-seg(t,lock,.9);alpha(f*.3,()=>{g.fillStyle=C.green;g.fillRect(0,y0,W,y1+h-y0)});
  ag.forEach((p,i)=>{if(p[0]<u0||p[0]>u0+span)return;const x=(p[0]-u0)/span*W,q=out(seg(t,lock+i*.05,.4));g.strokeStyle=C.green;g.lineWidth=1.5;g.beginPath();g.moveTo(x,y0);g.lineTo(x,y0+(y1+h-y0)*q);g.stroke();ring(x,(y0+y1+h)/2,seg(t,lock+i*.05,.8),C.green)})}
 const big=done&&!unsure?1+.12*(1-seg(t,lock,.35)):1;g.save();g.translate(W/2,y1+h+30);g.scale(big,big);
 txt((D*1000>=0?'+':'−')+Math.abs(D*1000).toFixed(0)+' ms',0,0,done?(unsure?C.warn:C.green):C.ink,'500 24px '+FM,'center');g.restore();
 const why=v.why==='speed'?`${v.n_agree} of ${v.n_points} spots agree, but the video runs ${(+v.speed_pct||0).toFixed(1)}% off speed: not snapped (this is the middle's delay)`
  :v.why==='low'?`A weak match (low confidence): not snapped, this delay is unsure`:`Only ${v.n_agree} of ${v.n_points} spots agree: not snapped, this delay is unsure`;
 txt(done?(unsure?why:`${v.n_agree} of ${v.n_points} spots agree`)
  :`from ${from>=0?'+':'−'}${Math.abs(from*1000).toFixed(0)} ms${v.old_ms==null?' (no delay set)':''}`,W/2,y1+h+50,C.dim,'12px '+FB,'center');
 return false}

// ---- Repair: the real plan's edits one at a time (a cut closes up in red, a pad opens with purple hatching, a
// speed change stretches), the link lines turn green as the pieces fall into place; then the video lane turns purple
// with the real encode progress
function repairPrep(s){const pl=s.d,P=pl.pieces||[],D0=(pl.ini_ms!=null?pl.ini_ms:0)/1000;const cs=P.filter(p=>p.kind==='content'&&p.v1>p.v0&&p.t1>p.t0);
 const L=Math.max(...P.map(p=>p.t1),1);const ed=[];let prevT1=null,prevV1=null;
 cs.forEach((p,k)=>{const w0=p.v1-p.v0,w1=p.t1-p.t0,ratio=w1/w0;const d=k===0?p.t0-(p.v0-D0):(p.t0-prevT1)-(p.v0-prevV1);
  const e={k,at:p.t0,d,ratio,real:Math.abs(d)>.05||Math.abs(ratio-1)>.002};
  e.label=k===0&&Math.abs(d)>.05?[`Delay ${d>0?'+':'−'}${Math.abs(d).toFixed(2)} s`,'at the start',C.teal]:d<-.05?[`Cut ${(-d).toFixed(1)} s`,'at '+mmss(p.t0),C.red]:d>.05?[`Pad ${d.toFixed(1)} s`,'at '+mmss(p.t0),C.purple]:[`Speed ${(100/ratio).toFixed(1)}%`,'from '+mmss(p.t0),C.warn];
  ed.push(e);prevT1=p.t1;prevV1=p.v1});
 const real=ed.filter(e=>e.real),per=Math.min(.9,6/Math.max(1,real.length));let tt=.4;ed.forEach(e=>{e.t=tt;e.dur=e.real?per:0;if(e.real)tt+=per});
 s.prep={cs,ed,L,D0,end:tt+.3,real};s.dur=tt+.6}
function repair(s,t){if(!s.prep)repairPrep(s);const {cs,ed,L,end,real}=s.prep,X=u=>u/L*W,y0=40,h=52,y1=y0+h+42;const enc=clamp(s.d.enc||0);
 const E=ed.map(e=>e.dur?io(seg(t,e.t,e.dur)):(t>=e.t?1:0));
 // current layout, left to right: each piece's start follows the previous piece's end until its own edit plays
 const cur=[];cs.forEach((p,k)=>{const iS=p.v0-s.prep.D0,iW=p.v1-p.v0,fS=p.t0,fW=p.t1-p.t0;let sh0=0;if(k){const q=cur[k-1];sh0=(q.s+q.w)-(cs[k-1].v1-s.prep.D0)}
  const sh=mix(sh0,fS-iS,E[k]);cur.push({s:iS+sh,w:mix(iW,fW,E[k])})});
 const st=enc>=1?(s.status&&s.status!=='running'?(s.status==='done'?'Finished':s.status):'Video written'):enc>0?`Building video ${Math.round(enc*100)}%`:t<end?'Planning the edits':'Edits ready';
 head(s.title||'Repair',st,enc>=1?C.green:C.amber);lane(y0,h,'Song');g.fillStyle='#181922';g.fillRect(0,y1,W,h);
 const PS=peaks(s.song,'song'),PV=peaks(s.song,'video');wave(PS,0,W,x=>x/W*L,y0+h/2+5,20,C.teal);
 const encX=W*enc,vcol=x=>enc>0&&x<encX?C.purple:C.amber;
 cs.forEach((p,k)=>{const c=cur[k],a=X(c.s),b=X(c.s+c.w);if(b<-2||a>W+2)return;box(a+.5,y1,b-a-1,h,4,'#1f2029','#3a3f4e');g.save();rr(a+.5,y1,b-a-1,h,4);g.clip();
  wave(PV,a+2,b-1,x=>p.v0+(x-a)/(b-a||1)*(p.v1-p.v0),y1+h/2+5,20,vcol);g.restore();
  // the space before this piece: the video being cut (red, closing) and the pad opening (purple hatching)
  if(k){const q=cur[k-1],qe=X(q.s+q.w),cut=Math.max(0,p.v0-cs[k-1].v1)*(1-E[k]),cw=X(cut),sp=a-qe;
   if(cw>.5){const m=seg(t,ed[k].t-.2,.3);g.save();rr(qe,y1,Math.min(cw,Math.max(0,sp)),h,3);g.clip();g.fillStyle=`rgba(239,106,98,${.1+.3*m})`;g.fillRect(qe,y1,cw,h);
    wave(PV,qe,qe+cw,x=>cs[k-1].v1+(x-qe)/W*L,y1+h/2+5,20,m>.5?C.red:C.amber);g.restore()}
   const pw=sp-Math.max(0,cw);if(pw>1.5){const px=qe+Math.max(0,cw);g.save();rr(px,y1,pw,h,3);g.clip();g.fillStyle='rgba(180,140,255,.2)';g.fillRect(px,y1,pw,h);g.strokeStyle='rgba(180,140,255,.6)';g.lineWidth=2;
    for(let x=px-h;x<px+pw;x+=9){g.beginPath();g.moveTo(x,y1+h);g.lineTo(x+h,y1);g.stroke()}g.restore()}}
  // a speed change: small arrows while it stretches
  const e=ed[k];if(Math.abs(e.ratio-1)>.002&&E[k]>0&&E[k]<1){g.strokeStyle=C.warn;g.lineWidth=2;const dir=e.ratio>1?1:-1;for(let i=0;i<4;i++){const x=a+(b-a)*(.2+.2*i);g.beginPath();g.moveTo(x-4*dir,y1+h-16);g.lineTo(x+2*dir,y1+h-11);g.lineTo(x-4*dir,y1+h-6);g.stroke()}}});
 // link lines: song time u to where its video now sits (green when within 0.15 s)
 for(let j=0;j<14;j++){const u=(j+.5)/14*L,p=cs.find(q=>u>=q.t0&&u<q.t1);if(!p)continue;const k=cs.indexOf(p),vv=p.v0+(u-p.t0)/(p.t1-p.t0)*(p.v1-p.v0),c=cur[k],ux=c.s+(vv-p.v0)/(p.v1-p.v0)*c.w;
  const dd=Math.abs(ux-u),col=dd<.15?C.green:dd<2.5?C.warn:C.red,x=X(u),vx=X(ux);g.strokeStyle=col;g.lineWidth=1.4;alpha(.8,()=>{g.beginPath();g.moveTo(x,y0+h);g.bezierCurveTo(x,y0+h+18,vx,y1-18,vx,y1);g.stroke()})}
 ed.forEach((e,k)=>{if(e.real&&k)ring(X(cur[k].s),y1+h/2,seg(t,e.t+e.dur*.8,.7),e.label[2],40)});
 if(enc>0&&enc<1){const gr=g.createLinearGradient(encX-70,0,encX,0);gr.addColorStop(0,'rgba(180,140,255,0)');gr.addColorStop(1,'rgba(220,200,255,.4)');g.fillStyle=gr;g.fillRect(encX-70,y1,70,h)}
 txt(enc>=1?'Repaired video':'Video',8,y1+14,'#c9d1dc','11px '+FB);
 // one chip per edit (the first few; with many edits a count)
 const show=real.slice(0,Math.max(1,Math.floor((W-20)/150))),more=real.length-show.length,cw=Math.min(170,(W-20-(more?60:0))/Math.max(1,show.length)-8);
 show.forEach((e,i)=>{const q=seg(t,e.t,.35);if(!q)return;alpha(q,()=>{const x=10+i*(cw+8),y=mix(y1+h+16,y1+h+8,out(q));box(x,y,cw,40,8,'#1b1e28',e.label[2]);txt(e.label[0],x+9,y+17,e.label[2],'600 13px '+FB);txt(e.label[1],x+9,y+33,C.dim,'11px '+FM)})});
 if(more&&t>=show[show.length-1].t)txt(`+${more} more`,10+show.length*(cw+8)+4,y1+h+36,C.dim,'12px '+FB);
 if(!real.length)txt(s.d.note||'No edits: the plan keeps the video as it is',10,y1+h+34,C.dim,'12px '+FB);
 return t<end}

// ---- 2.24.0 Before and after: when a check follows a change to the video or delay, the old verdict card flips to the
// new one and the section bars change from the old saved windows to the new ones, middle outwards. Worse or the same
// is shown as it is (no celebration).
const VC={Excellent:C.green,Good:C.teal,Fair:C.warn,Poor:C.red};const ORD={Excellent:4,Good:3,Fair:2,Poor:1};
function cells(rows,L,N){const out=[];for(let i=0;i<N;i++){const a=i/N*L,b=(i+1)/N*L,w=rows.filter(r=>r[0]>=a&&r[0]<b);out.push(w.length?(w.some(r=>!r[3])?1:0):-1)}return out}
function flip(s,t){const d=s.d,L=s.len||Math.max(...d.now.concat(d.was).map(r=>r[0]+10)),N=Math.max(12,Math.min(46,Math.floor((W-28)/9))),A=cells(d.was,L,N),B=cells(d.now,L,N);
 const a=.5,fl=seg(t,a,.75),ang=io(fl)*Math.PI,front=ang<Math.PI/2,sw=seg(t,a+.5,1.5),cw=Math.min(240,W*.5),cx=W/2,cy=74;
 const okW=d.was.filter(r=>r[3]).length,okN=d.now.filter(r=>r[3]).length,better=(ORD[d.vnow]||0)-(ORD[d.vwas]||0),fw=okW/Math.max(1,d.was.length),fn=okN/Math.max(1,d.now.length);
 const tone=better>0||(better===0&&fn>fw+.02)?'up':better<0||fn<fw-.02?'down':'same';
 head(s.title||'Before and after',t<a?'Checked again':tone==='up'?'Better':tone==='down'?'Worse':'No change',tone==='up'?C.green:tone==='down'?C.red:C.dim);
 const v=front?d.vwas:d.vnow,c=VC[v]||C.dim,sx=Math.max(.02,Math.abs(Math.cos(ang))),lift=Math.sin(ang)*10;
 g.save();g.translate(cx,cy-lift);g.scale(sx*(1+Math.sin(ang)*.06),1+Math.sin(ang)*.06);box(-cw/2,-40,cw,80,12,'#1b1e28');g.lineWidth=2.5;box(-cw/2,-40,cw,80,12,null,c);alpha(.1,()=>box(-cw/2,-40,cw,80,12,c));
 txt(v||'?',0,6,c,'700 30px '+FB,'center');txt(front?'before':'now',0,28,C.dim,'12px '+FB,'center');g.restore();
 if(tone==='up')ring(cx,cy,seg(t,a+.72,.9),C.green,150);
 const bw=(W-28)/N,base=200;let ok=0,tot=0;for(let i=0;i<N;i++){const dd=Math.abs(i-(N-1)/2)/((N-1)/2),k=seg(sw,dd*.72,.28),b0=A[i],b1=B[i],cur=k<.5?b0:b1;if(cur>=0){tot++;ok+=cur===0}
  const hh=x=>x<0?6:x?44:20,h=mix(hh(b0),hh(b1),io(k)),pop=b0!==b1?Math.sin(Math.PI*k)*8:0,x=14+i*bw,col=cur<0?'#2b2f3b':cur?C.red:C.green;box(x+1,base-h-pop,bw-2,h,Math.min(3,bw/4),col);
  if(b0!==b1&&k>0&&k<1)alpha(Math.sin(Math.PI*k)*.6,()=>box(x,base-h-pop-2,bw,h+4,3,'#fff'))}
 const done=t>a+2;txt(`${done?okN:okW} of ${done?d.now.length:d.was.length}`,14,base+30,C.ink,'500 22px '+FM);txt('checks line up',14,base+44,C.dim,'11px '+FB);
 const up=seg(t,a+2.1,.4);if(up)alpha(up,()=>{const same=d.was.length===d.now.length,diff=same?okN-okW:Math.round((fn-fw)*100),s2=diff===0||tone==='same'&&!same&&Math.abs(diff)<2?'no change':`${diff>0?'+':'−'}${Math.abs(diff)}${same?'':' points'}`;
  txt(s2,W-14,base+30-6*(1-out(up)),tone==='up'?C.green:tone==='down'?C.red:C.dim,'500 22px '+FM,'right');txt(`was ${okW} of ${d.was.length} (${d.vwas})`,W-14,base+44,C.dim,'11px '+FB,'right')});
 return false}
// ---- 2.24.0 Download: the thumbnail sharpens with yt-dlp's real percent
function thumbOf(s){if(s.im!==undefined)return s.im;s.im=null;const d=s.d;let id=null;const c=(S.song&&S.song.name===s.song&&S.song.candidates)||[];
 if(d.idx!=null&&c[d.idx]&&c[d.idx].id)id=c[d.idx].id;else if(d.url){const m=String(d.url).match(/(?:v=|youtu\.be\/|shorts\/)([\w-]{11})/);if(m)id=m[1]}
 s.title2=d.idx!=null&&c[d.idx]?c[d.idx].title:(d.url||'');if(!id)return null;const im=new Image();im.crossOrigin='anonymous';im.onload=()=>{s.im=im;paint()};im.onerror=()=>{s.im=false};im.src=`https://i.ytimg.com/vi/${id}/mqdefault.jpg`;return null}
const lowc=document.createElement('canvas');
function dl(s,t){const d=s.d,part=d.part||0,pct=(d.pct||0)/100,vid=part<=1?pct:1,k=part<=1?vid:1,ended=s.status&&s.status!=='running',got=ended&&s.status==='done'||part>=2&&pct>=1,ph=Math.min(GA.H-80,(W*.5)*9/16),pw=ph*16/9,x=14,y=34;
 if(s.disp==null)s.disp=0;s.disp+=(k-s.disp)*.15;if(Math.abs(k-s.disp)<.002)s.disp=k;const kk=s.disp;
 head('Download',ended?(s.status==='done'?'Downloaded':s.status==='failed'?'Download failed':s.status):part>=2?`Audio ${Math.round(pct*100)}%`:`Downloading ${Math.round(kk*100)}%`,ended&&s.status==='done'?C.green:ended?C.red:C.amber);
 const im=thumbOf(s);g.save();rr(x,y,pw,ph,8);g.clip();g.fillStyle='#232733';g.fillRect(x,y,pw,ph);
 if(im){const n=Math.max(8,Math.round(8*Math.pow(320/8,Math.pow(got?1:kk,1.7))));lowc.width=n;lowc.height=Math.max(5,Math.round(n*9/16));const lg=lowc.getContext('2d');lg.imageSmoothingEnabled=true;lg.drawImage(im,0,0,lowc.width,lowc.height);g.imageSmoothingEnabled=true;g.drawImage(got?im:lowc,x,y,pw,ph)}
 else txt('▶',x+pw/2,y+ph/2+10,'#4a5060','28px '+FB,'center');
 if(!got){g.fillStyle='rgba(13,15,20,.42)';g.fillRect(x+pw*kk,y,pw*(1-kk),ph)}g.restore();g.lineWidth=2;box(x,y,pw,ph,8,null,got&&ended?C.green:'#3a3f4e');
 const rx=x+pw+16,rw=W-rx-14;g.font='600 13px '+FB;let tt=s.title2||'';while(tt.length>4&&g.measureText(tt).width>rw)tt=tt.slice(0,-2);if(tt!==(s.title2||''))tt=tt.slice(0,-1)+'…';txt(tt,rx,y+14,C.ink,'600 13px '+FB);box(rx,y+28,rw,7,4,'#232733');box(rx,y+28,rw*kk,7,4,got?C.green:C.amber);
 txt(ended?(s.status==='done'?'downloaded: next, Sync':''):part>=2?'video done, now the audio':part===1?'the video':'starting',rx,y+52,C.dim,'12px '+FB);
 return Math.abs(k-kk)>.002||t<1}
const SCENES={verify,sync,repair,flip,dl};

// ---- hooks from app.js
// every job poll: start Sync / Repair for the open song, keep Repair's encode progress live
window.gaJobs=function(jobs,srvNow){if(!GA.init){GA.init=true;for(const j of jobs){const a=j.anim;if(!a)continue;if(a.sync)GA.seen['s'+j.id]=a.sync.seq;if(a.repair&&j.status!=='running')GA.seen['r'+j.id]=a.repair.seq;if(a.dl&&j.status!=='running')GA.seen['d'+j.id]=1}}
 if(!on())return;
 for(const j of jobs){const a=j.anim;if(!a)continue;
  if(!j.song)continue;const here=S.view==='work'&&S.sel===j.song||(typeof AE!=='undefined'&&AE.open&&AE.name===j.song);
  if(a.sync&&GA.seen['s'+j.id]!==a.sync.seq){GA.seen['s'+j.id]=a.sync.seq;if(here&&srvNow-a.sync.at<8)begin('sync',j.song,a.sync,{dur:3})}
  if(j.kind==='download'&&a.dl){const r=a.dl;if(!GA.seen['d'+j.id]){GA.seen['d'+j.id]=1;if(here&&j.status==='running')begin('dl',j.song,r,{job:j.id,live:true,dur:1,status:j.status})}
   else{const s=GA.sc&&GA.sc.kind==='dl'&&GA.sc.job===j.id?GA.sc:GA.next&&GA.next.kind==='dl'&&GA.next.job===j.id?GA.next:null;if(!s)continue;s.d=r;s.status=j.status;if(j.status!=='running'&&s.live){s.live=false;s.keep=20000}paint()}}
  if(a.repair){const r=a.repair;if(GA.seen['r'+j.id]!==r.seq){GA.seen['r'+j.id]=r.seq;if(here){const late=srvNow-r.at>4;begin('repair',j.song,r,{job:j.id,live:true,title:j.kind==='anchorrepair'?'Repair with anchors':'Repair',dur:1});if(late&&GA.sc&&GA.sc.job===j.id)GA.sc.t0=now()-999}}
   else if(GA.sc&&GA.sc.kind==='repair'&&GA.sc.job===j.id){const s=GA.sc;const ch=s.d.enc!==r.enc||s.status!==j.status;s.d=r;s.status=j.status;if(j.status!=='running'&&s.live){s.live=false;s.keep=20000}if(ch)paint()}}}};
// every panel render: keep the stage in place; a check that finished while the panel was open plays Verify
window.gaPanel=function(s){if(!s||!on()){return}const c=s.check_full;const at=c&&c.at;
 if(!(s.name in GA.vseen)){GA.vseen[s.name]=at;}else if(at&&at!==GA.vseen[s.name]){GA.vseen[s.name]=at;const vf=c.verify_full||{},rows=vf.windows_detail||[];
  if(rows.length&&S.now-at<(window.__gaAge||60)){const rs=rows.map(r=>[+r[0],+r[1],+r[2],!!r[3]]).sort((a,b)=>a[0]-b[0]);const bad=rs.filter(r=>!r[3]);
   const weak=(bad.length?bad:rs).reduce((m,r)=>Math.abs(r[1])>Math.abs(m[1])?r:m,(bad.length?bad:rs)[0]);
   const o=s.check_prev,orows=o&&o.windows_detail;
   if(orows&&orows.length&&Math.abs((o.until||0)-at)<30)begin('flip',s.name,{was:orows.map(r=>[+r[0],+r[1],+r[2],!!r[3]]).sort((a,b)=>a[0]-b[0]),now:rs,vwas:o.verdict,vnow:c.verdict||vf.verdict},{dur:3.2,len:(s.facts||{}).song_len,title:'Before and after'});
   else begin('verify',s.name,{rows:rs,verdict:c.verdict||vf.verdict},{dur:3.4,len:(s.facts||{}).song_len,weak})}}
 if(GA.sc&&GA.sc.song===s.name)paint()};
window.gaSync=function(){const cb=document.getElementById('gaAnim');if(cb)cb.checked=on();if(!on())hide()};
document.addEventListener('DOMContentLoaded',()=>window.gaSync());
window.__ga=GA;   // for the headless tests
})();
