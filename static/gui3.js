// RhythmSync GUI 3.0.0: the new frame.
// A left menu everywhere, All songs as a song list next to the full song page (or a Table with ticks and the bulk
// bar, remembered), a bottom job bar only while something runs. Every 2.24.0 feature is still here: this file only
// changes where things are drawn. It reuses app.js's functions (the same requests, the same rules) and replaces
// renderWork / renderPanel / crumbs / runbar / liveRows with versions for the new layout.
S.layout=localStorage.getItem('rs3-layout')==='table'?'table':'list';
S.sort=localStorage.getItem('rs3-sort')||'need';
S.q='';
const NAV_NEXT=[['novideo','Find a video','#7fb2ff'],['needs','Sync','#f2a33a'],['ear','Listen','#f0c04a'],['ready','Finish','#5fd17a']];
const NAV_ONLY=[['found','Videos to choose from'],['why','Problem songs'],['locked','No video wanted'],['done','Finished']];
const NAV_TIP={all:'Every song in the Working folder',novideo:'Songs that have no video yet',needs:'Songs whose video still has to be lined up',ear:"Songs the check wasn't sure about: watch a few seconds and decide",ready:'Songs that are in sync: trim the video, remove its sound and clean up',found:'Songs without a video that you searched for: pick one of the results',why:'Songs that did not pass the check, with the reason',locked:'Songs you chose to keep without a video',done:"Songs to move to your game's songs folder",cleanup:'Clear old backups and previews'};
const VCOL={Excellent:'#5fd17a',Good:'#4fc4b5',Fair:'#f0c04a',Poor:'#ff7b72'};

// ---- the menu
function navCount(f){const sg=S.songs;if(!sg)return'';if(f==='why')return sg.filter(s=>s.bucket!=='done'&&s.bucket!=='locked'&&s.has_video&&!s.anchored_stamp&&(s.verdict==='Poor'||s.verdict==='Unverified')).length;return sg.filter(s=>inFilter(s,f)).length}
function navItem(label,on,click,count,col,bx,tip){return `<a href="#" title="${esc(tip||'')}" class="nv${on?' on':''}" ${bx?`data-bx="${bx}"`:''} onclick="${click};return false"><span>${label}</span><span class="nc" ${col?`style="color:${col}"`:''}>${count===''||count==null?'':count}</span></a>`}
function drawNav(){const n=$('#navlinks');if(!n)return;const v=S.view,f=S.filter,w=v==='work';
 let h=navItem('Overview',v==='home'||v==='summaries',"go('home')")+navItem('All songs',w&&f==='all',"S.filter='all';if(S.layout==='table')S.sel=null;go('work')",navCount('all'),'','',NAV_TIP.all);
 h+='<div class="nh">Steps, in order</div>';
 for(const [k,l,c] of NAV_NEXT){if(k==='ear')h+=navItem(l,v==='listen',"go('listen')",navCount('ear'),c,k,NAV_TIP[k]);else if(k==='ready')h+=navItem(l,v==='finish',"S.finNames=null;go('finish')",navCount('ready'),c,k,NAV_TIP[k]);else h+=navItem(l,w&&f===k,`S.filter='${k}';go('work')`,navCount(k),c,k,NAV_TIP[k])}
 h+='<div class="nh">Lists</div>';
 for(const [k,l] of NAV_ONLY){if(k==='why')h+=navItem(l,v==='why',"go('why')",navCount('why'),'','',NAV_TIP.why);else h+=navItem(l,w&&f===k,`S.filter='${k}';go('work')`,navCount(k),'',k==='done'?k:'',NAV_TIP[k])}
 h+='<div class="nh">Tidy up</div>'+navItem('Cleanup',v==='cleanup',"go('cleanup')",'','','',NAV_TIP.cleanup)+navItem('Settings',false,"stay();location.href='/setup'")+navItem('Send feedback',false,'fbOpen()','','','','Report a bug, ask for something or ask a question, by email');
 if(n._h!==h){n.innerHTML=h;n._h=h}}
async function navSongs(force){if(S._navOk&&!force)return;S._navOk=true;try{const r=await api('/api/songs');S.songs=r.songs;S.working=r.working;drawNav()}catch(e){S._navOk=false}}
function crumbs(){drawNav();navSongs();const t={home:'Overview',work:'All songs',listen:'Listen',finish:'Finish',cleanup:'Cleanup',summaries:'Reports',why:'Problem songs'}[S.view]||'';document.title=(t?t+' · ':'')+(window.APP_NAME||'RhythmSync')}

// ---- covers: the song's own album art (cached thumbnails), or a letter tile
function tileCol(s){let h=0;for(const ch of s)h=(h*31+ch.charCodeAt(0))>>>0;const P=[['#23406b','#f2b84b'],['#5a2450','#ff8f7b'],['#154a4a','#cfe8d5'],['#3f5a26','#f0e3a1'],['#4a2430','#ff9d6b'],['#2a1f4d','#a78bfa'],['#1f4a63','#9be3ff'],['#5c3a1b','#ffd08a']];return P[h%P.length]}
function coverHtml(s,px){const t=(s.title||s.name||'?').replace(/^(the|a)\s+/i,'');const [bg,fg]=tileCol(s.name);const letter=esc((t.match(/[\p{L}\p{N}]/u)||['?'])[0].toUpperCase());
 const tile=`<span class="cv3" style="width:${px}px;height:${px}px;background:${bg};color:${fg};font-size:${Math.round(px*.46)}px">${letter}</span>`;
 if(!s.cover)return tile;return `<span class="cv3" style="width:${px}px;height:${px}px;background:${bg};color:${fg};font-size:${Math.round(px*.46)}px">${letter}<img loading="lazy" alt="" src="/api/cover?name=${enc(s.name)}" onerror="this.remove()"></span>`}

// ---- All songs
const EMPTY={novideo:'Every song has a video.',needs:'Nothing to sync. A song comes here when it gets a new video.',found:'No search results are waiting. Use Search in Find a video.',locked:'None. To keep a song without a video, open it and choose More > No video wanted.',done:'No finished songs yet.'};
function sortSongs(a){const rank={needs:0,ear:1,novideo:2,ready:3,locked:5,done:6};const k=S.sort;
 const cmp=(p,q)=>String(p||'').localeCompare(String(q||''),undefined,{sensitivity:'base',numeric:true});
 return a.slice().sort((x,y)=>k==='score'?((scoreRank(y)-scoreRank(x))||cmp(x.title,y.title)):k==='title'?(cmp(x.title,y.title)||cmp(x.artist,y.artist)):k==='artist'?(cmp(x.artist,y.artist)||cmp(x.title,y.title)):k==='recent'?(y.last_change||0)-(x.last_change||0):((rank[x.bucket]??4)-(rank[y.bucket]??4))||String(x.title).localeCompare(String(y.title)))}
