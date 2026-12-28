// RhythmSync GUI 2.11.0 (2.17.0: warnings for anchor spots that would freeze/pad or zigzag; 2.16.5: slow-motion labels in After repair; 2.16.3: bar/beat grid on all lanes and the pop-out; 2.16.2: lanes After repair / Song / Video; 2.16.1: proposals follow the anchors; 2.16.0: drums, beats; 2.13.0: vocals on both tracks, lyrics; 2.13.1: lyric bands, live; 2.14.0: after-repair preview): anchor editor, Audacity style.
// Two waveform tracks on one song-time timeline: the song (full mix or vocals) on top, the video's own
// audio below. Drag the video track (or nudge it) until the two line up, then set an anchor at the playhead.
// Delay convention (as song.ini video_start_time): video time = song time + delay/1000.
// Sound only ever plays when Play is pressed.
'use strict';
const AE={open:false,name:null,buf:{},pk:{},track:'song',d:0,ph:0,t0:0,pps:4,anchors:[],sel:new Set(),suggest:[],
  mute:{song:false,video:false},solo:{song:false,video:false},pan:true,loop:false,loopLen:4,playing:false,silent:false,dur:0};
const AE_RULER=30,AE_GAP=8;
let AE_TH=150,AE_TP=130;       // lane heights: lower on a short screen, so the anchor lists below keep room (3.10.4)
function aeToLists(){const B=$('#aeBody');if(B)B.scrollTop=B.scrollHeight}     // a short screen: the lists are further down
function aeLanes(){AE_TH=Math.max(84,Math.min(150,Math.round((window.innerHeight-460)/2)));AE_TP=Math.round(AE_TH*130/150)}

// ---------- song panel section (replaces the 2.11.0 first-draft controls)
S.anc=S.anc||{};
async function loadAnchors(){const n=S.sel;let r;try{r=await api('/api/anchors?name='+enc(n))}catch(e){return}if(n!==S.sel)return;S.anc[n]=r;drawAnchors()}
function drawAnchors(){const el=$('#anchorSec');const n=S.sel;const r=S.anc[n];if(!el||!r)return;const lr=r.last_repair;
 const vv=x=>x?esc(x.text||'?'):'?';const open=(r.suggest.items||[]).filter(i=>!r.anchors.some(a=>Math.abs(a.t-i.t)<8)).length;
 el.innerHTML=`<h3>Anchors <span class="kv" style="text-transform:none;letter-spacing:0">only if Sync and Repair didn't get it right</span></h3>
 <p class="kv">Line the video up with the song by hand. In the anchor editor you mark a few spots where the two match (anchors), then <b>Repair with anchors</b> rebuilds the video around them.</p>
 ${r.stale?`<div class="kv" style="color:var(--warn);margin:6px 0">These anchors were set on an earlier version of video.mp4: check them again in the editor before repairing.</div>`:''}
 <div class="row-btns"><button class="btn sm" onclick="aeOpen(S.sel)">Open the anchor editor</button>${abtn('anchor-repair',`Repair with anchors (${r.anchors.length})`,'sm'+(r.anchors.length&&!r.stale?'':' ghost'),n,`aeRepair()`)}
 <span class="kv">${pl(r.anchors.length,'anchor')} set${r.suggest.at&&open?` · ${pl(open,'spot')} worth marking`:''}</span></div>${aeWarnHtml(aeWarnList(r.anchors),false)}
 ${lr&&lr.refused?aeRefusedHtml(lr,n):lr?`<div class="kv" style="margin-top:6px">Last anchor repair ${ago(lr.at)}: ${lr.changed?`onset check ${vv(lr.before)} → <b>${vv(lr.after)}</b>, delay ${lr.after&&lr.after.delay_ms!=null?lr.after.delay_ms.toFixed(0)+' ms':'?'}`:'nothing changed'}${lr.ok===false?' · the repair failed (see the job log)':''}</div>${lr.warning?`<div class="kv" style="color:var(--warn)">⚠ ${esc(lr.warning)}</div>`:''}`:''}`;liveButtons()}
// 2.17.0: anchor spots to look at before Repair: too slow (the repair would freeze or pad there; slow motion
// covers 58 % speed and faster) and zigzags (the delay goes one way then straight back: one anchor may be off)
const AE_SLOW_MIN=0.58,AE_ZZ_S=0.15,AE_ZZ_GAP=12;
function aeWarnList(anc){const A=(anc||[]).slice().sort((a,b)=>a.t-b.t),W=[];
 for(let i=0;i+1<A.length;i++){const a=A[i],b=A[i+1],gap=b.t-a.t,d=(b.delay_ms-a.delay_ms)/1000;if(gap<=0||d>=0||-d<=AE_ZZ_S)continue;const sp=1+d/gap;
  if(sp<AE_SLOW_MIN)W.push({t0:a.t,t1:b.t,kind:-d<1.5?'freeze':'pad',msg:-d<1.5?`would freeze ${(-d).toFixed(2)} s: the video has to lose ${(-d*1000).toFixed(0)} ms in ${gap.toFixed(1)} s (${Math.max(0,sp*100).toFixed(0)} % speed; slow motion needs 58 % or more)`:`would pad ${(-d).toFixed(1)} s (a cover interlude): the video is ${(-d).toFixed(1)} s short over ${gap.toFixed(1)} s`})}
 for(let i=0;i+2<A.length;i++){const a=A[i],b=A[i+1],c=A[i+2],d1=(b.delay_ms-a.delay_ms)/1000,d2=(c.delay_ms-b.delay_ms)/1000;
  if(d1*d2<0&&Math.abs(d1)>AE_ZZ_S&&Math.abs(d2)>AE_ZZ_S&&b.t-a.t<=AE_ZZ_GAP&&c.t-b.t<=AE_ZZ_GAP)W.push({t0:a.t,t1:c.t,mid:b.t,kind:'zigzag',msg:`zigzag: ${d1>0?'+':''}${(d1*1000).toFixed(0)} ms then ${d2>0?'+':''}${(d2*1000).toFixed(0)} ms within ${(c.t-a.t).toFixed(1)} s; the anchor at ${aeMs(b.t).slice(0,-2)} may be off (listen again)`})}
 return W.sort((x,y)=>x.t0-y.t0)}
function aeWarnHtml(W,go){if(!W.length)return'';return `<div class="kv" style="color:var(--warn);margin:6px 0">⚠ ${W.length} anchor spot(s) to look at before repairing:<br>${W.map(w=>`<span class="mono">${aeMs(w.t0).slice(0,-2)}–${aeMs(w.t1).slice(0,-2)}</span> ${esc(w.msg)}${go?` <button class="btn ghost sm" onclick="aeGoWarn(${w.t0},${w.t1})">Go</button>`:''}`).join('<br>')}</div>`}
function aeGoWarn(t0,t1){const span=Math.max(t1-t0,1);AE.fitted=false;AE.pps=aeW()/(span*2.2);AE.t0=t0-span*0.6;aeClamp();AE.ph=t0;const a=AE.anchors.find(x=>x.t===t0);if(a){AE.sel=new Set([a.t]);AE.d=a.delay_ms}aeDraw();aeLists();if(AE.playing)aePlay(AE.ph)}
function aeRepair(name){name=name||S.sel;const r=S.anc[name]||{anchors:AE.anchors};if(!r.anchors.length)return toast('Set at least one anchor first',{bad:true});if(r.stale)return toast('Check the anchors on this video again first',{bad:true});
 start('anchor-repair',name,()=>api('/api/action',{name,action:'anchor-repair'}))}

// ---------- the editor
function aeMs(t){const m=Math.floor(t/60),s=t-m*60;return `${m}:${s.toFixed(3).padStart(6,'0')}`}
async function aeOpen(name){if(AE.open)aeClose();clearTimeout(AE.propT);Object.assign(AE,{open:true,name,buf:{},pk:{},sel:new Set(),playing:false,propBusy:false,propAgain:false,autoBusy:false,track:'song',vtrack:'video',bReadT:0,bRead:null,lyr:null,showLyr:true,lyrBusy:0,lyrSent:null,lyrUsed:false,plan:null,planUsed:false,pvProg:1,hearAfter:false,pvMix:'full',drRow:false,autoBusy:false,autoRan:false});anReset();aePvLoad();aeVolLoad();AE.simple=localStorage.getItem('rs-ae-more')!=='1';AE.pvWant=AE.pv;if(AE.simple)AE.pv='off';
 const o=document.createElement('div');o.id='aeOv';o.style.cssText='position:fixed;inset:0;z-index:50;background:var(--bg);display:flex;flex-direction:column;padding:10px 16px;gap:6px;overflow:hidden';
 o.innerHTML=`<div style="display:flex;align-items:center;gap:12px"><h2 style="font-size:18px;margin:0">Anchor editor</h2><span class="muted" id="aeTitle">${esc(name)}</span><span class="kv aem" id="aeSrc"></span><span class="kv aem" id="aeAuto" style="color:#b48cff"></span><span style="flex:1"></span><button class="btn sm" id="aeMore" onclick="aeSetSimple(!AE.simple)"></button><button class="btn sm" onclick="aeClose()">Close (Esc)</button></div>
 <div id="aeBody" style="flex:1;min-height:0;overflow-x:hidden;overflow-y:auto;display:flex;flex-direction:column;gap:6px"><div class="muted" id="aeMsg">Preparing the audio (song mix, vocals and the video's audio)…</div></div>`;document.body.appendChild(o);AE.prepCur='audio';AE.prepCurT=Date.now();aeLook();if(!AE.simple)aePrepShow();
 try{const r=await api('/api/action',{name,action:'anchor-prep'});if(!r.ready){pollJobs();await aeWaitAudio(name)}}catch(e){$('#aeMsg').textContent=e.message;return}
 const info=await api('/api/anchors?name='+enc(name));if(!AE.open||AE.name!==name)return;
 AE.anchors=info.anchors;AE.suggest=info.suggest.items||[];AE.info=info;AE.vraw=info.vocal||{items:[]};AE.draw=info.drum||{items:[]};aeMergeProps();AE.beats=info.beats||[];AE.showBeats=AE.beats.length>0;AE.vhits=null;AE.shits=null;AE.envD={};AE.showLow=false;AE.files=info.audio.concat(info.extra_audio||[]);AE.lyr=info.lyrics||null;AE.plan=info.plan||null;aeSrcLine();
 if(!AE.simple&&info.vocal_part&&!(AE.lyr&&AE.lyr.lines&&aeLyrFresh()))api('/api/action',{name,action:'anchor-lyrics-warm'}).catch(()=>{});
 $('#aeMsg').textContent='Loading the waveforms…';
 try{await Promise.all(['song','video'].map(aeLoad))}catch(e){$('#aeMsg').textContent='Could not load the audio: '+e.message;return}
 AE.dur=Math.max(AE.buf.song.duration,1);const sm=AE.suggest.find(i=>i.measured_ms!=null);AE.d=AE.anchors.length?AE.anchors[0].delay_ms:sm?sm.measured_ms:(info.source_is_current&&info.delay_ms!=null?info.delay_ms:0);
 AE.ph=AE.anchors.length?AE.anchors[0].t:(AE.suggest[0]?AE.suggest[0].t:0);aeBuild();aeFit();if(AE.simple){AE.fitted=false;AE.pps=aeW()/12;aeCenter(AE.ph);aeDraw()}aePvStart();if(!AE.simple)aeAutoStart()}
// 3.4.0: the editor opens with play, drag and set anchor only; More tools brings the rest and starts its preparation
function aeLook(){const o=$('#aeOv');if(!o)return;o.classList.toggle('aeS',!!AE.simple);const b=$('#aeMore');if(b){b.textContent=AE.simple?'More tools':'Fewer tools';b.title=AE.simple?'Proposed anchors, suggested spots, lyrics, beats, vocals only, volume and a preview of the repair':'Only play, drag and set anchor'}}
function aeSetSimple(on){AE.simple=on;localStorage.setItem('rs-ae-more',on?'0':'1');aeLook();if(!AE.buf.song||!AE.buf.video||!$('#aeC'))return;
 if(on){AE.pvWant=AE.pv;if(AE.pv==='window')aePopClose(true);AE.pv='off';AE.hearAfter=false;AE.track='song';AE.vtrack='video';AE.drRow=false;AE.solo.song=AE.solo.video=AE.mute.song=AE.mute.video=false;aeGains();aeButtons();if(AE.playing)aePlay()}
 else{AE.pv=AE.pvWant||'off';aePvStart();if(!AE.autoBusy&&!AE.autoRan)aeAutoStart()}aeLists();aeDraw()}
async function aeWaitAudio(name){for(let k=0;k<600;k++){await new Promise(r=>setTimeout(r,1500));if(!AE.open)return;
 const r=await api('/api/anchors?name='+enc(name));if(r.audio.includes('song')&&r.audio.includes('video'))return;
 const j=S.jobs.find(x=>x.song===name&&/anchor editor/.test(x.label));if(j&&j.status==='failed')throw new Error('preparing the audio failed: see the job log')}}
async function aeLoad(k){if(AE.buf[k])return;const r=await fetch(`/api/preview-file?name=${enc(AE.name)}&file=anchor_${k}.flac&t=${Date.now()}`);if(!r.ok)throw new Error(k+': HTTP '+r.status);
 const ab=await r.arrayBuffer();const oc=new OfflineAudioContext(1,44100,44100);const b=await oc.decodeAudioData(ab);
 const x=b.getChannelData(0);let m=0;for(let i=0;i<x.length;i++){const v=Math.abs(x[i]);if(v>m)m=v}if(m>0){const g=0.9/m;for(let i=0;i<x.length;i++)x[i]*=g}
 AE.buf[k]=b;AE.pk[k]=aePeaks(x)}
function aePeaks(x){const lv=[];let bin=16,n=Math.ceil(x.length/bin),mn=new Float32Array(n),mx=new Float32Array(n);
 for(let i=0;i<n;i++){let a=1,b=-1;const e=Math.min(x.length,(i+1)*bin);for(let j=i*bin;j<e;j++){const v=x[j];if(v<a)a=v;if(v>b)b=v}mn[i]=a;mx[i]=b}lv.push({bin,mn,mx});
 while(n>64){const p=lv[lv.length-1];n=Math.ceil(p.mn.length/2);const a=new Float32Array(n),b=new Float32Array(n);
  for(let i=0;i<n;i++){const j=2*i,k=Math.min(j+1,p.mn.length-1);a[i]=Math.min(p.mn[j],p.mn[k]);b[i]=Math.max(p.mx[j],p.mx[k])}bin*=2;lv.push({bin,mn:a,mx:b})}return lv}
