// Tells the server that this window is open, so the program can stop when it is closed (rhythmsync_app.py), and warns
// before closing while jobs run. Going to another page of RhythmSync, or loading it again, is not closing.
let hereBusy=0,hereStay=0;
const stay=()=>{hereStay=Date.now()};
(()=>{const es=new EventSource('/api/here');es.onmessage=e=>{hereBusy=+e.data||0};
 addEventListener('pagehide',()=>navigator.sendBeacon('/api/bye'));
 addEventListener('keydown',e=>{if(e.key==='F5'||((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='r'))stay()},true);
 addEventListener('click',e=>{const a=e.target.closest&&e.target.closest('a[href]');if(a&&a.origin===location.origin&&!a.target)stay()},true);
 addEventListener('beforeunload',e=>{if(!hereBusy||Date.now()-hereStay<2000)return;e.preventDefault();e.returnValue='';
  setTimeout(()=>{const t=`RhythmSync is still working (${hereBusy} job${hereBusy>1?'s':''} left). If you close it, that stops, and the song it is working on goes back to how it was.`;
   if(window.toast)toast(t);else if(window.msg)msg(t,true)},400)})})();