function verdictTxt(s){if(s.bucket==='locked')return['No video wanted','#8a93a5'];if(!s.has_video)return['No video','#7fb2ff'];if(!s.verdict||s.verdict==='Unverified')return[s.verdict||'Not synced yet','#b3bccb'];return[s.verdict,VCOL[s.verdict]||'#b3bccb']}
function nextTxt(s){if(s.bucket==='done')return s.done.at?'finished '+ago(s.done.at):'finished';if(s.bucket==='novideo'&&s.found)return s.found.error?'search failed':s.found.n?`${pl(s.found.n,'video')} to choose from`:'nothing found';return s.next||''}
function rowHtml(s){const [vt,vc]=verdictTxt(s);const w=s.check&&!s.stale&&s.check.windows&&!s.anchored_stamp?` <span class="mono w">${esc(s.check.windows)}</span>`:'';const nx=nextTxt(s);
 return `<div class="srow${S.sel===s.name?' sel':''}${s.bucket==='done'?' donerow':''}" data-name="${esc(s.name)}" onclick="openSong(this.dataset.name)">${coverHtml(s,42)}
<div class="st"><div class="t1"><span data-pring="${esc(s.name)}">${pringHtml(s.name)}</span>${conMark(s)}${esc(s.title)}</div><div class="t2">${esc(s.artist)}</div></div>
<div class="sv"><div style="color:${vc}">${s.score&&s.has_video&&s.bucket!=='locked'?scoreHtml(s.score):esc(vt)}${s.stale&&!s.anchored_stamp?'<span class="stale">*</span>':''}${w}${s.ear?'<span class="earm" title="You said it sounds right">✓</span>':''}</div><div class="t2 nx" data-next="${esc(s.name)}" data-idle="${esc(nx)}">${esc(nx)}</div></div></div>`}
async function renderWork(){const lst=$('#slist'),keepL=lst?lst.scrollTop:0,keep=$('#panel')?$('#panel').scrollTop:0;const vp=document.querySelector('#panel video');const vt=vp?[vp.currentSrc,vp.currentTime,vp.paused]:null;
 const r=S._noFetch&&S._lastR?S._lastR:await api('/api/songs');S._noFetch=false;if(S.view!=='work')return;S._lastR=r;S.songs=r.songs;S.working=r.working;drawNav();const sg=S.songs;if(S.sel&&!sg.some(s=>s.name===S.sel))S.sel=null;const cnt=f=>sg.filter(s=>inFilter(s,f)).length;
 S.tick=new Set([...S.tick].filter(n=>sg.some(s=>s.name===n)));
 const sm=r.summary&&!dismissed(r.summary.id)?summaryCard(r.summary,true):'';
 if(S.layout==='table'&&!S.sel){await renderTable(r,sg,cnt,sm,keep,vt);return}
 const q=S.q.trim().toLowerCase();let shown=sg.filter(s=>inFilter(s,S.filter));if(q)shown=shown.filter(s=>(s.title+' '+s.artist+' '+s.name).toLowerCase().includes(q));shown=sortSongs(shown);S.shown=shown.map(s=>s.name);
 const fl=(FILTERS.find(x=>x[0]===S.filter)||[0,S.filter])[1];
 const act=S.filter==='novideo'?abtn('search-all',`Search ${cnt('novideo')}…`,'sm primary','',"searchAll()"):S.filter==='needs'&&cnt('needs')?abtn('sync-all',`Sync ${cnt('needs')}`,'sm primary','',"start('sync-all','',()=>syncAll())"):'';
 const head=`<div class="lh"><div class="lt"><b>${esc(fl)}</b><span class="mono muted">${shown.length}</span><span class="spacer"></span>${act}<button class="btn sm" onclick="addSongs()">Add songs</button><button class="btn sm" onclick="setLayout('table')">${S.layout==='table'?'Back to table':'Table'}</button></div>
<div class="lt"><input id="q3" placeholder="Find a song" value="${esc(S.q)}" oninput="S.q=this.value;clearTimeout(S._qt);S._qt=setTimeout(()=>(S._noFetch=true,renderWork()).then(()=>{const i=$('#q3');if(i){i.focus();i.setSelectionRange(i.value.length,i.value.length)}}),160)">${sortSel('')}</div></div>`;
 const rows=shown.map(rowHtml).join('')||`<div class="empty">${sg.length?(q?'No song matches.':EMPTY[S.filter]||'No songs here.'):'No songs yet. Add some, or drop song folders on this window.<div style="margin-top:10px"><button class="btn sm primary" onclick="addSongs()">Add songs</button></div>'}</div>`;
 const right=S.sel?'<div id="panel" class="spage"></div>':`<div class="spage none">${sm}<div class="empty big">${!sg.length?'Your songs show up on the left.':shown.length?'Pick a song on the left to see it here.':''}</div></div>`;
 $('#main').innerHTML=`<div class="l3"><section class="scol">${head}${S.sel&&sm?`<div class="smwrap">${miniSummary(r.summary)}</div>`:''}${conProblems(r)}<div id="slist">${rows}</div>${conGone(r)}</section>${right}</div>`;
 const l2=$('#slist');if(l2){l2.scrollTop=keepL;if(S._jump){const e=l2.querySelector('.srow.sel');if(e&&(e.offsetTop<l2.scrollTop||e.offsetTop>l2.scrollTop+l2.clientHeight-60))e.scrollIntoView({block:'center'})}}
 liveRows();liveButtons();if(window.gaWork)gaWork(sg,sm?r.summary:null);if(S.sel)await renderPanel(keep,vt)}
function miniSummary(s){const t=sumTitle(s);
 return `<div class="card summary mini"><div class="lt"><b>${t}</b><span class="spacer"></span><a href="#summaries">details</a><button class="btn ghost sm" onclick="dismiss('${s.id}')">✕</button></div><div class="kv">${sumLine(s)}</div>${(s.counts.ear||0)?`<div class="row-btns" style="margin-top:6px"><button class="btn sm" onclick="go('listen')">Listen to ${s.counts.ear}</button></div>`:''}</div>`}