function aeBuild(){const B=$('#aeBody');const b=(k,l,t)=>`<button class="btn sm" id="aeB_${k}" onclick="${t}">${l}</button>`;
 B.innerHTML=`<div class="row-btns" style="align-items:center;flex-wrap:wrap">
  <button class="btn primary sm" id="aePlay" onclick="aeToggle()" title="Space">▶ Play</button>
  <span class="aem aerow"><span class="kv">Song track</span>${aeMixHtml('s')}${b('ms','Mute',"aeMS('mute','song')")}${b('ss','Solo',"aeMS('solo','song')")}${aeVolHtml('song')}
  <span class="kv">Video track</span>${aeMixHtml('v')}${b('mv','Mute',"aeMS('mute','video')")}${b('sv','Solo',"aeMS('solo','video')")}${aeVolHtml('video')}
  <label class="kv"><input type="checkbox" id="aePan" ${AE.pan?'checked':''} onchange="AE.pan=this.checked;aeGains()"> song left / video right</label>
  <label class="kv" title="the chart's lyrics along the song track and the same words found in the video's vocals (display only)"><input type="checkbox" id="aeLyr" ${AE.showLyr?'checked':''} onchange="aeLyrics(this.checked)"> lyrics</label><button class="btn sm" id="aeB_redo" style="display:none" onclick="aeLyrRedo()" title="place every line again from scratch (with your anchors and the current proposals)">Redo lyrics</button><button class="btn sm" id="aeB_ear" style="display:none" onclick="aeLyrEar()" title="Whisper writes down what it hears in the whole video with no script; lines whose words match the chart are placed there, whatever the anchors say">Find lyrics by ear</button><span class="kv" id="aeLyrInfo"></span>
  <label class="kv" title="the chart's bars and beats on the song track, and where the same beats land in the video by your anchors (video track); ticks under each track are the drum hits heard in it"><input type="checkbox" id="aeBeats" ${AE.showBeats?'checked':''} onchange="AE.showBeats=this.checked;if(this.checked)aeDrumsReady(true);aeDraw()"> beats</label>
  <label class="kv"><input type="checkbox" id="aeLoop" ${AE.loop?'checked':''} onchange="AE.loop=this.checked;if(AE.playing)aePlay()"> loop</label> <label class="kv" title="the editor's animations (separation sweep, proposals locking in, anchor pulse, lyrics gliding into place); off: everything shows in its final state at once"><input type="checkbox" id="aeAnim" ${AN.on?'checked':''} onchange="anSet(this.checked)"> animations</label>
  <select id="aeLoopLen" onchange="AE.loopLen=+this.value;if(AE.playing&&AE.loop)aePlay()">${[2,4,8].map(v=>`<option value="${v}" ${v===AE.loopLen?'selected':''}>${v} s</option>`).join('')}</select></span>
  <span class="aes kv">Play, drag the orange track until both match, then set an anchor. Do this at a few places through the song.</span>
  <span style="flex:1"></span><span class="kv">Zoom</span>${b('zf','Fit','aeFit()')}${b('zo','−','aeZoom(0.5)')}${b('zi','+','aeZoom(2)')}<span class="aem aerow">${b('zp','Playhead ±2 s','aeZoomPh()')}</span></div>
 <div class="row-btns" style="align-items:center;flex-wrap:wrap">
  <span class="kv">Move the video track</span>${[100,10,1].map(v=>`<span class="${v===10?'':'aem'}">${b('l'+v,'◀ '+v+' ms',`aeShift(${v})`)}</span>`).join('')}
  <input id="aeD" class="mono aem" style="width:110px" onchange="aeSetD(this.value)" title="delay in ms (song.ini video_start_time)">
  ${[1,10,100].map(v=>`<span class="${v===10?'':'aem'}">${b('r'+v,v+' ms ▶',`aeShift(${-v})`)}</span>`).join('')}<span class="kv aem" id="aeDinfo"></span>
  <span style="flex:1"></span><span class="kv">Playhead</span><span class="mono" id="aePh"></span><span class="kv aem" id="aeBeatInfo" style="min-width:150px"></span><button class="btn sm aem" id="aeB_snap" style="display:none" onclick="aeSnapDrums()" title="move the video track by what the drums say (it does not set an anchor)">Line up on drums</button>
  <button class="btn primary sm" onclick="aeSetAnchor()" title="A">Set anchor at playhead (A)</button><button class="btn sm" onclick="aeDelSel()" title="Delete">Delete selected</button></div>
 <div class="row-btns aem" id="aePvBar" style="align-items:center;flex-wrap:wrap"></div>
 <div id="aeWrap" style="flex:none;position:relative;border:1px solid var(--line);border-radius:8px;overflow:hidden;background:var(--panel)"><canvas id="aeC" style="display:block;width:100%;cursor:default"></canvas></div>
 <input id="aeScroll" type="range" min="0" max="1000" value="0" style="width:100%" oninput="aeScrollTo(+this.value)">
 <details class="kv aem"><summary style="cursor:pointer">How to use the editor (keys)</summary>Drag the <b>video track</b> left/right to line it up (or ◀ ▶, arrow keys: 1 ms, Shift 10 ms, Ctrl 100 ms). Click to place the playhead (it keeps playing from there); drag the song track or scroll to move along; Ctrl+wheel zooms. <b>Space</b> plays/stops both tracks; <b>A</b> sets an anchor at the playhead. Click an anchor flag to go back to it (Shift+click adds to the selection; Shift+drag on the ruler selects a range); Delete removes the selected anchors. <b>Vocals</b> on either track plays and draws just the singing (the video's vocals are separated on the graphics card the first time). Tick <b>lyrics</b> to see the chart's words along the song track and the same words found in the video's vocals (dim = unsure); each line is a band, solid when Whisper is sure, dashed when not, red ⚑ when it disagrees with your anchors; a dotted line joins a line's two bands while they are apart. Setting, moving or deleting an anchor searches the nearby lines again. <b>Find lyrics by ear</b> places lines where Whisper hears them in the whole video, independent of your anchors. They are only a guide, never used as anchors. Faint blue lines are the tool's suggested spots; purple ◆ are anchors proposed from the vocals. Going through proposals: <b>N</b> / <b>]</b> next, <b>P</b> / <b>[</b> previous (the playhead jumps there and keeps playing), <b>K</b> keeps it, <b>D</b> drops it (both move on to the next), <b>R</b> replays from the highlighted proposal (with none highlighted: from where playback last started). <b>After repair</b> (purple) is the video as Repair with anchors would rebuild it from your anchors, with the song faintly behind it: it updates a second or so after you set, keep or delete an anchor, and marks its cuts, dissolves, pads and speed changes. <b>Hear it</b> plays it with the song in place of the video track; <b>Watch it come together</b> replays (silently) each piece sliding from where it is now onto the song; drag the slider to scrub. <b>Pop out</b> moves it into its own window (song and repair drawn on top of each other, plus the whole song); <b>V</b> hides or shows it (nothing is worked out while it is hidden). The small sliders next to Mute/Solo set each track's volume (Hear it follows the video track's; the % shows while you hold one; double-click puts it back to 100 %). A couple of seconds after you set, move, keep or delete an anchor the vocal and drum proposals are made again with it: vocal lines between two of your anchors are only looked for near where those anchors put them. When the editor opens it separates the vocals, proposes anchors from them and finds the lyrics by itself, one after another (the line at the top shows how far it is); songs without a vocal part in the chart separate only the drums. <b>vocals</b> / <b>drums</b> next to each track play and draw just that part (both ticked: the two together; neither: the full mix). <b>beats</b> draws the chart's bars (numbered) and beats on the song track, and on the video track where the same beats land by your anchors, so you can see a bar drifting before you hear it; zoomed in, yellow ticks under each track are the drum hits heard in it. Next to the playhead: its bar and beat, and how early or late the video's drums are there at the current delay (<b>Line up on drums</b> moves the video track by that much). <b>Propose anchors from drums</b> (yellow ◆) fills the gaps between your anchors and the confident vocal proposals: the drums can't tell one bar from the next on their own, so they only place a spot whose delay the anchors around it already give to within about 150 ms.</details>
 <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;border-bottom:1px solid var(--line);padding:4px 0 6px;position:sticky;bottom:0;z-index:2;background:var(--bg)">
  <button class="btn sm aem" id="aeTab_anc" onclick="aeTab('anc');aeToLists()">My anchors</button><button class="btn sm aem" id="aeTab_voc" onclick="aeTab('voc');aeToLists()">Proposed <span style="color:#b48cff">◆</span><span style="color:#e8c547">◆</span></button><button class="btn sm aem" id="aeTab_sug" onclick="aeTab('sug');aeToLists()">Suggested spots</button>
  <span style="flex:1"></span>${abtn('anchor-repair','Repair with anchors','primary sm',AE.name,`aeRepair(AE.name)`)}</div>
 <div id="aeTabs" style="flex:1 0 300px;min-height:300px;height:0;overflow:auto">
  <div data-tab="anc"><div id="aeWarn"></div><div id="aeLast" class="kv" style="margin-bottom:6px"></div><div id="aeList"></div></div>
  <div data-tab="sug"><div class="row-btns">${abtn('anchor-suggest',AE.info.suggest.at?'Refresh suggestions':'Find spots that need an anchor','sm',AE.name,`aeFind()`)}<span class="kv" id="aeSugInfo"></span></div><div id="aeSug"></div></div>
  <div data-tab="voc"><div class="row-btns" style="align-items:center;flex-wrap:wrap">${abtn('anchor-vocals',AE.vraw.at?'Propose from vocals again':'Propose anchors from vocals','sm',AE.name,`aeVocals()`)}${abtn('anchor-drums',AE.draw.at?'Propose from drums again':'Propose anchors from drums','sm',AE.name,`aeDrums()`)}
   <label class="kv"><input type="checkbox" id="aeVBest"> best quality (slower)</label>
   <label class="kv"><input type="checkbox" id="aeVLow" onchange="AE.showLow=this.checked;aeLists();aeDraw()"> show low-confidence</label>
   <button class="btn sm" id="aeVKeepAll" onclick="aeKeepAllVoc()">Keep all confident</button><span class="kv" id="aeVInfo"></span></div>
   <div class="kv"><span style="color:#b48cff">◆</span> from the vocals, <span style="color:#e8c547">◆</span> from the drums (these fill the gaps between your anchors and the confident vocal ones, so run them after those). Nothing is applied until you keep it. <b>N</b>/<b>P</b> go to the next/previous proposal (it keeps playing), <b>K</b> keeps it as a normal anchor, <b>D</b> drops it, <b>R</b> replays from it; to adjust one first, line it up and press A. Proposals near your own anchors are hidden (yours win); ⚑ marks ones that break the pattern or disagree with your anchors.</div>
   <div class="kv" id="aeDInfo2"></div><div id="aeVoc"></div></div></div>`;
 const c=$('#aeC');c.addEventListener('mousedown',aeDown);c.addEventListener('wheel',aeWheel,{passive:false});c.addEventListener('mousemove',aeHover);
 aeLanes();window.addEventListener('resize',aeResize);aeTab(AE.tab||((AE.vocal.items||[]).length?'voc':'anc'));aeLists();aeButtons();aeDraw()}
async function aeTrack(k){if(k==='vocals'&&!AE.buf.vocals){try{if(!AE.files.includes('vocals'))await aeExtra('vocals','vocals');await aeLoad('vocals')}catch(e){return toast(esc(e.message),{bad:true})}}AE.track=k;aeButtons();aeDraw();if(AE.playing)aePlay()}
// 2.13.0: the video track's Full mix / Vocals switch (the vocals separated from the original video, made on demand)
async function aeVTrack(k){if(k==='videovocals'&&!AE.buf.videovocals){try{if(!AE.files.includes('videovocals'))await aeExtra('vocals','videovocals');await aeLoad('videovocals')}catch(e){return toast(esc(e.message),{bad:true})}}AE.vtrack=k;aeButtons();aeDraw();if(AE.playing)aePlay()}
function aeMS(w,k){AE[w][k]=!AE[w][k];aeButtons();aeGains()}
function aeButtons(){const on=(id,v)=>{const e=$('#aeB_'+id);if(e)e.classList.toggle('primary',!!v)};on('full',AE.track==='song');on('voc',AE.track==='vocals');on('vfull',AE.vtrack==='video');on('vvoc',AE.vtrack==='videovocals');
 on('ms',AE.mute.song);on('ss',AE.solo.song);on('mv',AE.mute.video);on('sv',AE.solo.video);const p=$('#aePlay');if(p)p.textContent=AE.playing?'❚❚ Pause':'▶ Play'}
// ---- view
function aeW(){return $('#aeC').clientWidth}
function aeFit(){AE.fitted=true;AE.pps=Math.max(aeW()/(AE.dur*1.02),0.5);AE.t0=0;aeDraw()}
function aeResize(){aeLanes();if(AE.fitted)aeFit();else aeDraw()}
function aeZoom(f,atX){AE.fitted=false;const w=aeW();const x=atX??(AE.ph>=AE.t0&&AE.ph<=AE.t0+w/AE.pps?(AE.ph-AE.t0)*AE.pps:w/2);const t=AE.t0+x/AE.pps;
 AE.pps=Math.min(Math.max(AE.pps*f,w/(AE.dur*1.02)),200000);AE.t0=t-x/AE.pps;aeClamp();aeDraw()}
function aeZoomPh(){AE.fitted=false;AE.pps=aeW()/4;AE.t0=AE.ph-2;aeClamp();aeDraw()}
function aeClamp(){const span=aeW()/AE.pps;AE.t0=Math.min(Math.max(AE.t0,-0.01*AE.dur),AE.dur*1.01-span)}
function aeScrollTo(v){const span=aeW()/AE.pps;AE.t0=(AE.dur*1.01-span)*v/1000;aeDraw()}
function aeCenter(t){const span=aeW()/AE.pps;if(t<AE.t0||t>AE.t0+span){AE.t0=t-span/2;aeClamp()}}
// ---- drawing
// 2.16.2: lanes top to bottom: After repair (only when shown as a track), Song, Video
function aeLay(){const pv=AE.pv==='track';const yS=AE_RULER+(pv?AE_TP+AE_GAP:0);return {pv,yA:AE_RULER,yS,yV:yS+aeLH()+AE_GAPV}}
function aeDraw(){const c=$('#aeC');if(!c||!AE.buf.song)return;anDrumsLoaded();const dpr=window.devicePixelRatio||1;const W=c.clientWidth,H=AE_RULER+2*aeLH()+AE_GAPV+(AE.pv==='track'?AE_GAP+AE_TP:0);
 if(c.width!==Math.round(W*dpr)||c.height!==Math.round(H*dpr)){c.width=Math.round(W*dpr);c.height=Math.round(H*dpr);c.style.height=H+'px'}
 const g=c.getContext('2d');g.setTransform(dpr,0,0,dpr,0,0);const cs=getComputedStyle(document.body);const col=v=>cs.getPropertyValue(v).trim();
 g.fillStyle=col('--panel');g.fillRect(0,0,W,H);const spp=1/AE.pps;const LY=aeLay(),yS=LY.yS,yV=LY.yV;
 g.fillStyle=col('--panel2');g.fillRect(0,yS,W,AE_TH);g.fillRect(0,yV,W,AE_TH);if(LY.pv)aeDrawAfter(g,W,LY.yA,AE_TP,col,false);
 // ruler
 const steps=[.001,.002,.005,.01,.02,.05,.1,.2,.5,1,2,5,10,15,30,60];const st=steps.find(s=>s*AE.pps>=90)||60;
 g.fillStyle=col('--muted');g.strokeStyle=col('--line');g.font='11px '+(col('--fm')||'monospace');g.beginPath();
 for(let t=Math.ceil(AE.t0/st)*st;t<AE.t0+W*spp;t+=st){const x=Math.round((t-AE.t0)*AE.pps)+.5;g.moveTo(x,AE_RULER-8);g.lineTo(x,AE_RULER);
  const lab=st>=1?`${Math.floor(t/60)}:${String(Math.round(t%60)).padStart(2,'0')}`:aeMs(t).replace(/0+$/,'').replace(/\.$/,'');g.fillText(lab,x+3,12)}g.stroke();
 // selection range
 if(AE.range){const a=Math.min(...AE.range),b=Math.max(...AE.range);g.fillStyle='rgba(242,163,58,.12)';g.fillRect((a-AE.t0)*AE.pps,0,(b-a)*AE.pps,H)}
 // waves
 const sb=AE.buf[AE.track]||AE.buf.song;aeWave(g,sb,AE.pk[AE.track]||AE.pk.song,AE.t0,spp,yS,AE_TH,W,col('--teal')||'#4fc4b5');
 aeWave(g,AE.buf[AE.vtrack]||AE.buf.video,AE.pk[AE.vtrack]||AE.pk.video,AE.t0+AE.d/1000,spp,yV,AE_TH,W,col('--accent')||'#f2a33a');anSepDraw(g,W,yS,yV,spp);anDrumRows(g,W,yS,yV,spp);
 g.fillStyle=col('--muted');g.font='12px '+col('--fb');g.fillText('Song: '+AE_MIXN[AE.track],8,yS+16);
 g.fillText(`Video audio${AE.vtrack!=='video'?' ('+AE_MIXN[AE.vtrack]+')':''} · delay ${AE.d.toFixed(1)} ms`,8,yV+16);if(!AE.simple){aeDrawBeats(g,W,yS,yV,LY.pv?LY.yA:null);aeDrawLyrics(g,W,yS,yV,col)}
 // suggestions
 g.setLineDash([4,4]);g.strokeStyle='rgba(110,160,255,.55)';g.fillStyle='rgba(140,180,255,.85)';g.font='11px '+col('--fb');
 let lastLab=-1e9;for(const s of AE.simple?[]:AE.suggest){const x=(s.t-AE.t0)*AE.pps;if(x<-2||x>W+2)continue;g.beginPath();g.moveTo(x+.5,AE_RULER);g.lineTo(x+.5,H);g.stroke();
  const short=s.why.replace(/ \(.*?\)/g,'').split(';')[0];const tw=g.measureText(short).width;if(x>lastLab+8){g.fillText(short,x+4,yS+AE_TH-6);lastLab=x+4+tw}}g.setLineDash([]);
 // 2.17.0: anchor spots to look at (too slow / zigzag): a band under the ruler, faint over the tracks
 for(const w of (AE.warn||[])){const x0=(w.t0-AE.t0)*AE.pps,x1=(w.t1-AE.t0)*AE.pps;if(x1<-2||x0>W+2)continue;const zz=w.kind==='zigzag';
  g.fillStyle=zz?'rgba(255,159,67,.10)':'rgba(255,90,90,.10)';g.fillRect(x0,AE_RULER,x1-x0,H-AE_RULER);g.fillStyle=zz?'rgba(255,159,67,.6)':'rgba(255,90,90,.6)';g.fillRect(x0,AE_RULER-4,x1-x0,4);
  g.font='11px '+col('--fb');g.fillStyle=zz?'#ff9f43':'#ff6b6b';const lab='⚠ '+w.kind;if(x1-x0>g.measureText(lab).width+6)g.fillText(lab,Math.max(x0,0)+3,AE_RULER+12)}
 // 2.12.0 / 2.22.0: proposals and anchors, each one line: straight down the song, curving in the gap to its place on the video
 if(!AE.simple)anDrawProps(g,W,H,LY);anDrawAnchors(g,W,H,LY,col);
 // playhead
 const px=Math.round((AE.ph-AE.t0)*AE.pps)+.5;g.strokeStyle='#ff5a5a';g.beginPath();g.moveTo(px,0);g.lineTo(px,H);g.stroke();
 const i=$('#aeD');if(i&&document.activeElement!==i)i.value=AE.d.toFixed(1);const p=$('#aePh');if(p)p.textContent=aeMs(AE.ph);aeBeatInfo();
 const di=$('#aeDinfo');if(di){const ini=AE.info.source_is_current?AE.info.delay_ms:null;di.textContent=!AE.info.source_is_current?'':ini!=null?`song.ini ${ini.toFixed(0)} ms (${AE.d-ini>=0?'+':''}${(AE.d-ini).toFixed(1)})`:'song.ini not set'}
 const sc=$('#aeScroll');if(sc){const span=W/AE.pps;const m=AE.dur*1.01-span;sc.value=m>0?Math.round(AE.t0/m*1000):0;sc.disabled=m<=0}if(AE.pv==='window')aePopDraw();anAfterDraw()}
