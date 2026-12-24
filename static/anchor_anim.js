// RhythmSync GUI 2.22.0: the anchor editor's animations.
// Everything here follows real progress or real results; nothing waits on an animation, and nothing is drawn when
// nothing moves (one requestAnimationFrame loop only while something is moving; the unsure proposals' shimmer
// redraws about 8 times a second, only while one is on screen and nothing else is drawing).
const AE_GAPV=26,AE_DR=22;                 // gap between the Song and Video lanes (room for the link curves); drums row
function aeLH(){return AE_TH+(AE.drRow?AE_DR:0)}
const AN={on:true,until:0,raf:0,shimT:0,last:0,props:{},pulses:[],afterPrev:null,lyr:{},drumIn:0,sawSep:false,sep:null,sepShow:0,sepSide:null,placeT:null,placeAt:0};
const anNow=()=>performance.now()/1000;
const anClamp=(x,a=0,b=1)=>Math.max(a,Math.min(b,x)),anMix=(a,b,k)=>a+(b-a)*k;
const anOut=x=>1-(1-anClamp(x))**3,anIo=x=>{x=anClamp(x);return x*x*(3-2*x)},anBack=x=>{x=anClamp(x);const c=1.9;return 1+(c+1)*(x-1)**3+c*(x-1)**2};
function anLoad(){let v=null;try{v=localStorage.getItem('yargAeAnim')}catch(e){}
 AN.on=v==null?!(window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)').matches):v==='1'}
anLoad();
function anSet(on){AN.on=!!on;const cb=document.getElementById('aeAnim');if(cb)cb.checked=AN.on;try{localStorage.setItem('yargAeAnim',on?'1':'0')}catch(e){}if(!on)anReset(true);if(AE.open)aeDraw();if(window.gaSync)gaSync()}
function anReset(keepSep){Object.assign(AN,{until:0,props:{},pulses:[],afterPrev:null,lyr:{},drumIn:0,placeT:null});if(!keepSep)Object.assign(AN,{sawSep:false,sep:null,sepShow:0,sepSide:null});
 if(AN.raf){cancelAnimationFrame(AN.raf);AN.raf=0}if(AN.shimT){clearTimeout(AN.shimT);AN.shimT=0}}
// keep drawing for `sec` more seconds
function anHold(sec){if(!AN.on||!AE.open)return;AN.until=Math.max(AN.until,anNow()+sec);anKick()}
function anBusy(){if(!AN.on||!AE.open)return false;const L=AE.lyr;return !!(AN.sep||(L&&L.busy&&L.cur&&AE.showLyr))}
function anKick(){if(AN.raf||!AE.open||!AN.on)return;AN.raf=requestAnimationFrame(anFrame)}
// while the editor is being prepared (Demucs, Whisper on the graphics card) at most 10 frames a second: measured, a
// full-rate loop made the lyrics step on Juke Box Hero about 13 s slower
function anPrepBusy(){return !!(AE.autoBusy||AN.sep||(AE.lyr&&AE.lyr.busy)||AE.lyrBusy)}
function anFrame(n){AN.raf=0;if(!AE.open)return;const t=anNow(),moving=t<AN.until,busy=anBusy();
 // the breathing bands alone need no more than about 30 frames a second
 const gap=anPrepBusy()?95:moving?0:32;if(!AE.playing&&n-AN.last>=gap){AN.last=n;aeDraw()}
 if(moving||busy)AN.raf=requestAnimationFrame(anFrame)}
// after every draw: the shimmer of unsure proposals, slowly, only while one is visible and nothing else redraws
function anAfterDraw(){if(!AN.on||!AN.shimNeed||AN.raf||AE.playing||AN.shimT||document.visibilityState!=='visible')return;
 AN.shimT=setTimeout(()=>{AN.shimT=0;if(AE.open&&!AE.playing&&!AN.raf)aeDraw()},125)}

// ---- the link line: straight down After repair and Song, curving in the gap to its place on the Video lane
function anLink(g,x,vx,y0,LY,H){const lh=aeLH(),yE=LY.yS+lh,yV=LY.yV;g.beginPath();g.moveTo(x+.5,y0);g.lineTo(x+.5,yE);
 // far away on the video lane at this delay (more than ~half the view): only a short lean that way in the gap
 if(Math.abs(vx-x)>Math.max(400,aeW()*.5)){const s=vx>x?1:-1;g.lineTo(x+.5+s*AE_GAPV*.9,yV-2);return}
 g.bezierCurveTo(x+.5,yE+AE_GAPV*.62,vx+.5,yV-AE_GAPV*.62,vx+.5,yV);g.lineTo(vx+.5,H)}
function anStroke(g,x,vx,y0,LY,H,grow){if(grow!=null&&grow<1){g.save();g.beginPath();g.rect(-20,0,1e6,y0+(H-y0)*anClamp(grow));g.clip();anLink(g,x,vx,y0,LY,H);g.stroke();g.restore()}else{anLink(g,x,vx,y0,LY,H);g.stroke()}}
const anVX=(t,dms,x)=>x+(dms-AE.d)/1000*AE.pps;      // where song time t at delay dms falls on the Video lane as drawn now
function anRing(g,cx,cy,k,colr,max){if(k<0||k>=1)return;g.save();g.strokeStyle=colr;g.globalAlpha=1-k;g.lineWidth=2.5*(1-k)+.5;g.beginPath();g.arc(cx,cy,5+(max||36)*anOut(k),0,7);g.stroke();g.restore()}

// ---- proposals: lock in (surest first), unsure ones shimmer, changed ones slide after an anchor change
function anKey(p){return (p.src||'vocals')+':'+p.t.toFixed(3)}
function anPropsArrived(src,old,items){if(!AN.on||!AE.open){return}const t=anNow();
 const mine=Object.keys(AN.props).filter(k=>k.startsWith(src+':'));mine.forEach(k=>delete AN.props[k]);
 if(!old||!old.length){            // the first ones: all appear faintly, then lock in, the surest first, within ~4 s
  const R=items.slice().sort((a,b)=>(b.score||0)-(a.score||0)),n=R.length,step=Math.min(.2,3.2/Math.max(n,1)),base=t+.35;
  R.forEach((p,r)=>{AN.props[anKey({...p,src})]={lock:base+r*step,born:t}});anHold(.35+n*step+.9);return}
 // made again after a change: those that moved slide over, rippling out from the anchor just placed
 const o=AN.placeT!=null&&t-AN.placeAt<30?AN.placeT:null;let end=0;
 for(const p of items){const q=old.find(x=>Math.abs(x.t-p.t)<0.02);const w=o==null?0:Math.min(1.5,Math.abs(p.t-o)*AE.pps/700);
  if(q){if(Math.abs(q.delay_ms-p.delay_ms)>3){AN.props[anKey({...p,src})]={from:q.delay_ms,slideAt:t+w,dur:.75};end=Math.max(end,w+.8)}}
  else{AN.props[anKey({...p,src})]={lock:t+.1+w,born:t};end=Math.max(end,w+.9)}}
 if(end)anHold(end)}
function anDrawProps(g,W,H,LY){const t=anNow(),y0=AE_RULER;let shim=false;const pps=AE.pps;
 for(const x of aeVVis()){const p=x.p,px=(p.t-AE.t0)*pps;if(px<-80||px>W+80)continue;const st=AN.on?AN.props[anKey(p)]:null;
  let dms=p.delay_ms,moving=false;
  if(st&&st.slideAt!=null){const k=(t-st.slideAt)/st.dur;if(k<1){dms=k<=0?st.from:anMix(st.from,p.delay_ms,anIo(k));moving=k>0}}
  const vx=anVX(p.t,dms,px),dr=p.src==='drums',unsure=!x.conf||x.f.length>0;
  const base=unsure?'#f0c04a':dr?'#e8c547':'#b48cff';
  const pre=st&&st.lock!=null&&t<st.lock,since=st&&st.lock!=null?t-st.lock:9,flash=since>=0&&since<.7?1-since/.7:0;
  const sh=unsure&&AN.on?.55+.3*Math.sin(t*3.4+p.t*1.9):1;if(unsure&&AN.on&&px>=0&&px<=W)shim=true;
  g.save();g.strokeStyle=base;g.fillStyle=base;
  if(pre){const born=anClamp((t-st.born)/.4);g.globalAlpha=.22*born;g.setLineDash([2,5]);g.lineWidth=1;anStroke(g,px,vx,y0,LY,H);g.setLineDash([]);
   g.globalAlpha=.5*born;g.beginPath();g.moveTo(px,AE_RULER-10);g.lineTo(px+4,AE_RULER-6);g.lineTo(px,AE_RULER-2);g.lineTo(px-4,AE_RULER-6);g.fill();g.restore();continue}
  const grow=since<.35?anOut(since/.35):1;
  g.globalAlpha=moving?.95:unsure?.42*sh:(x.conf?.55:.35)+.4*flash;g.lineWidth=moving?2:1+1.6*flash;g.setLineDash(moving?[]:unsure?[2,4]:[2,3]);anStroke(g,px,vx,y0,LY,H,grow);g.setLineDash([]);
  g.globalAlpha=unsure?Math.min(1,sh+.2):1;const r=5*(since<.35?anBack(since/.35):1)+2.5*flash;g.beginPath();g.moveTo(px,AE_RULER-6-r);g.lineTo(px+r,AE_RULER-6);g.lineTo(px,AE_RULER-6+r);g.lineTo(px-r,AE_RULER-6);g.fill();
  if(flash>0){const k=since/.7;anRing(g,px,LY.yS+AE_TH/2,k,base,22);anRing(g,vx,LY.yV+AE_TH/2,k,base,22)}
  g.restore()}
 AN.shimNeed=shim}

// ---- anchors: one line each; placing one drops the flag, sends a green pulse both ways and rings on every lane
function anPlace(t,dms){if(!AN.on)return;AN.pulses=AN.pulses.filter(p=>anNow()-p.at<2.5);AN.pulses.push({t,at:anNow()});AN.placeT=t;AN.placeAt=anNow();anHold(2.5)}
function anDrawAnchors(g,W,H,LY,col){const t=anNow(),okc=col('--ok')||'#5bc27a',lh=aeLH();
 for(const P of AN.on?AN.pulses:[]){const q=t-P.at;if(q>=2.4)continue;const x=(P.t-AE.t0)*AE.pps,r=q*520,al=(1-q/2.4)**1.5;
  for(const s of[-1,1]){const e=x+s*r,a0=e-s*150,a1=e+s*24,gr=g.createLinearGradient(a0,0,a1,0);gr.addColorStop(0,'rgba(95,209,122,0)');gr.addColorStop(.8,`rgba(95,209,122,${.30*al})`);gr.addColorStop(1,'rgba(95,209,122,0)');g.fillStyle=gr;g.fillRect(Math.min(a0,a1),AE_RULER,174,H-AE_RULER)}
  const a=AE.anchors.find(a=>Math.abs(a.t-P.t)<0.01),vx=a?anVX(a.t,a.delay_ms,x):x,k=q/.9;
  if(LY.pv)anRing(g,x,LY.yA+AE_TP/2,k,'#5fd17a',40);anRing(g,x,LY.yS+AE_TH/2,k,'#5fd17a',40);anRing(g,vx,LY.yV+AE_TH/2,k,'#5fd17a',40)}
 for(const a of AE.anchors){const x=Math.round((a.t-AE.t0)*AE.pps);const vx=anVX(a.t,a.delay_ms,x);if(Math.max(x,vx)<-40||Math.min(x,vx)>W+2)continue;const sel=AE.sel.has(a.t);
  const P=AN.on?AN.pulses.find(p=>Math.abs(p.t-a.t)<0.01):null,q=P?t-P.at:9,drop=q<.45?anBack(q/.45):1,grow=q<.4?anOut(q/.4):1;
  const c=sel?'#fff':okc;g.strokeStyle=c;g.lineWidth=sel?2:1.5;anStroke(g,x,vx,14,LY,H,grow);g.lineWidth=1;
  const fy=14-22*(1-drop);g.fillStyle=c;g.beginPath();g.moveTo(x+.5,fy);g.lineTo(x+9.5,fy+4);g.lineTo(x+.5,fy+8);g.fill();
  g.font='11px '+col('--fm');g.fillText(`${a.delay_ms.toFixed(0)} ms`,x+11,AE_RULER-4)}}

// ---- separation: a soft light sweeps at Demucs's real progress; no figure yet = a gentle breathing band
function anSepProg(sp){if(!AN.on){AN.sep=null;return}if(sp&&sp.side){if(AN.sepSide!==sp.side){AN.sepSide=sp.side;AN.sepShow=0}AN.sep={side:sp.side,pct:sp.pct,at:anNow()};AN.sawSep=true;anKick()}else AN.sep=null}
function anSepDraw(g,W,yS,yV,spp){const S=AN.sep;if(!S||!AN.on)return;const t=anNow();if(t-S.at>6){AN.sep=null;return}
 const vid=S.side==='video',y=vid?yV:yS,b=vid?(AE.buf[AE.vtrack]||AE.buf.video):(AE.buf[AE.track]||AE.buf.song),pk=vid?(AE.pk[AE.vtrack]||AE.pk.video):(AE.pk[AE.track]||AE.pk.song);
 if(S.pct==null){const br=.5+.5*Math.sin(t*2.6);g.fillStyle=`rgba(255,255,255,${.025+.045*br})`;g.fillRect(0,y,W,AE_TH);return}
 AN.sepShow+=(S.pct-AN.sepShow)*.12;const dur=b?b.duration:AE.dur,ts=vid?AE.t0+AE.d/1000:AE.t0,x=(AN.sepShow/100*dur-ts)/spp;
 if(x<W){g.save();g.beginPath();g.rect(Math.max(0,x),y,W,AE_TH);g.clip();g.fillStyle='rgba(20,22,30,.55)';g.fillRect(0,y,W,AE_TH);if(b)aeWave(g,b,pk,ts,spp,y,AE_TH,W,'#767d8e');g.restore()}
 if(x>-40&&x<W+40){const gr=g.createLinearGradient(x-90,0,x+34,0);gr.addColorStop(0,'rgba(255,255,255,0)');gr.addColorStop(.72,'rgba(255,255,255,.17)');gr.addColorStop(1,'rgba(255,255,255,0)');g.fillStyle=gr;g.fillRect(x-90,y,124,AE_TH)}}

// ---- the drums row: a small gold row under each lane whenever the drums are there
function anDrumsLoaded(){const had=AE.drRow;AE.drRow=!!(AE.buf.drums||AE.buf.videodrums);if(AE.drRow&&!had&&AN.on&&AN.sawSep){AN.drumIn=anNow();anHold(1.4)}}
function anDrumRows(g,W,yS,yV,spp){if(!AE.drRow)return;const t=anNow(),k0=AN.on&&AN.drumIn?(t-AN.drumIn)/1.1:9;
 for(const [b,pk,y,ts] of [[AE.buf.drums,AE.pk.drums,yS,AE.t0],[AE.buf.videodrums,AE.pk.videodrums,yV,AE.t0+AE.d/1000]]){const ry=y+AE_TH;
  g.fillStyle='rgba(232,197,71,.05)';g.fillRect(0,ry,W,AE_DR);if(!b)continue;
  if(k0>=1){aeWave(g,b,pk,ts,spp,ry,AE_DR,W,'rgba(232,197,71,.85)');anHitPulse(g,W,ry,y===yS?AE.shits:AE.vhits,y===yS?0:AE.d/1000);continue}
  // just separated: the bars drop into the row from left to right
  const front=k0*(W+130),CH=24;for(let x0=0;x0<W;x0+=CH){const q=anClamp((front-x0)/130);if(q<=0)break;g.save();g.globalAlpha=Math.min(1,q*2);g.translate(x0,-(1-anBack(q))*AE_TH*.45);
   g.beginPath();g.rect(0,ry,CH,AE_DR);g.clip();aeWave(g,b,pk,ts+x0*spp,spp,ry,AE_DR,CH,'rgba(232,197,71,.85)');g.restore()}}}

// 2.23.0: while playing, each drum hit pulses as the playhead crosses it (hits: track times; off: the track's delay)
function anPlayT(){return AN.on&&AE.playing&&!AE.scrub?aePos():null}
function anFirst(a,v){let lo=0,hi=a.length;while(lo<hi){const m=(lo+hi)>>1;if(a[m]<v)lo=m+1;else hi=m}return lo}
function anHitPulse(g,W,ry,hits,off){const p=anPlayT();if(p==null||!hits||!hits.length)return;const ph=p+off;
 for(let i=anFirst(hits,ph-.45);i<hits.length&&hits[i]<=ph;i++){const e=ph-hits[i],f=Math.exp(-e*7);if(f<.04)continue;
  const x=(hits[i]-off-AE.t0)*AE.pps;if(x<-20||x>W+20)continue;g.save();g.shadowColor='rgba(255,214,110,.95)';g.shadowBlur=14*f;g.globalAlpha=f*.8;g.fillStyle='#ffd65e';
  g.beginPath();g.roundRect(x-4-9*f,ry-3*f,8+18*f,AE_DR+6*f,5);g.fill();g.shadowBlur=0;g.globalAlpha=Math.min(1,.45+f);g.fillStyle='#fffbe6';g.fillRect(x-1.5-f,ry+1,3+2*f,AE_DR-2);g.restore()}}
// the word being sung: a box behind it, lifted a little, dark text (lit: 0..1 through the word)
function anWordLit(t,next,p){if(p==null||p<t)return -1;const d=Math.min(.7,Math.max(.12,(next==null?t+.6:next)-t));const k=(p-t)/d;return k<1?k:-1}
function anWordDraw(g,w,x,y,k,rgb){const tw=g.measureText(w).width,up=Math.sin(Math.PI*anClamp(k*2))*2.5;g.save();g.globalAlpha=.9*(1-anClamp((k-.75)*4));g.fillStyle=`rgb(${rgb})`;
 g.beginPath();g.roundRect(x,y-12-up,tw+4,16,4);g.fill();g.restore();g.fillStyle='#10131a';g.fillText(w,x+2,y-up)}

// ---- the After repair lane eases from its old shape to the new one
function anAfterPrev(){if(AN.on&&AE.buf.after&&AE.pk.after){AN.afterPrev={b:AE.buf.after,pk:AE.pk.after,at:anNow()};anHold(.9)}else AN.afterPrev=null}
function anAfterWave(g,A,ts,spp,y,h,W,colr){const P=AN.afterPrev,k=P&&AN.on?(anNow()-P.at)/.8:9;
 if(k>=1||!P){aeWave(g,A,AE.pk.after,ts,spp,y,h,W,colr);return}const e=anIo(k);g.save();g.globalAlpha=1-e;aeWave(g,P.b,P.pk,ts,spp,y,h,W,colr);g.globalAlpha=e;aeWave(g,A,AE.pk.after,ts,spp,y,h,W,colr);g.restore()}

// ---- lyrics: the line being listened to breathes on the Video lane; placed words glide in from where they were looked for
function anLyrChanged(oldL,L){if(!AN.on||!L||!L.vlines)return;const t=anNow();let any=false;
 L.vlines.forEach((v,li)=>{if(!v||!v.w)return;const o=oldL&&oldL.vlines?oldL.vlines[li]:null;if(o&&JSON.stringify(o.w)===JSON.stringify(v.w))return;
  const ln=L.lines[li];if(!ln)return;const from=v.w.map((w,k)=>{const ow=o&&o.w?o.w[k]:null;if(ow)return ow[0];const sw=L.song[ln[2]+k];return sw&&v.est!=null?sw[0]+v.est:null});
  AN.lyr[li]={at:t,from};any=true});if(any)anHold(2.2)}
function anLyrPos(li,k,vt){const G=AN.on?AN.lyr[li]:null;if(!G||G.from[k]==null)return [vt,0];const st=G.at+.15+Math.min(k*.09,.9),q=(anNow()-st)/.55;
 if(q>=1.2)return [vt,0];return [anMix(G.from[k],vt,anBack(q)),anClamp(q/.15)*(1-anClamp((q-.6)/.6))]}
function anLyrCur(g,W,yV,off,X){const L=AE.lyr;if(!AN.on||!L||!L.busy||!L.cur)return;const [,s,e,d]=L.cur;const a=X(s+d-off),b=X(e+d-off);if(b<-20||a>W+20)return;
 const br=.5+.5*Math.sin(anNow()*3.6);g.fillStyle=`rgba(227,156,53,${.07+.09*br})`;g.fillRect(a-14,yV,b-a+28,AE_TH)}
