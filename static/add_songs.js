// Adding songs: the Add songs window (Browse), dropping folders on the page, and showing new songs by themselves.
'use strict';
const AD={ver:null,last:undefined,drop:null,late:false};
const adName=n=>`<b>${esc(n)}</b>`;
const adList=a=>a.slice(0,3).map(adName).join(', ')+(a.length>3?` and ${a.length-3} more`:'');

async function addSongs(){const v=await modal(`<h2>Add songs</h2><p>Choose songs from your game's songs folder or anywhere else. RhythmSync copies them into the Working folder, so your originals stay as they are.</p>
<p>You can also drop them on this window, or copy them into the Working folder yourself: they show up here by themselves.</p>`,[{label:'Cancel',value:0},{label:'Open the Working folder',value:3},{label:'Rock Band CONs…',value:2},{label:'Song folders…',value:1,cls:'primary'}]);
 if(!v)return;if(v===3)return openFolder();
 try{const r=await api('/api/pick',{kind:v===1?'folders':'files',start:localStorage.getItem('rs-pick')||''});if(!r.paths.length)return;
  localStorage.setItem('rs-pick',r.paths[0].replace(/[\\/][^\\/]*$/,''));await addPaths(r.paths)}catch(e){toast(esc(e.message),{bad:true})}}
async function addPaths(paths,sure){const r=await api('/api/add',{paths,sure:!!sure});if(r.ask){if(await askMany(r.ask.n,r.ask.bytes))return addPaths(paths,true);return}pollJobs()}
const askMany=(n,b)=>modal(`<h2>Add ${n} songs?</h2><p>They take ${gb(b)} in the Working folder. You can also start with a few of them.</p>`,[{label:'Cancel',value:0},{label:`Add ${n} songs`,value:1,cls:'primary'}]);

// ---- dropped on the page. The browser gives the files, not where they are, so they are sent one by one
const dirAll=d=>new Promise((ok,bad)=>{const r=d.createReader(),out=[];const next=()=>r.readEntries(x=>{if(x.length){out.push(...x);next()}else ok(out)},bad);next()});
const fileOf=e=>new Promise((ok,bad)=>e.file(ok,bad));
async function isCon(f){if(f.size<0xD000)return false;return ['CON ','LIVE','PIRS'].includes(await f.slice(0,4).text())}
async function dropAll(e,path,out){if(e.isFile)out.push({path,file:await fileOf(e)});else for(const x of await dirAll(e))await dropAll(x,path+'/'+x.name,out)}
async function dropFind(e,songs,twice){if(e.isFile){const f=await fileOf(e);if(await isCon(f)){if(songs.has(e.name))twice.push(e.name);else songs.set(e.name,[{path:e.name,file:f}])}return}
 const kids=await dirAll(e);
 if(kids.some(k=>k.isFile&&k.name.toLowerCase()==='song.ini')){if(songs.has(e.name)){twice.push(e.name);return}const out=[];await dropAll(e,e.name,out);songs.set(e.name,out);return}
 for(const k of kids)await dropFind(k,songs,twice)}