function aeWave(g,b,lv,ts,spp,y,h,W,color){if(!b)return;const x=b.getChannelData(0),sr=b.sampleRate,mid=y+h/2,amp=h/2-4;
 g.strokeStyle='rgba(255,255,255,.08)';g.beginPath();g.moveTo(0,mid+.5);g.lineTo(W,mid+.5);g.stroke();g.strokeStyle=color;g.fillStyle=color;
 const sp=spp*sr;
 if(sp<lv[0].bin){g.beginPath();let first=true;const i0=Math.max(0,Math.floor(ts*sr)),i1=Math.min(x.length-1,Math.ceil((ts+W*spp)*sr));
  for(let i=i0;i<=i1;i++){const px=(i/sr-ts)/spp,py=mid-x[i]*amp;if(first){g.moveTo(px,py);first=false}else g.lineTo(px,py)}g.stroke();
  if(sp<0.12){for(let i=i0;i<=i1;i++)g.fillRect((i/sr-ts)/spp-1.5,mid-x[i]*amp-1.5,3,3)}return}
 let L=lv[0];for(const l of lv){if(l.bin<=sp)L=l;else break}
 for(let px=0;px<W;px++){const a=(ts+px*spp)*sr/L.bin,bE=(ts+(px+1)*spp)*sr/L.bin;let i0=Math.floor(a),i1=Math.max(i0+1,Math.floor(bE));
  if(i1<=0||i0>=L.mn.length)continue;i0=Math.max(i0,0);i1=Math.min(i1,L.mn.length);let lo=1,hi=-1;for(let i=i0;i<i1;i++){if(L.mn[i]<lo)lo=L.mn[i];if(L.mx[i]>hi)hi=L.mx[i]}
  if(hi<lo)continue;g.fillRect(px,mid-hi*amp,1,Math.max(1,(hi-lo)*amp))}}
// ---- mouse
function aeXY(e){const r=$('#aeC').getBoundingClientRect();return [e.clientX-r.left,e.clientY-r.top]}
function aeHover(e){if(AE.drag)return;const [x,y]=aeXY(e);const c=$('#aeC');const yV=aeLay().yV;
 c.style.cursor=y>=yV&&y<yV+aeLH()?'ew-resize':y<AE_RULER?(aeFlagAt(x)||aeVocAt(x,y)?'pointer':'text'):'grab'}
function aeFlagAt(x){return AE.anchors.find(a=>Math.abs((a.t-AE.t0)*AE.pps-x)<7)}
function aeDown(e){e.preventDefault();const [x,y]=aeXY(e);const t=AE.t0+x/AE.pps;const yV=aeLay().yV;
 const D={x,y,t0:AE.t0,d:AE.d,moved:false,zone:y<AE_RULER?'ruler':y>=yV&&y<yV+aeLH()?'video':'song',shift:e.shiftKey};AE.drag=D;
 if(D.zone==='ruler'&&!D.shift){const f=aeFlagAt(x);if(f){aeJumpAnchor(f,e.shiftKey);AE.drag=null;return}const v=aeVocAt(x,y);if(v){aeGoVoc(v.i);AE.drag=null;return}}
 const mv=ev=>{const [x2]=aeXY(ev);const dx=x2-D.x;if(Math.abs(dx)>2)D.moved=true;if(!D.moved)return;
  if(D.zone==='video'){AE.d=D.d-dx/AE.pps*1000;if(Math.abs(dx/AE.pps)<0.05)AE.d=Math.round(AE.d*10)/10;aeDraw()}
  else if(D.zone==='song'){AE.fitted=false;AE.t0=D.t0-dx/AE.pps;aeClamp();aeDraw()}
  else if(D.zone==='ruler'&&D.shift){AE.range=[t,AE.t0+x2/AE.pps];aeDraw()}
  else if(D.zone==='ruler'){D.scrub=true;AE.scrub=true;AE.ph=Math.max(0,Math.min(AE.t0+x2/AE.pps,AE.dur));aeDraw()}};
 const up=ev=>{window.removeEventListener('mousemove',mv);window.removeEventListener('mouseup',up);AE.drag=null;
  if(!D.moved){AE.range=null;if(!D.shift)AE.sel.clear();AE.ph=Math.max(0,Math.min(t,AE.dur));aeDraw();aeLists();if(AE.playing)aePlay(AE.ph);return}
  if(D.zone==='ruler'&&D.scrub){AE.scrub=false;if(AE.playing)aePlay(AE.ph);return}
  if(D.zone==='video'&&AE.playing)aePlay();
  if(D.zone==='ruler'&&AE.range){const a=Math.min(...AE.range),b=Math.max(...AE.range);AE.anchors.filter(x=>x.t>=a&&x.t<=b).forEach(x=>AE.sel.add(x.t));aeLists();aeDraw()}};
 window.addEventListener('mousemove',mv);window.addEventListener('mouseup',up)}
function aeWheel(e){e.preventDefault();const [x]=aeXY(e);if(e.ctrlKey||e.metaKey){aeZoom(e.deltaY<0?1.25:0.8,x);return}
 AE.fitted=false;AE.t0+=(e.deltaX||e.deltaY)/AE.pps;aeClamp();aeDraw()}
// ---- delay, anchors
function aeShift(ms){AE.d+=ms;AE.d=Math.round(AE.d*10)/10;aeDraw();if(AE.playing)aePlay()}
function aeSetD(v){const x=parseFloat(v);if(isNaN(x))return toast('Not a number',{bad:true});AE.d=x;aeDraw();if(AE.playing)aePlay()}
function aeJumpAnchor(a,add){if(!add)AE.sel.clear();AE.sel.add(a.t);AE.ph=a.t;AE.d=a.delay_ms;aeCenter(a.t);aeDraw();aeLists();if(AE.playing)aePlay(AE.ph)}
async function aeSave(){try{const r=await api('/api/anchors',{name:AE.name,anchors:AE.anchors});AE.anchors=r.anchors;if(S.anc[AE.name]){S.anc[AE.name].anchors=r.anchors;S.anc[AE.name].stale=false}}catch(e){toast(esc(e.message),{bad:true})}aeLists();aeDraw();aeLyrAnchorsChanged();aePvChanged();aeReprop()}
function aeSetAnchor(){const t=Math.round(AE.ph*1000)/1000;AE.anchors=AE.anchors.filter(a=>Math.abs(a.t-t)>=0.5);AE.anchors.push({t,delay_ms:Math.round(AE.d*10)/10});
 AE.anchors.sort((a,b)=>a.t-b.t);AE.sel=new Set([t]);anPlace(t);aeSave();toast(`Anchor set: ${aeMs(t)} at ${AE.d.toFixed(1)} ms`)}
function aeDelSel(){if(!AE.sel.size)return toast('Select an anchor first (click its flag)',{bad:true});const n=AE.sel.size;AE.anchors=AE.anchors.filter(a=>!AE.sel.has(a.t));AE.sel.clear();AE.range=null;aeSave();toast(`${pl(n,'anchor')} deleted`)}
function aeDelOne(t){AE.anchors=AE.anchors.filter(a=>a.t!==t);AE.sel.delete(t);aeSave()}
function aeGoSug(i){const s=AE.suggest[i];AE.ph=s.t;if(s.measured_ms!=null)AE.d=s.measured_ms;AE.sel.clear();if(AE.pps*AE.dur<aeW()*3){AE.pps=aeW()/10}AE.fitted=false;AE.t0=s.t-aeW()/AE.pps/2;aeClamp();aeDraw();aeLists();if(AE.playing)aePlay(AE.ph)}
async function aeDismiss(i){await api('/api/anchor-dismiss',{name:AE.name,t:AE.suggest[i].t});AE.suggest.splice(i,1);aeLists();aeDraw()}
function aeLists(){const L=$('#aeList');if(!L)return;const ini=AE.info.delay_ms;const AW=aeWarnList(AE.anchors);AE.warn=AW;const wb=$('#aeWarn');if(wb)wb.innerHTML=aeWarnHtml(AW,true);const wOf=t=>AW.filter(w=>w.t0===t||w.t1===t||w.mid===t);setTimeout(aeSugInfo,0);aeVocList();
 L.innerHTML=AE.anchors.length?`<table><thead><tr><th>Time</th><th>Delay</th><th>vs song.ini</th><th></th></tr></thead><tbody>${AE.anchors.map(a=>`<tr style="${AE.sel.has(a.t)?'background:var(--panel2)':''}"><td class="mono">${aeMs(a.t)}</td><td class="mono">${a.delay_ms.toFixed(1)} ms${wOf(a.t).length?` <span title="${esc(wOf(a.t).map(w=>w.msg).join('; '))}" style="color:var(--warn)">⚠ ${wOf(a.t).map(w=>w.kind).filter((k,i,x)=>x.indexOf(k)===i).join(', ')}</span>`:''}</td><td class="mono">${ini!=null?((a.delay_ms-ini>=0?'+':'')+(a.delay_ms-ini).toFixed(0)+' ms'):''}</td><td style="white-space:nowrap"><button class="btn ghost sm" onclick="aeJumpAnchor(AE.anchors.find(x=>x.t===${a.t}))">Go</button><button class="btn ghost sm" onclick="aeDelOne(${a.t})">Delete</button></td></tr>`).join('')}</tbody></table>`:'<div class="kv">No anchors yet. <b>1.</b> Press Play and find a spot you can hear clearly, such as the first sung word. <b>2.</b> Drag the orange video track until it matches the song there. <b>3.</b> Click that spot and press A. Do this at a few places through the song, then press Repair with anchors.</div>';
 const G=$('#aeSug');G.innerHTML=AE.suggest.length?`<table><tbody>${AE.suggest.map((s,i)=>{const done=AE.anchors.some(a=>Math.abs(a.t-s.t)<8);return `<tr><td class="mono">${aeMs(s.t).slice(0,-2)}</td><td style="font-size:12.5px">${esc(s.why)}${s.measured_ms!=null?` <span class="kv">(measured ${s.measured_ms.toFixed(0)} ms)</span>`:''}</td><td>${done?'<span class="badge b-good">anchored</span>':'<span class="badge b-warn">open</span>'}</td><td style="white-space:nowrap"><button class="btn ghost sm" onclick="aeGoSug(${i})">Go there</button>${done?'':`<button class="btn ghost sm" onclick="aeDismiss(${i})">Dismiss</button>`}</td></tr>`}).join('')}</tbody></table>`:`<div class="kv">${AE.info.suggest.at?'Nothing left to check.':'Not searched yet.'}</div>`;
 const lr=(S.anc[AE.name]||AE.info).last_repair;const vv=x=>x?esc(x.text||'?'):'?';
 $('#aeLast').innerHTML=lr?`Last anchor repair ${ago(lr.at)}: ${lr.changed?`${vv(lr.before)} → <b>${vv(lr.after)}</b>`:'nothing changed'}${lr.warning?`<div style="color:var(--warn)">⚠ ${esc(lr.warning)}</div>`:''}`:'';liveButtons()}
// ---- playback (only on Play)
function aeGains(){if(!AE.g)return;const any=AE.solo.song||AE.solo.video;const on=k=>AE.solo[k]||(!any&&!AE.mute[k]);
 AE.g.song.gain.value=on('song')?AE.vol.song:0;AE.g.video.gain.value=on('video')?AE.vol.video:0;AE.p.song.pan.value=AE.pan?-1:0;AE.p.video.pan.value=AE.pan?1:0;AE.master.gain.value=AE.silent?0:0.9}
function aeCtx(){if(AE.ctx)return;const C=new AudioContext();AE.ctx=C;AE.master=C.createGain();AE.master.connect(C.destination);AE.g={};AE.p={};
 for(const k of ['song','video']){AE.g[k]=C.createGain();AE.p[k]=C.createStereoPanner();AE.g[k].connect(AE.p[k]).connect(AE.master)}aeGains()}