function setLayout(l){S.layout=l;localStorage.setItem('rs3-layout',l);if(l==='table')S.sel=null;go('work')}
async function renderTable(r,sg,cnt,sm,keep,vt){const unchecked=sg.filter(s=>s.has_video&&(!s.check||s.stale)&&!s.audio_stripped&&s.bucket!=='done').length;
 const pipe=[['Songs',sg.length,`<button class="btn sm" onclick="addSongs()">Add songs</button> <button class="btn sm" onclick="openFolder()">Open the folder</button>`],
 ['Find a video',cnt('novideo'),abtn('search-all',`Search ${cnt('novideo')}…`,'sm','',"searchAll()")+(cnt('found')?` <button class="btn ghost sm" onclick="S.filter='found';renderWork()">${cnt('found')} found</button>`:'')],
 ['Sync',cnt('needs'),abtn('sync-all',cnt('needs')?`Sync ${cnt('needs')}`:'Sync',`sm${cnt('needs')?' primary':''}`,'',"start('sync-all','',()=>syncAll())")],
 ['Listen',cnt('ear'),`<button class="btn sm" onclick="go('listen')">Listen</button>`],
 ['Finish',cnt('ready'),`<button class="btn sm ${cnt('ready')?'primary':''}" onclick="S.finNames=null;go('finish')">Finish…</button>`],
 ['Not checked',unchecked,abtn('verify-all','Check all','sm','',"start('verify-all','',()=>api('/api/verify',{all:true}))")]];
 const q=S.q.trim().toLowerCase();let shown=sg.filter(s=>inFilter(s,S.filter));if(q)shown=shown.filter(s=>(s.title+' '+s.artist+' '+s.name).toLowerCase().includes(q));shown=sortSongs(shown).sort((a,b)=>(a.bucket==='locked')-(b.bucket==='locked'));S.shown=shown.map(s=>s.name);
 const rows=shown.map(s=>{if(s.bucket==='locked')return lockedRow(s);const nx=s.bucket==='novideo'&&s.found?(s.found.error?'search failed: '+(s.found.error.why||''):s.found.n?`${pl(s.found.n,'video')} to choose from`:'searched: nothing found'):(s.next||'');const idle=`<span class="next${s.stuck&&nx===s.stuck.reason?' stuck':''}">${esc(nx)}</span>`;
 return `<tr class="row ${s.bucket==='done'?'donerow':''} ${S.tick.has(s.name)?'ticked':''}" data-name="${esc(s.name)}" onclick="openSong(this.dataset.name)">
<td onclick="event.stopPropagation()"><input type="checkbox" data-tk="${esc(s.name)}" ${S.tick.has(s.name)?'checked':''} onclick="tickRow(event,this)"></td>
<td><div class="tcell">${coverHtml(s,34)}<div style="min-width:0"><div class="t1"><span data-pring="${esc(s.name)}">${pringHtml(s.name)}</span>${conMark(s)}${esc(s.title)}</div><div class="t2">${esc(s.artist)}</div></div></div></td>
<td>${pill(s.score||s.verdict)}${s.stale&&!s.anchored_stamp?'<span class="stale">changed since check</span>':''}${s.check&&!s.stale&&s.check.windows&&!s.anchored_stamp?`<div class="t2 mono">${esc(s.check.windows)}${beatShort(s)}</div>`:''}${s.anchored&&!s.anchored_stamp?'<div class="t2 anch" title="You set anchors for this song in the anchor editor, but this video was not made from them">anchors set</div>':''}</td>
<td class="mono">${s.delay_ms==null?'<span class="muted">–</span>':s.delay_ms.toFixed(2)}</td>
<td class="muted">${ago(s.last_change)}</td>
<td onclick="event.stopPropagation()"><input type="checkbox" ${s.ear?'checked':''} ${s.has_video&&s.bucket!=='done'?'':'disabled'} onchange="setEar(this.closest('tr').dataset.name,this.checked)"></td>
<td data-next="${esc(s.name)}" data-idle="${esc(idle)}">${idle}</td></tr>`}).join('');
 $('#main').innerHTML=`<div class="tpage">${sm}<div class="lt" style="margin-bottom:12px"><h2 style="margin:0">${esc((FILTERS.find(x=>x[0]===S.filter)||[0,'All songs'])[1])}</h2><span class="mono muted">${shown.length}</span><input id="q3" placeholder="Find a song" value="${esc(S.q)}" style="width:240px" oninput="S.q=this.value;clearTimeout(S._qt);S._qt=setTimeout(()=>(S._noFetch=true,renderWork()).then(()=>{const i=$('#q3');if(i){i.focus();i.setSelectionRange(i.value.length,i.value.length)}}),160)"><span class="spacer"></span><button class="btn sm" onclick="setLayout('list')">List view</button></div>
<div class="pipe">${pipe.map(p=>`<div><div class="l">${p[0]}</div><div class="n">${p[1]}</div><div class="row-btns" style="margin-top:4px">${p[2]}</div></div>`).join('')}</div>
<div class="toolbar">${FILTERS.map(f=>`<button class="fchip ${S.filter===f[0]?'on':''}" onclick="S.filter='${f[0]}';renderWork()">${f[1]}<span class="c">${cnt(f[0])}</span></button>`).join('')}</div>
<div class="toolbar tickbar" id="tickbar"></div>
${conProblems(r)}<div class="tablewrap"><table><thead><tr><th><input type="checkbox" title="Tick all shown" ${shown.length&&shown.every(s=>S.tick.has(s.name))?'checked':''} onclick="tickAll(this.checked)"></th><th>Song ${sortSel('thsort')}</th><th>Check</th><th title="Milliseconds, written to song.ini">Delay</th><th>Last change</th><th title="Tick a song when the preview looks and sounds right to you">Sounds right</th><th>Next step</th></tr></thead><tbody>${rows||'<tr><td colspan=7 class="muted">No songs here.</td></tr>'}</tbody></table></div>${conGone(r)}
<p class="muted mono" style="font-size:12px">${esc(S.working)}</p></div>`;
 drawTickbar();liveRows();liveButtons();if(window.gaWork)gaWork(sg,sm?r.summary:null)}
function openSong(n){S.sel=n;S.at=null;S._jump=true;S.showLog=false;go('work',n)}
function liveRows(){$$('[data-next]').forEach(td=>{const n=td.dataset.next;const js=jobsFor(n);const tr=td.closest('tr,.srow');if(!tr)return;
 if(js.length){const j=js.find(x=>x.status==='running')||js[0];tr.classList.add('busy');const rem=remaining(j),tot=elapsed(j)+(rem||0);
  td.innerHTML=`<div class="live-st">${j.status==='running'?'● ':'◌ '}${esc(j.status==='running'?(stepInfo(j).cur?.title||j.label):j.label)}${j.status==='running'?' '+dur(elapsed(j)):' · waiting'}${j.status==='running'&&tot?`<div class="bar2"><i style="width:${Math.min(100,100*elapsed(j)/tot).toFixed(0)}%"></i></div>`:''}</div>`}
 else if(tr.classList.contains('busy')){tr.classList.remove('busy');td.innerHTML=td.classList.contains('nx')?esc(td.dataset.idle||''):(td.dataset.idle||'')}})}

// ---- the song page
// 3.4.0: charts, numbers, anchors, logs and the rarer tools only show with Advanced on (elements with the class adv)
S.adv=localStorage.getItem('rs-adv')==='1';document.body.classList.toggle('simple',!S.adv);
function setAdv(on){S.adv=on;localStorage.setItem('rs-adv',on?'1':'0');document.body.classList.toggle('simple',!on);toast(on?'Charts, numbers and more tools are shown':'Only the main steps are shown')}
const STEPS=['Video','Sync','Watch','Finish'];
const stepNow=s=>s.bucket==='done'?5:!s.has_video&&!s.alt_video?1:s.bucket==='needs'?2:s.bucket==='ear'?3:4;
function stepBar(s){const at=stepNow(s);return `<ol class="stepbar" aria-label="Steps">${STEPS.map((l,i)=>{const n=i+1,opt=n===3&&at===4&&!s.ear,c=opt?'opt':n<at?'ok':n===at?'on':'';
  return `<li class="${c}" data-n="${n}" ${n===at?'aria-current="step"':''}><i>${c==='ok'?'✓':n}</i><span>${l}${opt?' <em>if you like</em>':''}</span></li>`}).join('')}</ol>`}
