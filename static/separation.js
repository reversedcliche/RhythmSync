// Vocal and drum separation (gui2_separation.py): the card on the settings page and the small note on the main page.
const sepEl=id=>document.getElementById(id);
const sepGB=b=>b>=1e9?(b/1e9).toFixed(1)+' GB':Math.round(b/1e6)+' MB';
const sepNow=s=>s.stage==='downloading'?(s.total?`Downloading: ${sepGB(s.done)} of ${sepGB(s.total)}`:'Getting ready…'):
 s.stage==='waiting'?'The download sites can’t be reached. It goes on by itself when they can.':
 s.stage==='installing'?`Installing: ${s.pct||0} %. This takes a few minutes.`:s.stage==='testing'?'Testing it with a short sound…':s.stage==='removing'?'Removing it…':'';
async function sepDo(what){const r=await fetch('/api/separation',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({do:what})});
 const j=await r.json();if(!r.ok)throw new Error(j.error||'It did not work');return j}

// ---- the main page: called with every look at the jobs
let sepWas='';
function sepTick(s){const c=sepEl('sepchip');if(!s||!c)return;const on=s.stage&&s.stage!=='removing';
 c.hidden=!on&&!s.error;c.classList.toggle('live',!!on&&s.stage!=='waiting');
 sepEl('septxt').textContent=s.stage==='downloading'?`Separation: ${s.pct||0} %`:s.stage==='waiting'?'Separation: offline':s.stage==='installing'?'Separation: installing':s.stage==='testing'?'Separation: testing':'Separation: not set up';
 c.title=(s.error||sepNow(s))+' Click for the settings.';
 if(sepWas==='testing'&&!s.stage&&s.ready&&!s.error)toast('Vocal and drum separation is ready. The anchor editor uses it by itself.',{ms:9000});
 sepWas=s.stage}

// ---- the settings page
function sepShow(s){const card=sepEl('sepcard');card.hidden=!s.possible&&!s.ready;if(card.hidden)return;const busy=!!s.stage,usable=s.kind&&s.kind!=='cpu';
 const show=(id,on,t)=>{sepEl(id).hidden=!on;if(t)sepEl(id).textContent=t};
 const size=s.size?` It downloads ${sepGB(s.size)} and uses about ${sepGB(s.disk)} on the disk.`:'';
 const on=s.device==='cpu'?'the processor, which is slow':(s.name||'the graphics card');
 let t=sepNow(s);
 if(!busy)t=s.ready?`Ready. It uses ${on}.`+(s.why?` The graphics card did not work: ${s.why}. A newer graphics driver may help.`:s.better?` Your ${s.card} can do it much faster.${size}`:''):
  s.kind===null&&s.possible?'Looking at your graphics card…':(usable?`Your ${s.card} can be used.`:`${s.card?`Your ${s.card} can’t be used for this, so`:'No graphics card was found, so'} the processor does the work. That is slow: several minutes for each song.`)+size;
 sepEl('sepstate').textContent=t;sepEl('seperr').textContent=busy?'':s.error;
 const bar=sepEl('sepbar');bar.hidden=s.pct===null;bar.firstElementChild.style.width=(s.pct||0)+'%';
 show('sepgo',s.possible&&(!busy||s.stage==='waiting')&&(!s.ready||s.better)&&s.kind!==null,s.stage==='waiting'?'Try now':s.error?'Try again':s.ready?'Use the graphics card':s.begun?'Continue':'Set up');
 show('septest',!busy&&s.ready&&!!s.why);show('sepstop',busy&&s.stage!=='removing');show('seprm',!busy&&(s.ours||s.begun))}
let sepBusy=false;
async function sepPage(what){if(sepBusy&&!what)return;try{if(what)await sepDo(what);if(sepBusy)return;sepBusy=true;
  for(;;){const s=await (await fetch('/api/separation')).json();sepShow(s);if(!s.stage&&(s.kind!==null||!s.possible)&&!document.hidden&&!sepPage.again)break;sepPage.again=false;await new Promise(z=>setTimeout(z,1000))}}
 catch(e){sepEl('seperr').textContent=e.message}finally{if(!what||sepBusy)sepBusy=false}}
if(sepEl('sepcard')){const go=(id,what,ask)=>sepEl(id).onclick=()=>{if(ask&&!confirm(ask))return;sepPage.again=true;sepPage(what)};
 go('sepgo','start');go('septest','test');go('sepstop','stop');go('seprm','remove','Remove vocal and drum separation and its downloads? You can set it up again later, but it has to be downloaded again.');sepPage()}
