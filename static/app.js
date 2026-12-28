// RhythmSync GUI 2 - test build 3 front end.
'use strict';
const S={view:'home',filter:'all',sel:null,songs:[],song:null,jobs:[],now:Date.now()/1000,jsel:null,at:null,
  pending:{},prevStatus:{},showLog:false,lq:null,lqi:0,lqs:0,lqSpot:false,tick:new Set(),lastTick:null};
const $=s=>document.querySelector(s);
const $$=s=>[...document.querySelectorAll(s)];
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
// a value inside the code of onclick="...": esc alone is not enough there (the browser undoes it before running the code)
const jsq=v=>esc(JSON.stringify(v));
const enc=encodeURIComponent;
async function api(p,b){const r=await fetch(p,b?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}:{});let j={};try{j=await r.json()}catch(e){}if(!r.ok)throw new Error(j.error||('HTTP '+r.status));return j}
const mmss=s=>s==null||isNaN(s)?'':`${Math.floor(s/60)}:${String(Math.floor(s%60)).padStart(2,'0')}`;
const dur=s=>s==null?'':s<60?`${Math.round(s)} s`:`${Math.floor(s/60)}:${String(Math.round(s%60)).padStart(2,'0')}`;
// 2.17.0: a clock time people can tell apart ("9:14 PM", "yesterday 8:02 PM", "Dec 12, 8:02 PM")
function when(t){if(!t)return'';const d=new Date(t*1000),n=new Date();const hm=d.toLocaleTimeString([],{hour:'numeric',minute:'2-digit'});
 const day=x=>new Date(x.getFullYear(),x.getMonth(),x.getDate()).getTime();const dd=Math.round((day(n)-day(d))/864e5);
 return dd===0?'today '+hm:dd===1?'yesterday '+hm:d.toLocaleDateString([],{month:'short',day:'numeric'})+', '+hm}
// 2.17.0: the song panel's Last action: the newest real action (not previews / proposals / searches) and, when it is
// older, the newest Sync and anchor repair, each with its result and clock time, so an old refusal is not taken for a new one
const LA_MAIN=/^(Sync|Repair|Fix|Trim|Verify|Check|Undo|Download|Convert|Remove the cover|Use |Finish|Guided|Ear:|Move to No-video|Set the video aside|Bring video back|Measure|Apply)/i;
const LA_BAD=/refus|not repaired|not used|fail|undone|worse|stuck|your ear|did not|error/i;
function lastActs(s){const H=(s.history||[]).filter(h=>LA_MAIN.test(h.job||''));if(!H.length)return'';const top=H[H.length-1];const rows=[top];
 for(const re of [/^Sync/i,/^Repair with anchors/i]){const x=[...H].reverse().find(h=>re.test(h.job));if(x&&!rows.includes(x))rows.push(x)}
 const res=h=>{const t=(h.last||'').trim();const bad=h.status==='failed'||h.status==='stopped'||LA_BAD.test(t);return `<span style="color:${bad?'var(--bad)':'var(--ok)'}">${esc(h.status==='done'?(t||'done'):h.status+(t?': '+t:''))}</span>`};
 const tb=top.status==='failed'||top.status==='stopped'||LA_BAD.test(top.last||'');
 return `<div class="kv${tb?'':' adv'}" style="margin:6px 0;line-height:1.6">${rows.map((h,i)=>`${i?'<span class="muted">Earlier</span>':'<b>Last action</b>'} <b>${esc(h.job)}</b>: ${res(h)} <span class="mono muted">· ${when(h.at)}</span>`).join('<br>')}</div>`}
// 2.17.0: Why unverified: every Poor / Unverified song in Working with the reason in plain words
const WHY_K={take:'Different recording',speed:'Different speed',refused:'Sync could not set a delay',beat:'Maybe one beat off',few:'Too little to measure',anchored:'Lined up by hand',noaudio:'No sound in the video',stuck:'Other',misses:"Doesn't line up"};
async function renderWhy(){let r;try{r=await api('/api/why')}catch(e){$('#main').innerHTML=`<div class="card">${esc(e.message)}</div>`;return}
 if(S.view!=='why')return;S.whyRows=r.rows;S.whySort=S.whySort||'reason';drawWhy()}
function drawWhy(){const R=S.whyRows||[];const cnt={};R.forEach(x=>x.reasons.forEach(z=>cnt[z.k]=(cnt[z.k]||0)+1));const f=S.whyF;
 let rows=R.filter(x=>!f||x.reasons.some(z=>z.k===f));const key={song:x=>(x.artist+' '+x.title).toLowerCase(),verdict:x=>String(900-((x.score&&x.score.rank)||0))+' '+x.windows,reason:x=>WHY_K[x.reasons[0].k]+x.artist,checked:x=>-(x.checked||0)}[S.whySort];
 rows=rows.slice().sort((a,b)=>{const p=key(a),q=key(b);return p<q?-1:p>q?1:0});
 const th=(k,l)=>`<th style="cursor:pointer" onclick="S.whySort='${k}';drawWhy()">${l}${S.whySort===k?' ▾':''}</th>`;
 $('#main').innerHTML=`<div class="card"><div style="display:flex;align-items:baseline;gap:10px"><h2>Problem songs</h2><span class="muted">${pl(R.length,'song')} with 1 or 2 stars, or not verified (?)</span></div>
 <p class="kv">Why the check could not confirm each song. Some of these may be in sync all the same, above all videos with a different recording and songs you lined up by hand: watch the preview to decide. Click a reason to show only those songs.</p>
 <div class="row-btns"><button class="btn sm ${f?'':'primary'}" onclick="S.whyF=null;drawWhy()">All (${R.length})</button>${Object.keys(WHY_K).filter(k=>cnt[k]).map(k=>`<button class="btn sm ${f===k?'primary':''}" onclick="S.whyF='${k}';drawWhy()">${WHY_K[k]} (${cnt[k]})</button>`).join('')}<span class="spacer"></span>${abtn('verify-all','Check all songs again','sm','',"start('verify-all','',()=>api('/api/verify',{all:true}))")}</div>
 <table class="tbl"><thead><tr>${th('song','Song')}${th('verdict','Check')}${th('reason','Why')}${th('checked','Checked')}<th></th></tr></thead><tbody>
 ${rows.map(x=>`<tr><td><b>${esc(x.title)}</b><div class="kv">${esc(x.artist)}</div></td><td>${pill(x.score||x.verdict)} <span class="mono kv">${esc(x.windows||'')}</span>${x.ear?' <span class="badge b-good">sounds right ✓</span>':''}</td>
 <td style="font-size:13px">${x.reasons.map((z,i)=>`<div${i?' class="kv"':''}><b>${esc(WHY_K[z.k]||z.k)}</b>: ${esc(z.txt)}</div>`).join('')}</td><td class="kv mono">${x.checked?when(x.checked):''}</td>
 <td style="white-space:nowrap"><button class="btn sm" onclick="go('work',${jsq(x.name)})">Open</button></td></tr>`).join('')||'<tr><td colspan="5" class="kv">No problem songs. Songs that Sync could not get right show up here.</td></tr>'}</tbody></table></div>`}
function ago(t){if(!t)return'';const d=Date.now()/1000-t;if(d<90)return'just now';if(d<3600)return Math.round(d/60)+' min ago';if(d<86400)return Math.round(d/3600)+' h ago';return new Date(t*1000).toLocaleDateString()}
const gb=b=>b>=1e9?(b/1e9).toFixed(1)+' GB':(b/1e6).toFixed(0)+' MB';
const pl=(n,w)=>`${n} ${w}${n===1?'':'s'}`;
// what each verdict means, shown wherever the word is
const VWHAT={Excellent:'The video lines up with the whole song.',Good:'The video lines up with nearly the whole song.',Fair:'Most of the song lines up. Watch the preview to decide.',Poor:'Much of the song doesn\'t line up.',Unverified:'It could not be measured. Watch the preview to decide.'};
function pill(v){   // gui3.js draws a score object as stars
 const k=v?v.replace(' ',''):'none';return `<span class="pill p-${k}" title="${esc(VWHAT[v]||'')}">${esc(v||'Not checked')}</span>`}
function tagHtml(t){if(!t)return'';const c=t==='refused'?'refused':'rule';return `<span class="badge b-${c}">${esc(t)}</span>`}
function toast(t,opts={}){const d=document.createElement('div');d.className='toast'+(opts.click?' click':'')+(opts.bad?' bad':'');d.innerHTML=t;if(opts.click)d.onclick=()=>{opts.click();d.remove()};$('#toasts').appendChild(d);setTimeout(()=>d.remove(),opts.ms||(opts.click?9000:3200))}
function modal(html,buttons){return new Promise(res=>{$('#mbox').innerHTML=html+`<div class="row-btns" style="justify-content:flex-end;margin-top:14px">${buttons.map((b,i)=>`<button class="btn ${b.cls||''}" data-i="${i}">${esc(b.label)}</button>`).join('')}</div>`;$('#modal').hidden=false;$$('#mbox [data-i]').forEach(x=>x.onclick=()=>{$('#modal').hidden=true;res(buttons[+x.dataset.i].value)})})}
const closeModal=()=>{$('#modal').hidden=true};

// ---------------------------------------------------------------- navigation
function go(view,sel){if(sel!==undefined)S.sel=sel;const h='#'+view+(view==='work'&&S.sel?'/'+enc(S.sel):'');if(location.hash===h){S.view=view;render()}else location.hash=h}
function fromHash(){const h=decodeURIComponent(location.hash.slice(1));const [v,...rest]=h.split('/');S.view=v||'home';S.sel=S.view==='work'&&rest.length?rest.join('/'):(S.view==='work'?null:S.sel)}
window.addEventListener('hashchange',()=>{fromHash();render()});
async function render(){crumbs();try{({home:renderHome,work:renderWork,listen:renderListen,finish:renderFinish,cleanup:renderCleanup,summaries:renderSummaries,why:renderWhy}[S.view]||renderHome)()}catch(e){$('#main').innerHTML=`<div class="card">${esc(e.message)}</div>`}}

// ---------------------------------------------------------------- live job state (3a)
function jobsFor(song){return S.jobs.filter(j=>j.song===song&&(j.status==='queued'||j.status==='running'))}
function queuePos(j){return j.status==='queued'?(j.pos||null):null}
function ord(n){const s=['th','st','nd','rd'],v=n%100;return n+(s[(v-20)%10]||s[v]||s[0])}
// 2.5.0: Sync all / Verify all buttons follow their batch
function batchOf(act){const k=act==='sync-all'?'sync':act==='verify-all'?'verify':act==='search-all'?'search':null;return k&&S.queue?(S.queue.batches||[]).find(b=>b.kind===k):null}
function elapsed(j){return j.started?Math.max(0,S.now-j.started):0}
// remaining time: steps that only run "if still below Good" count towards the upper bound only
function remaining(j,upper){if(!j.plan)return null;let r=0;for(const p of j.plan){if(p.status==='pending'&&(upper||!p.cond))r+=p.est||0;else if(p.status==='running')r+=Math.max(5,(p.est||0)-(S.now-(p.started||S.now)))}return r}
function remTxt(j){const a=remaining(j),b=remaining(j,true);if(a==null)return'';return b>a+5?`about ${dur(a)} left (up to ${dur(b)} if it needs a fix or repair)`:`about ${dur(a)} left`}
function stepInfo(j){if(!j.plan)return{i:1,n:1,cur:null};const live=j.plan.filter(p=>p.status!=='skipped');const i=live.findIndex(p=>p.status==='running');const cur=live[i]||null;const nxt=live.slice(i+1).find(p=>p.status==='pending');return{i:i<0?live.filter(p=>p.status!=='pending').length:i+1,n:live.length,cur,next:nxt}}
function jobLabel(j){if(j.status==='queued'){const p=queuePos(j);return `Queued${p?', '+ord(p):''}`}const si=stepInfo(j);return `${si.cur?si.cur.title:j.label} · ${dur(elapsed(j))}`}
// buttons that start a job: data-act / data-song; their look follows the job queue
function abtn(act,label,cls,song,onclick){song=song??S.sel;return `<button class="btn ${cls||''}" data-act="${act}" data-song="${esc(song||'')}" data-label="${esc(label)}" onclick="${onclick}">${esc(label)}</button>`}
function liveButtons(){$$('button[data-act]').forEach(b=>{const song=b.dataset.song,act=b.dataset.act;const key=song+'|'+act;
 const j=S.jobs.find(x=>(x.song===song||(!song&&!x.song))&&x.act===act&&(x.status==='queued'||x.status==='running'));
 const bt=batchOf(act);if(bt){b.disabled=true;b.classList.add('busy');b.textContent=(act==='sync-all'?'syncing… ':act==='search-all'?'searching… ':'checking… ')+bt.left+' left';delete S.pending[key];return}
 if(S.pending[key]==='sending'&&!j){b.textContent=act==='sync-all'?'syncing…':act==='verify-all'?'checking…':'starting…';b.disabled=true;b.classList.add('busy');return}
 if(j){b.disabled=true;b.classList.add('busy');b.textContent=j.status==='queued'?`queued, ${queuePos(j)?ord(queuePos(j)):'waiting'}`:`${act==='search'?'Searching…':'Running'} ${dur(elapsed(j))}`;delete S.pending[key];return}
 if(S.pending[key]&&S.pending[key].startsWith('flash')){const ok=S.pending[key]==='flash-ok';b.classList.remove('busy');b.classList.add(ok?'flash-ok':'flash-bad');b.textContent=(ok?'✓ ':'✗ ')+b.dataset.label;return}
 b.classList.remove('busy','flash-ok','flash-bad');b.textContent=b.dataset.label;b.disabled=b.hasAttribute('data-off')})}