function aeStopSrc(){for(const s of AE.src||[]){try{s.stop()}catch(e){}}AE.src=[]}
function aePos(){if(!AE.playing)return AE.ph;let p=AE.from+(AE.ctx.currentTime-AE.when);if(AE.loop&&p>AE.from+AE.loopLen)p=AE.from+((p-AE.from)%AE.loopLen);return p}
function aePlay(at){aeCtx();if(AE.ctx.state==='suspended')AE.ctx.resume();const from=at!=null?at:(AE.playing?aePos():AE.ph);AE.lastStart=from;aeStopSrc();
 const C=AE.ctx,when=C.currentTime+0.06,sb=AE.buf[AE.track]||AE.buf.song,hear=AE.hearAfter&&AE.pv!=='off'&&AE.buf.after,vb=hear?AE.buf.after:(AE.buf[AE.vtrack]||AE.buf.video),vt=hear?from:from+AE.d/1000;
 const s=C.createBufferSource();s.buffer=sb;s.connect(AE.g.song);const v=C.createBufferSource();v.buffer=vb;v.connect(AE.g.video);
 if(AE.loop){s.loop=true;s.loopStart=from;s.loopEnd=from+AE.loopLen;if(vt>=0){v.loop=true;v.loopStart=vt;v.loopEnd=vt+AE.loopLen}}
 s.start(when,Math.max(0,from));if(vt>=0){if(vt<vb.duration)v.start(when,vt)}else v.start(when-vt,0);
 AE.src=[s,v];AE.from=from;AE.when=when;AE.playing=true;aeGains();aeButtons();cancelAnimationFrame(AE.raf);
 const tick=()=>{if(!AE.playing||!AE.open)return;const p=aePos();if(!AE.loop&&p>=AE.dur){aeStop();return}if(AE.scrub){aeDraw();AE.raf=requestAnimationFrame(tick);return}AE.ph=p;
  const span=aeW()/AE.pps;if(p>AE.t0+span*0.95&&!AE.drag){AE.t0=p-span*0.05;aeClamp()}aeDraw();AE.raf=requestAnimationFrame(tick)};AE.raf=requestAnimationFrame(tick)}
function aeStop(){if(AE.playing){AE.ph=aePos();if(AE.loop)AE.ph=AE.from}aeStopSrc();AE.playing=false;cancelAnimationFrame(AE.raf);aeButtons();aeDraw()}
function aeToggle(){AE.playing?aeStop():aePlay()}
function aeClose(){aeStop();anReset();clearTimeout(AE.lyrT);clearTimeout(AE.pvT);cancelAnimationFrame(AE.pvRaf);aePopClose(true);if(AE.planUsed){AE.planUsed=false;api('/api/action',{name:AE.name,action:'anchor-plan-stop'}).catch(()=>{})}if(AE.lyrUsed){AE.lyrUsed=false;api('/api/action',{name:AE.name,action:'anchor-lyrics-stop'}).catch(()=>{})}if(AE.ctx){AE.ctx.close();AE.ctx=null}AE.open=false;const o=$('#aeOv');if(o)o.remove();window.removeEventListener('resize',aeResize);if(S.sel)loadAnchors()}
document.addEventListener('keydown',e=>{if(!AE.open)return;
 if(e.key===' '||e.code==='Space'){e.preventDefault();e.stopPropagation();if(!e.repeat)aeToggle();return}
 if(e.target.id==='aeD'&&e.key==='Enter'){e.preventDefault();aeSetD(e.target.value);e.target.blur();return}
 if(['INPUT','TEXTAREA','SELECT'].includes(e.target.tagName))return;
 const k=e.key;if(AE.simple&&/^[npkdrv\[\]]$/i.test(k))return;if(false){}else if(k==='ArrowLeft'||k==='ArrowRight'){e.preventDefault();const m=e.ctrlKey?100:e.shiftKey?10:1;aeShift(k==='ArrowLeft'?m:-m)}
 else if(k==='a'||k==='A'){aeSetAnchor()}else if(k==='n'||k==='N'||k===']'){e.preventDefault();aeStepVoc(1)}else if(k==='p'||k==='P'||k==='['){e.preventDefault();aeStepVoc(-1)}else if((k==='k'||k==='K')&&!e.ctrlKey){e.preventDefault();aeKeepCur()}else if((k==='d'||k==='D')&&!e.ctrlKey){e.preventDefault();aeDropCur()}else if((k==='r'||k==='R')&&!e.ctrlKey&&!e.metaKey){e.preventDefault();aeReplay()}else if(k==='Delete'){e.preventDefault();aeDelSel()}else if((k==='v'||k==='V')&&!e.ctrlKey&&!e.metaKey){e.preventDefault();aePvToggle()}else if(k==='Escape'){aeClose()}
 else if(k==='+'||k==='='){aeZoom(2)}else if(k==='-'){aeZoom(0.5)}else if(k==='Home'){AE.ph=0;aeCenter(0);aeDraw()}},true);

// ---- 2.11.0: always the original download; suggestions refresh when found
function aeSrcLine(){const el=$('#aeSrc');const i=AE.info;if(!el||!i)return;const when=i.source_time?new Date(i.source_time*1000).toLocaleDateString():'';
 el.innerHTML=i.source_is_current?` · video: <b>video.mp4</b> (the original download, not repaired yet)`:` · video: <b>the original download</b> (${esc(i.source)}${when?', '+when:''}). Repair with anchors rebuilds from it; the current repaired video is kept for Undo.`}
async function aeFind(){const n=AE.name;const at0=AE.info.suggest.at;try{await start('anchor-suggest',n,()=>api('/api/action',{name:n,action:'anchor-suggest'}))}catch(e){return}
 for(let k=0;k<300&&AE.open&&AE.name===n;k++){await new Promise(r=>setTimeout(r,2000));let r;try{r=await api('/api/anchors?name='+enc(n))}catch(e){continue}
  if(r.suggest.at&&r.suggest.at!==at0){AE.info.suggest=r.suggest;AE.suggest=r.suggest.items||[];aeSugBtn();aeLists();aeDraw();toast(`${AE.suggest.length} suggested spot(s) found`);return}
  const j=S.jobs.find(x=>x.song===n&&/need an anchor/.test(x.label)&&x.status==='failed');if(j){toast('Finding spots failed: see the job log',{bad:true});return}}}

// ---- 2.11.2: an anchor repair the tool built but did not use: why, Preview, Use it anyway
function aeRefusedHtml(lr,n){const built=!!lr.repaired_file;
 return `<div class="kv" style="margin-top:6px;color:var(--warn)">Last anchor repair ${ago(lr.at)}: <b>${built?'built but not used':'not repaired'}</b>: ${esc(lr.refused)}.${built?' Your current video is unchanged.':''}</div>
 ${built?`<div class="row-btns" style="margin-top:4px"><button class="btn sm" onclick="aePreviewRepaired()">Preview the repaired video</button>${abtn('anchor-use','Use it anyway','sm',n,`aeUseAnyway()`)}<span class="kv">the current video is kept as a backup: Undo last change puts it back</span></div>`:''}`}
function aePreviewRepaired(n){n=n||S.sel;window.open('/api/preview-file?name='+enc(n)+'&file=video.repaired.mp4','_blank')}
function aeUseAnyway(name){name=name||S.sel;if(!confirm('Use the anchor repair the tool did not use? Your current video is kept as a backup (Undo last change puts it back).'))return;
 start('anchor-use',name,()=>api('/api/action',{name,action:'anchor-use'}))}


// ---- 2.11.3: Space never reaches the page or a focused button; buttons give the focus back after a click
document.addEventListener('keyup',e=>{if(AE.open&&(e.key===' '||e.code==='Space')){e.preventDefault();e.stopPropagation()}},true);
document.addEventListener('click',e=>{if(!AE.open)return;const b=e.target.closest&&e.target.closest('#aeOv button, #aeOv input[type=checkbox], #aeOv input[type=range]');if(b)setTimeout(()=>b.blur(),0)},true);
function aeSugInfo(){const el=$('#aeSugInfo');if(!el)return;const s=AE.info.suggest||{};
 el.textContent=s.at?` found ${ago(s.at)}`+(s.with_anchors?` with ${s.with_anchors} of your anchors`:' before any anchors')+(s.with_anchors!==AE.anchors.length?' · anchors changed since: Refresh to update':''):''}

function aeSugBtn(){const b=document.querySelector('#aeOv button[data-act="anchor-suggest"]');if(b&&AE.info.suggest.at){b.dataset.label='Refresh suggestions';if(!b.disabled)b.textContent='Refresh suggestions'}}

// ---- 2.12.0: anchors proposed from the vocals (never applied until kept)
function aeVFlags(p){const t=p.t,d=p.delay_ms/1000,f=[...(p.flags||[])];const ag=(t1,d1,t2,d2)=>Math.abs(d2-d1)<=0.3+0.2*Math.abs(t2-t1);
 let lo=null,hi=null;for(const a of AE.anchors){const q=[a.t,a.delay_ms/1000];if(q[0]<=t&&(!lo||q[0]>lo[0]))lo=q;if(q[0]>=t&&(!hi||q[0]<hi[0]))hi=q}
 const ms=v=>`${v>=0?'+':''}${(v*1000).toFixed(0)} ms`;
 if(lo&&hi&&lo!==hi&&hi[0]-lo[0]<=40&&ag(lo[0],lo[1],hi[0],hi[1])){const w=lo[1]+(hi[1]-lo[1])*(t-lo[0])/(hi[0]-lo[0]);if(Math.abs(d-w)>0.25)f.push('disagrees with your anchors around it by '+ms(d-w))}
 else if(lo&&!hi&&t-lo[0]<=10&&Math.abs(d-lo[1])>0.3+0.2*(t-lo[0]))f.push('disagrees with your anchor before it by '+ms(d-lo[1]));
 else if(hi&&!lo&&hi[0]-t<=10&&Math.abs(d-hi[1])>0.3+0.2*(hi[0]-t))f.push('disagrees with your anchor after it by '+ms(d-hi[1]));
 return f}
function aeVAll(){const it=(AE.vocal&&AE.vocal.items)||[];return it.map((p,i)=>{const f=aeVFlags(p);return {p,i,f,conf:!p.blank&&(p.src==='drums'?p.confident!==false:p.score>=0.75)&&!f.length,near:AE.anchors.some(a=>Math.abs(a.t-p.t)<1.0)}})}
function aeVVis(){return aeVAll().filter(x=>!x.near&&(AE.showLow||(!x.p.blank&&(x.conf||x.f.length))))}
function aeVocAt(x,y){if(y==null||y<AE_RULER-14||y>AE_RULER)return null;return aeVVis().find(v=>Math.abs((v.p.t-AE.t0)*AE.pps-x)<6)||null}
function aeGoVoc(i){const p=AE.vocal.items[i];if(!p)return;AE.ph=p.t;AE.d=p.delay_ms;AE.sel.clear();AE.selV=i;if(AE.pps*AE.dur<aeW()*3){AE.pps=aeW()/10}AE.fitted=false;AE.t0=p.t-aeW()/AE.pps/2;aeClamp();aeDraw();aeLists();if(AE.playing)aePlay(AE.ph)}
function aeKeepVoc(i){const p=AE.vocal.items[i];if(!p)return;AE.anchors=AE.anchors.filter(a=>Math.abs(a.t-p.t)>=0.5);AE.anchors.push({t:p.t,delay_ms:p.delay_ms});AE.anchors.sort((a,b)=>a.t-b.t);AE.sel=new Set([p.t]);anPlace(p.t);aeSave();toast(`Anchor kept: ${aeMs(p.t)} at ${p.delay_ms.toFixed(1)} ms`)}
function aeKeepAllVoc(){const L=aeVAll().filter(x=>x.conf&&!x.near);if(!L.length)return toast('No confident proposals left to keep',{bad:true});
 if(!confirm(`Keep ${pl(L.length,'confident anchor')}? They become normal anchors: you can still move or delete them.`))return;
 for(const x of L){AE.anchors=AE.anchors.filter(a=>Math.abs(a.t-x.p.t)>=0.5);AE.anchors.push({t:x.p.t,delay_ms:x.p.delay_ms})}AE.anchors.sort((a,b)=>a.t-b.t);aeSave();toast(`${pl(L.length,'anchor')} kept`)}
async function aeDropVoc(i){const p=AE.vocal.items[i];if(!p)return;try{await api('/api/vocal-dismiss',{name:AE.name,t:p.t,src:p.src||'vocals'})}catch(e){return toast(esc(e.message),{bad:true})}
 const R=p.src==='drums'?AE.draw:AE.vraw;R.items=(R.items||[]).filter(x=>x.t!==p.t);if(R.blank)R.blank=R.blank.filter(x=>x.t!==p.t);aeMergeProps();aeLists();aeDraw()}
function aeVocList(){setTimeout(aeTabCounts,0);const G=$('#aeVoc');if(!G)return;const all=aeVAll(),vis=aeVVis();const v=AE.vraw||{};
 const nNear=all.filter(x=>x.near).length,nLow=all.filter(x=>!x.near&&!x.conf&&!x.f.length&&!x.p.blank).length,nConf=all.filter(x=>x.conf&&!x.near).length,nBlank=v.blank_lines||0;
 const I=$('#aeVInfo');if(I)I.textContent=v.at?` found ${ago(v.at)} · ${v.model==='roformer'?'best quality':'htdemucs'} on ${v.device==='cuda'?'the graphics card':'the processor'} · ${v.lines||0} vocal lines`+(nNear?` · ${nNear} near your anchors hidden`:'')+(nLow&&!AE.showLow?` · ${nLow} low-confidence hidden`:'')+(nBlank?` · ${nBlank} line${nBlank===1?'':'s'} left blank: nothing fit well`:''):'';
 const K=$('#aeVKeepAll');if(K){K.textContent=`Keep all confident (${nConf})`;K.disabled=!nConf}
 G.innerHTML=vis.length?`<table><thead><tr><th>Time</th><th>From</th><th>Delay</th><th>Score</th><th></th><th></th></tr></thead><tbody>${vis.map(x=>`<tr id="aeV_${x.i}" style="${AE.selV===x.i?'background:var(--panel2)':''}"><td class="mono">${aeMs(x.p.t)}</td><td>${x.p.src==='drums'?'<span style="color:#e8c547">◆</span> drums':'<span style="color:#b48cff">◆</span> vocals'}</td><td class="mono">${x.p.delay_ms.toFixed(1)} ms</td><td class="mono">${x.p.score.toFixed(2)}</td><td style="font-size:12.5px">${x.p.blank?`<span class="badge b-warn">unsure</span> <span class="kv">best guess for a line left blank (nothing fit well)</span>`:x.f.length?`<span style="color:var(--warn)">⚑ ${esc(x.f.join('; '))}</span>`:x.conf?'<span class="badge b-good">confident</span>':`<span class="badge b-warn">low confidence</span>${x.p.src==='drums'&&x.p.moved_ms!=null?` <span class="kv">moved ${Math.abs(x.p.moved_ms).toFixed(0)} ms from the line between its neighbours</span>`:''}`}</td><td style="white-space:nowrap"><button class="btn ghost sm" onclick="aeGoVoc(${x.i})">Go there</button><button class="btn ghost sm" onclick="aeKeepVoc(${x.i})">Keep</button><button class="btn ghost sm" onclick="aeDropVoc(${x.i})">Drop</button></td></tr>`).join('')}</tbody></table>`
  :`<div class="kv">${v.at?(all.length?'All proposals are kept, dropped or hidden.':'No vocal lines or drum stretches could be matched in the video.'):'Not proposed yet: about half a minute on the graphics card (the first time for each video).'}</div>`;aeDrumInfo()}
async function aeVocals(quiet){const n=AE.name;const at0=(AE.vraw||{}).at;const best=quiet?(AE.vraw||{}).model==='roformer':$('#aeVBest')&&$('#aeVBest').checked;
 try{await start('anchor-vocals',n,()=>api('/api/action',{name:n,action:'anchor-vocals',quality:best?'best':'fast'}))}catch(e){return}
 for(let k=0;k<900&&AE.open&&AE.name===n;k++){await new Promise(r=>setTimeout(r,quiet?700:2000));let r;try{r=await api('/api/anchors?name='+enc(n))}catch(e){continue}
  if(r.vocal&&r.vocal.at&&r.vocal.at!==at0){const o_=(AE.vraw||{}).items||[];AE.vraw=r.vocal;aeMergeProps();anPropsArrived('vocals',o_,r.vocal.items||[]);const b=document.querySelector('#aeOv button[data-act="anchor-vocals"]');if(b){b.dataset.label='Propose from vocals again';if(!b.disabled)b.textContent='Propose from vocals again'}
   aeLists();aeDraw();const all=aeVAll().filter(x=>x.p.src!=='drums');if(!quiet)toast(`${pl(all.length,'anchor')} proposed from the vocals, ${all.filter(x=>x.conf&&!x.near).length} confident`);return}
  const j=S.jobs.find(x=>x.song===n&&/Propose anchors from vocals/.test(x.label)&&(x.status==='failed'||x.status==='stopped'));if(j&&j.ended&&j.ended*1000>Date.now()-k*2000-5000){if(!quiet)aeVocFail(j);return}}}

