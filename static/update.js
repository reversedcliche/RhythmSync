// Updates (gui2_update.py): the notice on the main page, the Updates card on the settings page, and the cover while the
// installer replaces the program. Shared by both pages, so it uses nothing of theirs.
const upEl=id=>document.getElementById(id);
const upEsc=s=>String(s).replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
const upMB=b=>Math.round(b/1048576)+' MB';
// the release notes as plain lines: only list marks and bold are shown as such
const upNotes=t=>upEsc(t).split('\n').map(x=>x.replace(/^#+\s*/,'').replace(/^\s*[-*]\s+/,'• ').replace(/\*\*(.+?)\*\*/g,'<b>$1</b>').replace(/`/g,'')).join('\n').trim();
let upHidden='',upOver=false,upKey='';
async function upDo(what){const r=await fetch('/api/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({do:what})});
 const j=await r.json();if(!r.ok)throw new Error(j.error||'It did not work');return j}

// ---- the main page: called with every look at the jobs
function updTick(u){if(!u)return;if(u.state==='installing')return upCover(u);window.UPD=u;
 const chip=upEl('updchip'),n=u.new;chip.hidden=!n;
 if(n)upEl('updtxt').textContent=u.state==='downloading'?`Updating: ${u.pct} %`:u.state==='waiting'?'Update: waiting for jobs':`Update to ${n.version}`;
 upBox()}
function updOpen(){upHidden='';window.UPD.later=false;upKey='';upBox(true)}
function upBox(open){const u=window.UPD,box=upEl('updbox'),n=u.new;if(!n||((u.later&&!upBox.open&&!open||upHidden===n.version)&&u.state==='idle')){box.hidden=true;upKey='';return}
 if(open)upBox.open=true;const key=JSON.stringify([n.version,u.state,u.pct,u.error]);if(key===upKey&&!box.hidden)return;upKey=key;
 const st=u.state,btn=(f,t,c)=>`<button class="btn sm ${c||''}" onclick="${f}">${t}</button>`;
 const txt=st==='downloading'?`Downloading the update: ${u.pct} %`:st==='waiting'?'The update is ready. It starts when the running jobs are done.':'';
 box.innerHTML=`<b>RhythmSync ${upEsc(n.version)} is out</b><div class="kv">You have ${upEsc(u.version)}.</div>`+
  (txt?`<div style="margin-top:8px">${txt}</div>`+(st==='downloading'?`<div class="prog" style="margin-top:8px"><i style="width:${u.pct}%"></i></div>`:''):n.notes?`<div class="upnotes">${upNotes(n.notes)}</div>`:'')+
  (u.error?`<div style="color:var(--bad);margin-top:8px">${upEsc(u.error)}</div>`:'')+
  (st==='idle'?`<div class="kv" style="margin-top:8px">${u.installed?`${upMB(n.size)}. RhythmSync closes for about a minute and opens again by itself. Your songs and settings are kept.`:'This copy was not installed with the installer, so it can’t update itself.'}</div>`:'')+
  `<div class="row-btns" style="justify-content:flex-end;margin-top:10px">${st!=='idle'?btn("upPress('stop')",'Cancel'):btn('upLater()','Later')+(u.installed?btn("upPress('update')",'Update','primary'):`<a class="btn sm primary" href="${upEsc(u.page)}" target="_blank" rel="noopener">Download page</a>`)}</div>`;
 box.hidden=false}
async function upPress(what){try{updTick(await upDo(what))}catch(e){toast(upEsc(e.message),{bad:true})}}
function upLater(){upBox.open=false;upHidden=window.UPD.new.version;upBox();upDo('later').catch(()=>{});toast('OK. It stays in the menu, bottom left, whenever you want it.')}

// ---- while the installer works: wait for the new program on the same address, then load it
async function upCover(u){if(upOver)return;upOver=true;const o=upEl('updover'),old=u.version;
 const say=(h,t)=>{o.innerHTML=`<div role="status"><b>${h}</b><span>${t}</span></div>`};o.hidden=false;say('Updating RhythmSync…','Leave this window open. It comes back by itself in about a minute.');
 let gone=false;const t0=Date.now();
 for(;;){await new Promise(z=>setTimeout(z,1000));
  try{const s=await (await fetch('/api/update',{cache:'no-store'})).json();
   if(s.version!==old||(gone&&s.state!=='installing')){if(window.stay)stay();location.reload();return}
   if(s.state!=='installing'){upOver=false;o.hidden=true;if(window.updTick&&upEl('updbox'))updTick(s);else if(upEl('upmsg'))updPage();return}}
  catch(e){gone=true}
  if(Date.now()-t0>240000)say('This is taking longer than usual','If nothing happens, close this window and start RhythmSync from the Start menu.')}}

// ---- the settings page
let upBusy=false;
function upShow(u){const n=u.new,st=u.state,m=upEl('upmsg');upEl('upcheck').hidden=st!=='idle'&&st!=='checking';upEl('upcheck').disabled=st==='checking';
 upEl('updo').hidden=!n||!u.installed||st!=='idle';if(n)upEl('updo').textContent='Update to '+n.version;upEl('upstop').hidden=st!=='downloading'&&st!=='waiting';upEl('uppage').hidden=!n||u.installed;upEl('uppage').href=u.page;
 m.style.color=u.error?'var(--bad)':'';
 m.textContent=u.error||(st==='checking'?'Checking…':st==='downloading'?`Downloading the update: ${u.pct} %`:st==='waiting'?'The update is ready. It starts when the running jobs are done.':
  n?`Version ${n.version} is out. You have ${u.version}.`+(u.installed?` ${upMB(n.size)}. RhythmSync closes for about a minute and opens again by itself.`:' This copy was not installed with the installer, so download the new version yourself.'):
  u.checked?`You have ${u.version}, the newest version. Checked ${new Date(u.checked*1000).toLocaleString([],{dateStyle:'medium',timeStyle:'short'})}.`:`You have ${u.version}.`);
 const w=upEl('upnotes');w.hidden=!n||!n.notes;if(n)w.innerHTML=upNotes(n.notes)}
async function updPage(what){if(upBusy)return;upBusy=true;try{if(what==='check')upShow({...await (await fetch('/api/update')).json(),state:'checking',error:''});
  let u=what?await upDo(what):await (await fetch('/api/update')).json();
  for(;;){upShow(u);if(u.state==='installing'){upCover(u);return}if(u.state==='idle')return;await new Promise(z=>setTimeout(z,1000));u=await (await fetch('/api/update')).json()}}
 catch(e){upEl('upmsg').style.color='var(--bad)';upEl('upmsg').textContent=e.message}finally{upBusy=false}}
if(upEl('updcard')){upEl('upcheck').onclick=()=>updPage('check');upEl('updo').onclick=()=>updPage('update');upEl('upstop').onclick=()=>upDo('stop').catch(()=>{})}