async function start(act,song,fn){const key=(song||'')+'|'+act;S.pending[key]='sending';liveButtons();try{const r=await fn();
 if(r&&r.cached){delete S.pending[key];S.showClip=r.cached;toast('This preview was made before: here it is');renderPanel();return}
 if(act==='ab'||act==='fullsong')S.showClip=null;await pollJobs();if(S.pending[key]==='sending'){delete S.pending[key];liveButtons()}}catch(e){delete S.pending[key];liveButtons();toast(esc(e.message),{bad:true})}}
function runbar(){const r=S.jobs.find(j=>j.status==='running');const q=S.jobs.filter(j=>j.status==='queued').length;const el=$('#runbar');
 $('#jobtxt').textContent=r||q?`${r?1:0} running · ${q} queued`:'no jobs running';$('#jobchip').classList.toggle('live',!!r);
 if(!r){el.hidden=true;return}el.hidden=false;const si=stepInfo(r);const rem=remaining(r);const tot=elapsed(r)+(rem||0);const pct=tot?Math.min(100,100*elapsed(r)/tot):0;
 const verb={sync:'Syncing',check:'Verifying',tool:r.label+':',download:'Downloading for',finish:'Finishing',cleanup:'Cleaning up'}[r.kind]||r.label;
 el.innerHTML=`<span class="spin"></span><span class="what">${esc(verb)} ${r.song?esc(r.song):''}</span>
 <span>${si.n>1?`step ${si.i} of ${si.n}: `:''}${esc(si.cur?si.cur.title:r.label)}</span>
 <span class="mono">${dur(elapsed(r))}${rem!=null?` · ${remTxt(r)}`:''}</span><span class="prog"><i style="width:${pct.toFixed(0)}%"></i></span>
 ${si.next?`<span class="muted">next step: ${esc(si.next.title)}</span>`:''}${queueLine()}
 <span class="sub" title="${esc(r.last)}">${esc(r.last)}</span><span class="spacer"></span>
 <button class="btn sm" onclick="S.jsel=${r.id};toggleTray(true)">${$('#tray').classList.contains('open')?'Hide log':'Show log'}</button><button class="btn sm danger" onclick="stopJob(${r.id})">Stop</button>`}
function liveRows(){$$('[data-next]').forEach(td=>{const n=td.dataset.next;const js=jobsFor(n);const tr=td.closest('tr');
 if(js.length){const j=js.find(x=>x.status==='running')||js[0];tr.classList.add('busy');const rem=remaining(j),tot=elapsed(j)+(rem||0);
  td.innerHTML=`<div class="live-st">${j.status==='running'?'● ':'◌ '}${esc(j.status==='running'?(stepInfo(j).cur?.title||j.label):j.label)}${j.status==='running'?' '+dur(elapsed(j)):' · queued'}${j.status==='running'&&tot?`<div class="bar2"><i style="width:${Math.min(100,100*elapsed(j)/tot).toFixed(0)}%"></i></div>`:''}</div>`}
 else if(tr.classList.contains('busy')){tr.classList.remove('busy');td.innerHTML=td.dataset.idle||''}})}
function liveSteps(){const box=$('#steps');if(!box||!S.song)return;const j=jobsFor(S.song.name).find(x=>x.kind==='sync');const plan=j?j.plan:(S.song.sync&&S.song.sync.plan);box.innerHTML=stepsHtml(plan,j)}
function stepsHtml(plan,j){if(!plan)return'<span class="muted" style="font-size:13px">Sync has not run on this song yet.</span>';
 const ic={done:'✓',running:'●',pending:'○',skipped:'–',failed:'✗',stopped:'■'};
 return `<ul class="steps">${plan.map(p=>`<li class="${p.status}"><span class="ic">${ic[p.status]||'○'}</span><span>${esc(p.title)}${p.result?` <span class="muted">— ${esc(p.result)}</span>`:''}</span><span class="rs">${p.status==='running'?dur(S.now-(p.started||S.now))+' / ~'+dur(p.est):p.secs!=null?dur(p.secs):p.status==='pending'?'~'+dur(p.est):''}</span></li>`).join('')}</ul>${j?'':`<div class="kv" style="margin-top:4px">Last Sync ${ago(S.song.sync&&S.song.sync.at)}</div>`}`}
function liveTray(){const jl=S.jobs.slice().reverse();const run=S.jobs.filter(j=>j.status==='running').length,q=S.jobs.filter(j=>j.status==='queued').length;
 $('#traysum').textContent=S.jobs.length?`${run} running · ${q} queued · ${S.jobs.filter(j=>j.status==='done').length} done`:'';
 if(!$('#tray').classList.contains('open'))return;
 const jle=$('#jlist'),jlh=queueBox()+jl.map(j=>`<div class="jrow ${S.jsel===j.id?'sel':''}" onclick="S.jsel=${j.id};pollJobs()"><span class="s s-${j.status}">${j.status}</span><div style="min-width:0"><div>${esc(j.label)}${j.status==='running'?` <span class="kv" style="color:var(--accent)">· ${esc(stepInfo(j).cur?.title||'')}</span>`:''}</div><div class="kv" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(j.song||'')}${j.summary?' · '+esc(j.summary):j.last?' · '+esc(j.last):''}</div></div></div>`).join('')||'<div class="jrow muted">No jobs yet.</div>';if(jle._h!==jlh){const st=jle.scrollTop;jle.innerHTML=jlh;jle._h=jlh;jle.scrollTop=st}}
async function trayLog(){if(!$('#tray').classList.contains('open'))return;if(S.jsel==null&&S.jobs.length)S.jsel=(S.jobs.find(j=>j.status==='running')||S.jobs[S.jobs.length-1]).id;if(S.jsel==null)return;
 try{const j=await api('/api/job?id='+S.jsel);$('#jtitle').textContent=`${j.label}${j.song?' · '+j.song:''}`;const pre=$('#jlog');const lg=j.log||'';if(pre._t!==lg||pre._id!==S.jsel){const atEnd=pre._id!==S.jsel||pre.scrollTop+pre.clientHeight>=pre.scrollHeight-20;const st=pre.scrollTop;pre.textContent=lg;pre._t=lg;pre._id=S.jsel;pre.scrollTop=atEnd?pre.scrollHeight:st}$('#jstop').disabled=!(j.status==='running'||j.status==='queued')}catch(e){}}
async function panelLog(){const pre=$('#plog');if(!pre||!S.sel)return;try{const r=await api('/api/song-log?name='+enc(S.sel));const lg=r.log||'(nothing has run on this song since RhythmSync was started)';if(pre._t!==lg){const atEnd=pre.scrollTop+pre.clientHeight>=pre.scrollHeight-20;const st=pre.scrollTop;pre.textContent=lg;pre._t=lg;pre.scrollTop=atEnd?pre.scrollHeight:st}}catch(e){}}
function toggleTray(force){const t=$('#tray');if(force===true&&t.classList.contains('open')){t.classList.remove('open')}else t.classList.toggle('open',force===true?true:undefined);runbar();liveTray();trayLog()}
async function stopJob(id){if(id==null)return;await api('/api/stop',{id});toast('Stopping…');pollJobs()}
function onFinished(j){// result highlight + click-to-jump toast
 if(j.status==='done'&&/^Preparing a hard song/.test(j.label))return;   // nobody asked for it: no message
 const ok=j.status==='done';const key=(j.song||'')+'|'+j.act;S.pending[key]=ok?'flash-ok':'flash-bad';setTimeout(()=>{if(S.pending[key]&&S.pending[key].startsWith('flash'))delete S.pending[key];liveButtons()},1600);
 if(j.song){const row=document.querySelector(`tr[data-name="${CSS.escape(j.song)}"]`);if(row){row.classList.remove('flash');void row.offsetWidth;row.classList.add('flash')}}
 const txt=`<b>${esc(j.label)}</b>${j.song?' · '+esc(j.song):''}<br>${ok?'':'<span style="color:var(--bad)">'+esc(j.status)+'</span> '}${esc(j.summary||j.last||'')}`;
 if(j.song&&!(S.view==='work'&&S.sel===j.song))toast(txt,{click:()=>{S.sel=j.song;go('work',j.song)},bad:!ok});else toast(txt,{bad:!ok})}
let lastSig='';
async function pollJobs(){let r;try{r=await api('/api/jobs')}catch(e){return}S.jobs=r.jobs;S.now=r.now;S.clipStatus=r.clips;S.bg=r.bg;S.queue=r.queue;drawBg();S.bgprep=r.bgprep;S.feat=r.features||{};document.body.classList.toggle('no-sep',!S.feat.sep);drawPrep();pringTick();if(window.gaJobs)gaJobs(S.jobs,r.now);if(window.addTick)addTick(r);if(window.updTick)updTick(r.upd);if(window.sepTick)sepTick(r.sepset);
 for(const j of S.jobs){const p=S.prevStatus[j.id];if(p&&p!==j.status&&(j.status==='done'||j.status==='failed'||j.status==='stopped'))onFinished(j);S.prevStatus[j.id]=j.status}
 runbar();liveButtons();liveRows();liveSteps();liveTray();
 const sig=S.jobs.map(j=>j.id+j.status).join();if(sig!==lastSig){const first=!lastSig;lastSig=sig;if(!first)refreshView()}}
async function refreshView(){if(S.view==='work')renderWork();else if(S.view==='home')renderHome();else if(S.view==='listen')loadListen(false);else if(S.view==='cleanup')renderCleanup();else if(S.view==='finish'){renderFinish();navSongs(true)}else if(S.view==='why')renderWhy()}
setInterval(pollJobs,1000);setInterval(()=>{trayLog();if(S.showLog)panelLog()},2000);

// ---------------------------------------------------------------- home
// the one thing to do next, for the Overview's main button
function homeNext(n,c){const b=(l,f)=>`<button class="btn primary" onclick="${f}">${l}</button>`;
 if(!n)return['<b>Start here:</b> add a few songs. You can also drop song folders on this window.',b('Add songs','addSongs()')];
 if(c.novideo)return[`<b>Next:</b> ${pl(c.novideo,'song')} without a video.`,b('Find a video',"S.filter='novideo';go('work')")];
 if(c.needs)return[`<b>Next:</b> ${pl(c.needs,'song')} to sync.`,b('Sync',"S.filter='needs';go('work')")];
 if(c.ear)return[`<b>Next:</b> ${pl(c.ear,'song')} the check wasn't sure about. Watch a few seconds and decide.`,b('Listen',"go('listen')")];
 if(c.ready)return[`<b>Next:</b> ${pl(c.ready,'song')} in sync and ready to finish.`,b('Finish',"S.finNames=null;go('finish')")];
 return["<b>All done.</b> Move the finished songs to your game's songs folder, or add more here.",b('Add songs','addSongs()')]}