// the step a running job belongs to pulses
function liveBar(){const b=$('#panel .stepbar');if(!b||!S.song)return;const j=jobsFor(S.sel).find(x=>x.status==='running'),k=!j?0:j.kind==='download'||j.act==='search'?1:j.kind==='finish'?4:/^(sync|repair|repair-chords|fix|anchor-repair|verify)$/.test(j.act||j.kind)?2:0;
 b.querySelectorAll('li').forEach(e=>e.classList.toggle('busy',+e.dataset.n===k))}
// under the preview, once there is something to judge
function matchBox(s){if(!s.has_video||s.ear||!['ear','ready'].includes(s.bucket))return'';return `<div class="mbx"><b>Does it match?</b><button class="btn sm" onclick="earSet(S.sel,true)">It matches</button><button class="btn sm" onclick="songOff()">It's off…</button>${s.bucket==='ready'?`<span class="kv">${s.anchored_stamp?'You lined it up by hand':'The check says yes'}, so this is optional.</span>`:''}</div>`}
async function songOff(){const s=S.song;if(!s)return;try{if(await askOff(s))renderWork()}catch(e){toast(esc(e.message),{bad:true})}}
function recAction(s){if(s.bucket==='done')return `<button class="btn primary big" onclick="openFolder(${s.con?'':'S.sel'})">${s.con?(s.con.present?'Open the CON\'s folder':'Open the Working folder'):'Open its folder'}</button>`;if(s.stuck||s.ear_note)return'';
 if(!s.has_video)return s.found&&s.found.n?`<button class="btn primary big" onclick="findVideo()">Choose a video</button>`:abtn('search','Find a video','primary big',s.name,'findVideo()');
 if(s.bucket==='needs')return abtn('sync','Sync','primary big',s.name,`start('sync',S.sel,()=>api('/api/sync',{name:S.sel}))`)+'<div class="kv" style="margin-top:6px">Works out when the video has to start, and checks the whole song. This takes a minute or so.</div>';
 if(s.bucket==='ear')return '<div class="kv">Watch the preview, then press It matches or It\'s off under it.</div>'+(!s.audio_stripped&&/^(Poor|Fair)$/.test(s.verdict)?'<button class="btn sm" style="margin-top:8px" onclick="aeOpen(S.sel)">Line it up by hand</button>':'');
 if(s.bucket==='ready')return `<button class="btn primary big" onclick="S.finNames=[S.sel];go('finish')">Finish…</button><div class="kv" style="margin-top:6px">${s.anchored_stamp?'You lined it up by hand.':'It is in sync.'} Watch the preview if you like, then trim it, remove the video's sound and clean up.</div>`;
 return ''}
function verdictBlock(s,c){if(s.anchored_stamp)return `<div class="vb">${scoreHtml(s.score,true)}</div><p class="why">You lined this video up with anchors, so it isn't given a score.</p>`;
 const [vt,vc]=verdictTxt(s);const w=c&&!s.stale&&c.windows?String(c.windows).split('/'):null;
 const why=s.stale?'The video or delay changed since the last check. Press Sync or Check again.':c&&c.dense&&c.dense.rows&&!s.stuck?curveCaption(c,s):s.has_video&&!s.stuck&&VWHAT[s.verdict]||'';
 return `<div class="vb">${s.score&&s.score.kind==='stars'?scoreHtml(s.score,true):`${s.score?scoreHtml(s.score,true):''}<span class="vbig" style="color:${vc}" title="${esc(VWHAT[s.verdict]||'')}">${esc(vt)}</span>`}${w&&w.length===2?`<span class="muted" title="The song is checked at ${esc(w[1])} spots">${esc(w[0])} of ${esc(w[1])} spots line up</span>`:''}</div>${why?`<p class="why">${why}</p>`:''}`}
// 3.0.1: the ear tick on the song page (the same request as the table's Ear box, disabled in the same cases)
// Rock Band CONs: YARG plays the CON as it is; Finish builds the delay into a video beside it
function conMark(s){const c=s.con;if(!c)return'';return `<span class="conm" title="From the Rock Band CON ${esc(c.file)}${c.multi?' (song '+esc(c.short)+')':''}. The CON is never changed.">CON</span>`}
function conBox(s){const c=s.con;if(!c)return'';const hv=s.has_video,d=s.delay_ms;let st,cls='';
 if(!c.present){if(s.done)return'';st=`The CON is no longer in the Working folder. Put it back to finish this song.`;cls=' bad'}
 else if(c.current)st=`<b>${esc(c.video_name)}</b> is beside the CON, with the ${(d/1000).toFixed(2)} s delay built in${c.plan&&c.plan.check_err_ms!=null?' and its timing checked':c.plan&&c.plan.frames&&c.plan.frames.ok?' and its pictures checked':''}.`;
 else if(c.made){st=`<b>${esc(c.video_name)} is out of date:</b> the video or delay changed since it was made. Finish makes it again.`;cls=' warn'}
 else st=`${hv&&d!=null?'':'Find a video and sync it as usual. '}YARG can't read a delay for a CON, so Finish makes <b>${esc(c.video_name)}</b> beside it with the delay built in.`;
 return `<div class="conbox${cls}"><div class="ch"><span class="conm">CON</span> <span class="mono" title="${esc(c.file)}">${esc(c.file)}</span>${c.multi?` <span class="kv">· song ${esc(c.short)}</span>`:''}</div><div class="cb">${st}</div></div>`}