async function dropped(entries){if(AD.drop)return toast('Songs are still being added: wait for them first',{bad:true});
 if(entries.some(e=>e.isFile&&e.name.toLowerCase()==='song.ini'))return toast('Drop the whole song folder, not the files in it',{bad:true});
 AD.drop={stop:false};drawAdd();let id=null;
 try{const songs=new Map(),twice=[];for(const e of entries)await dropFind(e,songs,twice);
  if(!songs.size)throw new Error('No songs found there. Drop folders that have a song.ini in them, or Rock Band CONs. Zipped songs have to be unzipped first, and .sng files can\'t be used');
  const bytes=()=>[...songs.values()].flat().reduce((a,x)=>a+x.file.size,0);
  if(songs.size>25&&!await askMany(songs.size,bytes()))return;
  const r=await api('/api/drop-begin',{names:[...songs.keys()],bytes:bytes()});
  if(!r.new.length){toast(`Already in the Working folder: ${adList(r.there)}`);return}
  id=r.id;
  for(const n of r.new)for(const x of songs.get(n)){if(AD.drop.stop)return;
   const q=await fetch(`/api/drop-file?id=${id}&path=${enc(x.path)}&t=${x.file.lastModified}`,{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:x.file});
   if(!q.ok)throw new Error((await q.json().catch(()=>({}))).error||'a file could not be copied')}
  await api('/api/drop-end',{id});id=null;
  if(twice.length)toast(`Two songs have the same folder name, so only the first was added: ${adList(twice)}`,{bad:true})}
 catch(e){toast(esc(e.message),{bad:true})}
 finally{if(id)await api('/api/drop-end',{id,cancel:true}).catch(()=>{});AD.drop=null;drawAdd();pollJobs()}}
{let hide,inner=false;const ok=e=>!inner&&e.dataTransfer&&[...e.dataTransfer.types].includes('Files');
 const free=()=>$('#modal').hidden&&!(typeof AE!=='undefined'&&AE.open)&&!AD.drop;
 document.addEventListener('dragstart',()=>{inner=true});document.addEventListener('dragend',()=>{inner=false});
 document.addEventListener('dragover',e=>{if(!ok(e))return;e.preventDefault();const f=free();e.dataTransfer.dropEffect=f?'copy':'none';$('#dropover').hidden=!f;clearTimeout(hide);hide=setTimeout(()=>{$('#dropover').hidden=true},250)});
 document.addEventListener('drop',e=>{if(!ok(e))return;e.preventDefault();$('#dropover').hidden=true;if(!free())return;
  dropped([...e.dataTransfer.items].map(i=>i.webkitGetAsEntry&&i.webkitGetAsEntry()).filter(Boolean))})}
function addStop(){if(AD.drop)AD.drop.stop=true;else api('/api/add-stop',{}).catch(()=>{})}
function drawAdd(){const b=$('#addbox'),n=S.adding&&S.adding.now;if(!b)return;if(!n&&!AD.drop){b.hidden=true;return}
 const p=n&&n.total?Math.min(100,100*n.bytes/n.total):0;b.hidden=false;
 b.innerHTML=n?`<div><b>Adding ${n.of>1?`song ${Math.max(1,n.n)} of ${n.of}`:'the song'}</b> <span class="muted">${esc(n.name)}</span></div><span class="prog"><i style="width:${p.toFixed(0)}%"></i></span><button class="btn sm" onclick="addStop()">Stop</button>`:'<div><b>Looking for songs…</b></div>'}

// ---- once a second, from pollJobs
function addTick(r){S.adding=r.adding;S.autoSync=r.auto_sync;drawAuto();drawAdd();const L=r.adding&&r.adding.last,id=L?L.id:null;let fresh=false;
 if(AD.last!==undefined&&id&&id!==AD.last){fresh=L.added.length>0;
  if(L.added.length)toast(`Added ${L.added.length===1?adName(L.added[0]):pl(L.added.length,'song')}`);
  if(L.there.length)toast(`Already in the Working folder, so not added again: ${adList(L.there)}`);
  if(L.error&&L.error!=='stopped')toast(esc(L.error),{bad:true});else if(L.error)toast('Stopped')}
 AD.last=id;if(AD.ver!==null&&r.songs_v!==AD.ver)fresh=true;AD.ver=r.songs_v;if(fresh)AD.late=true;
 // never while someone is typing: the page is drawn again as soon as they are done
 const a=document.activeElement;if(AD.late&&!(a&&a.closest&&a.closest('#main')&&/^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)&&a.type!=='checkbox')){AD.late=false;if(S.view==='work'||S.view==='home')refreshView();else navSongs(true)}}
function drawAuto(){const b=$('#autochip');if(!b)return;$('#autotxt').textContent='Sync new songs: '+(S.autoSync?'On':'Off');b.classList.toggle('off',!S.autoSync);
 b.title=S.autoSync?'New songs that have a video are synced by themselves. Click to turn it off.':'Click to sync new songs by themselves, when they already have a video.'}
async function toggleAuto(){const on=!S.autoSync;try{await api('/api/settings',{auto_sync:on});toast(on?'On: songs you add from now on are synced by themselves when they have a video':'Off: new songs wait until you press Sync');pollJobs()}catch(e){toast(esc(e.message),{bad:true})}}