async function renderHome(){const h=await api('/api/home');if(S.view!=='home')return;const c=h.counts||{},t=Math.max(1,h.songs);
const nx=homeNext(h.songs,c);const seg=(n,col)=>n?`<div style="width:${100*n/t}%;background:${col}"></div>`:'';
$('#main').innerHTML=`<div class="homegrid">
<div class="card"><div style="display:flex;align-items:baseline;gap:10px"><h2>Working folder</h2><span class="spacer"></span><span class="mono muted">${pl(h.songs,'song')}</span></div>
<div class="mono muted" style="margin-top:4px">${esc(h.working)}</div>
<div class="bar">${seg(c.novideo,'var(--info)')}${seg(c.needs,'var(--accent)')}${seg(c.ear,'var(--warn)')}${seg(c.ready,'var(--ok)')}${seg(c.done,'#4fc4b5')}</div>
<div class="legend"><span><i style="background:var(--info)"></i>Find a video <b class="mono">${c.novideo||0}</b></span><span><i style="background:var(--accent)"></i>Sync <b class="mono">${c.needs||0}</b></span><span><i style="background:var(--warn)"></i>Listen <b class="mono">${c.ear||0}</b></span><span><i style="background:var(--ok)"></i>Finish <b class="mono">${c.ready||0}</b></span><span><i style="background:#4fc4b5"></i>Finished <b class="mono">${c.done||0}</b></span></div>
<div style="margin-top:14px;display:flex;gap:10px;align-items:center;flex-wrap:wrap"><b style="font-size:13px">Video type</b><span class="seg" role="group" aria-label="Video type">${VT.map(([k,l])=>`<button class="${h.video_type===k?'on':''}" aria-pressed="${h.video_type===k}" onclick="setVideoType('${k}')">${l}</button>`).join('')}</span><span class="kv">For new downloads and repairs: ${VT.find(x=>x[0]===h.video_type)[2]}.</span></div>
<div class="nextup" style="margin-top:18px"><div style="margin-bottom:10px;font-size:14.5px">${nx[0]}</div><div class="row-btns">${nx[1]}${h.songs?`<button class="btn" onclick="S.filter='all';go('work')">All songs</button>${nx[1].includes('addSongs')?'':'<button class="btn" onclick="addSongs()">Add songs</button>'}`:''}<button class="btn" onclick="openFolder()">Open the folder</button></div></div>
${h.cleanup.n?`<div class="infobox" style="margin-top:16px;font-size:13px">Leftovers: <b>${gb(h.cleanup.bytes)}</b> in ${pl(h.cleanup.n,'item')} (backups and previews) can be cleared, ${gb(h.cleanup.safe_bytes)} of it without losing Undo. <a href="#cleanup">Open cleanup</a></div>`:''}
${(h.summaries||[]).length?`<div class="sec"><h3>Recent reports</h3>${h.summaries.slice().reverse().map(s=>`<div class="kv" style="padding:3px 0">${sumTitle(s)} · ${sumLine(s)} <a href="#summaries">details</a></div>`).join('')}</div>`:''}</div>
<div class="card"><h2>How it works</h2><ol class="howto">
<li><b>Add songs.</b> Press Add songs, or drop song folders or Rock Band CONs on this window. RhythmSync works on copies, so your originals stay as they are.</li>
<li><b>Find a video</b> for the songs that have none. It searches YouTube and you pick one.</li>
<li><b>Sync.</b> It works out when the video has to start and checks the whole song.</li>
<li><b>Listen</b> to the ones it isn't sure about, and say if they look right.</li>
<li><b>Finish.</b> It trims the video, removes its sound and clears the leftovers, all inside the song's own folder. For a CON it makes the video beside it.</li>
<li><b>Move</b> the finished song folders to your game's songs folder, then rescan songs in the game.</li></ol>
<div class="kv"><a href="/setup">Settings and folder</a></div></div></div>`}
function openFolder(n){api('/api/open-folder',n?{name:n}:{}).catch(e=>toast(esc(e.message),{bad:true}))}
const sumTitle=s=>({finish:'Finish report',sync:'Sync report',search:'Video search report'})[s.kind]||'Check report';
const sumLine=s=>[pl(s.rows.length||(s.extra&&s.extra.results||[]).length,'song'),ago(s.at),countsTxt(s.counts)].filter(Boolean).join(' · ');
function countsTxt(c){const n={ready:'ready to finish',needs:'to sync',ear:'to listen to',novideo:'without a video',done:'finished',locked:'no video wanted'};return Object.entries(c||{}).map(([k,v])=>`${v} ${n[k]||k}`).join(', ')}

// ---------------------------------------------------------------- working folder
const FILTERS=[['all','All songs'],['novideo','Find a video'],['needs','Sync'],['ear','Listen'],['ready','Finish'],['done','Finished'],['found','Videos to choose from'],['locked','No video wanted']];
function inFilter(s,f){if(f==='all')return true;if(f==='found')return s.bucket==='novideo'&&s.found&&s.found.n>0;return s.bucket===f}
function tickRow(e,cb){const n=cb.dataset.tk,i=S.shown.indexOf(n);
 if(e.shiftKey&&S.lastTick!=null&&S.shown[S.lastTick]!==undefined){const [a,b]=[Math.min(i,S.lastTick),Math.max(i,S.lastTick)];S.shown.slice(a,b+1).forEach(x=>cb.checked?S.tick.add(x):S.tick.delete(x))}
 else cb.checked?S.tick.add(n):S.tick.delete(n);
 S.lastTick=i;$$('input[data-tk]').forEach(c=>{c.checked=S.tick.has(c.dataset.tk);c.closest('tr').classList.toggle('ticked',c.checked)});drawTickbar()}
function tickAll(on){S.shown.forEach(n=>on?S.tick.add(n):S.tick.delete(n));S.lastTick=null;$$('input[data-tk]').forEach(c=>{c.checked=S.tick.has(c.dataset.tk);c.closest('tr').classList.toggle('ticked',c.checked)});drawTickbar()}
function drawTickbar(){const b=$('#tickbar');if(!b)return;const n=S.tick.size;b.hidden=!n;if(!n){b.innerHTML='';return}
 const sel=S.songs.filter(s=>S.tick.has(s.name));
 b.innerHTML=`<b>${n} ticked</b><span class="kv">(shift-click ticks a range)</span><button class="btn sm primary" onclick="S.finNames=[...S.tick];go('finish')">Finish ${n}…</button><button class="btn sm" onclick="hevcMany([...S.tick])">Convert ${n} videos…</button><button class="btn sm" onclick="lockNoVideo([...S.tick])">No video wanted for ${n}</button>${sel.some(s=>s.locked)?`<button class="btn sm" onclick="unlockNoVideo(S.songs.filter(s=>S.tick.has(s.name)&&s.locked).map(s=>s.name))">Allow a video for ${sel.filter(s=>s.locked).length}</button>`:''}<button class="btn ghost sm" onclick="tickAll(false);S.tick.clear();drawTickbar()">Clear ticks</button>`}