function conGone(r){const n=(r&&r.con_gone)||0;return n?`<div class="congone">${n===1?'1 song is':n+' songs are'} hidden because ${n===1?'its':'their'} CON is gone. Put the CON back to see ${n===1?'it':'them'} again, or <a href="#cleanup">clear ${n===1?'it':'them'} in Cleanup</a>.</div>`:''}
function conProblems(r){const p=(r&&r.con_problems)||[];if(!p.length)return'';return `<div class="conprob"><b>${p.length===1?"A Rock Band song can't be used":p.length+" Rock Band songs can't be used"}</b>${p.slice(0,6).map(x=>`<div><span class="mono">${esc(x.file)}</span>${x.song?' · '+esc(x.song):''}: ${esc(x.why)}${x.kind==='encrypted'||x.kind==='nosongs'?'':` <button class="btn sm" data-file="${esc(x.file)}" onclick="conReread(this.dataset.file)">Read again</button>`}</div>`).join('')}${p.length>6?`<div class="kv">and ${p.length-6} more</div>`:''}</div>`}
async function conReread(f){try{await api('/api/con-reread',{file:f});toast('Reading '+esc(f)+' again');renderWork()}catch(e){toast(esc(e.message),{bad:true})}}
function sideHtml(s,c){return `${verdictBlock(s,c)}${earTick(s)}${conBox(s)}${c&&!s.stale?beatLong(s):''}${recBox(s)}${recAction(s)?`<div class="ra">${recAction(s)}</div>`:''}${facts(s)}`}
// the song page's tick updates the list row, the menu counts and this side of the page in place, so the preview keeps playing
async function earSet(n,v){try{await api('/api/ear',{name:n,value:v})}catch(e){toast(esc(e.message),{bad:true});return}toast(v?'Marked: ready to finish':'Mark removed');
 try{const r=await api('/api/songs');S._lastR=r;S.songs=r.songs;drawNav();const s=r.songs.find(x=>x.name===n);const row=document.querySelector(`#slist .srow[data-name="${CSS.escape(n)}"]`);if(s&&row){row.outerHTML=rowHtml(s);const nr=document.querySelector(`#slist .srow[data-name="${CSS.escape(n)}"]`);if(nr&&S.sel===n)nr.classList.add('sel')}
  if(S.sel===n&&$('#panel .sright')){const s2=await api('/api/song?name='+enc(n));S.song=s2;$('#panel .sright').innerHTML=sideHtml(s2,s2.check_full);const mb=$('#matchBox');if(mb)mb.innerHTML=matchBox(s2);const sb=$('#panel .stepbar');if(sb)sb.outerHTML=stepBar(s2)}liveRows();liveButtons()}catch(e){renderWork()}}
