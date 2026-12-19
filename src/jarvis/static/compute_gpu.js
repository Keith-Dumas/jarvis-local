'use strict';
// Read-only interpretation of the latest Compute snapshot. No independent polling.
window.computeGpu=(()=>{
  const root=$('compute-gpu');
  if(!root)return {render(){},clear(){}};
  const states={
    offline:'Offline',paused:'Paused',unknown:'Missing readings',unsupported:'Unsupported',
    insufficient:'Low VRAM',busy:'In use',hot:'Too warm',available:'Hardware candidate'
  };
  const fallback={
    offline:'Check the worker connection and refresh.',
    paused:'This worker is paused.',
    unknown:'Current readings are incomplete.',
    unsupported:'This GPU does not meet the profile requirements.',
    insufficient:'There is too little free video memory for this profile.',
    busy:'GPU load is too high for this check.',
    hot:'The GPU needs to cool down.',
    available:'The hardware meets the initial checks. A pool trial requires separate approval.'
  };
  const card=node('section',undefined,'compute-card');
  const title=node('h3','GPU readiness'), list=node('ul');
  title.id='gpu-prep-title';card.setAttribute('aria-labelledby',title.id);
  card.append(title,node('p','Eligible PCs can add a 15-minute POL trial in Pool mining. This check does not start a GPU miner, stop a CPU session or unload AI models.','muted'),list);
  root.replaceChildren(card);
  const rows=new Map();
  const text=(element,value)=>{if(element.textContent!==value)element.textContent=value;};
  const label=(value,missing='—')=>typeof value==='string'&&value.trim()?value:missing;
  const memory=n=>Number.isSafeInteger(n)&&n>=0;
  const mib=n=>memory(n)?n.toLocaleString()+' MiB':'—';
  const reading=(n,suffix)=>Number.isFinite(n)&&n>=0?n.toLocaleString(undefined,{maximumFractionDigits:1})+suffix:'—';
  function sampleText(sample,miner=''){
    if(!sample||!Number.isInteger(sample.at)||sample.at<=0||!Number.isFinite(sample.hashes_per_second)||
      sample.hashes_per_second<=0||!Number.isFinite(sample.peak_gpu_c)||sample.peak_gpu_c<0||
      !Number.isFinite(sample.elapsed_s)||sample.elapsed_s<=0)return '';
    const at=new Date(sample.at*1000);
    if(!Number.isFinite(at.getTime()))return '';
    const rate=sample.hashes_per_second;
    // Keep both Quantus samples in the same units, even across the GH/s boundary.
    const [scale,unit]=miner?[1e6,'MH/s']:rate>=1e9?[1e9,'GH/s']:rate>=1e6?[1e6,'MH/s']:rate>=1e3?[1e3,'kH/s']:[1,'H/s'];
    const speed=(rate/scale).toLocaleString(undefined,{maximumFractionDigits:2});
    const result=[miner+'Offline sample',speed+' '+unit,'peak '+reading(sample.peak_gpu_c,' °C'),
      reading(sample.elapsed_s,' s')];
    if(memory(sample.min_free_mib))result.push('lowest free VRAM '+mib(sample.min_free_mib));
    result.push(at.toLocaleString());
    return result.join(' · ');
  }
  function comparison(baseline,alternative){
    const difference=(alternative.hashes_per_second/baseline.hashes_per_second-1)*100;
    if(!Number.isFinite(difference))return '';
    if(Math.abs(difference)<0.05)return 'The sample rates were within 0.05% of each other. ';
    const change=reading(Math.abs(difference),'%');
    return 'WildRig’s sample rate was '+change+(difference>0?' higher':' lower')+' than Quantus 4.2.1. ';
  }

  function metric(parent,name){
    const item=node('div'),caption=node('dt',name),value=node('dd');
    item.append(caption,value);parent.append(item);
    return {caption,value};
  }
  function create(){
    const item=node('li'), header=node('div',undefined,'gpu-line');
    const identity=node('div'),name=node('strong'),model=node('span',undefined,'muted');
    const algorithm=node('span',undefined,'gpu-profile');
    identity.append(name,algorithm,model);
    const badge=node('span',undefined,'compute-state'),stats=node('dl');
    const vram=metric(stats,'Free / total VRAM'),load=metric(stats,'GPU use'),temp=metric(stats,'Temperature');
    header.append(identity,stats,badge);
    const detail=node('p'),sample=node('p',undefined,'gpu-sample');
    const wildrig=node('p',undefined,'gpu-wildrig'),note=node('p',undefined,'muted');
    const more=node('details'),summary=node('summary','Check GPU requirements');
    const budget=node('dl'),profile=metric(budget,'Profile'),capability=metric(budget,'Compute capability');
    const free=metric(budget,'Driver-reported free'),required=metric(budget,'Required free VRAM');
    const explanation=node('small',undefined,'muted');
    more.append(summary,budget,explanation);item.append(header,detail,sample,wildrig,note,more);
    list.append(item);
    return {item,name,algorithm,model,badge,vram,load,temp,detail,sample,wildrig,note,summary,profile,capability,free,required,explanation};
  }
  function update(row,entry){
    const state=Object.hasOwn(states,entry.state)?entry.state:'unknown';
    const name=label(entry.label,entry.id);
    const algorithm=label(entry.profile,'GPU profile');
    text(row.algorithm,algorithm);
    text(row.name,name);text(row.model,label(entry.gpu,'GPU not reported'));
    text(row.badge,states[state]);row.badge.dataset.state=state;
    const quantus=algorithm==='Quantus';
    const sample=sampleText(entry.sample,quantus?'Quantus 4.2.1 · ':'');
    const wildrig=quantus?sampleText(entry.wildrig,'WildRig NG 1.0.14 · 50% compute request · '):'';
    const limits=[];
    if(sample&&entry.sample.peak_gpu_c>=73)limits.push('Quantus 4.2.1 approached its 78 °C stop limit.');
    if(wildrig&&entry.wildrig.peak_gpu_c>=70)limits.push('WildRig NG approached its 75 °C stop limit.');
    const warning=limits.length?limits.join(' ')+' Sustained use is unverified. ':'';
    text(row.detail,warning+label(entry.detail,fallback[state]));
    text(row.sample,sample);row.sample.hidden=!sample;
    text(row.wildrig,wildrig);row.wildrig.hidden=!wildrig;
    const delta=sample&&wildrig?comparison(entry.sample,entry.wildrig):'';
    const note=sample||wildrig?delta+'Short offline tests only. No pool connection or payout.':'';
    text(row.note,note);row.note.hidden=!note;
    row.summary.setAttribute('aria-label','Check GPU requirements for '+name+' · '+algorithm);
    const {free_mib:free,total_mib:total,required_mib:required}=entry;
    const known=memory(free)&&(!memory(total)||free<=total);
    const exact=entry.exact===true;
    const bound=known&&!exact?'At most ':'';
    const display=known?free.toLocaleString():'—';
    text(row.vram.value,memory(total)?bound+display+' / '+mib(total):known?bound+mib(free):'—');
    text(row.load.value,entry.load<=100?reading(entry.load,'%'):'—');
    text(row.temp.value,reading(entry.temperature,' °C'));
    text(row.profile.value,label(entry.profile));
    text(row.capability.value,label(entry.capability));
    text(row.free.caption,exact?'Driver-reported free':'Free VRAM limit');
    text(row.free.value,known?bound+mib(free):'—');
    text(row.required.value,mib(required));
    const notes=[];
    if(!known)notes.push('Free VRAM is unavailable. The memory requirement cannot be checked.');
    else{
      if(!exact)notes.push('Total minus used is an upper bound. Driver reservations can reduce the space available.');
      if(memory(required)&&free<required)notes.push('Short by '+(exact?'':'at least ')+mib(required-free)+'.');
      if(memory(required)&&free>=required&&exact)notes.push(mib(free-required)+' above the memory requirement.');
    }
    text(row.explanation,notes.join(' '));row.explanation.hidden=!notes.length;
  }
  function clear(){
    rows.clear();list.replaceChildren();root.hidden=true;
  }
  function render(data){
    if(!Array.isArray(data?.gpu_prep)||!data.gpu_prep.length){clear();return;}
    // Reuse the disclosure and focus when polling updates temperatures or status.
    const current=new Set();
    for(const entry of data.gpu_prep){
      if(typeof entry?.id!=='string'||!entry.id)continue;
      const key=JSON.stringify([entry.id,label(entry.profile)]);
      if(current.has(key))continue;
      current.add(key);
      if(!rows.has(key))rows.set(key,create());
      update(rows.get(key),entry);
    }
    for(const [id,row] of rows)if(!current.has(id)){row.item.remove();rows.delete(id);}
    root.hidden=!rows.size;
  }
  return {render,clear};
})();