async function syncAll(){const r=await api('/api/sync',{all:true});if(!r.queued.length)toast('Nothing needs syncing');return r}
async function setEar(n,v){await api('/api/ear',{name:n,value:v});toast(v?'Marked as sounding right: ready to finish':'Mark removed');renderWork()}
function openSong(n){S.sel=n;S.at=null;S._jump=true;S.showLog=false;go('work',n)}
const dismissed=id=>{try{return localStorage.getItem('gui2-dismiss-'+id)==='1'}catch(e){return false}};
function dismiss(id){try{localStorage.setItem('gui2-dismiss-'+id,'1')}catch(e){}renderWork()}
function summaryCard(s,small){const rows=s.rows.filter(r=>small?r.before!==r.after||r.stuck:true);
 return `<div class="card summary" style="margin-bottom:16px"><div style="display:flex;gap:10px;align-items:baseline"><h3>${sumTitle(s)}</h3><span class="kv">${pl(s.rows.length||(s.extra&&s.extra.results||[]).length,'song')} · took ${dur(s.secs)} · ${ago(s.at)}</span><span class="spacer"></span>${small?`<a href="#summaries">all reports</a><button class="btn ghost sm" onclick="dismiss('${s.id}')">✕</button>`:''}</div>
<div class="kv" style="margin:6px 0">${countsTxt(s.counts)}${s.not_asked&&s.not_asked.length?` · ${s.not_asked.length} unclear`:''}</div>
${s.extra&&s.extra.finished&&s.extra.finished.length?`<div class="infobox" style="font-size:13px;margin:6px 0">Finished ${pl(s.extra.finished.length,'song')}. Move ${(()=>{const c=(s.extra.results||[]).filter(x=>x.ok&&x.con).length;return !c?'their folders':c===s.extra.finished.length?'each CON together with its video':'their folders, and each CON together with its video,'})()} to your game's songs folder, then rescan songs in the game. <button class="btn sm" onclick="openFolder()">Open the folder</button></div>`:''}
${s.extra&&s.extra.results?`<table><tbody>${s.extra.results.slice(0,small?8:500).map(x=>`<tr><td>${x.ok?'✓':'✗'} ${esc(x.title||x.name)}</td><td class="t2">${x.ok?esc((x.did||[]).join(', ')||'nothing needed changing'):`<span style="color:var(--bad)">not finished, the song is as it was: ${esc(x.error||'')}</span>`}</td></tr>`).join('')}</tbody></table>`:''}
${rows.length?`<table><tbody>${rows.slice(0,small?8:500).map(r=>`<tr class="row" onclick="openSong(${jsq(r.name)})"><td>${esc(r.title)} <span class="t2">${esc(r.artist)}</span></td><td style="white-space:nowrap">${pill(r.before_score||r.before)} → ${pill(r.after_score||r.after)}</td><td class="t2">${r.stuck?esc(r.stuck):esc((r.what||'').slice(0,90))}</td></tr>`).join('')}</tbody></table>`:''}
<div class="row-btns">${(s.counts.ear||0)?`<button class="btn sm" onclick="go('listen')">Listen to ${s.counts.ear}</button>`:''}${(s.counts.needs||0)?`<button class="btn sm" onclick="S.filter='needs';go('work')">Show songs to sync</button>`:''}</div></div>`}

// ---------------------------------------------------------------- song panel
// ---- previews: the Vocals | Full mix switch applies to every clip; each version is cached separately
function mixSwitch(m){return `<span class="seg" title="What you hear in every preview: only the song's vocals (if the song has them as a separate file), or the whole song.">${[['vocals','Vocals'],['full','Full mix']].map(([k,l])=>`<button class="${m===k?'on':''}" onclick="setMix('${k}')">${l}</button>`).join('')}</span>`}
function viewSwitch(v){return `<span class="seg" title="The video as it is now, or the earlier version and the new one side by side.">${[['current','Now'],['ab','Before and after']].map(([k,l])=>`<button class="${v===k?'on':''}" onclick="setView('${k}')">${l}</button>`).join('')}</span>`}
async function setView(v){try{await api('/api/settings',{view:v});S.showClip=null;toast(v==='ab'?'Previews now show before and after side by side':'Previews now show the current video');if(S.view==='listen')loadListen(false);else renderPanel()}catch(e){toast(esc(e.message),{bad:true})}}
async function setMix(m){try{await api('/api/settings',{mix:m});S.mix=m;S.showClip=null;toast(m==='full'?'Previews now use the full mix':'Previews now use the vocals');if(S.view==='listen')loadListen(false);else renderPanel()}catch(e){toast(esc(e.message),{bad:true})}}
function preview(act){const at=act==='ab'?S.at:null;start(act,S.sel,()=>api('/api/action',{name:S.sel,action:act,at}))}
function clipHtml(s){if(!s.has_video)return `<div class="vph">This song has no video yet.</div>`;
 const sid=JSON.stringify(s.sig);const made=(s.clips_made||[]).filter(c=>JSON.stringify(c.sig)===sid&&!c.queue);
 let c=S.showClip?made.find(x=>x.file===S.showClip):null;
 const wantAb=s.view==='ab'&&s.has_backup;
 if(!c)c=made.filter(x=>x.mix===s.mix&&!!x.compare===wantAb).sort((a,b)=>b.built-a.built)[0];
 let other=null;if(!c){other=made.sort((a,b)=>b.built-a.built)[0]}
 const scw=x=>{const k=x.selfcheck;if(!k)return'';if(k.ok===false)return `<div class="kv" style="color:var(--bad)">⚠ This preview may be broken (${esc(k.why)}). Make it again.</div>`;return k.tail_still_s>=3?`<div class="kv muted">The picture holds still for the last ${k.tail_still_s.toFixed(0)} s (usually the video ending before the song).</div>`:''};
 const desc=x=>`${x.kind==='full'?'Full song':'25 s clip'+(x.at!=null?' @ '+mmss(x.at):'')} · <b>${x.mix==='full'?'Full mix':'Vocals'}</b>${x.compare?' · left: before, right: now':''} · made ${ago(x.built)}`;
 if(c)return `<video controls src="/api/preview-file?name=${enc(s.name)}&file=${enc(c.file)}"></video><div class="kv">${desc(c)}</div>${scw(c)}`;
 if(other)return `<video controls src="/api/preview-file?name=${enc(s.name)}&file=${enc(other.file)}"></video><div class="kv">${desc(other)}</div><div class="kv" style="color:var(--warn)">You changed what previews show. Press Preview 25 s or Full song to make a new one (${s.mix==='full'?'full mix':'vocals'}${wantAb?', before and after':''}).</div>`;
 const pv=s.previews||{};const pick=Object.entries(pv).sort((a,b)=>b[1]-a[1])[0];
 if(pick){const [file,mt]=pick;return `<video controls src="/api/preview-file?name=${enc(s.name)}&file=${file}&t=${mt}"></video><div class="kv">${file==='q_full.mp4'?'Full song':file==='preview_compare.mp4'?'Left: before (backup) · Right: now':'25 s clip'} · made ${ago(mt)}</div>${mt<s.last_change?'<div class="kv" style="color:var(--warn)">Out of date: the video or delay changed after this preview was made.</div>':''}`}
 return `<div class="vph">No preview yet. Press Preview 25 s to watch part of it, or Full song.</div>`}
// the audio fingerprint: is the video's own audio the same RECORDING as the song? (separate from the sync verdict)
function fpPill(s){if(!s.has_video)return'';const f=s.fp;
 if(!f){const busy=jobsFor(s.name).some(j=>j.kind==='fp');return `<span class="fpill unk" title="Fingerprint: is the video's audio the same recording as the song?">${busy?'recording: checking…':'recording: not checked'}</span>`}
 if(f.verdict.startsWith('n/a'))return `<span class="fpill unk" title="The video's audio was stripped, so it can't be compared.">recording: unknown, no sound left</span>`;
 const pct=Math.round((f.match_share||0)*100);const cls=f.verdict==='same recording'?'same':f.verdict==='partly the same'?'part':'diff';
 const txt=f.verdict==='same recording'?'same recording':f.verdict==='partly the same'?'partly same recording':'other recording';
 const tip=f.verdict==='same recording'?'The video plays this exact recording, so any misses are real timing errors (repair/fix can work).':'The video carries another performance or mix (live, TV, re-recorded, edited). The sync check can\'t confirm it: judge by ear. Not a wrong video by itself.';
 return `<span class="fpill ${cls}" title="Fingerprint: ${pct} % of the song's 8 s parts match the video's audio. ${tip}">${txt} · ${pct} %</span>`}
async function undo(){const ok=await modal(`<h2>Undo the last change?</h2><p>The latest backup video and song.ini.bak come back. The current ones are kept as backups (you can move them to the Recycle Bin afterwards).</p>`,[{label:'Cancel',value:0},{label:'Undo',value:1,cls:'primary'}]);if(ok)start('undo',S.sel,()=>api('/api/action',{name:S.sel,action:'undo'}))}
async function delLeft(){const ok=await modal(`<h2>Move the undone version to the Recycle Bin?</h2><div class="list">${S.song.leftovers.map(n=>`<div class="mono">${esc(n)}</div>`).join('')}</div><p class="kv">You can restore it from the Recycle Bin if needed.</p>`,[{label:'Cancel',value:0},{label:'Move to Recycle Bin',value:1,cls:'primary'}]);if(!ok)return;const r=await api('/api/delete-leftovers',{name:S.sel});toast(r.errors&&r.errors.length?'Some could not be moved: '+esc(r.errors[0]):'Moved to the Recycle Bin: '+esc(r.deleted.join(', ')),{bad:!!(r.errors&&r.errors.length)});renderWork()}
async function park(){const ok=await modal(`<h2>Set this video aside?</h2><p>The file is renamed to <span class="mono">video.parked.mp4</span> and the song has no video until you pick another. You can bring it back under History.</p>`,[{label:'Cancel',value:0},{label:'Set aside',value:1,cls:'primary'}]);if(!ok)return;try{await api('/api/park',{name:S.sel});toast('Video moved aside');renderWork()}catch(e){toast(esc(e.message),{bad:true})}}
async function unpark(f){try{await api('/api/unpark',{name:S.sel,file:f});toast('Video brought back. Checking it');renderWork();pollJobs()}catch(e){toast(esc(e.message),{bad:true})}}
function pickTime(){modal(`<h2>Which part of the song?</h2><p class="muted">Type a time, such as 1:30. The preview shows about 12 seconds on each side of it.</p><input id="tin" style="width:100%" value="${S.at!=null?mmss(S.at):''}" oninput="S._tin=this.value">`,[{label:'Cancel',value:0},{label:'Make the preview',value:1,cls:'primary'}]).then(v=>{if(!v)return;const t0=S._tin||'';const m=t0.match(/^(\d+):(\d{1,2})$/);const t=m?(+m[1]*60+ +m[2]):parseFloat(t0);if(isNaN(t))return toast('Type a time such as 1:30',{bad:true});S.at=t;start('ab',S.sel,()=>api('/api/action',{name:S.sel,action:'ab',at:t}))})}

// recommendation box: the rule's reason (stuck) or your own note
// What already ran on this video is not suggested again (s.tried); it stays under More
const DIDNAME={repair:'Repair',chords:'Repair by chords'};
const didTxt=l=>`${l.map(x=>DIDNAME[x]).join(' and ')} ${l.length>1?'were':'was'} already tried on this video.`;
function recBox(s){
 const tr=s.tried||[],pick=p=>`<button class="btn ${p?'primary ':''}sm" onclick="findVideo()">Pick another video</button>`,hand=p=>`<button class="btn ${p?'primary ':''}sm" onclick="aeOpen(S.sel)">Line it up by hand</button>`,
  rep=(k,p)=>k==='repair'?abtn('repair','Repair',(p?'primary ':'')+'sm',s.name,`start('repair',S.sel,()=>api('/api/action',{name:S.sel,action:'repair'}))`):abtn('repair-chords','Repair by chords',(p?'primary ':'')+'sm',s.name,`start('repair-chords',S.sel,()=>api('/api/action',{name:S.sel,action:'repair-chords'}))`);
 if(s.ear_note){const w=/wrong/i.test(s.ear_note.reason),snd=!s.audio_stripped,did=['repair','chords'].filter(x=>tr.includes(x)),next=['repair','chords'].find(x=>!did.includes(x));
  const tip=w?'Pick another video.':!snd?'Its video has no sound any more, so pick another one.':!did.length?'Try Repair first. If it is still off, line it up by hand in the anchor editor.':next?`${didTxt(did)} Try ${DIDNAME[next]}, or line it up by hand in the anchor editor.`:`${didTxt(did)} Line it up by hand in the anchor editor, or pick another video.`;
  return `<div class="sec"><h3>What to do</h3><div class="rec" style="border-color:var(--bad)"><div class="cv">You marked it: ${esc(s.ear_note.reason)}</div>${s.ear_note.text?`<div style="font-size:13px">${esc(s.ear_note.text)}</div>`:''}<div style="font-size:13px;margin-top:4px">${tip}</div><div class="row-btns">${w||!snd?pick(true):next?rep(next,true)+hand(false):hand(true)+pick(false)}</div></div></div>`}
 if(s.stuck){const st=s.stuck;const col=st.tag==='refused'?'var(--bad)':'var(--warn)';
  const snd=s.has_video&&!s.audio_stripped;
  const look=(st.listen||[]).length?`<button class="btn primary sm" onclick="S.at=${st.listen[0]};start('ab',S.sel,()=>api('/api/action',{name:S.sel,action:'ab',at:${st.listen[0]}}))">Preview at ${mmss(st.listen[0])}</button>`:'';
  const want=/^Same recording/.test(st.reason)?'repair':/^Another performance/.test(st.reason)?'chords':'',again=want&&tr.includes(want);
  let act=st.action==='pick-video'?pick(true)+(snd?hand(false):''):look+(want&&snd&&!again?rep(want,false):'')+(snd?hand(!look):'')+(again||!snd||!st.action?pick(!snd&&!look):'');
  const tip=st.action==='pick-video'?(snd?'Pick another video. If it is the right video with another recording or edit of the song, line it up by hand instead.':st.suggestion):
   !snd&&want?'Watch the preview and decide yourself. The video has no sound any more, so if it is off, pick another one.':
   again?`Watch the preview and decide yourself. ${didTxt([want])} If it is off, line it up by hand or pick another video.`:st.suggestion;
  if(s.no_delay&&s.measured_ms!=null)act+=abtn('forceapply',`Use measured delay (${s.measured_ms>=0?'+':''}${(s.measured_ms/1000).toFixed(2)} s)`,'sm',s.name,`forceApply()`);
  return `<div class="sec"><h3>What to do</h3><div class="rec" style="border-color:${col}"><div class="cv">${esc(st.reason)}</div><div style="font-size:13px">${esc(st.detail)}</div><div style="font-size:13px;margin-top:4px">${esc(tip)}</div>${act?`<div class="row-btns">${act}</div>`:''}</div></div>`}
 return ''}
// Find a video / Pick another video: shows the results, and searches YouTube at once when there are none yet
const searching=n=>S.pending[n+'|search']==='sending'||S.jobs.some(j=>j.song===n&&j.act==='search'&&(j.status==='queued'||j.status==='running'));
async function findVideo(){const n=S.sel,s=S.song;S.showPick=n;
 if(s&&s.name===n&&!s.candidates){S._findFor=n;if(!searching(n))start('search',n,()=>api('/api/action',{name:n,action:'search'}))}
 await renderPanel();$('#pick')?.scrollIntoView({behavior:'smooth'})}
// YouTube refuses this PC: what happened and what to try
function blockCard(b){return b?`<div class="card" style="margin:10px 0;border-color:var(--warn)"><b>YouTube is blocking this PC for now</b>
<p style="margin:6px 0">YouTube thinks the ${b.what==='search'?'searches':'downloads'} come from a bot, and asks for a sign-in (${ago(b.at)}). It is about your internet connection, not about this song${b.what==='search'?'':': another video will most likely fail too'}. It usually passes by itself.</p>
<ul style="margin:6px 0 6px 18px;padding:0"><li>Using a VPN? Turn it off. YouTube blocks many VPN addresses.</li><li>Wait a few hours. Trying again and again can make it last longer.</li><li>Try another connection, such as a phone hotspot, or restart your router.</li><li>Update yt-dlp under <a href="/setup">Settings</a>.</li><li>Do you have the video as a file? Name it <span class="mono">video.mp4</span> and put it in this song's folder.</li></ul></div>`:''}
// pick another video (3d)
function pickCard(s){const c=window.gaPick?gaPick(s,s.candidates):s.candidates;const L=s.facts.song_len;
 const list=c?c.map(x=>{const dl=x.len_diff_song;const lenTxt=dl==null?'':lenDiff(dl);
  const warn=[x.official?`<span class="badge b-official" style="margin:0">official music video</span>`:'',x.current?'<span class="w">the current video</span>':'',x.rejected?'<span class="w">rejected before</span>':'',x.other_song?'<span class="w">a different song</span>':'',x.wrong_words.length?`<span class="w">title says ${x.wrong_words.map(w=>'“'+esc(w)+'”').join(', ')}</span>`:''].filter(Boolean).join(' · ');
  return `<div class="cand ${x.current||x.rejected||x.other_song||x.wrong_words.length?'dim':''}" data-k="${esc(x.clean_url||x.webpage_url||x.title)}"><div style="min-width:0"><a href="${esc(x.clean_url||x.webpage_url)}" target="_blank">${esc(x.title)}</a><div class="kv">${esc(x.channel)} · <b>${mmss(x.duration)}</b>${lenTxt?' '+lenTxt:''} ${x.height?` · ${x.height}p`:''}</div>${warn?`<div class="kv">${warn}</div>`:''}</div>${abtn('download','Download','sm '+(x.current?'':'primary'),s.name,`dl(${x.idx})`)}</div>`}).join(''):'';
 return `<div class="sec" id="pick"><h3>${s.has_video?'Pick another video':'Find a video'}</h3>${blockCard(s.yt_block)}${L?`<div style="margin-bottom:6px">Song: <b>${mmss(L)}</b> <span class="kv">· the colour shows how close a video's length is: green within 5 s, amber within 20 s, red further off</span></div>`:''}
${c?`<div class="kv">Results for “${esc(s.search_meta.query)}”${s.search_meta.searched_at?' ('+esc(s.search_meta.searched_at)+')':''}. The best matches are at the top. Pick one with a length close to the song's. Nothing is downloaded until you choose.${s.has_video?' The current video is kept until you clean up.':''}</div><div class="cands" onmouseleave="window.gaHoldEnd&&gaHoldEnd()">${list}</div>`:`<div class="kv">${searching(s.name)?'Searching YouTube. The results show up here, and you pick which one to download.':s.found&&s.found.error?'The last search did not work. Search again, or paste a link.':s.found&&s.found.at?'The last search found nothing. Search again, or paste a link.':'Search YouTube for this song; you pick which one to download.'}</div>`}
<div class="row-btns">${abtn('search',c?'Search again':'Search YouTube',c?'sm':'primary sm',s.name,`start('search',S.sel,()=>api('/api/action',{name:S.sel,action:'search'}))`)}
<input id="pasteurl" placeholder="or paste a YouTube link" style="flex:1;min-width:180px" oninput="S._url=this.value"><button class="btn sm" onclick="dlUrl()">Download link</button>
${s.has_video?`<button class="btn sm" onclick="park()">No good video: set this one aside</button>`:''}</div></div>`}
async function dl(i){const ok=await modal(`<h2>Download this video?</h2><p>${S.song.has_video?'The current video is kept until you clean up. ':''}Sync starts by itself after the download.</p>`,[{label:'Cancel',value:0},{label:'Download',value:1,cls:'primary'}]);if(ok)start('download',S.sel,()=>api('/api/download',{name:S.sel,idx:i}))}
async function dlUrl(){const u=(S._url||'').trim();if(!u)return toast('Paste a YouTube link first',{bad:true});const ok=await modal(`<h2>Download this link?</h2><p class="mono" style="word-break:break-all">${esc(u)}</p><p>${S.song.has_video?'The current video is kept until you clean up. ':''}Sync starts by itself after the download.</p>`,[{label:'Cancel',value:0},{label:'Download',value:1,cls:'primary'}]);if(ok)start('download',S.sel,()=>api('/api/download',{name:S.sel,url:u}))}
function curveSVG(c,s){if(!c||!c.dense||!c.dense.rows)return `<div class="muted" style="font-size:13px">Press Sync or Check to see how well it lines up.</div>`;
const rows=c.dense.rows,W=520,H=190,L=46,R=10,T=12,B=26;const len=c.dense.song_len_s||Math.max(...rows.map(r=>r[0]))+10;
const good=rows.filter(r=>r[3]!=='untrusted');const ini=s.facts.video_start_time!=null&&s.facts.video_start_time!==''?+s.facts.video_start_time:null;
let vals=good.map(r=>r[1]);const med=vals.length?vals.slice().sort((a,b)=>a-b)[Math.floor(vals.length/2)]:(ini||0);vals=vals.filter(v=>Math.abs(v-med)<2000);if(ini!=null)vals.push(ini);if(!vals.length)vals=[0];
let lo=Math.min(...vals),hi=Math.max(...vals);if(hi-lo<60){const m=(hi+lo)/2;lo=m-30;hi=m+30}const pad=(hi-lo)*.12;lo-=pad;hi+=pad;
const X=t=>L+(W-L-R)*t/len,Y=v=>T+(H-T-B)*(1-(v-lo)/(hi-lo));const inr=r=>r[1]>=lo&&r[1]<=hi;
const line=good.filter(inr).sort((a,b)=>a[0]-b[0]).map((r,i)=>(i?'L':'M')+X(r[0]).toFixed(1)+' '+Y(r[1]).toFixed(1)).join(' ');
let g='';for(let k=0;k<=4;k++){const v=lo+(hi-lo)*k/4;g+=`<line x1="${L}" x2="${W-R}" y1="${Y(v)}" y2="${Y(v)}" stroke="#2a2b39"/><text x="${L-6}" y="${Y(v)+4}" text-anchor="end">${Math.round(v)}</text>`}
for(let t=0;t<=len;t+=60)g+=`<text x="${X(t)}" y="${H-8}" text-anchor="middle">${mmss(t)}</text>`;
const dots=rows.filter(inr).map(r=>r[3]==='untrusted'?`<circle style="--d:${(1.6*r[0]/len).toFixed(2)}s" cx="${X(r[0])}" cy="${Y(r[1])}" r="3" fill="#9a99ad" opacity=".35"><title>${mmss(r[0])} ${r[1]} ms (untrusted)</title></circle>`:`<circle style="--d:${(1.6*r[0]/len).toFixed(2)}s" cx="${X(r[0])}" cy="${Y(r[1])}" r="3.2" fill="#4fc4b5"><title>${mmss(r[0])} ${r[1]} ms</title></circle>`).join('');
const offm=rows.filter(r=>!inr(r)).map(r=>{const up=r[1]>hi;return `<path d="M${X(r[0])-4} ${up?T+7:H-B-7} L${X(r[0])+4} ${up?T+7:H-B-7} L${X(r[0])} ${up?T+1:H-B-1}Z" fill="#9a99ad" opacity=".45"><title>${mmss(r[0])} ${(r[1]/1000).toFixed(1)} s off the chart (${r[3]})</title></path>`}).join('');
const il=ini!=null?`<line x1="${L}" x2="${W-R}" y1="${Y(ini)}" y2="${Y(ini)}" stroke="#f2a33a" stroke-dasharray="5 4"/><text x="${W-R}" y="${Y(ini)-5}" text-anchor="end" style="fill:#f2a33a">song.ini ${ini.toFixed(1)} ms</text>`:'';
return `<svg class="dcurve" viewBox="0 0 ${W} ${H}" width="100%" style="cursor:crosshair;max-width:620px;display:block" onclick="curvePick(event,${L},${W-R},${len})">${g}${il}<path class="dcl" pathLength="1" d="${line}" fill="none" stroke="#4fc4b5" stroke-width="2"/>${dots}${offm}</svg>
<div class="cap">${curveCaption(c,s)}</div>
<div class="kv">Each dot is the delay that fits one part of the song, in milliseconds. A flat line on the dashed one means in sync. Faint dots are less sure.</div>`}
// one plain-English line read off the stored curve and the song.ini delay (display only: no verdict logic)
function curveCaption(c,s){const rows=(c.dense.rows||[]).filter(r=>r[3]!=='untrusted').sort((a,b)=>a[0]-b[0]);
 const ini=s.facts.video_start_time!=null&&s.facts.video_start_time!==''?+s.facts.video_start_time:null;
 if(rows.length<4)return VWHAT[s.verdict]||'Too few clear spots to say more.';
 const sorted=rows.map(r=>r[1]).sort((a,b)=>a-b);const med=sorted[Math.floor(sorted.length/2)];const pts=rows.filter(r=>Math.abs(r[1]-med)<2000);
 if(pts.length<4)return VWHAT[s.verdict]||'Too few clear spots to say more.';
 const n=pts.length,mt=pts.reduce((a,r)=>a+r[0],0)/n,mo=pts.reduce((a,r)=>a+r[1],0)/n;let sxx=0,sxy=0;pts.forEach(r=>{sxx+=(r[0]-mt)**2;sxy+=(r[0]-mt)*(r[1]-mo)});
 const slope=sxx?sxy/sxx:0,span=slope*(pts[n-1][0]-pts[0][0]);const res=pts.map(r=>Math.abs(r[1]-(mo+slope*(r[0]-mt)))).sort((a,b)=>a-b);const r80=res[Math.floor(0.8*(n-1))];
 let shape=c.shape;if(!shape)shape=r80<=25?(Math.abs(span)>40?'steady drift':'flat'):'edits';
 const ms=v=>Math.abs(Math.round(v));
 let big=null;for(let i=1;i<n;i++){const d=pts[i][1]-pts[i-1][1];if(!big||Math.abs(d)>Math.abs(big.d))big={d,t:(pts[i][0]+pts[i-1][0])/2}}
 const ok=s.anchored_stamp||s.verdict==='Excellent'||s.verdict==='Good';   // wording only: the verdict itself is not touched
 // a step the overall shape smooths over (e.g. only the last 20 s jump) is still worth one clause
 const tail=big&&Math.abs(big.d)>=40?` There is a jump of about ${ms(big.d)} ms at ${mmss(big.t)}${ok?': watch the preview there':''}.`:'';
 if(shape==='flat'){const off=ini==null?0:med-ini,tn=s.tune;
  if(tn)return `<b>The whole song is about ${ms(tn.ms)} ms off</b> (${tn.landed} of ${tn.counted} spots agree).${tail} ${abtn('sync',`Correct the delay (${tn.ms>0?'+':'−'}${ms(tn.ms)} ms)`,'sm',s.name,`start('sync',S.sel,()=>api('/api/sync',{name:S.sel}))`)}`;
  if(!ok&&Math.abs(off)>20)return `<b>The whole video seems about ${ms(off)} ms off.</b>${tail} Watch the preview, and line it up by hand if it is.`;
  return '<b>In sync</b>'+(tail?' for most of the song.'+tail:ok?' all the way through.':' where it could be measured, but not every spot passed the check.')}
 if(shape==='steady drift')return `<b>It drifts apart slowly,</b> about ${ms(span)} ms over the song: use Fix speed (under More).`;
 if(big&&Math.abs(big.d)>=40)return ok?`<b>A small jump at ${mmss(big.t)}</b> (about ${ms(big.d)} ms), but the whole song passes the check: watch the preview there.`:`<b>It jumps at ${mmss(big.t)}</b> by about ${ms(big.d)} ms: use Repair (under More).`;
 return ok?'<b>A little uneven</b>, but the whole song passes the check: watch the preview to be sure.':'<b>No clear line:</b> a different recording, or the wrong video.'}
function curvePick(e,x0,x1,len){const svg=e.currentTarget,r=svg.getBoundingClientRect();const x=(e.clientX-r.left)*svg.viewBox.baseVal.width/r.width;S.at=Math.max(0,Math.min(len,(x-x0)/(x1-x0)*len));renderPanel();toast('Preview time '+mmss(S.at))}

// ---------------------------------------------------------------- listen queue (3c)
async function loadListen(reset){const r=await api('/api/listen'+(S.lqSpot?'?spot=1':''));S.lqMix=r.mix;S.lqView=r.view;const prev=S.lq&&S.lq[S.lqi]?S.lq[S.lqi].name:null;S.lq=r.songs;if(reset){S.lqi=0;S.lqs=0;S.lqDone={}}else if(prev){const k=S.lq.findIndex(x=>x.name===prev);S.lqi=k<0?Math.min(S.lqi,Math.max(0,S.lq.length-1)):k}S.lqClips=r.clips;drawListen()}
function renderListen(){S.lqDone=S.lqDone||{};$('#main').innerHTML='<div class="card">Loading…</div>';loadListen(true)}
function drawListen(){const q=S.lq||[];const done=S.lqDone||{};
 if(!q.length){$('#main').innerHTML=`<div class="card"><h2>Listen</h2><p class="muted">Nothing to listen to. Songs come here when Sync isn't sure they line up.</p><div class="row-btns"><label class="kv"><input type="checkbox" ${S.lqSpot?'checked':''} onchange="S.lqSpot=this.checked;loadListen(true)"> also show songs that passed the check (one clip each)</label></div>${listenSummary()}</div>`;return}
 const s=q[S.lqi]||q[0];const sp=s.spots[S.lqs]||s.spots[0];const full=S.lqFull===s.name;
 const src=full?(s.full_ready?`/api/preview-file?name=${enc(s.name)}&file=${enc(s.full_file)}`:null):(sp&&sp.ready?`/api/preview-file?name=${enc(s.name)}&file=${enc(sp.file)}`:null);
 $('#main').innerHTML=`<div class="lq"><div class="card"><div style="display:flex;gap:10px;align-items:baseline"><h2>${esc(s.title)}</h2><span class="muted">${esc(s.artist)}</span>${pill(s.score||s.verdict)}<span class="spacer"></span><span class="kv">song ${S.lqi+1} of ${q.length}</span></div>
 <p style="margin:6px 0 4px;font-size:14px">Watch the clip. You hear the song, not the video's own sound. Do the singer's lips and the drummer's hands match it?</p>${s.stuck?`<div class="kv">Why it is here: ${esc(s.stuck.reason)}. ${esc(s.stuck.detail)}</div>`:''}
 <div class="spots">${s.spots.map((x,i)=>`<button class="spot ${i===S.lqs&&!full?'on':''}" onclick="S.lqFull=null;S.lqs=${i};drawListen()">${mmss(x.at)} · ${esc(x.why)}${x.ready?'':' · being made…'}</button>`).join('')}<button class="spot ${full?'on':''}" onclick="fullSong()">Full song (P)</button></div>
 ${src?`<video id="lqv" controls autoplay src="${src}"></video>`:`<div class="vph">Making this preview. It plays as soon as it is ready.${S.lqClips&&S.lqClips.current?`<br><span class="kv">now: ${esc(S.lqClips.current.song)}${S.lqClips.queued?` · ${S.lqClips.queued} more waiting`:''}</span>`:''}</div>`}
 <div class="row-btns" style="margin-top:6px"><span class="kv">${full?'Full song':`25 s clip centred on ${sp?mmss(sp.at):''}`}${sp&&sp.compare?' · left: before, right: now':''} · <b>${S.lqMix==='full'?'Full mix':'Vocals'}</b></span><span class="spacer"></span>${mixSwitch(S.lqMix)}<span class="kv">(F)</span>${viewSwitch(S.lqView)}<span class="kv">(B)</span></div>
 <div class="row-btns"><button class="btn primary" onclick="lqGood()">It matches (Enter)</button><button class="btn danger" onclick="lqBad()">It's off (N)</button><button class="btn" onclick="lqSkip()">Skip (S)</button><button class="btn ghost" onclick="openSong(${jsq(s.name)})">Open the song's page</button></div></div>
 <div class="card"><h3 style="margin-bottom:8px">Keys</h3><div class="keys"><kbd>Space</kbd><span>play / pause</span><kbd>R</kbd><span>replay this clip</span><kbd>→ ←</kbd><span>next / previous clip</span><kbd>F</kbd><span>vocals only / full mix</span><kbd>B</kbd><span>now / before and after</span><kbd>P</kbd><span>full-song preview</span><kbd>Enter</kbd><span>it matches: ready to finish</span><kbd>N</kbd><span>it's off: you choose why</span><kbd>S</kbd><span>skip for now</span></div>
 <h3 style="margin:16px 0 8px">Songs to listen to</h3><div class="qlist">${q.map((x,i)=>`<div class="${i===S.lqi?'cur':''} ${done[x.name]?'doneq':''}"><span>${esc(x.title)}</span><span class="kv">${done[x.name]?esc(done[x.name]):x.spots.filter(y=>y.ready).length+'/'+x.spots.length+' clips'}</span></div>`).join('')}</div>
 <label class="kv" style="display:block;margin-top:10px"><input type="checkbox" ${S.lqSpot?'checked':''} onchange="S.lqSpot=this.checked;loadListen(true)"> also show songs that passed the check (one clip each)</label>${listenSummary()}</div></div>`;
 if(!src&&!full)setTimeout(()=>{if(S.view==='listen')loadListen(false)},2500)}
function listenSummary(){const d=Object.values(S.lqDone||{});if(!d.length)return'';const c=k=>d.filter(x=>x===k).length;return `<div class="infobox" style="margin-top:12px;font-size:13px">This session: ${c('sounds good')} matched, ${d.filter(x=>x.startsWith('needs')).length} off, ${c('skipped')} skipped.</div>`}
function lqNext(){const q=S.lq||[];S.lqs=0;S.lqFull=null;const nxt=q.findIndex((x,i)=>i>S.lqi&&!S.lqDone[x.name]);S.lqi=nxt<0?q.findIndex(x=>!S.lqDone[x.name]):nxt;if(S.lqi<0){S.lqi=0;toast('That was the last song.');loadListen(false);return}drawListen()}
async function lqGood(){const s=S.lq[S.lqi];if(!s)return;await api('/api/ear',{name:s.name,value:true});S.lqDone[s.name]='sounds good';if(window.gaLq)gaLq(true);toast(esc(s.title)+' is ready to finish');lqNext()}
async function askOff(s){S._reason='late';S._rtext='';const v=await modal(`<h2>What is wrong with ${esc(s.title)}?</h2><p class="muted">The song goes back to Sync with your answer, and its page says what to try.</p><div class="row-btns">${[['early','the video is early'],['late','the video is late'],['drifts','it drifts apart'],['wrong video','wrong video'],['other','something else']].map(([r,l])=>`<label class="spot"><input type="radio" name="rs" value="${r}" ${r==='late'?'checked':''} onchange="S._reason=this.value"> ${l}</label>`).join('')}</div><input style="width:100%;margin-top:10px" placeholder="note (optional)" oninput="S._rtext=this.value">`,[{label:'Cancel',value:0},{label:'Save',value:1,cls:'primary'}]);
 if(!v)return false;await api('/api/ear-note',{name:s.name,reason:S._reason,text:S._rtext});return true}
async function lqBad(){const s=S.lq[S.lqi];if(!s||!await askOff(s))return;S.lqDone[s.name]='needs work: '+S._reason;if(window.gaLq)gaLq(false);lqNext()}
function lqSkip(){const s=S.lq[S.lqi];if(s)S.lqDone[s.name]='skipped';lqNext()}
async function fullSong(){const s=S.lq[S.lqi];S.lqFull=s.name;drawListen();if(!s.full_ready){await api('/api/action',{name:s.name,action:'fullsong'});pollJobs();waitFull(s.name)}}
function waitFull(n){// the full-song job's clip is kept as q_full.mp4; drawListen shows it once the listen data says it is ready
 const tick=async()=>{if(S.view!=='listen'||S.lqFull!==n)return;await loadListen(false);const s=(S.lq||[]).find(x=>x.name===n);if(!(s&&s.full_ready))setTimeout(tick,2500)};setTimeout(tick,2500)}
document.addEventListener('keydown',e=>{if(S.view!=='listen'||!$('#modal').hidden||['INPUT','TEXTAREA','SELECT'].includes(e.target.tagName))return;const v=$('#lqv');const s=S.lq&&S.lq[S.lqi];if(!s)return;
 if(e.key===' '){e.preventDefault();if(v)v.paused?v.play():v.pause()}
 else if(e.key==='Enter'){e.preventDefault();lqGood()}else if(e.key==='n'||e.key==='N')lqBad();else if(e.key==='s'||e.key==='S')lqSkip();
 else if(e.key==='r'||e.key==='R'){if(v){v.currentTime=0;v.play()}}
 else if(e.key==='ArrowRight'){S.lqFull=null;S.lqs=Math.min(s.spots.length-1,S.lqs+1);drawListen()}else if(e.key==='ArrowLeft'){S.lqFull=null;S.lqs=Math.max(0,S.lqs-1);drawListen()}
 else if(e.key==='p'||e.key==='P')fullSong();
 else if(e.key==='f'||e.key==='F'){setMix(S.lqMix==='full'?'vocals':'full')}
 else if(e.key==='b'||e.key==='B'){setView(S.lqView==='ab'?'current':'ab')}});

// ---------------------------------------------------------------- finish: trim, remove the video's sound, clean up, in place
const FIN=[['trim','Trim the video','Cuts off the video before and after the song, but keeps up to 10 seconds on each side. No quality is lost.'],
 ['strip',"Remove the video's sound","The game plays the song's own audio. Do this last: without its sound, the video can't be checked or repaired again."],
 ['clean','Clean up','Moves backups, set-aside videos and previews to the Recycle Bin.']];
S.fin=(()=>{try{return Object.assign({trim:true,strip:true,clean:true},JSON.parse(localStorage.getItem('rs-finish')||'{}'))}catch(e){return{trim:true,strip:true,clean:true}}})();
function finSet(k,on){S.fin[k]=on;try{localStorage.setItem('rs-finish',JSON.stringify(S.fin))}catch(e){}finSum()}
function finKeep(){const f=S.fin;return f.clean?f.trim||f.strip?'The finished video replaces the current one. The current one goes to the <b>Recycle Bin</b>, so you can still get it back.':'Only leftover files are moved. The video stays as it is.':f.trim||f.strip?"The finished video replaces the current one. The current one stays in the song's folder as a backup, so <b>Undo last change</b> can bring it back.":''}
async function renderFinish(){const names=S.finNames&&S.finNames.length?S.finNames:null;const r=await api('/api/finish-plan',{names});if(S.view!=='finish')return;S.finRows=r.rows;
 S.finTick=new Set(r.rows.filter(x=>x.ok&&(names||!x.confirm)).map(x=>x.name));
 $('#main').innerHTML=`<div class="card"><div style="display:flex;gap:10px;align-items:baseline"><h2>Finish</h2><span class="muted">the last step before you move songs to your game</span><span class="spacer"></span>${names?`<a href="#" onclick="S.finNames=null;renderFinish();return false">show all songs</a>`:''}</div>
 <div class="fopts">${FIN.map(([k,l,t])=>`<label><input type="checkbox" ${S.fin[k]?'checked':''} onchange="finSet('${k}',this.checked)"><span><b>${l}</b><br><span class="kv">${t}</span></span></label>`).join('')}</div>
 <p class="kv" id="finkeep"></p>${r.rows.some(x=>x.con)?`<p class="kv"><span class="conm">CON</span> The CON itself is never changed. Finish makes a video beside it with the delay built in and no sound, and keeps the synced video, so trimming and removing the sound don't apply to it. YARG plays CONs; Clone Hero doesn't read CONs.</p>`:''}
 ${r.rows.length?`<table class="sendt"><thead><tr><th><input type="checkbox" title="Tick all" onclick="finTickAll(this.checked)"></th><th>Song</th><th>Video</th><th>Leftovers</th><th>Notes</th></tr></thead><tbody>${r.rows.map(x=>`<tr style="${x.ok?'':'opacity:.65'}"><td><input type="checkbox" data-fin="${esc(x.name)}" ${x.ok?'':'disabled'} ${S.finTick.has(x.name)?'checked':''} onchange="this.checked?S.finTick.add(this.dataset.fin):S.finTick.delete(this.dataset.fin);finSum()"></td>
 <td>${x.con?'<span class="conm">CON</span>':''}${esc(x.title)}<div class="t2">${esc(x.artist||'')}</div><div style="margin-top:4px">${pill(x.score||x.verdict)}${x.ear?' <span class="kv">sounds right ✓</span>':''}${x.done?' <span class="kv">finished</span>':''}</div></td>
 <td>${x.has_video?`<span class="mono">${mmss(x.video_len||0)}</span>${x.song_len?` <span class="kv">for a ${mmss(x.song_len)} song</span>`:''}<div class="kv">${gb(x.video_bytes)} · ${x.sound?'has its own sound':'no sound'}</div>`:'<span class="muted">none</span>'}</td>
 <td class="kv">${x.left_n?`${pl(x.left_n,'file')} · ${gb(x.left_bytes)}`:'none'}</td>
 <td class="kv">${x.notes.map(n=>/confirm it when you finish|will write the measured delay/.test(n)?`<span style="color:var(--warn)">${esc(n)}</span>`:esc(n)).join('<br>')}${x.can_force_ms!=null?`<div style="margin-top:6px">${abtn('forceapply',`Use measured delay (${x.can_force_ms>=0?'+':'−'}${Math.abs(x.can_force_ms/1000).toFixed(2)} s)`,'sm',x.name,`finForce(${jsq(x.name)})`)}</div>`:''}</td></tr>`).join('')}</tbody></table>`:'<p class="muted">Nothing to finish yet. Songs come here when they have a video and are synced.</p>'}
 <div class="row-btns" style="margin-top:12px"><span class="kv" id="finsum"></span><span class="spacer"></span>${abtn('finish','Finish the ticked songs…','primary','',`finGo()`)}</div></div>`;finSum();liveButtons()}
function finTickAll(on){S.finRows.filter(x=>x.ok).forEach(x=>on?S.finTick.add(x.name):S.finTick.delete(x.name));$$('input[data-fin]').forEach(c=>{if(!c.disabled)c.checked=on});finSum()}
function finSum(){const rows=S.finRows||[],t=rows.filter(x=>S.finTick.has(x.name)),nod=rows.filter(x=>!x.ok).length,c=t.filter(x=>x.confirm).length;const k=$('#finkeep');if(k)k.innerHTML=finKeep();
 const el=$('#finsum');if(el)el.innerHTML=`${t.length} ticked of ${rows.length-nod}${nod?` · <span style="color:var(--warn)">${nod} can't be finished yet (see notes)</span>`:''}${c?` · ${c} to confirm`:''}`}
async function finGo(){const t=(S.finRows||[]).filter(x=>x.ok&&S.finTick.has(x.name)),f=S.fin;if(!t.length)return toast('Tick some songs first',{bad:true});if(!f.trim&&!f.strip&&!f.clean&&t.some(x=>!x.con))return toast('Choose at least one thing to do',{bad:true});
 const xc=t.filter(x=>x.confirm);S._xconf=false;
 const v=await modal(`<h2>Finish ${t.length} song${t.length===1?'':'s'}?</h2><ul class="howto">${FIN.filter(x=>f[x[0]]&&(x[0]==='clean'||t.some(y=>!y.con))).map(x=>`<li>${x[1]}</li>`).join('')}</ul>${t.some(x=>x.con)?`<p>${t.filter(x=>x.con).length} from a Rock Band CON: a video with the delay built in is made beside the CON. This can take a few minutes.</p>`:''}<p>${t.some(x=>!x.con)?finKeep():''}</p><div class="list" style="max-height:36vh;overflow:auto">${t.map(x=>`<div><b>${esc(x.title)}</b>${pill(x.score||x.verdict)}</div>`).join('')}</div>
 ${xc.length?`<label class="infobox" style="display:flex;gap:8px;align-items:flex-start;margin-top:10px;font-size:13px"><input type="checkbox" onchange="S._xconf=this.checked"><span>Also finish ${xc.length===1?'this song':'these songs'}, although the check wasn't sure and you haven't said ${xc.length===1?'it sounds':'they sound'} right: ${xc.map(x=>`<b>${esc(x.title)}</b> ${pill(x.score||x.verdict)}`).join(', ')}</span></label>`:''}`,[{label:'Cancel',value:0},{label:`Finish ${t.length}`,value:1,cls:'primary'}]);
 if(!v)return;if(xc.length&&!S._xconf)return toast(`Not started: tick the box to confirm ${pl(xc.length,'unsure song')}, or leave ${xc.length===1?'it':'them'} out`,{bad:true});
 start('finish','',()=>api('/api/finish',{names:t.map(x=>x.name),trim:f.trim,strip:f.strip,clean:f.clean,confirmed_extra:!!S._xconf}).then(r=>{S.finNames=null;S.tick=new Set();toast('Finishing: see the bar at the bottom');return r}))}

// ---------------------------------------------------------------- cleanup (3f)
async function renderCleanup(){const r=await api('/api/cleanup');if(S.view!=='cleanup')return;const items=r.items;S.clean=S.clean||{};if(!S._cleanInit){items.forEach(i=>{if(i.safe)S.clean[i.path]=true});S._cleanInit=true}
 const groups={};items.forEach(i=>{(groups[i.kind]=groups[i.kind]||[]).push(i)});const sel=items.filter(i=>S.clean[i.path]);
 $('#main').innerHTML=`<div class="card"><div style="display:flex;gap:10px;align-items:baseline"><h2>Cleanup</h2><span class="muted">clears backups and previews to the Recycle Bin</span></div>
 <p class="kv">What is safe to remove is ticked for you, and you confirm the list first. The newest backup of an unfinished song is never listed, so Undo keeps working.</p>
 ${Object.keys(groups).length?Object.entries(groups).map(([k,v])=>`<div class="sec"><h3>${esc(k)} <span class="kv">${v.length} · ${gb(v.reduce((a,i)=>a+i.size,0))}</span><span class="spacer"></span><button class="btn ghost sm" onclick="cleanGroup(${jsq(k)},true)">tick all</button><button class="btn ghost sm" onclick="cleanGroup(${jsq(k)},false)">untick</button></h3>
 ${v.map(i=>`<div class="hist"><div><label style="min-width:0;display:flex;gap:8px;align-items:center"><input type="checkbox" ${S.clean[i.path]?'checked':''} onchange="S.clean[${jsq(i.path)}]=this.checked;cleanSum()"><span style="overflow:hidden;text-overflow:ellipsis">${esc(i.song)} <span class="kv mono">${esc(i.path.split('\\').pop())}</span>${i.note?` <span class="kv">${esc(i.note)}</span>`:''}</span></label><span class="mono muted">${gb(i.size)} · ${i.age_days} d</span></div></div>`).join('')}</div>`).join(''):'<p class="muted">Nothing to clean.</p>'}
 <div class="row-btns" style="margin-top:14px"><span id="cleansum" class="kv"></span><span class="spacer"></span>${abtn('cleanup','Move ticked items to the Recycle Bin','primary','',`cleanGo()`)}</div></div>`;S.cleanItems=items;cleanSum();liveButtons()}
function cleanGroup(k,on){S.cleanItems.filter(i=>i.kind===k).forEach(i=>S.clean[i.path]=on);renderCleanup()}
function cleanSum(){const sel=(S.cleanItems||[]).filter(i=>S.clean[i.path]);$('#cleansum').textContent=`${pl(sel.length,'item')} ticked · ${gb(sel.reduce((a,i)=>a+i.size,0))}`}
async function cleanGo(){const sel=S.cleanItems.filter(i=>S.clean[i.path]);if(!sel.length)return toast('Nothing ticked',{bad:true});
 const v=await modal(`<h2>Move ${pl(sel.length,'item')} to the Recycle Bin?</h2><div class="list">${sel.map(i=>`<div><span class="mono" style="word-break:break-all">${esc(i.path)}</span><span class="kv">${gb(i.size)}</span></div>`).join('')}</div><p class="kv">You can restore them from the Recycle Bin.</p>`,[{label:'Cancel',value:0},{label:'Move to Recycle Bin',value:1,cls:'primary'}]);
 if(v)start('cleanup','',()=>api('/api/cleanup',{paths:sel.map(i=>i.path)}).then(()=>{S.clean={};S._cleanInit=false}))}
async function renderSummaries(){const r=await api('/api/summaries');if(S.view!=='summaries')return;$('#main').innerHTML=r.summaries.length?r.summaries.slice().reverse().map(s=>summaryCard(s,false)).join(''):'<div class="card muted">No reports yet. Sync, Finish and searches for several songs leave one here.</div>'}

// ---------------------------------------------------------------- start
// 3.0.0: the first render waits until every script has loaded (gui3.js replaces some of these functions)
window.addEventListener('DOMContentLoaded',()=>{fromHash();render();pollJobs()});

// ---------------------------------------------------------------- background previews (2.3.0)
function drawBg(){const b=$('#bgchip');if(!b||!S.bg)return;const g=S.bg;const on=g.on;
 let st=!on?'off':g.state.startsWith('building')?(g.current?`building ${g.state.replace('building ','')}`:g.state):g.state==='all built'?`all ${g.total} built`:g.state;
 $('#bgtxt').textContent='Make previews ahead: '+(on?'On':'Off');b.classList.toggle('live',on&&g.state.startsWith('building'));b.classList.toggle('off',!on);
 const sk=Object.entries(g.skipped||{});b.title=`Makes the full-song preview of every song in the background, so it is ready when you open the song. It waits while something else runs. Click to turn it ${on?'off':'on'}.${on?'\nNow: '+st:''}`+(g.current?` · ${g.current.song}`:'')+(sk.length?`\nSkipped:\n`+sk.map(([n,w])=>`· ${n}: ${w}`).join('\n'):'')}
// 2.20.0: the anchor editor's prep, made in the background for Poor / Unverified / stuck songs
// 2.22.0: a progress ring on the song being prepared for the anchor editor (editor prep or background prep), with
// four small icons that fill in as each part is made (from /api/prep: what is really made), and a green tick when ready
S.pring={name:null,steps:null,at:0,busy:false,tick:null};
function pringWho(){const ed=typeof AE!=='undefined'&&AE.open&&AE.autoBusy?AE.name:null;const g=S.bgprep;return ed||(g&&g.on&&g.state==='preparing'?g.song:null)}
async function pringTick(){const P=S.pring,n=pringWho(),now=Date.now();
 if(!n){if(P.name&&P.steps){const all=P.steps.filter(s=>!s.skip).every(s=>s.done);if(all)P.tick={name:P.name,until:now+20000}}if(P.name){P.name=null;P.steps=null;pringPaint()}else if(P.tick&&now>P.tick.until){P.tick=null;pringPaint()}return}
 if(P.name!==n){P.name=n;P.steps=null;P.at=0;P.tick=null}
 if(P.busy||now-P.at<2500)return;P.busy=true;P.at=now;try{const r=await api('/api/prep?name='+encodeURIComponent(n));if(P.name===n)P.steps=r.steps}catch(e){}P.busy=false;pringPaint()}
function pringPaint(){document.querySelectorAll('[data-pring]').forEach(el=>{const h=pringHtml(el.dataset.pring);if(el.innerHTML!==h)el.innerHTML=h})}
function pringHtml(name){const P=S.pring;
 if(P.tick&&P.tick.name===name&&!(P.name===name))return '<span class="pring" title="Ready for the anchor editor"><b style="color:#5fd17a">✓</b></span>';
 if(P.name!==name)return '';const st=(P.steps||[]).filter(s=>!s.skip),tot=st.reduce((a,s)=>a+s.est,0)||1,pct=Math.round(100*st.filter(s=>s.done).reduce((a,s)=>a+s.est,0)/tot);
 const fx=(typeof AN!=='undefined'&&!AN.on)?'transition:none':'';
 return `<span class="pring" title="Getting this song ready for the anchor editor: ${pct}%${P.steps?'':' (checking…)'}"><svg width="14" height="14" viewBox="0 0 16 16" style="vertical-align:-2px"><circle cx="8" cy="8" r="6" fill="none" stroke="rgba(180,140,255,.25)" stroke-width="2.4"/><circle cx="8" cy="8" r="6" fill="none" stroke="#b48cff" stroke-width="2.4" pathLength="100" stroke-dasharray="${pct} 100" transform="rotate(-90 8 8)" stroke-linecap="round" style="${fx}"/></svg>`+'</span> '}
function drawPrep(){const b=$('#prepchip');if(!b||!S.bgprep)return;const g=S.bgprep;const on=g.on;const busy=on&&g.state==='preparing';
 $('#preptxt').textContent='Prepare hard songs: '+(on?'On':'Off');b.classList.toggle('live',busy);b.classList.toggle('off',!on);
 b.title=`Gets the anchor editor ready in the background for songs that Sync could not get right, so it opens faster. Only while you don't use the PC. Click to turn it ${on?'off':'on'}.${busy?`\nNow: ${g.song||''}`:''}`}
async function togglePrep(){const on=!(S.bgprep&&S.bgprep.on);try{await api('/api/settings',{bg_prep:on});toast(on?'On: the anchor editor is prepared for hard songs while the PC is idle':'Off. A step that is running is finished first');pollJobs()}catch(e){toast(esc(e.message),{bad:true})}}
async function toggleBg(){const on=!(S.bg&&S.bg.on);try{await api('/api/settings',{bg_previews:on});toast(on?'On: previews are made when nothing else is running':'Off: previews are only made when you ask for one');pollJobs()}catch(e){toast(esc(e.message),{bad:true})}}
function mmss2(t){return `${Math.floor(t/60)}:${(t%60).toFixed(2).padStart(5,'0')}`}
// ---------------------------------------------------------------- queue lanes (2.5.0)
function queueLine(){const Q=S.queue;if(!Q)return'';const nx=Q.next?S.jobs.find(x=>x.id===Q.next.id):null;let s='';
 if(nx)s+=`<span class="muted">Next: ${esc(nx.label)}${nx.song?' · '+esc(nx.song):''}${nx.lane==='click'?' (your click)':''}</span>`;
 for(const b of Q.batches||[]){const nm=b.kind==='sync'?'Sync all':b.kind==='verify'?'Check all':b.kind;s+=`<span class="muted">${nm}: ${b.paused_for?`paused for ${b.paused_for} click${b.paused_for>1?'s':''}, `:''}${b.left} song${b.left>1?'s':''} left${b.est?` · about ${dur(b.est)}`:''}</span>`}
 return s}
function queueBox(){const run=S.jobs.find(j=>j.status==='running');const q=S.jobs.filter(j=>j.status==='queued').sort((a,b)=>(a.pos||999)-(b.pos||999));if(!run&&!q.length)return'';
 const tag=j=>j.lane==='click'?'<span class="badge b-good">your click</span>':`<span class="badge b-warn">${j.batch?(j.batch.startsWith('sync')?'Sync all':j.batch.startsWith('verify')?'Check all':'batch'):'background'}</span>`;
 return `<div class="qbox"><div class="kv" style="margin-bottom:4px">One thing runs at a time. What you click goes before Sync all and Check all.</div>
 ${run?`<div class="qrow"><span class="s s-running">running</span><span class="qt">${esc(run.label)}${run.song?' · '+esc(run.song):''}</span>${tag(run)}</div>`:''}
 ${q.map(j=>`<div class="qrow"><span class="s s-queued">${j.pos?ord(j.pos):'queued'}</span><span class="qt">${esc(j.label)}${j.song?' · '+esc(j.song):''}</span>${tag(j)}<span class="spacer"></span>${j.pos>1?`<button class="btn ghost sm" onclick="event.stopPropagation();doNext(${j.id})">Do next</button>`:''}<button class="btn ghost sm" onclick="event.stopPropagation();stopJob(${j.id})">Cancel</button></div>`).join('')}</div>`}
async function doNext(id){try{await api('/api/job-next',{id});toast('Moved to the front: it runs as soon as the current job ends');pollJobs()}catch(e){toast(esc(e.message),{bad:true})}}

// ---------------------------------------------------------------- 2.6.0: search all videos, "no video" decision
function lockedRow(s){return `<tr class="row lockedrow ${S.sel===s.name?'sel':''} ${S.tick.has(s.name)?'ticked':''}" data-name="${esc(s.name)}" onclick="openSong(this.dataset.name)">
<td onclick="event.stopPropagation()"><input type="checkbox" data-tk="${esc(s.name)}" ${S.tick.has(s.name)?'checked':''} onclick="tickRow(event,this)"></td>
<td colspan="5"><span class="locktag">🔒 No video wanted</span> <span class="t1" style="display:inline">${esc(s.title)}</span> <span class="t2" style="display:inline">· ${esc(s.artist)}</span></td>
<td onclick="event.stopPropagation()"><button class="btn ghost sm" onclick="unlockNoVideo([${jsq(s.name)}])">Allow a video</button></td></tr>`}
function lockedPanel(s){const lk=s.locked||{};
 return `<div class="ph"><div style="min-width:0"><h2 style="font-size:19px">${esc(s.title)}</h2><div class="muted">${esc(s.artist)}</div></div><button class="btn ghost sm x" onclick="S.sel=null;go('work')">✕</button></div>
 <div class="infobox" style="font-size:13.5px"><b>🔒 No video wanted</b> ${ago(lk.at)}. You chose to keep this song without a video, so everything skips it.${lk.parked?` Its old video was set aside as <span class="mono">${esc(lk.parked)}</span>; Allow a video puts it back.`:''}</div>
 <div class="row-btns" style="margin-top:10px"><button class="btn primary sm" onclick="unlockNoVideo([S.sel])">Allow a video</button><button class="btn sm" onclick="api('/api/open-folder',{name:S.sel})">Open folder</button></div>
 <div class="sec"><h3>History</h3><div class="hist">${(s.history||[]).slice(-8).reverse().map(h=>`<div><span>${esc(h.job)}</span><span class="mono muted" title="${esc(h.last)}">${esc(h.status)} · ${ago(h.at)}</span></div>`).join('')}</div></div>`}
async function lockNoVideo(names){if(!names.length)return;try{const r=await api('/api/lock-novideo',{names,lock:true});S.tick=new Set();renderWork();
 toast(`No video wanted${names.length>1?` (${r.count} songs)`:''} · <u>Undo</u>`,{click:()=>unlockNoVideo(names)})}catch(e){toast(esc(e.message),{bad:true})}}
async function unlockNoVideo(names){if(!names.length)return;try{const r=await api('/api/lock-novideo',{names,lock:false});toast(`${pl(r.count,'song')} can have a video again`);renderWork()}catch(e){toast(esc(e.message),{bad:true})}}
S._srch={inc:false,again:false};
async function searchAll(){const count=async()=>api('/api/search-count',{include_with_video:S._srch.inc,again:S._srch.again});let c=await count();
 const body=()=>`<h2>Search YouTube for ${c.count} song${c.count===1?'':'s'}</h2><p class="kv">Nothing is downloaded: the results wait on each song's page, where you pick one.${c.skipped_cached?` ${pl(c.skipped_cached,'song')} searched before ${c.skipped_cached===1?'is':'are'} skipped.`:''}</p>
 <label class="kv" style="display:block"><input type="checkbox" ${S._srch.inc?'checked':''} onchange="S._srch.inc=this.checked;searchAllRefresh()"> also songs whose video doesn't line up well</label>
 <label class="kv" style="display:block"><input type="checkbox" ${S._srch.again?'checked':''} onchange="S._srch.again=this.checked;searchAllRefresh()"> search again songs already searched</label>`;
 window.searchAllRefresh=async()=>{c=await count();const h=$('#mbox h2');if(h)h.textContent=`Search YouTube for ${c.count} song${c.count===1?'':'s'}`};
 const v=await modal(body(),[{label:'Cancel',value:0},{label:'Search',value:1,cls:'primary'}]);if(!v)return;
 start('search-all','',async()=>{const r=await api('/api/search-all',{include_with_video:S._srch.inc,again:S._srch.again});if(!r.queued.length)toast('Nothing to search');else toast(`Searching for ${pl(r.queued.length,'song')}`);return r})}


// 2.7.3: write the tool's measured delay although Sync refused it (speed mismatch / low agreement)
function forceApply(){start('forceapply',S.sel,()=>api('/api/action',{name:S.sel,action:'forceapply'}))}

// 2.8.0: song / video length (panel), length difference colours (picker)
function lenDiff(d){const a=Math.abs(d),col=a<=5?'var(--ok)':a<=20?'var(--warn)':'var(--bad)';return `<span style="color:${col};font-weight:600">(${d>=0?'+':'−'}${a.toFixed(0)} s)</span>`}
function altLine(s){if(!s.alt_video)return'';return `<div class="kv" style="color:var(--warn);margin-top:4px">The video is <b>${esc(s.alt_video)}</b>, but it has to be an .mp4 before it can be synced. ${abtn('convertvideo','Convert to video.mp4','sm primary',s.name,`start('convertvideo',S.sel,()=>api('/api/action',{name:S.sel,action:'convertvideo'}))`)} <span class="muted">${/\.mov$/i.test(s.alt_video)?'H.264 is re-packaged without re-encoding':'re-encoded to near-lossless H.264'}; the original is kept as video.original${esc(s.alt_video.slice(5))}</span></div>`}
function coverLine(s){const r=(s.facts||{}).resolution;if(!r||!r.cover)return altLine(s);return `<div class="kv" style="color:var(--warn);margin-top:4px">This video file also holds an embedded cover image. ${abtn('stripcover','Remove cover image','sm',s.name,`start('stripcover',S.sel,()=>api('/api/action',{name:S.sel,action:'stripcover'}))`)} <span class="muted">lossless; the old file is kept as video.withcover.mp4</span></div>`}
// the three video types; a convert button for each one the song's video isn't
const VT=[['h264','H.264','plays in both games, biggest files'],['h265','H.265','smaller files, may not play in Clone Hero'],['av1','AV1','smallest files, may not play in Clone Hero']];
function vtOf(s){const c=((s.facts||{}).resolution||{}).codec;return c==='hevc'?'h265':c}
function lenLine(s){const f=s.facts||{};if(!f.song_len&&!f.video_len)return coverLine(s);const parts=[];if(f.song_len)parts.push(`Song <b>${mmss(f.song_len)}</b>`);if(f.video_len)parts.push(`Video <b>${mmss(f.video_len)}</b>${f.song_len?' '+lenDiff(f.video_len-f.song_len):''}${(f.resolution||{}).codec?' · '+esc(f.resolution.codec.toUpperCase().replace('HEVC','H.265').replace('H264','H.264')):''}`);return `<div class="kv" style="margin-top:2px">${parts.join(' · ')}</div>${coverLine(s)}`}

// 2.8.2: write the measured delay from the Finish list, then show the list again
async function finForce(n){try{const r=await api('/api/action',{name:n,action:'forceapply'});toast('Writing the measured delay…');pollJobs();const id=(r.queued||[])[0];
 for(let i=0;i<120&&id!=null;i++){await new Promise(z=>setTimeout(z,1000));const j=await api('/api/job?id='+id);if(!['queued','running'].includes(j.status)){toast(j.status==='done'?'Measured delay written':'Could not write the delay: '+esc(j.last||''),{bad:j.status!=='done'});break}}
 if(S.view==='finish')renderFinish()}catch(e){toast(esc(e.message),{bad:true})}}

// the type for new downloads and repairs (a setting), and converting on request
async function setVideoType(t){try{await api('/api/settings',{video_type:t});toast(`New downloads and repairs are now ${VT.find(x=>x[0]===t)[1]}`);if(S.view==='home')renderHome()}catch(e){toast(esc(e.message),{bad:true})}}
async function hevcMany(names){if(!names.length)return;const t=await modal(`<h2>Convert ${names.length} video${names.length===1?'':'s'}</h2><p>They are converted one at a time, and a game gets the processor first. A video that already is the type you choose is skipped. Each original is kept as <span class="mono">video.original.mp4</span> until you clean up.</p><p class="kv">${VT.map(x=>`<b>${x[1]}</b>: ${x[2]}`).join('<br>')}</p>`,[{label:'Cancel',value:''},...VT.map(x=>({label:x[1],value:x[0]}))]);if(!t)return;let n=0;
 for(const x of names){try{await api('/api/action',{name:x,action:'hevc',video_type:t});n++}catch(e){toast(esc(x)+': '+esc(e.message),{bad:true})}}toast(`${pl(n,'video')} waiting to be converted`);pollJobs()}


// ---- 2.11.1: beat-ambiguous verify misses + anchored by ear (the verdict itself is unchanged)
function beatShort(s){const b=s.check&&s.check.beat;if(!b||!b.beat_ambiguous)return '';return ` <span class="beatamb" title="${esc(b.summary)}">+${b.beat_ambiguous} on a beat</span>`}
function beatLong(s){const b=s.check&&s.check.beat;if(!b||!b.beat_ambiguous)return '';
 return `<div class="kv beatamb">Some misses are exactly one beat away (${esc(b.summary)}). The check may have counted the wrong beat; with those, ${b.landed_or_beat} of ${b.counted} line up. Trust the preview here.</div>`}