function earTick(s){const ok=s.has_video&&s.bucket!=='done';if(!s.has_video)return'';return `<label class="ear3${ok?'':' off'}${s.ear?'':' adv'}" title="${ok?'Tick this when the preview matches the song. The song can then be finished, whatever the check says.':'This song is finished'}"><input type="checkbox" ${s.ear?'checked':''} ${ok?'':'disabled'} onchange="earSet(S.sel,this.checked)"> I watched it and it matches</label>`}
// the menu opens inside the song page: a narrow window puts the button on the left, where it was cut off
function placeMore(d){if(!d.open)return;const m=d.querySelector('.mbody'),p=$('#panel');if(!m||!p)return;const w=p.getBoundingClientRect(),b=d.getBoundingClientRect(),r=b.right-m.offsetWidth>=w.left+8?null:Math.max(w.left+12,Math.min(b.left,w.right-m.offsetWidth-24))-b.left;m.style.right=r==null?'':'auto';m.style.left=r==null?'':r+'px'}
function moreMenu(s){const hv=s.has_video,snd=hv&&!s.audio_stripped,r=(s.facts||{}).resolution;
 const g=(t,items)=>items.filter(Boolean).length?`<div><div class="mh">${t}</div>${items.filter(Boolean).join('')}</div>`:'';
 const b=(act,label,fn,note)=>abtn(act,label,'mi'+(/^(hevc|stripcover|trim|audacity)$/.test(act)?' adv':''),s.name,fn)+(note?`<div class="mn">${note}</div>`:'');
 return `<details class="more" ontoggle="placeMore(this)"><summary class="btn sm">More</summary><div class="mbody">
${g('Fix the sync',[snd&&b('repair','Repair',`start('repair',S.sel,()=>api('/api/action',{name:S.sel,action:'repair'}))`,'when the video jumps, or has scenes added or cut'),snd&&b('repair-chords','Repair by chords',`start('repair-chords',S.sel,()=>api('/api/action',{name:S.sel,action:'repair-chords'}))`,'when the video is a live or different recording'),snd&&b('fix','Fix speed',`start('fix',S.sel,()=>api('/api/action',{name:S.sel,action:'fix'}))`,'when it drifts apart slowly'),snd&&`<button class="mi" onclick="aeOpen(S.sel)">Line it up by hand<span class="mn">in the anchor editor</span></button>`,b('undo','Undo last change','undo()','brings the earlier video and delay back')])}
${g('Video file',[`<button class="mi" onclick="findVideo()">${hv?'Pick another video':'Find a video'}</button>`,s.alt_video&&b('convertvideo','Convert to video.mp4',`start('convertvideo',S.sel,()=>api('/api/action',{name:S.sel,action:'convertvideo'}))`),...(hv&&r?VT.filter(x=>x[0]!==vtOf(s)).map(x=>b('hevc',`Convert to ${x[1]}`,`start('hevc',S.sel,()=>api('/api/action',{name:S.sel,action:'hevc',video_type:'${x[0]}'}))`)):[]),r&&r.cover&&b('stripcover','Remove cover image',`start('stripcover',S.sel,()=>api('/api/action',{name:S.sel,action:'stripcover'}))`),hv&&`<button class="mi" onclick="park()">Set this video aside</button>`,`<button class="mi" onclick="lockNoVideo([S.sel])" title="Keep this song without a video: everything skips it from now on">No video wanted</button>`])}
${g('Files',[snd&&b('trim','Trim the video',`start('trim',S.sel,()=>api('/api/action',{name:S.sel,action:'trim'}))`),`<button class="mi" onclick="api('/api/open-folder',{name:S.sel})">Open folder</button>`,snd&&b('audacity','Open in Audacity',`start('audacity',S.sel,()=>api('/api/action',{name:S.sel,action:'audacity'}))`),hv&&`<button class="mi" onclick="S.finNames=[S.sel];go('finish')">Finish…</button>`])}
</div></details>`}
function facts(s){const f=s.facts||{},res=f.resolution;
 const pr=S.pring&&S.pring[s.name];
 const row=(k,v)=>v==null||v===''?'':`<dt>${k}</dt><dd>${v}</dd>`;
 return `<div class="adv"><dl class="facts3">${row('Delay',f.video_start_time==null?'<span class="muted">not set</span>':`<span class="mono">${esc(f.video_start_time)} ms</span>`)}
${s.has_video?row('Recording',fpPill(s)):''}
${row('Video',`<span class="mono">${res?`${res.w}×${res.h} · ${res.fps} fps · ${mmss(res.dur)}`:(s.has_video?'?':'none')}</span>`)}
</dl>
<details class="kf"><summary>More details</summary><div class="facts">
<div>song.ini delay</div><div class="mono">${esc(f.video_start_time??'not set')} ms</div>
<div>Video from</div><div style="font-size:12.5px;word-break:break-word">${f.source?esc(f.source).replace(/(https?:\/\/\S+)/,'<a href="$1" target="_blank">$1</a>').replace(/\n/g,'<br>'):'<span class="muted">unknown</span>'}</div>
${f.markers&&f.markers.length?`<div>Markers</div><div>${f.markers.map(esc).join(', ')}${s.stale_marker?' <span class="badge b-refused" title="The current video.mp4 has an audio track, so it is checked as usual. Finish removes the sound and writes a fresh marker.">stale stripped marker</span>':''}</div>`:''}
${s.has_video?`<div>Compared with</div><div style="font-size:12.5px">${s.sync_audio?`<b>${esc(s.sync_audio)}</b> <span class="kv">(this song has no song or vocals file)</span>`:'<span class="muted">the sound of the song itself</span>'}</div>`:''}</div></details></div>`}
// the delay curve at the page's own width (a copy of app.js curveSVG with W as a parameter, so its text stays its size)
function curve3(c,s,W){W=W||900;if(!c||!c.dense||!c.dense.rows)return `<div class="muted" style="font-size:13px">Press Sync or Check to see how well it lines up.</div>`;
const rows=c.dense.rows,H=170,L=46,R=10,T=12,B=26;const len=c.dense.song_len_s||Math.max(...rows.map(r=>r[0]))+10;
const good=rows.filter(r=>r[3]!=='untrusted');const ini=s.facts.video_start_time!=null&&s.facts.video_start_time!==''?+s.facts.video_start_time:null;
let vals=good.map(r=>r[1]);const med=vals.length?vals.slice().sort((a,b)=>a-b)[Math.floor(vals.length/2)]:(ini||0);vals=vals.filter(v=>Math.abs(v-med)<2000);if(ini!=null)vals.push(ini);if(!vals.length)vals=[0];
let lo=Math.min(...vals),hi=Math.max(...vals);if(hi-lo<60){const m=(hi+lo)/2;lo=m-30;hi=m+30}const pad=(hi-lo)*.12;lo-=pad;hi+=pad;
const X=t=>L+(W-L-R)*t/len,Y=v=>T+(H-T-B)*(1-(v-lo)/(hi-lo));const inr=r=>r[1]>=lo&&r[1]<=hi;
const line=good.filter(inr).sort((a,b)=>a[0]-b[0]).map((r,i)=>(i?'L':'M')+X(r[0]).toFixed(1)+' '+Y(r[1]).toFixed(1)).join(' ');
let g='';for(let k=0;k<=4;k++){const v=lo+(hi-lo)*k/4;g+=`<line x1="${L}" x2="${W-R}" y1="${Y(v)}" y2="${Y(v)}" stroke="#2a2b39"/><text x="${L-6}" y="${Y(v)+4}" text-anchor="end">${Math.round(v)}</text>`}
for(let t=0;t<=len;t+=60)g+=`<text x="${X(t)}" y="${H-8}" text-anchor="middle">${mmss(t)}</text>`;
const dots=rows.filter(inr).map(r=>r[3]==='untrusted'?`<circle style="--d:${(1.6*r[0]/len).toFixed(2)}s" cx="${X(r[0])}" cy="${Y(r[1])}" r="3" fill="#9a99ad" opacity=".35"><title>${mmss(r[0])} ${r[1]} ms (untrusted)</title></circle>`:`<circle style="--d:${(1.6*r[0]/len).toFixed(2)}s" cx="${X(r[0])}" cy="${Y(r[1])}" r="3.2" fill="#4fc4b5"><title>${mmss(r[0])} ${r[1]} ms</title></circle>`).join('');
const offm=rows.filter(r=>!inr(r)).map(r=>{const up=r[1]>hi;return `<path d="M${X(r[0])-4} ${up?T+7:H-B-7} L${X(r[0])+4} ${up?T+7:H-B-7} L${X(r[0])} ${up?T+1:H-B-1}Z" fill="#9a99ad" opacity=".45"><title>${mmss(r[0])} ${(r[1]/1000).toFixed(1)} s off the chart (${r[3]})</title></path>`}).join('');
const il=ini!=null?`<line x1="${L}" x2="${W-R}" y1="${Y(ini)}" y2="${Y(ini)}" stroke="#f2a33a" stroke-dasharray="5 4"/><text x="${W-R}" y="${Y(ini)-5}" text-anchor="end" style="fill:#f2a33a">delay ${ini.toFixed(1)} ms</text>`:'';
return `<svg class="dcurve" viewBox="0 0 ${W} ${H}" width="100%" style="cursor:crosshair;display:block" onclick="curvePick(event,${L},${W-R},${len})">${g}${il}<path class="dcl" pathLength="1" d="${line}" fill="none" stroke="#4fc4b5" stroke-width="2"/>${dots}${offm}</svg>
<div class="cap">${curveCaption(c,s)}</div>
<div class="kv">Each dot is the delay that fits one part of the song, in milliseconds. A flat line on the dashed one means in sync. Faint dots are less sure.</div>`}
// "How well it lines up": the song's light waveform (cached peaks), the check windows and the delay curve on one time axis
function linesUp(s,c){const len=(c&&c.dense&&c.dense.song_len_s)||(s.facts||{}).song_len;if(!c||!len)return `<div class="sec"><h3>How well it lines up</h3>${curveSVG(c,s)}</div>`;
 const pw=$('#panel')?$('#panel').clientWidth-48:900,W=window.__luW=Math.max(420,Math.min(1600,Math.round(pw))),L=46,R=10,X=t=>L+(W-L-R)*Math.max(0,Math.min(1,t/len));const rows=((c.verify_full||{}).windows_detail||[]).map(r=>[+r[0],!!r[3]]).sort((a,b)=>a[0]-b[0]);
 let cells='';rows.forEach((r,i)=>{const a=i?(rows[i-1][0]+r[0])/2:0,b=i<rows.length-1?(r[0]+rows[i+1][0])/2:len;cells+=`<rect x="${(X(a)+.5).toFixed(1)}" y="${r[1]||s.anchored_stamp?7:0}" width="${Math.max(1,X(b)-X(a)-1).toFixed(1)}" height="${r[1]||s.anchored_stamp?11:18}" rx="1.5" fill="${s.anchored_stamp?'#5d6678':r[1]?'#5fd17a':'#ff7b72'}"><title>${mmss(r[0])}${s.anchored_stamp?'':r[1]?': lines up':': off'}</title></rect>`});
 return `<div class="sec lu"><div class="luh"><h3>How well it lines up</h3><span class="kv">${s.anchored_stamp?'':"green lines up, red doesn't · "}click to choose where the preview plays</span></div>
<svg class="luwave" data-len="${len}" data-w="${W}" viewBox="0 0 ${W} 40" width="100%" preserveAspectRatio="none" style="max-width:none;display:block;cursor:crosshair" onclick="curvePick(event,${L},${W-R},${len})"></svg>
${rows.length?`<svg viewBox="0 0 ${W} 18" width="100%" preserveAspectRatio="none" style="display:block;cursor:crosshair;height:20px" onclick="curvePick(event,${L},${W-R},${len})">${cells}</svg>`:''}
${c.dense&&c.dense.rows?curve3(c,s,W):curveSVG(c,s)}</div>`}
function drawWave(s){const sv=document.querySelector('#panel svg.luwave');if(!sv)return;const len=+sv.dataset.len;
 const go2=n=>api('/api/peaks?name='+enc(s.name)+'&src=song').then(r=>{if(!r.ready){if(n<20)setTimeout(()=>{if(S.sel===s.name)go2(n+1)},1500);return}if(!r.p||!sv.isConnected)return;
  const W=+sv.dataset.w||520,L=46,R=10,p=r.p,rate=r.rate;let d='';for(let x=L;x<W-R;x+=2){const t0=(x-L)/(W-L-R)*len,t1=(x+2-L)/(W-L-R)*len;let m=0;for(let i=Math.floor(t0*rate);i<Math.min(p.length,Math.ceil(t1*rate));i++)if(p[i]>m)m=p[i];const h=Math.max(.4,m/255*18);d+=`M${x} ${(20-h).toFixed(1)}V${(20+h).toFixed(1)}`}
  sv.innerHTML=`<path d="${d}" stroke="#4fc4b5" stroke-width="1.3" opacity=".8"/>`}).catch(()=>{});go2(0)}