// ---- 2.12.1: tabs under a fixed timeline; stepping through the proposals from the keyboard
function aeTab(k){AE.tab=k;for(const d of document.querySelectorAll('#aeTabs>[data-tab]'))d.style.display=d.dataset.tab===k?'':'none';
 for(const t of ['anc','voc','sug']){const b=$('#aeTab_'+t);if(b)b.classList.toggle('primary',t===k)}}
function aeTabCounts(){const s=(id,txt)=>{const b=$('#aeTab_'+id);if(b)b.innerHTML=txt};
 s('anc',`My anchors (${AE.anchors.length})`);
 const v=aeVVis();s('voc',`Proposed <span style="color:#b48cff">◆</span><span style="color:#e8c547">◆</span> (${v.length})`);
 const open=AE.suggest.filter(x=>!AE.anchors.some(a=>Math.abs(a.t-x.t)<8)).length;s('sug',`Suggested spots (${open} open)`)}
function aeCurVoc(){const v=aeVVis();if(!v.length)return null;return v.find(x=>x.i===AE.selV)||v.find(x=>Math.abs(x.p.t-AE.ph)<0.05)||null}
function aeStepVoc(dir){const v=aeVVis().sort((a,b)=>a.p.t-b.p.t);if(!v.length)return toast('No proposals to go through',{bad:true});
 const cur=aeCurVoc();let x;if(cur){const j=v.findIndex(y=>y.i===cur.i);x=v[j+dir]}else x=dir>0?v.find(y=>y.p.t>AE.ph+0.05):[...v].reverse().find(y=>y.p.t<AE.ph-0.05);
 if(!x)return toast(dir>0?'That was the last proposal':'That was the first proposal');aeTab('voc');aeGoVoc(x.i);aeShowRow(x.i)}
function aeShowRow(i){setTimeout(()=>{const r=$('#aeV_'+i);const T=$('#aeTabs');if(!r||!T)return;const a=r.getBoundingClientRect(),b=T.getBoundingClientRect();   // only the list scrolls: the tracks stay in view
  if(a.top<b.top)T.scrollTop-=b.top-a.top;else if(a.bottom>b.bottom)T.scrollTop+=a.bottom-b.bottom},0)}
function aeKeepCur(){const cur=aeCurVoc();if(!cur)return toast('Go to a proposal first (N)',{bad:true});const v=aeVVis().sort((a,b)=>a.p.t-b.p.t);const nx=v[v.findIndex(y=>y.i===cur.i)+1];
 aeKeepVoc(cur.i);if(nx){aeGoVoc(nx.i);aeShowRow(nx.i)}}
async function aeDropCur(){const cur=aeCurVoc();if(!cur)return toast('Go to a proposal first (N)',{bad:true});const v=aeVVis().sort((a,b)=>a.p.t-b.p.t);const nx=v[v.findIndex(y=>y.i===cur.i)+1];
 const t=nx?nx.p.t:null;await aeDropVoc(cur.i);if(t!=null){const y=aeVVis().find(z=>Math.abs(z.p.t-t)<1e-6);if(y){aeGoVoc(y.i);aeShowRow(y.i)}}}

// 2.12.2: say why proposing failed (the reason from the job log), not just a red X
async function aeVocFail(j){let why=j.status==='stopped'?'stopped':'failed';try{const r=await api('/api/job?id='+j.id);const L=(r.log||'').split('\n').map(s=>s.trim()).filter(s=>s&&!/^\$ |^Exit code|^Proposing anchors from the vocals failed/.test(s));if(L.length&&j.status!=='stopped')why=L[L.length-1]}catch(e){}
 const I=$('#aeVInfo');if(I)I.innerHTML=` <span style="color:var(--bad,#ff6b6b)">Could not propose: ${esc(why)}</span>`;toast('Proposing anchors '+(j.status==='stopped'?'stopped':'failed: '+esc(why)),{bad:true})}
// 2.12.3: R replays from the highlighted proposed anchor (or, with none highlighted, from where playback last started)
function aeReplay(){const c=aeCurVoc();if(c){aeGoVoc(c.i);if(!AE.playing)aePlay(AE.ph);return}
 const t=AE.lastStart!=null?AE.lastStart:AE.ph;AE.ph=t;aeDraw();aePlay(t)}

// ---- 2.13.0: separated vocals on demand, and lyrics (display only: never an anchor source)
async function aeExtra(mode,want){const n=AE.name;const job=()=>api('/api/action',{name:n,action:'anchor-extra',mode});
 const r=await job();if(r.error)throw new Error(r.error);pollJobs();
 toast(mode==='vocals'?'Separating the vocals and drums on the graphics card (about 20 s the first time)…':'Finding the lyrics (about 30 s the first time)…');
 for(let k=0;k<400;k++){await new Promise(z=>setTimeout(z,1500));if(!AE.open||AE.name!==n)throw new Error('editor closed');
  const i=await api('/api/anchors?name='+enc(n));AE.files=i.audio.concat(i.extra_audio||[]);if(mode==='vocals')anSepProg(i.sep_progress);
  if(mode==='lyrics'){anLyrChanged(AE.lyr,i.lyrics);AE.lyr=i.lyrics||null;if(AE.lyr&&AE.lyr.busy&&AE.lyr.cur)anKick();aeLyrInfo();aeDraw();if(AE.lyr&&AE.lyr.video_status!=='pending')return}
  else if(AE.files.includes(want)){anSepProg(null);return}
  const j=S.jobs.find(x=>x.song===n&&/^(Separate the vocals|Find the lyrics)/.test(x.label)&&(x.status==='failed'||x.status==='stopped'));
  if(j&&j.ended&&j.ended*1000>Date.now()-k*1500-5000)throw new Error((mode==='vocals'?'separating the vocals ':'finding the lyrics ')+j.status+': see the job log')}
 throw new Error('timed out')}
// ---- 2.13.1: lyrics guide v2. Each chart line is a band on the song track; the same line as Whisper heard it in the
// video's vocals is a band on the video track (it moves with the track). A live worker on the graphics card searches
// the lines near an anchor again after it is set, moved or deleted. Lines that disagree with the anchors are flagged.
async function aeLyrics(on){AE.showLyr=on;AE.lyrUsed=AE.lyrUsed||on;aeLyrInfo();aeDraw();
 if(on&&(!AE.lyr||!AE.lyr.lines||!aeLyrFresh()))aeLyrRun(null,null)}
function aeAncKey(){return AE.anchors.map(a=>[Math.round(a.t*1000)/1000,Math.round(a.delay_ms*10)/10000])}
function aeLyrFresh(){const k=JSON.stringify(aeAncKey().map(a=>[a[0],+a[1].toFixed(4)]));return AE.lyr&&!AE.lyr.stale&&AE.lyr.anchors&&JSON.stringify(AE.lyr.anchors.map(a=>[a[0],+a[1].toFixed(4)]))===k}
async function aeLyrRun(range,mode){const n=AE.name;AE.lyrUsed=true;AE.lyrSent=AE.anchors.map(a=>({...a}));const rev0=AE.lyr&&AE.lyr.rev!=null?AE.lyr.rev:-1;
 AE.lyrBusy=(AE.lyrBusy||0)+1;aeLyrInfo();
 try{await api('/api/action',{name:n,action:'anchor-lyrics',anchors:AE.anchors,range,mode})}catch(e){AE.lyrBusy--;aeLyrInfo();return toast(esc(e.message),{bad:true})}
 let dead=0;for(let k=0;k<600;k++){await new Promise(z=>setTimeout(z,1200));if(!AE.open||AE.name!==n){AE.lyrBusy=0;return}
  let i;try{i=await api('/api/anchors?name='+enc(n))}catch(e){continue}const L=i.lyrics;
  if(L&&L.lines){anLyrChanged(AE.lyr,L);AE.lyr=L;aeDraw();if(L.busy&&L.cur)anKick()}aeLyrInfo();
  if(L&&L.rev>rev0&&!L.busy)break;
  if(!(L&&L.worker)&&++dead>8){toast('The lyrics worker stopped: see %TEMP%\\yarg_lyrics_worker.log',{bad:true});break}}
 AE.lyrBusy=Math.max(0,AE.lyrBusy-1);aeLyrInfo();aeDraw()}
// after an anchor is set, moved (set again) or deleted: search again the lines between its neighbouring anchors
function aeLyrAnchorsChanged(){if(!AE.showLyr||!AE.lyr||!AE.lyr.lines||!AE.lyrSent)return;clearTimeout(AE.lyrT);AE.lyrT=setTimeout(()=>{
 const ky=a=>a.t.toFixed(3)+'/'+a.delay_ms.toFixed(1),was=new Set(AE.lyrSent.map(ky)),now=new Set(AE.anchors.map(ky));
 const ch=[...AE.lyrSent.filter(a=>!now.has(ky(a))),...AE.anchors.filter(a=>!was.has(ky(a)))].map(a=>a.t);if(!ch.length)return;
 const ts=[...new Set([...AE.lyrSent,...AE.anchors].map(a=>a.t))].sort((a,b)=>a-b);const lo=Math.min(...ch),hi=Math.max(...ch);
 const a=ts.filter(t=>t<lo-1e-6).pop(),b=ts.find(t=>t>hi+1e-6);aeLyrRun([a!=null?a:0,b!=null?b:1e9],null)},1200)}
function aeLyrEar(){if(!AE.showLyr){AE.showLyr=true;const c=$('#aeLyr');if(c)c.checked=true}aeLyrRun(null,AE.lyr&&AE.lyr.mode==='ear'?'est':'ear')}
function aeEstAt(t){const A=AE.anchors;if(!A.length)return null;if(t<=A[0].t)return A[0].delay_ms/1000;if(t>=A[A.length-1].t)return A[A.length-1].delay_ms/1000;
 for(let i=1;i<A.length;i++)if(t<=A[i].t){const a=A[i-1],b=A[i],f=(t-a.t)/(b.t-a.t);return (a.delay_ms+f*(b.delay_ms-a.delay_ms))/1000}return null}
function aeLineInfo(li){const L=AE.lyr,ln=L.lines[li],v=L.vlines[li];if(!v)return null;const off=[];let v0=1e9,v1=-1e9;
 v.w.forEach((w,k)=>{if(!w)return;off.push(w[0]-L.song[ln[2]+k][0]);v0=Math.min(v0,w[0]);v1=Math.max(v1,w[1])});if(!off.length)return null;
 off.sort((a,b)=>a-b);const d=off[Math.floor(off.length/2)],est=aeEstAt(ln[0]);
 return {v0,v1,d,est,how:v.how,p:v.p,level:v.p>=0.5?2:v.p>=0.25?1:0,flag:est!=null&&Math.abs(d-est-(AE.lyrBias||0))>0.5}}
// Whisper puts words a little early (about 0.2-0.3 s on these songs): the flags allow for the song's typical gap
function aeLyrBiasCalc(){const L=AE.lyr;AE.lyrBias=0;if(!L||!L.lines)return;const g=[];L.lines.forEach((ln,i)=>{const x=aeLineInfo(i);if(x&&x.est!=null&&x.level>=1)g.push(x.d-x.est)});
 if(g.length>=3){g.sort((a,b)=>a-b);AE.lyrBias=Math.max(-0.5,Math.min(0.5,g[Math.floor(g.length/2)]))}}
function aeLyrInfo(){const el=$('#aeLyrInfo'),eb=$('#aeB_ear');{const r=$('#aeB_redo');if(r)r.style.display=AE.showLyr?'':'none'}if(eb){eb.style.display=AE.showLyr?'':'none';eb.textContent=AE.lyr&&AE.lyr.mode==='ear'?'Lyrics by ear ✓ (back to estimate)':'Find lyrics by ear';eb.classList.toggle('primary',!!(AE.lyr&&AE.lyr.mode==='ear'))}
 if(!el)return;const L=AE.lyr;if(!AE.showLyr){el.textContent='';return}
 if(!L||!L.lines){el.textContent='finding the lyrics…';return}if(L.video_status&&!['ok','pending'].includes(L.video_status)){el.textContent=`${L.song.length} words; video: ${L.video_status}`;return}
 aeLyrBiasCalc();let placed=0,sure=0,flag=0,ear=0;L.lines.forEach((ln,i)=>{const x=aeLineInfo(i);if(!x)return;placed++;if(x.level===2)sure++;if(x.flag)flag++;if(x.how==='ear')ear++});
 el.textContent=`${L.lines.length} lines: ${placed} found in the video (${sure} sure)`+(L.mode==='ear'?`, ${ear} by ear`:'')+(flag?`, ⚑ ${flag} disagree with your anchors`:'')+
  (AE.lyrBusy||L.busy?` · ${L.note||'updating'}…`:'')}
function aeDrawLyrics(g,W,yS,yV,col){const L=AE.lyr;if(!AE.showLyr||!L||!L.lines)return;g.save();g.font='12px '+col('--fb');g.textBaseline='alphabetic';
 const off=AE.d/1000,X=t=>(t-AE.t0)*AE.pps,vis=(a,b)=>b>=-30&&a<=W+30;const sT=yS+24,sB=yS+46,vT=yV+24,vB=yV+46;
 aeLyrBiasCalc();const busy=L.busy?L.busy:null;
 L.lines.forEach((ln,li)=>{const [s,e]=ln;const x0=X(s),x1=X(e);
  if(vis(x0,x1)){g.fillStyle='rgba(79,196,181,.12)';g.fillRect(x0,sT,x1-x0,sB-sT);g.strokeStyle='rgba(79,196,181,.75)';g.lineWidth=1;g.strokeRect(x0+.5,sT+.5,x1-x0,sB-sT)}
  const I=aeLineInfo(li);if(!I)return;const a=X(I.v0-off),b=X(I.v1-off);
  const pend=busy&&e>=busy[0]-0.5&&s<=busy[1]+0.5;
  if(vis(a,b)){g.globalAlpha=pend?0.45:1;g.fillStyle=I.level===2?'rgba(242,163,58,.16)':I.level===1?'rgba(242,163,58,.10)':'rgba(242,163,58,.05)';g.fillRect(a,vT,b-a,vB-vT);
   g.setLineDash(I.level===0?[4,3]:[]);g.lineWidth=I.flag?2:1;g.strokeStyle=I.flag?'rgba(255,90,90,.9)':I.level===2?'rgba(242,163,58,.9)':I.level===1?'rgba(242,163,58,.6)':'rgba(242,163,58,.4)';
   g.strokeRect(a+.5,vT+.5,b-a,vB-vT);g.setLineDash([]);g.lineWidth=1;
   if(I.flag){g.fillStyle='rgba(255,90,90,.95)';g.fillText('⚑',a+2,vT-3)}else if(I.how==='ear'){g.fillStyle='rgba(255,220,180,.7)';g.font='10px '+col('--fb');g.fillText('by ear',a+2,vT-3);g.font='12px '+col('--fb')}g.globalAlpha=1}
  // a thin connector between the two bands when they are apart at the current delay
  if(Math.abs((I.v0-off)-s)>0.25&&(vis(x0,x1)||vis(a,b))){g.setLineDash([2,3]);g.strokeStyle='rgba(200,200,220,.45)';g.beginPath();g.moveTo(x0+.5,sB);g.lineTo(a+.5,vT);g.stroke();g.setLineDash([])}});
 anLyrCur(g,W,yV,off,X);
 // the words inside the bands
 let last=-1e9;g.fillStyle='rgba(235,255,250,.95)';
 const pl=typeof anPlayT==='function'?anPlayT():null;
 for(let i=0;i<L.song.length;i++){const [t,w]=L.song[i];const x=X(t);if(x<-60)continue;if(x>W)break;if(x>last+3){const k=pl==null?-1:anWordLit(t,(L.song[i+1]||[])[0],pl);
  if(k>=0){anWordDraw(g,w,x,sB-6,k,'79,196,181');g.fillStyle='rgba(235,255,250,.95)'}else g.fillText(w,x+2,sB-6);last=x+2+g.measureText(w).width}}
 const vw=[];L.lines.forEach((ln,li)=>{const v=L.vlines[li];if(!v)return;v.w.forEach((w,k)=>{if(w)vw.push([w[0],L.song[ln[2]+k][1],w[2],li,k])})});vw.sort((a,b)=>a[0]-b[0]);
 const pv=pl==null?null:pl+off;
 last=-1e9;for(let j=0;j<vw.length;j++){const [vt0,w,p,li,k]=vw[j];const [vt,lit]=anLyrPos(li,k,vt0);const x=X(vt-off);if(x<-60||x>W)continue;g.fillStyle=p>=0.5?'rgba(255,244,230,.95)':'rgba(255,244,230,.5)';
  const sk=pv==null?-1:anWordLit(vt0,(vw[j+1]||[])[0],pv);
  if(x>last+3){if(sk>=0){anWordDraw(g,w,x,vB-8,sk,'227,156,53');last=x+2+g.measureText(w).width;continue}if(lit>0){g.save();g.shadowColor='rgba(255,200,120,.95)';g.shadowBlur=12*lit;g.fillStyle=p>=0.5?'#fff':'rgba(255,244,230,.6)';g.fillText(w,x+2,vB-8);g.restore()}else g.fillText(w,x+2,vB-8);last=x+2+g.measureText(w).width}}
 g.restore()}

