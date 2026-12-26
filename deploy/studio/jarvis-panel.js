// This static shell stays inert until the authenticated owner opens the editor.
import {startStudio,choices} from './studio.js';
const origin='http://127.0.0.1:8765';
const byId=id=>document.getElementById(id);
const notify=type=>parent.postMessage({type},origin);
function safeDraft(d){
 if(!d||!Object.hasOwn(choices,d.mode)||!choices[d.mode].includes(d.model))return;
 if(![d.prompt,d.negative].every(t=>typeof t==='string'&&t.length<=2000&&!/[\x00-\x08\x0b\x0c\x0e-\x1f]/.test(t)))return;
 return {mode:d.mode,model:d.model,prompt:d.prompt,negative:d.negative};
}
async function receive(event){
 if(event.origin!==origin||event.source!==parent||event.ports.length||event.data?.type!=='jarvis:editor')return;
 removeEventListener('message',receive);
 try{
  const {grant,mode,draft}=event.data;
  if(typeof grant!=='string'||!/^[a-f0-9]{64}$/.test(grant))throw Error();
  const response=await fetch('/jarvis-enter',{cache:'no-store',mode:'same-origin',redirect:'error',
      headers:{'X-Studio-Panel':grant},signal:AbortSignal.timeout(8000)});
  if(!response.ok)throw Error();
  const layout=new DOMParser().parseFromString(await response.text(),'text/html');
  if(!layout.getElementById('controls'))throw Error();
  document.body.replaceChildren(...layout.body.childNodes);
  const approved=safeDraft(draft);
  startStudio(approved,approved?null:mode);
  timeline();
  notify('studio:connected');
 }catch{
  document.body.replaceChildren(document.createTextNode('Reopen the editor in JARVIS to reconnect.'));
  notify('studio:error');
 }
}
if(parent!==window&&parent===top){
 addEventListener('message',receive);
 notify('studio:waiting');
}
function timeline(){
 const bar=document.createElement('div');
 bar.id='jarvis-timeline';bar.hidden=true;
 const title=document.createElement('label'),time=document.createElement('output');
 const range=document.createElement('input');
 range.type='range';range.id='video-position';range.min='0';range.step='0.05';
 title.htmlFor=range.id;title.textContent='Clip start';
 const from=document.createElement('button');from.type='button';from.textContent='Use playhead';
 const message=document.createElement('p');
 message.className='help';
 bar.append(title,time,range,from,message);byId('canvas').after(bar);
 const clock=n=>Math.floor(n/60)+':'+(n%60).toFixed(1).padStart(4,'0');
 let video=null;
 const field=()=>byId('offset')||byId('sampleStart');
 function show(){
  const el=field();
  const duration=video?.duration;
  bar.hidden=!Number.isFinite(duration)||duration<=0;
  if(bar.hidden)return;
  const clip=el&&!el.disabled;
  range.disabled=from.disabled=!clip;
  range.max=String(Math.min(86400,Math.max(0,duration-0.05)));
  range.value=clip?el.value:0;
  time.textContent=clock(Number(range.value))+' / '+clock(duration);
  message.textContent=clip?'Drag to preview the start, or pause the video and use the playhead.':'Full video selected. Choose a clip or sample to set its start.';
 }
 function sync(){
  const next=byId('stage').querySelector('video[src^="blob:"]');
  if(video!==next){
   video?.removeEventListener('loadedmetadata',show);
   video=next;
   video?.addEventListener('loadedmetadata',show);
  }
  show();
 }
 function set(seconds){
  const el=field();if(!el||el.disabled||!video||bar.hidden)return;
  range.value=String(seconds);video.pause();video.currentTime=Number(range.value);
  el.value=range.value;el.dispatchEvent(new Event('input',{bubbles:true}));show();
 }
 range.oninput=()=>set(range.value);
 from.onclick=()=>set(video.currentTime);
 byId('controls').addEventListener('input',e=>{if(e.target===field())show()});
 const observer=new MutationObserver(sync);
 observer.observe(byId('stage'),{childList:true});
 observer.observe(byId('options'),{childList:true,subtree:true,attributes:true,attributeFilter:['disabled']});
 sync();
}