async function renderPanel(keep,vt){const p=$('#panel');if(!p)return;window.__luW=null;let s;try{s=await api('/api/song?name='+enc(S.sel))}catch(e){p.innerHTML=`<div class="empty">${esc(e.message)}</div>`;return}S.song=s;
 const vid=clipHtml(s);const c=s.check_full,bk=s.backups||[];
 const undoable=bk.some(b=>/^video\.(orig|originaltiming)/.test(b.name))||bk.some(b=>b.name==='song.ini.bak')||s.undo_tune;
 const showPick=!s.has_video||(s.stuck&&s.stuck.action==='pick-video')||(s.ear_note&&/wrong/i.test(s.ear_note.reason))||S.showPick===s.name||s.candidates;
 const done=s.bucket==='done',snd=s.has_video&&!s.audio_stripped;
 if(s.locked){p.innerHTML=`<div class="ph">${coverHtml(s,56)}<div class="pt"><h1>${esc(s.title)}</h1><div class="muted">${esc(s.artist)}</div></div></div>`+lockedPanel(s);return}
 if(window.gaPre)gaPre();
 p.innerHTML=`<div class="ph">${coverHtml(s,56)}<div class="pt"><h1 title="${esc(s.title)}">${esc(s.title)}</h1><div class="muted">${esc(s.artist)}</div>${lenLine(s)}</div>
<div class="pa">${snd?abtn('sync',c?'Sync again':'Sync','sm'+(s.bucket==='needs'&&!s.stuck&&!s.ear_note?' adv':''),s.name,`start('sync',S.sel,()=>api('/api/sync',{name:S.sel}))`)+abtn('verify',c?'Check again':'Check','sm adv',s.name,`start('verify',S.sel,()=>api('/api/verify',{name:S.sel}))`):''}${s.has_video||s.candidates?`<button class="btn sm" onclick="findVideo()">${s.has_video?'Pick another video':'Choose a video'}</button>`:abtn('search','Find a video','sm',s.name,'findVideo()')}${moreMenu(s)}<label class="advsw" title="Shows charts, numbers, anchors, logs and more tools"><input type="checkbox" ${S.adv?'checked':''} onchange="setAdv(this.checked)"> Advanced</label><button class="btn sm ghost" title="Close this song" onclick="S.sel=null;go('work')">✕</button></div></div>
${stepBar(s)}
${done?`<div class="infobox" style="font-size:13px"><b>Finished</b>${s.done.at?' '+ago(s.done.at):''}. ${s.con?(s.con.present?`Move <span class="mono">${esc(s.con.file)}</span> and <span class="mono">${esc(s.con.video_name)}</span> together to your YARG songs folder.${s.con.multi?' Wait until the other songs of this CON are finished too.':''}`:'The CON was moved away. Cleanup can remove what is left of it here.'):`Move this song's folder to your game's songs folder when you like.`}${s.audio_stripped?" The video has no sound any more, so it can't be checked or repaired again: pick another video to start over.":''}</div>`:''}
<div class="sgrid"><div class="sleft">${s.has_video?`${vid}
<div class="row-btns">${abtn('ab',`Preview 25 s${S.at!=null?' at '+mmss(S.at):''}`,(s.bucket==='needs'||s.bucket==='done'||s.bucket==='ear'&&s.stuck&&(s.stuck.listen||[]).length?'':'primary ')+'sm',s.name,`preview('ab')`)}${abtn('fullsong','Full song','sm',s.name,`preview('fullsong')`)}<button class="btn sm adv" onclick="pickTime()">Choose where…</button></div>
<div class="kv" style="margin-top:8px">You hear the song, not the video's own sound. Watch the singer's lips and the drummer's hands: do they match?</div>
<div id="matchBox">${matchBox(s)}</div>
<div class="row-btns adv">${mixSwitch(s.mix)}${s.has_backup?viewSwitch(s.view):''}</div>`:clipHtml(s)}</div>
<div class="sright">${sideHtml(s,c)}</div></div>
${lastActs(s)}
${showPick?pickCard(s):''}
<div class="adv">${s.has_video?linesUp(s,c)+(window.gaFpStrips?gaFpStrips(s):''):''}
${snd?'<div class="sec" id="anchorSec"><h3>Anchors</h3><div class="kv">Loading…</div></div>':''}
<details class="sec dsec" ${S.openSteps?'open':''} ontoggle="S.openSteps=this.open"><summary><h3>Sync steps</h3></summary><div id="steps"></div></details>
<details class="sec dsec" ${S.showLog?'open':''} ontoggle="S.showLog=this.open;if(this.open)panelLog()"><summary><h3>Log</h3></summary><pre class="log" id="plog">loading…</pre></details>
<details class="sec dsec" ${S.openHist?'open':''} ontoggle="S.openHist=this.open"><summary><h3>History and undo</h3><span class="kv">${pl(bk.length,'backup')}${(s.leftovers||[]).length?' · an undone version is kept':''}</span></summary><div class="hist">${bk.map(b=>`<div><span>${esc(b.kind)}</span><span class="mono muted">${esc(b.name)} · ${ago(b.mtime)}</span>${/video\.(parked|rejected)/.test(b.name)&&!s.has_video?`<button class="btn sm" onclick="unpark(${jsq(b.name)})">Bring back</button>`:''}</div>`).join('')||'<span class="muted">No backups: nothing has been changed yet.</span>'}
${(s.history||[]).slice(-8).reverse().map(h=>`<div><span>${esc(h.job)}</span><span class="mono muted" title="${esc(h.last)}">${esc(h.status)} · ${ago(h.at)}</span></div>`).join('')}</div>
${(s.leftovers||[]).length?`<div class="infobox" style="margin-top:8px;font-size:13px">Undo kept the undone version: <span class="mono">${s.leftovers.map(esc).join(', ')}</span>. <button class="btn sm" onclick="delLeft()">Move it to the Recycle Bin</button></div>`:''}
<div class="row-btns">${abtn('undo','Undo last change','sm',s.name,`undo()`)}</div></details></div>`;
 if(!undoable)$$('#panel button[data-act="undo"]').forEach(b=>b.setAttribute('data-off',''));
 liveSteps();liveButtons();if(S.showLog)panelLog();if(window.gaPanel)gaPanel(s);if(window.gaPanel2)gaPanel2(s);drawWave(s);
 if($('#anchorSec'))loadAnchors();if(keep)p.scrollTop=keep;const nv=p.querySelector('video');if(nv&&vt&&nv.src===vt[0]){nv.currentTime=vt[1];if(!vt[2])nv.play().catch(()=>{})}
 const rr=document.querySelector(`#slist .srow[data-name="${CSS.escape(s.name)}"]`);$$('#slist .srow.sel').forEach(e=>e!==rr&&e.classList.remove('sel'));if(rr)rr.classList.add('sel');S._jump=false;
 if(S._findFor===s.name&&s.candidates){S._findFor=null;$('#pick')?.scrollIntoView({behavior:'smooth'})}}