// ---- 2.14.0: the after-repair preview. The tool's own anchored-repair plan (anchor_plan.py, no encoding) says which
// piece of the original video goes where; the browser rebuilds the video's audio from those pieces, so the purple
// track is what Repair with anchors would make. Shown as a third track (default), popped out into its own window,
// or hidden (V); nothing is worked out while it is hidden. The last choice is remembered.
function aePvLoad(){let v='track',l='track',m='full';try{v=localStorage.getItem('yargAePv')||v;l=localStorage.getItem('yargAePvLast')||l;m=localStorage.getItem('yargAePvMix')||m}catch(e){}
 AE.pv=['track','window','off'].includes(v)?v:'track';AE.pvLast=l==='window'?'window':'track';AE.pvMix=m==='vocals'?'vocals':'full'}
function aePvSave(){try{localStorage.setItem('yargAePv',AE.pv);localStorage.setItem('yargAePvLast',AE.pvLast);localStorage.setItem('yargAePvMix',AE.pvMix)}catch(e){}}
function aePvBar(){const B=$('#aePvBar');if(!B)return;const b=(id,l,f,on,t)=>`<button class="btn sm${on?' primary':''}" id="aePv_${id}" onclick="${f}"${t?` title="${t}"`:''}>${l}</button>`;
 if(AE.pv==='off'){B.innerHTML=`<span class="kv">After repair</span>${b('show','Show repair preview (V)','aePvToggle()',false)}`;return}
 B.innerHTML=`<span class="kv" style="color:#b48cff">After repair</span>${b('full','Full mix',"aePvSetMix('full')",AE.pvMix==='full')}${b('voc','Vocals',"aePvSetMix('vocals')",AE.pvMix==='vocals')}
  ${b('hear','Hear it','aePvHear()',AE.hearAfter,'play the repaired video with the song, in place of the video track')}${b('watch','⟲ Watch it come together','aePvWatch()',false,'replays silently: each piece slides from where it is now onto the song')}
  <input id="aePvSlide" type="range" min="0" max="1000" value="${Math.round(AE.pvProg*1000)}" style="width:140px" oninput="aePvScrub(this.value)" title="scrub the replay">
  ${AE.pv==='track'?b('pop','⧉ Pop out','aePvSet(\'window\')',false):b('dock','⇲ Pop back in','aePvSet(\'track\')',false)}${b('hide','Hide (V)','aePvToggle()',false)}<span class="kv" id="aePvInfo"></span>`;aePvInfo()}
function aePvInfo(){const el=$('#aePvInfo'),P=AE.plan;let t='';
 if(!AE.anchors.length)t='set anchors to see the repair';else if(!P||AE.pvBusy&&!P.pieces)t=(P&&P.note)||'working out the repair…';
 else if(P.status&&P.status!=='ok')t='could not work out the repair: '+P.status;else{const n=aePvCount();t=P.constant!=null?`no cuts: the anchors agree (${(P.constant*1000).toFixed(0)} ms)`:`${n.cut} cut(s), ${n.dis} dissolve(s), ${n.pad} pad(s), ${n.speed} speed change(s)`;if(AE.pvBusy||P.busy)t+=' · updating…'}
 if(el)el.textContent=t;const pd=AE.pop&&!AE.pop.closed&&AE.pop.document.getElementById('pvInfo');if(pd)pd.textContent=t}
function aePvCount(){const n={cut:0,dis:0,pad:0,speed:0};for(const j of aePvJoins())n[j.k]++;return n}
function aePvStart(){aePvBar();if(AE.pv==='off')return;if(AE.pv==='window')aePopOpen(true);if(AE.pvMix==='vocals'&&!(AE.buf.videovocals&&AE.buf.vocals))aePvSetMix('vocals');
 if(AE.anchors.length&&!(AE.plan&&aePvFresh()))aePvRun();else{aePvBuild();aeDraw()}}
function aePvFresh(){const P=AE.plan;if(!P||!P.anchors||P.status!=='ok'||P.busy)return false;const a=AE.anchors.map(x=>[Math.round(x.t*1000)/1000,+(x.delay_ms/1000).toFixed(4)]);
 return JSON.stringify(a)===JSON.stringify(P.anchors.map(x=>[x[0],+x[1].toFixed(4)]))}
function aePvChanged(){if(AE.pv==='off')return;clearTimeout(AE.pvT);AE.pvT=setTimeout(aePvRun,600)}
async function aePvRun(){if(AE.pv==='off'||!AE.anchors.length){AE.buf.after=null;aePvInfo();aeDraw();return}const n=AE.name,rev0=AE.plan&&AE.plan.rev!=null?AE.plan.rev:-1;
 AE.planUsed=true;AE.pvBusy=(AE.pvBusy||0)+1;aePvInfo();
 try{await api('/api/action',{name:n,action:'anchor-plan',anchors:AE.anchors})}catch(e){AE.pvBusy--;aePvInfo();return toast(esc(e.message),{bad:true})}
 let dead=0;for(let k=0;k<400;k++){await new Promise(z=>setTimeout(z,700));if(!AE.open||AE.name!==n){AE.pvBusy=0;return}
  let i;try{i=await api('/api/anchors?name='+enc(n))}catch(e){continue}const P=i.plan;if(P){AE.plan=P;aePvInfo()}
  if(P&&P.rev>rev0&&!P.busy)break;if(!(P&&P.worker)&&++dead>10){toast('The repair preview stopped: see %TEMP%\\yarg_plan_worker.log',{bad:true});break}}
 AE.pvBusy=Math.max(0,AE.pvBusy-1);anAfterPrev();aePvBuild();aePvInfo();aeDraw()}
// rebuild the repaired video's audio from the plan's pieces (song time)
function aePvSrc(){return AE.pvMix==='vocals'?AE.buf.videovocals:AE.buf.video}
function aePvBuild(){const P=AE.plan,src=aePvSrc();AE.buf.after=null;AE.pk.after=null;if(!P||P.status!=='ok'||!src||!AE.buf.song)return;
 let pcs=P.pieces||[];if(P.constant!=null)pcs=[{kind:'content',t0:0,t1:AE.dur,v0:P.constant,slope:0}];if(!pcs.length)return;
 const sr=src.sampleRate,x=src.getChannelData(0),N=Math.ceil(AE.dur*sr),out=new Float32Array(N);
 const at=v=>{const f=v*sr,i=Math.floor(f);if(i<0||i+1>=x.length)return 0;const r=f-i;return x[i]*(1-r)+x[i+1]*r};
 for(const p of pcs){const i0=Math.max(0,Math.round(p.t0*sr)),i1=Math.min(N,Math.round(p.t1*sr));
  if(p.kind==='content'){const k=1+(p.slope||0);for(let i=i0;i<i1;i++)out[i]=at(p.v0+(i/sr-p.t0)*k)}
  else if(p.kind==='dissolve'){const d=Math.max(p.t1-p.t0,1e-3);for(let i=i0;i<i1;i++){const tt=i/sr-p.t0,w=tt/d;out[i]=(1-w)*at(p.va+tt*(1+p.sa))+w*at(p.vb+tt*(1+p.sb))}}}
 const b=new AudioBuffer({length:N,sampleRate:sr,numberOfChannels:1});b.copyToChannel(out,0);AE.buf.after=b;AE.pk.after=aePeaks(out);AE.pvPieces=pcs}
// the joins between pieces: cuts, dissolves, pads, speed changes
function aePvJoins(){const P=AE.plan;if(!P||P.status!=='ok'||P.constant!=null)return[];const pcs=P.pieces||[],J=[];
 for(let i=0;i<pcs.length;i++){const p=pcs[i],q=pcs[i-1];
  if(p.kind==='pad')J.push({t:p.t0,k:'pad',l:`pad ${(p.t1-p.t0).toFixed(2)} s`});
  else if(p.kind==='dissolve')J.push({t:(p.t0+p.t1)/2,k:'dis',l:`dissolve ${(p.t1-p.t0).toFixed(1)} s`});
  else if(q&&q.kind==='content'&&p.kind==='content'&&p.v0-q.v1>0.05)J.push({t:p.t0,k:'cut',l:`cut ${(p.v0-q.v1).toFixed(2)} s`});
  if(p.kind==='content'&&p.blend){if(!(q&&q.blend))J.push({t:p.t0,k:'slow',l:`slow ${Math.round((1+(p.slope||0))*100)} %`});continue}
  if(p.kind==='content'&&Math.abs(p.slope||0)>=0.005&&p.t1-p.t0>=1&&!(q&&q.kind==='content'&&Math.abs((q.slope||0)-(p.slope||0))<0.002))J.push({t:(p.t0+p.t1)/2,k:'speed',l:`${p.slope>0?'+':''}${(p.slope*100).toFixed(1)} % speed`})}
 return J}
function aePvEase(x){x=Math.max(0,Math.min(1,x));return 1-Math.pow(1-x,3)}
function aePvShift(i,n,p){const P=AE.pvPieces[i];if(AE.pvProg>=1||!P||P.kind==='pad')return 0;const v=P.kind==='dissolve'?P.va:P.v0;
 const s=(v-AE.d/1000)-P.t0;return s*(1-aePvEase((AE.pvProg-0.5*i/Math.max(1,n))/0.5))}
// one lane: the song faintly behind, the repair on top (overlay: both full strength, for the pop-out window)
function aeDrawAfter(g,W,y,h,col,overlay,ts,pps){ts=ts??AE.t0;pps=pps??AE.pps;const spp=1/pps;g.fillStyle=overlay?'#1d1a27':'rgba(180,140,255,.07)';g.fillRect(0,y,W,h);
 const sb=AE.pvMix==='vocals'?(AE.buf.vocals||AE.buf.song):AE.buf.song,spk=AE.pvMix==='vocals'?(AE.pk.vocals||AE.pk.song):AE.pk.song;
 aeWave(g,sb,spk,ts,spp,y,h,W,overlay?'rgba(79,196,181,.6)':'rgba(79,196,181,.28)');
 const A=AE.buf.after;g.font='12px '+(col('--fb')||'sans-serif');
 if(A){const pcs=AE.pvPieces||[],n=pcs.length;
  if(AE.pvProg>=1)anAfterWave(g,A,ts,spp,y,h,W,overlay?'rgba(180,140,255,.8)':'#b48cff');
  else pcs.forEach((p,i)=>{if(p.kind==='pad')return;const s=aePvShift(i,n);const xa=(p.t0+s-ts)*pps,xb=(p.t1+s-ts)*pps;if(xb<0||xa>W)return;
   g.save();g.beginPath();g.rect(xa,y,xb-xa,h);g.clip();aeWave(g,A,AE.pk.after,ts-s,spp,y,h,W,overlay?'rgba(180,140,255,.8)':'#b48cff');g.restore()});
  let last=-1e9;for(const j of aePvJoins()){const x=(j.t-ts)*pps;if(x<-80||x>W+4)continue;g.strokeStyle='rgba(255,255,255,.55)';g.setLineDash([3,3]);g.beginPath();g.moveTo(x+.5,y+20);g.lineTo(x+.5,y+h);g.stroke();g.setLineDash([]);
   const tw=g.measureText(j.l).width+10;if(x>last+4){g.fillStyle='rgba(20,23,29,.85)';g.fillRect(x+3,y+h-22,tw,18);g.fillStyle='#e2d5ff';g.fillText(j.l,x+8,y+h-9);last=x+3+tw}}}
 g.fillStyle='#e2d5ff';g.fillText(`After repair · ${AE.pvMix==='vocals'?'vocals':'full mix'}${A?'':' · '+(AE.anchors.length?((AE.plan&&AE.plan.note)||'working out the repair…'):'set anchors to see it')}`,8,y+16)}
function aePvSet(v){if(v==='off'){if(AE.pv!=='off')AE.pvLast=AE.pv}else AE.pvLast=v;const was=AE.pv;AE.pv=v;aePvSave();
 if(v==='window')aePopOpen();else aePopClose(true);if(v==='off'){AE.hearAfter=false;clearTimeout(AE.pvT)}
 aePvBar();aeDraw();if(v!=='off'&&was==='off'){AE.anchors.length&&!(AE.plan&&aePvFresh())?aePvRun():(aePvBuild(),aeDraw())}if(AE.playing)aePlay()}
function aePvToggle(){aePvSet(AE.pv==='off'?(AE.pvLast||'track'):'off')}
async function aePvSetMix(m){if(m==='vocals'){try{for(const k of ['videovocals','vocals']){if(!AE.buf[k]){if(!AE.files.includes(k))await aeExtra('vocals',k);await aeLoad(k)}}}catch(e){return toast(esc(e.message),{bad:true})}}
 AE.pvMix=m;aePvSave();aePvBuild();aePvBar();aeDraw();if(AE.playing&&AE.hearAfter)aePlay()}
function aePvHear(){AE.hearAfter=!AE.hearAfter;if(AE.hearAfter&&!AE.buf.after)toast('The repair preview is not ready yet',{bad:true});aePvBar();if(AE.playing)aePlay()}
function aePvScrub(v){cancelAnimationFrame(AE.pvRaf);AE.pvProg=v/1000;aeDraw()}
function aePvWatch(){if(!AE.buf.after)return toast('The repair preview is not ready yet',{bad:true});cancelAnimationFrame(AE.pvRaf);
 const reduce=window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)').matches,t0=performance.now(),D=reduce?1:3200;
 const step=n=>{AE.pvProg=Math.min(1,(n-t0)/D);const s=$('#aePvSlide');if(s)s.value=Math.round(AE.pvProg*1000);const s2=AE.pop&&!AE.pop.closed&&AE.pop.document.getElementById('pvSlide');if(s2)s2.value=Math.round(AE.pvProg*1000);
  aeDraw();if(AE.pvProg<1)AE.pvRaf=requestAnimationFrame(step)};AE.pvProg=0;AE.pvRaf=requestAnimationFrame(step)}
