// Send feedback: writes an email in the person's own mail program. RhythmSync itself sends nothing, and everything
// that will be in the email is shown first. No log and no folder paths are added.
const FB_TO='Rhythmsync@protonmail.me';
const FB_KIND={bug:['Something is wrong','Bug report','What did you do, and what happened instead?'],idea:['An idea or request','Request','What would you like RhythmSync to do?'],other:['Something else','Feedback','Your message']};
let fbText='',fbKind='bug',fbSys='';
async function fbDetails(){if(!fbSys){let w='';try{const v=await navigator.userAgentData.getHighEntropyValues(['platformVersion']);const n=parseInt(v.platformVersion);w=n>=13?'Windows 11':n>0?'Windows 10':''}catch(e){}
 fbSys=`RhythmSync ${$('#vertag').textContent}${w?', '+w:''}`}return fbSys}
const fbBody=()=>$('#fbText').value.trim()+($('#fbInc').checked?`\n\n${fbSys}`:'');
const fbMail=()=>`mailto:${FB_TO}?subject=${enc('RhythmSync: '+FB_KIND[fbKind][1])}&body=${enc(fbBody().replace(/\n/g,'\r\n'))}`;
async function fbOpen(){const d=await fbDetails();
 modal(`<h2>Send feedback</h2><p>Bugs, requests, questions: all welcome. This writes an email in your own mail program, and you send it from there.</p>
<div style="display:flex;flex-direction:column;gap:10px"><select id="fbKind" aria-label="What is it about?">${Object.entries(FB_KIND).map(([k,v])=>`<option value="${k}" ${k===fbKind?'selected':''}>${v[0]}</option>`).join('')}</select>
<textarea id="fbText" rows="7" aria-label="Your message" style="font:inherit;color:var(--fg);background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:8px 10px;resize:vertical;width:100%;box-sizing:border-box">${esc(fbText)}</textarea>
<label style="display:flex;gap:8px;align-items:center"><input type="checkbox" id="fbInc" checked><span>Add this line: <b>${esc(d)}</b></span></label>
<div class="row-btns"><button class="btn primary" id="fbGo">Open the email</button><button class="btn" id="fbCopy">Copy the message</button></div>
<div class="kv">If no email opens, copy the message and send it to <span class="mono" style="user-select:all">${FB_TO}</span> yourself.</div></div>`,[{label:'Close',value:0}]);
 const t=$('#fbText'),k=$('#fbKind'),hint=()=>{t.placeholder=FB_KIND[fbKind][2]};hint();t.focus();
 t.oninput=()=>{fbText=t.value};k.onchange=()=>{fbKind=k.value;hint()};
 const need=()=>{if(t.value.trim())return false;toast('Write your message first',{bad:true});t.focus();return true};
 const copy=async()=>{try{await navigator.clipboard.writeText(fbBody());return true}catch(e){toast('It could not be copied: select the text and press Ctrl+C',{bad:true});return false}};
 $('#fbCopy').onclick=async()=>{if(!need()&&await copy())toast(`Copied. Send it to ${FB_TO}`)};
 $('#fbGo').onclick=async()=>{if(need())return;let u=fbMail();
  if(u.length>1900){if(!await copy())return;u=`mailto:${FB_TO}?subject=${enc('RhythmSync: '+FB_KIND[fbKind][1])}`;toast('Your message is long, so it was copied: paste it into the email',{ms:9000})}   // Windows cuts long mail links off
  stay();const a=document.createElement('a');a.href=u;a.click()}}