document.addEventListener('click',e=>{for(const d of $$('details.more[open]'))if(!d.contains(e.target)||e.target.closest('.mi'))d.open=false});

// ---- the bottom job bar: only while something runs
function runbar(){liveBar();const r=S.jobs.find(j=>j.status==='running');const q=S.jobs.filter(j=>j.status==='queued').length;const el=$('#runbar');
 $('#jobtxt').textContent=r||q?`Jobs: ${r?1:0} running · ${q} waiting`:'Jobs';$('#jobchip').classList.toggle('live',!!r);
 document.body.classList.toggle('running',!!r);
 if(!r){el.hidden=true;return}el.hidden=false;const si=stepInfo(r);const rem=remaining(r);const tot=elapsed(r)+(rem||0);const pct=tot?Math.min(100,100*elapsed(r)/tot):0;
 const verb={sync:'Syncing',check:'Checking',ask:'Asking about',tool:r.label+':',download:'Downloading for',finish:'Finishing',cleanup:'Cleaning up'}[r.kind]||r.label;
 const h=`<b class="rv">${esc(verb)}</b><span class="rw" title="${esc(r.song||'')}">${r.song?esc(r.song):''}${si.n>1?`, step ${si.i} of ${si.n}`:''}: ${esc(si.cur?si.cur.title:r.label)}</span>
<span class="prog"><i style="width:${pct.toFixed(0)}%"></i></span><span class="mono rt">${dur(elapsed(r))}${rem!=null?`, ${remTxt(r)}`:''}</span>${q?`<span class="rq">${q} more queued</span>`:''}
<span class="sub" title="${esc(r.last)}">${esc(r.last)}</span><button class="btn sm" onclick="S.jsel=${r.id};toggleTray(true)">${$('#tray').classList.contains('open')?'Hide queue':'Queue'}</button><button class="btn sm danger" onclick="stopJob(${r.id})">Stop</button>`;
 if(el._h!==h){el.innerHTML=h;el._h=h}}

// ---- the anchor editor in the new look: two tool rows (the After-repair bar joins the second), the three lanes,
// then proposals on the left and your own anchors on the right (Suggested spots swaps in on the right).
if(typeof aeBuild==='function'&&!window.__ae3){window.__ae3=1;const _b=aeBuild;
 aeBuild=function(){_b.apply(this,arguments);const o=$('#aeOv');if(!o)return;o.classList.add('ae3');const rows=o.querySelectorAll('#aeBody>.row-btns');const pv=$('#aePvBar');
  if(rows[1]&&pv&&pv!==rows[1]){pv.classList.add('aepv3');rows[1].insertBefore(pv,rows[1].firstChild?rows[1].querySelector('span[style*="flex:1"]'):null)}
  const T=$('#aeTabs');if(T){T.classList.add('ae3cols');const v=T.querySelector('[data-tab="voc"]');if(v)T.insertBefore(v,T.firstChild)}aeTab(AE.tab);aeLook()};
 const _t=aeTab;aeTab=function(k){_t(k);const T=$('#aeTabs');if(!T||!T.classList.contains('ae3cols'))return;const right=k==='sug'?'sug':(AE.tabR||'anc');if(k!=='voc')AE.tabR=k;
  for(const d of T.querySelectorAll(':scope>[data-tab]'))d.style.display=d.dataset.tab==='voc'||d.dataset.tab===right?'':'none';
  for(const t of ['anc','voc','sug']){const b=$('#aeTab_'+t);if(b)b.classList.toggle('primary',t==='voc'||t===right)}
  if(k==='voc')T.scrollTop=0}}

// ---- 3.2.0 star scores. The score object comes from the server (gui2_score.py); this only draws it.
const STAR_D='M8 1.2l2.05 4.3 4.7.55-3.47 3.22.92 4.65L8 11.6l-4.2 2.32.92-4.65L1.25 6.05l4.7-.55z';
function starSvg(on,gold,sz){return `<svg class="st5${on?' on':''}${gold?' gold':''}" viewBox="0 0 16 15" width="${sz}" height="${sz}" aria-hidden="true"><path d="${STAR_D}"/></svg>`}
function scoreHtml(sc,big){const sz=big?26:13;if(!sc)return `<span class="sc none">Not checked</span>`;
 if(sc.kind==='anchored')return `<span class="sc anch${big?' big':''}" role="img" aria-label="Anchored" title="${esc(sc.tip||'Anchored')}"><svg viewBox="0 0 16 16" width="${big?20:11}" height="${big?20:11}" aria-hidden="true"><path d="M8 1.5a1.6 1.6 0 1 1 0 3.2 1.6 1.6 0 0 1 0-3.2zM8 4.7v9.3M5 7h6M2.5 9.5c.5 2.6 2.8 4.4 5.5 4.4s5-1.8 5.5-4.4" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>Anchored</span>`;
 if(sc.kind==='unverified')return `<span class="sc unv${big?' big':''}" role="img" aria-label="Unverified" title="${esc(sc.tip||'Unverified')}">?</span>`;
 let h='';for(let i=0;i<5;i++)h+=starSvg(i<sc.stars,sc.gold,sz);
 return `<span class="sc stars s${sc.stars}${sc.gold?' gold':''}${big?' big':''}" role="img" aria-label="${esc(sc.label)}" title="${esc(sc.tip||sc.label)}">${h}${sc.gold?'<b class="gl">Gold</b>':''}</span>`}
function scoreRank(s){return s&&s.has_video&&s.score?s.score.rank:-1}
const _pill0=pill;pill=function(v){return v&&typeof v==='object'?scoreHtml(v):_pill0(v)};

// 3.2.0: one sort menu for the list and the table's Song column (Song title or Artist; case and accents ignored)
function sortSel(cls){const o=[['need','To do first'],['title','Song title'],['artist','Artist'],['recent','Last change'],['score','Stars, best first']];
 return `<select${cls?` class="${cls}"`:''} onclick="event.stopPropagation()" onchange="S.sort=this.value;localStorage.setItem('rs3-sort',this.value);renderWork()" title="Sort" aria-label="Sort">${o.map(([v,l])=>`<option value="${v}" ${S.sort===v?'selected':''}>${l}</option>`).join('')}</select>`}