// ---- the pop-out window (song and repair on top of each other, and the whole song with the view marked)
function aePopOpen(auto){if(AE.pop&&!AE.pop.closed){aePopDraw();return}const w=window.open('','yargAfterRepair','width=1180,height=430');
 if(!w){AE.pv='track';if(auto)toast('The repair preview is on the track: click Pop out to open its window again');else{toast('The browser blocked the pop-out window: allow pop-ups for this page',{bad:true});aePvSave()}aePvBar();aeDraw();return}
 aePopInit(w)}
function aePopInit(w){AE.pop=w;const cs=getComputedStyle(document.body),v=k=>cs.getPropertyValue(k).trim();
 w.document.open();w.document.write(`<!doctype html><title>After repair · ${esc(AE.name)}</title><body style="margin:0;background:${v('--bg')||'#14171d'};color:${v('--ink')||v('--fg')||'#e6e9ef'};font:13px ${v('--fb')||'system-ui,sans-serif'}">
 <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:10px 14px;background:#29233a"><b style="color:#e2d5ff">After repair</b><span style="opacity:.75">${esc(AE.name)}</span><span style="flex:1"></span>
 <button id="pvFull">Full mix</button><button id="pvVoc">Vocals</button><button id="pvWatch">⟲ Watch it come together</button><input id="pvSlide" type="range" min="0" max="1000" value="1000" style="width:140px"><button id="pvDock">⇲ Pop back in</button></div>
 <div style="padding:8px 14px"><div id="pvInfo" style="opacity:.8;margin-bottom:6px"></div><canvas id="pvC" style="display:block;width:100%;height:240px"></canvas>
 <div style="margin:8px 0 4px;opacity:.75">Whole song (the box is the part shown above and in the editor)</div><canvas id="pvO" style="display:block;width:100%;height:44px"></canvas>
 <div style="margin-top:6px;opacity:.75">Song (teal) and the repaired video (purple) on top of each other: where they match, the repair is in sync. It follows the editor's zoom and scroll.</div></div></body>`);w.document.close();
 const d=w.document,on=(id,f)=>d.getElementById(id).addEventListener('click',f);on('pvFull',()=>aePvSetMix('full'));on('pvVoc',()=>aePvSetMix('vocals'));on('pvWatch',()=>aePvWatch());on('pvDock',()=>aePvSet('track'));
 d.getElementById('pvSlide').addEventListener('input',e=>aePvScrub(e.target.value));d.getElementById('pvO').addEventListener('mousedown',e=>{const r=e.target.getBoundingClientRect();const t=(e.clientX-r.left)/r.width*AE.dur;const span=aeW()/AE.pps;AE.fitted=false;AE.t0=t-span/2;aeClamp();aeDraw()});
 for(const b of d.querySelectorAll('button'))b.style.cssText='font:600 13px system-ui,sans-serif;border-radius:8px;border:1px solid #3a4150;background:#232833;color:#e6e9ef;padding:0 12px;height:32px;cursor:pointer';
 w.addEventListener('resize',()=>aePopDraw());w.addEventListener('beforeunload',()=>{if(AE.popClosing)return;AE.pop=null;if(AE.open&&AE.pv==='window'){AE.pv='track';AE.pvLast='track';aePvSave();aePvBar();aeDraw()}});
 setTimeout(()=>{aePvInfo();aePopDraw()},50)}
function aePopClose(silent){if(AE.pop&&!AE.pop.closed){AE.popClosing=true;try{AE.pop.close()}catch(e){}AE.popClosing=false}AE.pop=null}
function aePopDraw(){const w=AE.pop;if(!w||w.closed)return;const d=w.document,c=d.getElementById('pvC'),o=d.getElementById('pvO');if(!c||!o||!AE.buf.song)return;
 const cs=getComputedStyle(document.body),col=k=>cs.getPropertyValue(k).trim(),dpr=w.devicePixelRatio||1;
 for(const [k,on] of [['pvFull',AE.pvMix==='full'],['pvVoc',AE.pvMix==='vocals']]){const b=d.getElementById(k);if(b){b.style.background=on?'#e6e9ef':'#232833';b.style.color=on?'#14171d':'#e6e9ef'}}
 const fit=cv=>{const W=cv.clientWidth,H=cv.clientHeight;if(cv.width!==Math.round(W*dpr)||cv.height!==Math.round(H*dpr)){cv.width=Math.round(W*dpr);cv.height=Math.round(H*dpr)}const g=cv.getContext('2d');g.setTransform(dpr,0,0,dpr,0,0);return [g,W,H]};
 // the same span of song time as the editor shows
 const [g,W,H]=fit(c),span=aeW()/AE.pps,pps=W/span;aeDrawAfter(g,W,0,H,col,true,AE.t0,pps);if(AE.showBeats)aeBeatLane(g,W,0,H,AE.t0,pps,false,'226,213,255',30);
 for(const a of AE.anchors){const x=(a.t-AE.t0)*pps;if(x<0||x>W)continue;g.strokeStyle='#5bc27a';g.beginPath();g.moveTo(x+.5,0);g.lineTo(x+.5,H);g.stroke()}
 const px=(AE.ph-AE.t0)*pps;g.strokeStyle='#ff5a5a';g.beginPath();g.moveTo(px+.5,0);g.lineTo(px+.5,H);g.stroke();
 const [g2,W2,H2]=fit(o);g2.fillStyle='#20252f';g2.fillRect(0,0,W2,H2);const A=AE.buf.after;
 if(A)aeWave(g2,A,AE.pk.after,0,AE.dur/W2,0,H2,W2,'rgba(180,140,255,.75)');else aeWave(g2,AE.buf.song,AE.pk.song,0,AE.dur/W2,0,H2,W2,'rgba(79,196,181,.5)');
 const x0=AE.t0/AE.dur*W2,x1=(AE.t0+span)/AE.dur*W2;g2.strokeStyle='#e6e9ef';g2.lineWidth=1.5;g2.strokeRect(Math.max(1,x0),1,Math.max(4,Math.min(W2-2,x1)-Math.max(1,x0)),H2-2);g2.lineWidth=1}

// ---- 2.15.0: track volumes (remembered) and the helpers starting by themselves when the editor opens
function aeVolLoad(){let v=null;try{v=JSON.parse(localStorage.getItem('yargAeVol')||'null')}catch(e){}
 AE.vol={song:v&&v.song>=0&&v.song<=1.5?v.song:1,video:v&&v.video>=0&&v.video<=1.5?v.video:1}}
function aeVolHtml(k){const p=Math.round(AE.vol[k]*100);return `<span style="position:relative;display:inline-block;vertical-align:middle"><input type="range" id="aeVol_${k}" min="0" max="150" step="5" value="${p}" style="width:84px;vertical-align:middle" title="${k==='song'?'song track':'video track (and Hear it)'} volume (double-click: back to 100 %)" oninput="aeVol('${k}',this.value)" onpointerdown="aeVolBub('${k}',true)" ondblclick="aeVolReset('${k}')"><span id="aeVolB_${k}" style="display:none;position:absolute;bottom:24px;transform:translateX(-50%);background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:6px;padding:1px 7px;font-size:11.5px;white-space:nowrap;pointer-events:none;z-index:5"></span></span>`}
// 2.16.1: the bubble over the slider while it is held
function aeVolBub(k,on){const b=$('#aeVolB_'+k),i=$('#aeVol_'+k);if(!b||!i)return;if(!on){b.style.display='none';return}
 const f=(+i.value-+i.min)/(+i.max-+i.min);b.style.left=`calc(${(f*100).toFixed(1)}% + ${((0.5-f)*14).toFixed(1)}px)`;b.textContent=`${i.value} %`;b.style.display='';
 if(!AE.volUp){AE.volUp=()=>{for(const q of ['song','video'])aeVolBub(q,false)};window.addEventListener('pointerup',AE.volUp);window.addEventListener('pointercancel',AE.volUp)}}
function aeVolReset(k){const i=$('#aeVol_'+k);if(!i)return;i.value=100;aeVol(k,100);aeVolBub(k,false)}
function aeVol(k,v){AE.vol[k]=Math.max(0,Math.min(1.5,(+v)/100));{const b=$('#aeVolB_'+k);if(b&&b.style.display!=='none')aeVolBub(k,true)}const e=$('#aeVol_'+k);if(e)
 try{localStorage.setItem('yargAeVol',JSON.stringify(AE.vol))}catch(e){}aeGains()}
function aeAuto(t){const e=$('#aeAuto');if(e)e.textContent=t?' · '+t:''}
async function aeAutoStart(){AE.autoBusy=true;AE.autoRan=true;aePrepShow();AE.prepCur='separate';AE.prepCurT=Date.now();try{await aeAutoStart0()}finally{AE.autoBusy=false;AE.prepCur=null;aePrepRefresh(true);if(AE.propAgain)aeReprop()}}
async function aeAutoStart0(){const n=AE.name,alive=()=>AE.open&&AE.name===n;
 // the vocal/drum separation is optional: without it only the suggested spots are made
 if(!(S.feat||{}).sep){AE.showLyr=false;try{if(!AE.info.suggest.at){aePrepCur('suggest');aeAuto('finding spots that need an anchor…');await aeFind()}
   if(alive())aeAuto('vocal and drum proposals are off (separation is not set up yet: see Settings)')}catch(e){if(alive())aeAuto('stopped: '+e.message)}return}
 if(!AE.info.vocal_part){AE.showLyr=false;const c=$('#aeLyr');if(c)c.checked=false;aeLyrInfo();aeDraw();
  try{aePrepCur('separate');aeAuto('separating the drums…');await aeDrumsReady(false);
   if(alive()&&!AE.draw.at){aePrepCur('drums');aeAuto('proposing anchors from the drums…');await aeDrums(true)}
   if(alive()&&!AE.info.suggest.at){aePrepCur('suggest');await aeFind()}
   if(alive())aeAuto('no vocal part in the chart: drums only (the vocal proposals and lyrics buttons still work)')}catch(e){if(alive())aeAuto('stopped: '+e.message)}return}
 try{
  for(let i=0;i<2&&alive();i++){const want=['videovocals','videodrums','vocals','drums'].find(k=>!AE.files.includes(k));if(!want)break;
   aePrepCur('separate');aeAuto('separating the vocals and drums…');await aeExtra('vocals',want)}
  if(!alive())return;aeAuto('loading the vocals and drums…');await Promise.all(['vocals','videovocals'].filter(k=>AE.files.includes(k)).map(aeLoad));await aeDrumsReady(false);
  if(!alive())return;
  if(!AE.vraw.at||!(AE.vraw.items||[]).length){aePrepCur('vocals');aeAuto('proposing anchors from the vocals…');await aeVocals()}
  if(!alive())return;
  // 2.20.0: the lyrics start now (they use the vocal proposals) and run alongside the drums and the suggestions
  let ly=null;
  if(AE.showLyr&&(!AE.lyr||!AE.lyr.lines||!aeLyrFresh())){aeAuto('finding the lyrics…');ly=aeLyrRun(null,null)}else{AE.lyrUsed=AE.lyrUsed||AE.showLyr;aeLyrInfo();aeDraw()}
  if(!AE.draw.at){aePrepCur('drums');aeAuto('proposing anchors from the drums'+(ly?' (lyrics alongside)…':'…'));await aeDrums(true)}
  if(!alive())return;
  if(!AE.info.suggest.at){aePrepCur('suggest');aeAuto('finding spots that need an anchor'+(ly?' (lyrics alongside)…':'…'));await aeFind()}
  if(ly){aePrepCur('lyrics');aeAuto('finding the lyrics…');await ly}
  if(alive())aeAuto('')}
 catch(e){if(alive())aeAuto('stopped: '+e.message)}}

// ---- 2.20.0: the prep progress pane (closes by itself when everything is ready)
function aePrepShow(){if(!$('#aeOv')||$('#aePrep'))return;const d=document.createElement('div');d.id='aePrep';
 d.style.cssText='position:absolute;right:16px;top:48px;z-index:60;background:var(--panel,#1b1d24);border:1px solid #b48cff;border-radius:8px;padding:10px 12px;min-width:320px;max-width:380px;box-shadow:0 4px 18px rgba(0,0,0,.45);font-size:13px;line-height:1.55';
 $('#aeOv').appendChild(d);aePrepRefresh()}
function aePrepCur(k){AE.prepCur=k;AE.prepCurT=Date.now();aePrepRefresh()}
function aeFmtS(s){s=Math.max(0,Math.round(s));return s<60?s+' s':Math.floor(s/60)+' min '+String(s%60).padStart(2,'0')+' s'}
async function aePrepRefresh(final){const d=$('#aePrep');if(!d||!AE.open)return;clearTimeout(AE.prepTm);const n=AE.name;let r;
 try{r=await api('/api/prep?name='+enc(n))}catch(e){AE.prepTm=setTimeout(()=>aePrepRefresh(),3000);return}
 if(!AE.open||AE.name!==n||!$('#aePrep'))return;
 const st=r.steps.filter(s=>!s.skip),cur=AE.prepCur,el=(Date.now()-(AE.prepCurT||Date.now()))/1000;
 const tot=st.reduce((a,s)=>a+s.est,0)||1;
 const left=st.filter(s=>!s.done).reduce((a,s)=>a+(s.key===cur?Math.max(2,s.est-el):s.est),0);
 const pct=Math.max(0,Math.min(100,Math.round(100*(1-left/tot))));
 if(st.every(s=>s.done)){d.innerHTML='<b>✓ The editor is ready</b>';setTimeout(()=>{const x=$('#aePrep');if(x)x.remove()},1500);return}
 const busy=AE.autoBusy||cur==='audio';
 d.innerHTML=`<div style="display:flex;justify-content:space-between;gap:10px;align-items:baseline"><b>Getting the editor ready</b><span class="kv">${pct} %${busy?' · about '+aeFmtS(left)+' left':''}</span></div>
 <div style="height:5px;background:rgba(255,255,255,.12);border-radius:3px;margin:6px 0 8px"><div style="height:100%;width:${pct}%;background:#b48cff;border-radius:3px;transition:width .5s"></div></div>`+
  st.map(s=>`<div>${s.done?'<span style="color:#6c6">✓</span>':s.key===cur&&busy?'<span style="color:#b48cff">●</span>':'<span class="kv">○</span>'} <span style="${s.done?'opacity:.6':''}">${esc(s.label)}</span>${s.done?'':` <span class="kv">${s.key===cur&&busy?'running · ':''}~${aeFmtS(s.est)}</span>`}</div>`).join('')+
  (final||!busy?`<div class="kv" style="margin-top:6px">${st.filter(s=>!s.done).length} step(s) were not made: see the job log, or use their buttons. <a href="#" onclick="event.preventDefault();$('#aePrep').remove()">Close</a></div>`
   :`<div class="kv" style="margin-top:6px">You can already work in the editor.${r.steps.some(s=>s.skip)?' Steps that this song or your set-up does not support are skipped.':''}</div>`);
 if(final||!busy){AE.prepTm=setTimeout(()=>{const x=$('#aePrep');if(x)x.remove()},8000);return}
 AE.prepTm=setTimeout(()=>aePrepRefresh(),1500)}

// ---- 2.15.1: Redo lyrics (every line placed again, with the current anchors and proposals)
function aeLyrRedo(){if(AE.lyrBusy)return toast('The lyrics are being placed already');AE.showLyr=true;const c=$('#aeLyr');if(c)c.checked=true;aeLyrRun(null,(AE.lyr&&AE.lyr.mode)||'est')}


// ---- 2.16.0: Vocals / Drums on each track (neither = full mix), the chart's beats, the drum hits and the
// drums readout at the playhead, anchors proposed from the drums
const AE_MIXN={song:'full mix',vocals:'vocals',drums:'drums',vocdrums:'vocals + drums',video:'full mix',videovocals:'vocals',videodrums:'drums',videovocdrums:'vocals + drums'};
function aeMixHtml(s){const k=s==='s'?AE.track:AE.vtrack;const v=/voc/.test(k),d=/drums/.test(k);
 return `<label class="kv" title="play and draw only the singing (both ticked: vocals and drums)"><input type="checkbox" id="aeMx_${s}_v" ${v?'checked':''} onchange="aeMix('${s}')"> vocals</label><label class="kv" title="play and draw only the drums"><input type="checkbox" id="aeMx_${s}_d" ${d?'checked':''} onchange="aeMix('${s}')"> drums</label>`}
async function aeMix(s){const v=$('#aeMx_'+s+'_v').checked,d=$('#aeMx_'+s+'_d').checked;const pre=s==='s'?'':'video';
 const key=v&&d?pre+'vocdrums':v?pre+'vocals':d?pre+'drums':(s==='s'?'song':'video');
 const need=key==='song'||key==='video'?[]:v&&d?[pre+'vocals',pre+'drums']:[key];
 try{for(const k of need){if(!AE.buf[k]){if(!AE.files.includes(k))await aeExtra('vocals',k);await aeLoad(k)}}if(v&&d)aeCombo(key,need[0],need[1])}
 catch(e){const c=$('#aeMx_'+s+'_'+(d?'d':'v'));if(c)c.checked=false;return toast(esc(e.message),{bad:true})}
 if(s==='s')AE.track=key;else AE.vtrack=key;if(need.some(k=>/drums/.test(k)))aeDrumsReady(true);aeDraw();if(AE.playing)aePlay()}
function aeCombo(key,a,b){if(AE.buf[key])return;const A=AE.buf[a],B=AE.buf[b];const n=Math.max(A.length,B.length);
 const buf=new AudioBuffer({length:n,numberOfChannels:1,sampleRate:A.sampleRate});const x=buf.getChannelData(0),xa=A.getChannelData(0),xb=B.getChannelData(0);
 let m=0;for(let i=0;i<n;i++){const v=(i<xa.length?xa[i]:0)+(i<xb.length?xb[i]:0);x[i]=v;const q=Math.abs(v);if(q>m)m=q}if(m>0){const g=0.9/m;for(let i=0;i<n;i++)x[i]*=g}
 AE.buf[key]=buf;AE.pk[key]=aePeaks(x)}
// the drum tracks loaded and their hits found (once); quiet: no toast when they are missing
async function aeDrumsReady(loud){if(!(S.feat||{}).sep&&!AE.files.includes('videodrums'))return;const n=AE.name;try{
  for(const k of ['videodrums','drums']){if(!AE.files.includes(k))await aeExtra('vocals',k)}
  await Promise.all(['videodrums','drums'].filter(k=>AE.files.includes(k)).map(aeLoad))}catch(e){if(loud)toast(esc(e.message),{bad:true});return}
 if(!AE.open||AE.name!==n)return;for(const k of ['videodrums','drums'])if(AE.buf[k]&&!AE.envD[k])AE.envD[k]=aeOnsetEnv(AE.buf[k].getChannelData(0),AE.buf[k].sampleRate);
 if(AE.envD.videodrums&&!AE.vhits)AE.vhits=aeHits(AE.envD.videodrums);if(AE.envD.drums&&!AE.shits)AE.shits=aeHits(AE.envD.drums);AE.bRead=null;aeDraw()}
// drum hits: 10 ms log-energy rises, scaled, lightly smoothed (as vocal_propose.onset_env)
function aeOnsetEnv(x,sr){const hop=Math.round(sr/100),n=Math.floor(x.length/hop);const e=new Float64Array(n);
 for(let i=0;i<n;i++){let s=0;const o=i*hop;for(let j=0;j<hop;j++){const v=x[o+j];s+=v*v}e[i]=Math.log10(s/hop+1e-8)}
 const o=new Float64Array(n);for(let i=1;i<n;i++)o[i]=Math.max(0,e[i]-e[i-1]);const srt=Array.from(o).sort((a,b)=>a-b);const hi=Math.max(srt[Math.floor(n*0.995)]||1e-6,1e-6);
 const K=[];let ks=0;for(let k=-6;k<=6;k++){const w=Math.exp(-0.5*(k/1.5)**2);K.push(w);ks+=w}
 const out=new Float32Array(n);for(let i=0;i<n;i++){let s=0;for(let k=-6;k<=6;k++){const j=i+k;if(j>=0&&j<n)s+=o[j]*K[k+6]}out[i]=Math.min(1.5,s/ks/hi)}return out}
function aeHits(env){const h=[];let last=-1e9;const s=Array.from(env).sort((a,b)=>a-b);const th=Math.max(0.08,0.6*(s[Math.floor(s.length*0.99)]||0));for(let i=1;i<env.length-1;i++){if(env[i]>=th&&env[i]>=env[i-1]&&env[i]>env[i+1]&&i-last>=7){h.push(i/100);last=i}}return h}
// the delay the anchors give at song time t (constant beyond the first and last); without anchors: the track's
function aeDelayAt(t){const A=AE.anchors;if(!A.length)return AE.d;if(t<=A[0].t)return A[0].delay_ms;if(t>=A[A.length-1].t)return A[A.length-1].delay_ms;
 let lo=0,hi=A.length-1;while(hi-lo>1){const m=(lo+hi)>>1;if(A[m].t<=t)lo=m;else hi=m}const a=A[lo],b=A[hi];return a.delay_ms+(b.delay_ms-a.delay_ms)*(t-a.t)/(b.t-a.t)}
// 2.16.3: one lane's bar/beat grid with bar numbers. warp: the video lane, where each beat sits where the anchors put it
function aeBeatLane(g,W,y,h,t0,pps,warp,rgb,ly){const B=AE.beats;if(!B.length)return;const t1=t0+W/pps;
 const bw=B.length>8?(B[B.length-1][0]-B[0][0])/B.length*pps:99;const showBeat=bw>=6;let lastLab=-1e9;
 g.font='10px '+(getComputedStyle(document.body).getPropertyValue('--fm')||'monospace');
 for(const [t,bar,beat] of B){if(t<t0-2||t>t1+2)continue;if(beat!==1&&!showBeat)continue;const one=beat===1;
  if(!one&&bw<6)continue;if(one&&bw*4<5&&bar%4!==1)continue;
  const x=(t+(warp?(aeDelayAt(t)-AE.d)/1000:0)-t0)*pps;g.strokeStyle=`rgba(${rgb},${one?(warp?.45:.38):(warp?.16:.14)})`;g.beginPath();g.moveTo(x+.5,y);g.lineTo(x+.5,y+h);g.stroke();
  if(one&&x>lastLab+26&&x>=0&&x<=W){g.fillStyle=`rgba(${rgb},.6)`;g.fillText(String(bar),x+2,y+ly);lastLab=x}}}
function aeDrawBeats(g,W,yS,yV,yA){if(!AE.showBeats)return;const pps=AE.pps,t0=AE.t0;
 if(AE.beats.length){aeBeatLane(g,W,yS,AE_TH,t0,pps,false,'230,233,239',AE_TH-18);aeBeatLane(g,W,yV,AE_TH,t0,pps,true,'255,210,150',AE_TH-18);
  if(yA!=null)aeBeatLane(g,W,yA,AE_TP,t0,pps,false,'226,213,255',30)}
 // drum hits: short ticks along the bottom of each track (only when zoomed in enough to tell them apart)
 if(W/pps>40)return;
 const tick=(arr,off,y,colr)=>{if(!arr)return;g.fillStyle=colr;let lo=0,hi=arr.length;const ta=t0+off-0.1;while(lo<hi){const m=(lo+hi)>>1;if(arr[m]<ta)lo=m+1;else hi=m}
  for(let i=lo;i<arr.length;i++){const x=(arr[i]-off-t0)*pps;if(x>W+2)break;g.fillRect(x-.5,y+AE_TH-9,2,8)}};
 tick(AE.shits,0,yS,'rgba(232,197,71,.85)');tick(AE.vhits,AE.d/1000,yV,'rgba(232,197,71,.85)')}
// the playhead's bar and beat; how early or late the video's drums are against the song's there
function aeBeatInfo(){const el=$('#aeBeatInfo');if(!el)return;let s='';const B=AE.beats||[];
 if(B.length&&AE.ph>=B[0][0]){let lo=0,hi=B.length;while(hi-lo>1){const m=(lo+hi)>>1;if(B[m][0]<=AE.ph)lo=m;else hi=m}s=`bar ${B[lo][1]} beat ${B[lo][2]}`}
 const now=performance.now();const key=Math.round(AE.ph*4)+':'+AE.d.toFixed(1)+':'+AE.anchors.length;
 if(AE.envD.drums&&AE.envD.videodrums&&(AE.bRead==null||AE.bRead.key!==key)&&now-AE.bReadT>150){AE.bReadT=now;AE.bRead=Object.assign({key},aeDrumOff(AE.ph,AE.d/1000))}
 const r=AE.bRead;let dr='';const sb=$('#aeB_snap');
 if(r&&r.d!=null){const off=(r.d-AE.d/1000)*1000;dr=r.sure?(Math.abs(off)<8?'drums line up':`video drums ${Math.abs(off).toFixed(0)} ms ${off>0?'late':'early'}`):'drums: unclear here'}
 else if(AE.envD.videodrums&&AE.envD.drums)dr='drums: too few hits here';
 if(sb)sb.style.display=r&&r.sure&&Math.abs((r.d-AE.d/1000)*1000)>=8?'':'none';
 el.textContent=[s,dr].filter(Boolean).join(' · ')}
// as vocal_propose.drum_local: 5 s of the song's drums around t, stretched by the anchors' local speed, looked
// for in the video's within 150 ms either side of the delay d (s)
function aeDrumOff(t,d){const fs=AE.envD.drums,fv=AE.envD.videodrums;const i0=Math.round((t-2.5)*100),i1=Math.round((t+2.5)*100);
 if(i0<0||i1>fs.length)return {d:null};let mean=0,cnt=0;for(let i=i0;i<i1;i++){mean+=fs[i];if(fs[i]>0.3)cnt++}mean/=(i1-i0);if(cnt<6)return {d:null};
 const slope=(aeDelayAt(t+2.5)-aeDelayAt(t-2.5))/5000;const m=Math.max(10,Math.round((i1-i0)*(1+slope)));
 const a=new Float64Array(m);let na=0;for(let k=0;k<m;k++){const p=i0+k*(i1-i0-1)/(m-1);const j=Math.floor(p),f=p-j;a[k]=fs[j]*(1-f)+(fs[Math.min(j+1,fs.length-1)]||0)*f}
 let am=0;for(let k=0;k<m;k++)am+=a[k];am/=m;for(let k=0;k<m;k++){a[k]-=am;na+=a[k]*a[k]}na=Math.sqrt(na)+1e-9;if(na<0.03*Math.sqrt(m))return {d:null};
 const vc=(t+d)*100,lo=Math.round(vc-m/2-15),hi=Math.round(vc+m/2+15);if(lo<0||hi+1>fv.length)return {d:null};
 const r=[];for(let L=lo;L+m<=hi+1;L++){let s=0,s1=0,s2=0;for(let k=0;k<m;k++){const v=fv[L+k];s+=a[k]*v;s1+=v;s2+=v*v}const vr=Math.max(s2-s1*s1/m,1e-9);r.push(s/(na*Math.sqrt(vr)))}
 let j=0;for(let k=1;k<r.length;k++)if(r[k]>r[j])j=k;let r2=-1;for(let k=0;k<r.length;k++)if(Math.abs(k-j)>6&&r[k]>r2)r2=r[k];
 return {d:(lo+j+m/2)/100-t,r:r[j],sure:r[j]>=0.45&&r[j]-r2>=0.08}}
function aeSnapDrums(){const r=AE.bRead;if(!r||!r.sure)return;AE.d=Math.round(r.d*10000)/10;aeDraw();if(AE.playing)aePlay();toast(`Video track moved to ${AE.d.toFixed(1)} ms by the drums (press A to set an anchor)`)}
// proposals from both sources in one list
function aeMergeProps(){const v=AE.vraw||{items:[]},d=AE.draw||{items:[]};
 // 3.9.0: lines left blank (nothing fit well) come with their best guess: shown only with "show low-confidence", never confident
 AE.vocal=Object.assign({},v,{items:[...(v.items||[]).map(x=>Object.assign({},x,{src:'vocals'})),...(v.blank||[]).map(x=>Object.assign({},x,{src:'vocals',blank:true,confident:false})),...(d.items||[]).map(x=>Object.assign({},x,{src:'drums'}))].sort((a,b)=>a.t-b.t)})}
function aeDrumInfo(){const el=$('#aeDInfo2');if(!el)return;const d=AE.draw||{};
 el.textContent=d.at?`Drums: proposed ${ago(d.at)} from ${d.base||0} anchor(s) and confident vocal proposal(s); ${d.lines||0} spot(s) tried in ${d.lines_from||'the gaps'}, ${(d.items||[]).length} placed`+(d.song_drums==='separated'?' (the song\'s drums were separated: the chart has no real drums stem)':'')+(d.note?` · ${d.note}`:''):''}
async function aeDrums(quiet){const n=AE.name;const at0=(AE.draw||{}).at;
 try{await start('anchor-drums',n,()=>api('/api/action',{name:n,action:'anchor-drums'}))}catch(e){return}
 for(let k=0;k<900&&AE.open&&AE.name===n;k++){await new Promise(r=>setTimeout(r,quiet?700:2000));let r;try{r=await api('/api/anchors?name='+enc(n))}catch(e){continue}
  if(r.drum&&r.drum.at&&r.drum.at!==at0){const o_=(AE.draw||{}).items||[];AE.draw=r.drum;aeMergeProps();anPropsArrived('drums',o_,r.drum.items||[]);const b=document.querySelector('#aeOv button[data-act="anchor-drums"]');if(b){b.dataset.label='Propose from drums again';if(!b.disabled)b.textContent='Propose from drums again'}
   aeLists();aeDraw();const all=aeVAll().filter(x=>x.p.src==='drums');if(!quiet||all.length)toast(r.drum.note?`Drums: ${esc(r.drum.note)}`:`${pl(all.length,'anchor')} proposed from the drums, ${all.filter(x=>x.conf&&!x.near).length} confident`);return}
  const j=S.jobs.find(x=>x.song===n&&/Propose anchors from drums/.test(x.label)&&(x.status==='failed'||x.status==='stopped'));if(j&&j.ended&&j.ended*1000>Date.now()-k*2000-5000){if(!quiet)aeVocFail(j);return}}}

// ---- 2.16.1: the proposals follow the anchors: 2 s after the last set / move / delete / keep, the vocal and drum
// proposals are made again in the background with the current anchors (seconds: the separations are kept).
// Playback is never touched; the diamonds just change. Runs again once at the end if anchors changed meanwhile.
function aeReprop(){if(!AE.open||AE.simple)return;clearTimeout(AE.propT);AE.propT=setTimeout(aeRepropRun,2000)}
async function aeRepropRun(){const n=AE.name,alive=()=>AE.open&&AE.name===n;if(!alive())return;
 const voc=AE.info.vocal_part&&(AE.vraw||{}).at,dr=(AE.draw||{}).at||AE.files.includes('videodrums');if(!voc&&!dr)return;
 if(AE.propBusy||AE.autoBusy){AE.propAgain=true;return}AE.propBusy=true;
 try{do{AE.propAgain=false;aeAuto('updating the proposals with your anchors…');const t=performance.now();
   if(voc)await aeVocals(true);if(!alive())return;if(dr)await aeDrums(true);if(!alive())return;
   AE.propMs=Math.round(performance.now()-t);aeAuto('')}while(AE.propAgain&&alive())}
 catch(e){if(alive())aeAuto('')}finally{AE.propBusy=false}}
