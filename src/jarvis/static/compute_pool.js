'use strict';
// A local review produces a single-use ticket. Only a separate click may start a session.
window.computePool=(()=>{
  const root=$('compute-pool');
  if(!root)return {render(){},clear(){}};
  const labels={idle:'Off',checking:'Checking',starting:'Starting',running:'Running',stopping:'Stopping',
    stopped:'Stopped',completed:'Completed',failed:'Failed',interrupted:'Interrupted',unconfirmed:'Unconfirmed'};
  const active=status=>['checking','starting','running','stopping','unconfirmed'].includes(status?.state);
  const clean=value=>typeof value==='string'?value.replace(/(?:0x)?[0-9a-f]{36,}/gi,'[hidden]')
    .replace(/[1-9A-HJ-NP-Za-km-z]{32,}/g,'[hidden]').slice(0,240):'';
  const assets={
    POL:{network:'Polygon PoS',minimum:3,rule:'The payout threshold is 3 POL.',
      url:'https://unmineable.com/coins/POL',hint:'0x followed by 40 hex characters',
      partial:/^(?:0|0x[0-9a-fA-F]{0,40})$/,full:/^0x[0-9a-fA-F]{40}$/,empty:/^0x0{40}$/,tag:/^0x[0-9a-f]{4}…[0-9a-f]{4}$/i},
    SOL:{network:'Solana',minimum:0.05,rule:'The payout threshold is 0.05 SOL.',
      url:'https://unmineable.com/coins/SOL',hint:'32 to 44 Base58 characters',
      partial:/^[1-9A-HJ-NP-Za-km-z]{0,44}$/,full:/^[1-9A-HJ-NP-Za-km-z]{32,44}$/,empty:/^1+$/,tag:/^[1-9A-HJ-NP-Za-km-z]{4}…[1-9A-HJ-NP-Za-km-z]{4}$/}
  };
  function valid(value){
    const asset=assets[coin.value];
    return !!asset&&asset.full.test(value)&&!asset.empty.test(value);
  }
  const visible=()=>!root.hidden&&!$('compute-view').hidden&&!$('shell').hidden&&!document.hidden&&!!state.token;
  const button=(id,text,kind='quiet')=>{
    const b=node('button',text,kind);
    b.type='button';b.id='pool-'+id;
    return b;
  };
  const link=(url,text)=>{
    const a=node('a',text);
    a.href=url;a.target='_blank';a.rel='noopener noreferrer';a.referrerPolicy='no-referrer';
    return a;
  };
  const field=(parent,id,label,options)=>{
    const wrap=node('label',label), select=node('select');
    select.id='pool-'+id;
    for(const [value,text] of options)select.add(new Option(text,String(value)));
    wrap.append(select);parent.append(wrap);
    return select;
  };
  const card=node('section',undefined,'compute-card'), head=node('div',undefined,'compute-row');
  const title=node('h3','Pool mining'), badge=node('span','','compute-state');
  title.id='pool-title';card.setAttribute('aria-labelledby',title.id);
  badge.setAttribute('role','status');head.append(title,badge);
  const intro=node('p','unMineable · RandomX on CPU by default. Eligible PCs can add a GPU for a 15-minute POL trial. POL and SOL balances are separate.','muted');
  const session=node('div',undefined,'pool-session'), info=node('div',undefined,'compute-row');
  const description=node('strong'), stop=button('stop','Stop mining');
  const metrics=node('dl'), detail=node('p','','muted');
  function counters(list,names){
    return names.map(name=>{
      const cell=node('div'), value=node('dd','—');
      cell.append(node('dt',name),value);list.append(cell);
      return value;
    });
  }
  metrics.setAttribute('aria-label','CPU RandomX');
  const readings=counters(metrics,['Time left','CPU hash rate','CPU accepted','CPU rejected']);
  const gpuStatus=node('section',undefined,'pool-session'),gpuHead=node('div',undefined,'compute-row');
  const gpuState=node('span','','compute-state'),gpuDetail=node('p','','muted'),gpuMetrics=node('dl');
  gpuStatus.id='pool-gpu-status';gpuStatus.setAttribute('aria-label','GPU trial');
  gpuState.setAttribute('role','status');
  gpuHead.append(node('strong','GPU · GTX 1060 · WildRig NG 30%'),gpuState);
  gpuStatus.append(gpuHead,gpuMetrics,gpuDetail);
  const gpuReadings=counters(gpuMetrics,['Temperature','GPU hash rate','GPU accepted','GPU rejected']);
  info.append(description,stop);
  session.append(info,metrics,detail,node('small','Accepted shares are work submitted to the pool. They do not confirm a payout.','muted'));
  const ratesRow=node('div',undefined,'compute-row');
  const ratesButton=button('rates','Estimate POL earnings'),ratesResult=node('small');
  const ratesInfo=node('small','Checks unMineable’s public calculator with generic speeds. No wallet address is sent.','muted');
  ratesInfo.id='pool-rates-info';ratesButton.setAttribute('aria-describedby',ratesInfo.id);
  ratesResult.id='pool-rates-result';ratesResult.setAttribute('role','status');
  ratesRow.append(ratesButton,ratesInfo);
  ratesRow.hidden=ratesResult.hidden=true;session.append(ratesRow,ratesResult);
  const note=node('p','','muted'), error=node('p');
  error.className='pool-error';error.setAttribute('role','alert');error.hidden=true;
  const setup=node('details'), summary=node('summary','Set up one mining session');
  setup.append(summary);
  const coin=field(setup,'coin','Payout coin and network',[
    ['POL','POL on Polygon PoS · Recommended'],['SOL','SOL on Solana']
  ]);
  const terms=node('p',undefined,'muted');
  const editor=node('div',undefined,'pool-editor'), fields=node('div',undefined,'pool-fields');
  const device=field(fields,'device','Worker PC',[]);
  const threads=field(fields,'threads','CPU threads',[[2,'2 threads'],[4,'4 threads'],[6,'6 threads']]);
  const minutes=field(fields,'minutes','Session limit',[[15,'15 minutes'],[60,'1 hour'],[360,'6 hours']]);
  threads.value='4';
  const gpuOption=node('div',undefined,'pool-approvals'),gpuLabel=node('label'),gpu=node('input');
  const gpuHint=node('small',undefined,'muted');
  gpu.type='checkbox';gpu.id='pool-gpu';gpu.autocomplete='off';gpuHint.id='pool-gpu-hint';
  gpu.setAttribute('aria-describedby',gpuHint.id);
  gpuLabel.append(gpu,node('span','Add GTX 1060 · WildRig NG 30%'));
  gpuOption.append(gpuLabel,gpuHint);gpuOption.hidden=true;
  const steps=node('p');
  const addressLabel=node('label','Public deposit address');
  const address=node('input');
  address.id='pool-address';address.type='text';address.autocomplete='off';address.spellcheck=false;
  address.setAttribute('autocorrect','off');address.setAttribute('autocapitalize','off');
  address.setAttribute('aria-describedby','pool-hint pool-validation');
  addressLabel.append(address);
  const hint=node('small','Use only your public address. Never enter a seed phrase or private key. No wallet connection or signing is required.','muted');
  hint.id='pool-hint';
  const validation=node('small',undefined,'pool-error');validation.id='pool-validation';validation.setAttribute('role','status');
  const review=button('review','Review','primary');
  const actions=node('div',undefined,'compute-row');
  actions.append(node('small','Review sends the address only to this JARVIS host. Mining stays off.','muted'),review);
  const recommendation=node('small',undefined,'muted');
  recommendation.hidden=true;
  const projection=node('p',undefined,'muted');
  projection.id='pool-estimate';
  let observations=[],quote=null;
  // Keep generic rates only. Always use the measured speeds on this session,
  // never a benchmark, a previous session or the setup form's selected worker.
  let rateContext=null;
  const measured=state=>state==='running'||state==='completed';
  const positive=value=>Number.isFinite(value)&&value>0;
  const fresh=at=>Number.isSafeInteger(at)&&at<=Date.now()/1000+60&&at>Date.now()/1000-3600;
  function rateSummary(row,rates){
    if(!fresh(rates.at)||!positive(rates.randomx)||!positive(rates.quantus))return '';
    const cpu=row.hashes_per_second/1000*rates.randomx;
    const gpuDaily=row.gpu!==false&&row.minutes===15&&measured(row.gpu_state)&&
      positive(row.gpu_hashes_per_second)&&row.gpu_hashes_per_second<1e12?
      row.gpu_hashes_per_second/1e6*rates.quantus:0;
    const daily=cpu+gpuDaily,hours=24*assets.POL.minimum/daily;
    if(!positive(daily)||!positive(hours))return '';
    const price=quote?.payouts?.POL, hourly=daily*price/24;
    const cad=fresh(quote?.at)&&positive(price)&&positive(hourly)?' · CA$'+hourly.toFixed(5)+'/hour':'';
    const basis=gpuDaily?'CPU + GPU':'CPU only';
    const duration=hours<0.1?'Under 0.1':'About '+hours.toLocaleString(undefined,{maximumFractionDigits:1});
    return 'Estimate at last speed · '+basis+' · '+daily.toLocaleString(undefined,{maximumSignificantDigits:5})+
      ' POL/day'+cad+'. '+duration+' active hours from zero to 3 POL, before fees, costs and downtime. Rates as of '+
      new Date(rates.at*1000).toLocaleTimeString()+'.';
  }
  function renderRates(row){
    const eligible=row?.coin==='POL'&&measured(row.state)&&positive(row.hashes_per_second)&&row.hashes_per_second<1e8;
    ratesRow.hidden=!eligible;
    if(!eligible){rateContext=null;ratesResult.hidden=true;ratesResult.textContent='';return;}
    const key=JSON.stringify([row.device,row.state,row.threads,row.minutes]);
    if(rateContext?.key!==key)rateContext={key};
    const {loading,rates,failed}=rateContext;
    ratesButton.disabled=!!loading;
    const text=loading?'Checking public rates…':failed?'Rates unavailable. Try again later.':
      rates?rateSummary(row,rates)||'Rates expired or unavailable. Check again for a fresh estimate.':'';
    ratesResult.hidden=!text;
    if(text!==ratesResult.textContent)ratesResult.textContent=text;
  }
  ratesButton.onclick=async()=>{
    if(!visible()||!rateContext||ratesButton.disabled)return;
    const request=rateContext;
    request.loading=true;request.failed=false;renderRates(status);
    try{
      const rates=await api('compute/market',{action:'pool-rates'});
      if(rateContext!==request)return;
      if(!rates||!rateSummary(status,rates))throw new Error('Invalid rates');
      request.rates=rates;
    }catch{
      request.failed=true;
    }finally{
      request.loading=false;
      if(rateContext===request)renderRates(status);
    }
  };
  function estimate(){
    const sample=observations.find(r=>r.device===device.value&&r.threads===Number(threads.value)&&
      r.algorithm==='RandomX (rx/0)'&&Number.isFinite(r.hashes_per_second)&&r.hashes_per_second>0);
    const price=quote?.payouts?.[coin.value];
    let text='';
    if(device.value&&!sample)text='Run an offline RandomX test with these threads for an estimate.';
    else if(sample){
      const age=Date.now()/1000-quote?.at;
      if(![price,quote?.price,quote?.network].every(v=>Number.isFinite(v)&&v>0)||!(age>=-60&&age<3600)){
        text='Use Hourly estimate → Refresh rates to estimate the time to this payout.';
      }else{
        // The conversion is illustrative. A pool credits according to its own rules.
        const hourly=sample.hashes_per_second*18*quote.price/(quote.network*1e9);
        const hours=Math.max(1,Math.round(assets[coin.value].minimum*price/hourly));
        const session=hourly*Number(minutes.value)/60;
        text='At '+Math.round(sample.hashes_per_second).toLocaleString()+' H/s, estimated gross is CA$'+hourly.toFixed(5)+
          '/hour or CA$'+session.toFixed(5)+' this session. About '+hours.toLocaleString()+
          ' active hours from zero to the minimum, before fees, donation, conversion losses and power costs. Rates as of '+
          new Date(quote.at*1000).toLocaleTimeString()+'.';
      }
    }
    if(gpu.checked&&text)text='CPU only · '+text;
    projection.hidden=!text;
    if(projection.textContent!==text)projection.textContent=text;
  }
  editor.append(fields,recommendation,gpuOption,projection,steps,addressLabel,hint,validation,actions);

  const confirmation=node('div',undefined,'pool-confirm');
  const choice=node('strong'), destination=node('code'), expires=node('small',undefined,'muted');
  destination.id='pool-destination';
  const approvals=node('div',undefined,'pool-approvals');
  function check(id,text){
    const label=node('label'),input=node('input');
    input.type='checkbox';input.id='pool-'+id;
    input.onchange=controls;
    label.append(input,node('span',text));approvals.append(label);
    return input;
  }
  const checks=[
    check('match',''),
    check('eligible','I accept the unMineable terms, have reached the age of majority, am not a US person and am eligible to use the service.'),
    check('consent','I allow the worker to share my public address and its IP with unMineable over pinned TLS and allow the separate XMRig developer connection.')
  ];
  const gpuConsent=node('span',' I authorize the 15-minute CPU + GPU trial, including quantus.unmineable.com and the separate WildRig publisher fee check.');
  gpuConsent.hidden=true;checks[2].nextElementSibling.append(gpuConsent);
  const privacy=node('p','JARVIS trusts the self-signed TLS certificate seen by both PCs on first use and pins it for later connections. No external certificate authority verified the pool.','muted');
  const gpuTerms=node('div',undefined,'muted');
  gpuTerms.append(
    node('p','WildRig NG requests 30% compute for Quantus. JARVIS pins the TLS certificate for quantus.unmineable.com on first use without external CA confirmation. The worker sends your public address only to the pool.'),
    node('p','Before login, WildRig NG contacts its publisher over HTTPS to fetch a signed developer fee. We observed 0% for version 1.0.14. JARVIS stops the GPU if the fee is nonzero or unavailable, or if the GPU reaches 75 °C. The CPU continues. Estimates cover the CPU only.')
  );
  gpuTerms.id='pool-gpu-terms';gpuTerms.hidden=true;
  const cancel=button('cancel','Cancel review'),start=button('start','Start mining','primary');
  const commit=node('div',undefined,'compute-actions');commit.append(cancel,start);
  confirmation.append(choice,destination,expires,privacy,gpuTerms,approvals,commit);
  setup.append(terms,editor,confirmation);
  card.append(head,intro,session,note,error,setup);root.replaceChildren(card);

  function describeCoin(){
    const asset=assets[coin.value];
    address.placeholder=asset.hint;
    steps.textContent='In Brave, open Wallet → More → Deposit → '+coin.value+' on '+asset.network+' → Continue → Copy.';
    terms.replaceChildren(asset.rule+' Platform fees are 1–10%. By default, XMRig uses a separate developer connection to donate about 1% of mining time. ',
      link(asset.url,coin.value+' payout rules'),' · ',
      link('https://unmineable.com/support/article/term-and-conditions-platform-usage','unMineable terms'));
    checks[0].nextElementSibling.textContent='I checked the full '+coin.value+' address against Brave and verified '+asset.network+' in the pool dashboard if I used this address before.';
  }
  describeCoin();

  let status=null,workers=[],blocked=true,pending='',ticket=null,expiry,revision=0;
  const selected=()=>workers.find(d=>d.id===device.value);
  const manualThreads=new Map();
  function updateThreadChoices(){
    const target=selected(),before=Number(threads.value);
    const reviewing=!!ticket||pending==='review';
    const preferred=reviewing?before:manualThreads.get(device.value);
    const suggested=setComputeThreads(threads,target,preferred,4);
    if(reviewing&&before!==Number(threads.value)){
      discard();warn('The CPU limit changed. Check the new thread count and review again.');
    }
    recommendation.hidden=!suggested;
    const message=suggested?'Mining only · Recommended setting for this PC is '+suggested+' CPU threads.':'';
    if(recommendation.textContent!==message)recommendation.textContent=message;
  }
  const hasTime=()=>Number.isFinite(selected()?.expires)&&selected().expires>Date.now()/1000+Number(minutes.value)*60+30;
  const offersGpu=()=>selected()?.dedicated===true&&selected().gpu===true&&coin.value==='POL'&&minutes.value==='15';
  const gpuReady=()=>offersGpu()&&selected().gpu_ready===true&&hasTime();
  const approved=()=>ticket&&ticket.coin===coin.value&&ticket.device===device.value&&ticket.threads===Number(threads.value)&&
    ticket.minutes===Number(minutes.value)&&ticket.gpu===gpu.checked&&(!ticket.gpu||gpuReady())&&
    ticket.expires>Date.now()/1000&&checks.every(c=>c.checked);
  function warn(message=''){
    error.hidden=!message;error.textContent=message;
  }
  function discard(){
    revision++;clearTimeout(expiry);ticket=null;
    checks.forEach(c=>{c.checked=false;});
    gpu.checked=false;gpuTerms.hidden=gpuConsent.hidden=true;
    address.value='';address.removeAttribute('aria-invalid');
    destination.textContent=choice.textContent=expires.textContent=validation.textContent='';
  }
  function controls(){
    const live=active(status),allowed=!live&&!blocked&&!!workers.length;
    setup.hidden=!allowed;
    note.hidden=live||allowed;
    note.textContent=blocked?'Use Allow Compute again before setting up a session.':
      'No eligible worker is available. Check that a permitted worker is online and free.';
    stop.hidden=!live;
    stop.disabled=!!pending||status?.state==='stopping';
    coin.disabled=!allowed||pending==='start'||pending==='stop';
    editor.hidden=!!ticket;confirmation.hidden=!ticket;
    for(const field of [device,threads,minutes,address])field.disabled=!allowed||!!ticket||!!pending;
    threads.disabled=threads.disabled||!device.value;
    gpuOption.hidden=!offersGpu();
    gpu.disabled=!allowed||!!ticket||!!pending||!gpuReady();
    gpuHint.textContent=gpuOption.hidden?'':gpuReady()?'Optional Quantus trial. A GPU stop leaves the CPU running.':
      !hasTime()?'The worker key expires too soon.':clean(selected().gpu_detail)||'GPU trial unavailable. CPU mining is still available.';
    review.disabled=!allowed||!!ticket||!!pending||!threads.value||!valid(address.value)||!hasTime()||gpu.checked&&!gpuReady();
    review.textContent=pending==='review'?'Reviewing…':'Review';
    start.disabled=!allowed||!!pending||!hasTime()||!approved();
    if(selected()&&!hasTime())validation.textContent='Choose a shorter session. This worker key expires too soon.';
    else if(!address.value||valid(address.value))validation.textContent='';
    validation.hidden=!validation.textContent;estimate();
  }
  function invalidate(reason){
    discard();warn(reason);controls();
  }
  function show(status,devices){
    badge.textContent=labels[status.state];badge.dataset.state=status.state;
    session.hidden=status.state==='idle';
    const name=devices.find(d=>d.id===status.device)?.label||status.device;
    const asset=Object.hasOwn(assets,status.coin)?assets[status.coin]:null;
    const tag=typeof status.tag==='string'&&asset?.tag.test(status.tag)?status.tag:'';
    description.textContent=[clean(name),status.threads?status.threads+' threads':'',status.minutes?status.minutes+' min':'',
      asset?status.coin+' on '+asset.network:'',tag].filter(Boolean).join(' · ');
    detail.textContent=clean(status.detail);
    detail.hidden=!detail.textContent;
    const left=Number.isFinite(status.seconds_left)?Math.max(0,Math.ceil(status.seconds_left)):null;
    const clock=left===null?'—':Math.floor(left/60)+'m '+String(left%60).padStart(2,'0')+'s';
    const number=n=>Number.isFinite(n)&&n>=0?n.toLocaleString(undefined,{maximumFractionDigits:1}):'—';
    const rate=Number.isFinite(status.hashes_per_second)?number(status.hashes_per_second)+' H/s':'—';
    const values=[clock,rate,number(status.accepted),number(status.rejected)];
    readings.forEach((reading,i)=>reading.textContent=values[i]);
    renderRates(status);
    const gpuKnown=Object.hasOwn(labels,status.gpu_state)&&status.gpu_state!=='idle';
    if(!gpuKnown&&status.gpu!==true){gpuStatus.remove();return;}
    if(!gpuStatus.isConnected)detail.after(gpuStatus);
    const current=gpuKnown?status.gpu_state:'unconfirmed';
    gpuState.textContent=labels[current];gpuState.dataset.state=current;
    gpuDetail.textContent=clean(status.gpu_detail);gpuDetail.hidden=!gpuDetail.textContent;
    const temperature=number(status.gpu_temp_c);
    const speed=status.gpu_hashes_per_second;
    const gpuRate=Number.isFinite(speed)&&speed>=0?(speed/1e6).toLocaleString(undefined,{maximumFractionDigits:2})+' MH/s':'—';
    const gpuValues=[temperature==='—'?'—':temperature+' °C',gpuRate,number(status.gpu_accepted),number(status.gpu_rejected)];
    gpuReadings.forEach((reading,i)=>reading.textContent=gpuValues[i]);
  }
  function render(data){
    if(Array.isArray(data?.rates))observations=data.rates;
    if(Object.hasOwn(data||{},'market'))quote=data.market;
    const next=data?.pool;
    if(!next||!Object.hasOwn(labels,next.state)){
      discard();renderRates(null);root.hidden=true;status=null;blocked=true;workers=[];warn();return;
    }
    root.hidden=false;blocked=data.stopped!==false;
    // Keep in-flight actions independent of earlier dashboard polls.
    if((pending==='start'||pending==='stop')&&!blocked)return;
    status=next;
    workers=Array.isArray(next.eligible)?next.eligible.filter(d=>typeof d?.id==='string'&&d.id):[];
    const old=device.value;
    const id=workers.some(d=>d.id===old)?old:!device.length&&workers.length===1?workers[0].id:'';
    const options=workers.map(d=>[d.id,clean(d.label)||d.id]);
    if(!id)options.unshift(['','Choose a worker']);
    if(device.length!==options.length||options.some(([k,v],i)=>device.options[i].value!==k||device.options[i].text!==v)){
      device.replaceChildren(...options.map(([k,v])=>new Option(v,k)));
      device.value=id;
    }
    if(active(next)||blocked||!workers.length||old&&old!==id){
      discard();warn();setup.open=false;
    }else if(gpu.checked&&!gpuReady()){
      discard();warn('The GPU trial is no longer available. Check the worker and review again.');
    }else if(ticket&&(!hasTime()||ticket.expires<=Date.now()/1000)){
      invalidate('The review expired. Check the worker and review again.');
    }
    updateThreadChoices();show(next,data.devices||[]);controls();
  }
  function clear(){
    // Unknown is never a successful stop. Keep the explicit stop available.
    const possible=active(status)||pending==='start'||pending==='stop';
    discard();renderRates(null);blocked=true;setup.open=false;
    if(!possible){root.hidden=true;return;}
    status={state:'unconfirmed',detail:'Refresh to check the worker. The session may still be active.'};
    root.hidden=false;show(status,[]);controls();
  }
  address.oninput=()=>{
    warn();
    // Never truncate a longer key to a syntactically valid destination.
    const bad=address.value&&!valid(address.value);
    if(bad&&!assets[coin.value]?.partial.test(address.value))address.value='';
    address.setAttribute('aria-invalid',String(!!bad));
    controls();
    if(bad){
      validation.textContent='Enter a valid public '+coin.value+' address with '+assets[coin.value].hint+'.';
      validation.hidden=false;
    }
  };
  coin.onchange=()=>{
    discard();warn();manualThreads.clear();minutes.value='15';
    if(!device.querySelector('option[value=""]'))device.add(new Option('Choose a worker',''),0);
    device.value='';
    updateThreadChoices();describeCoin();controls();
  };
  device.onchange=()=>{discard();warn();updateThreadChoices();controls();};
  threads.onchange=()=>{
    if(threads.disabled)return;
    manualThreads.set(device.value,Number(threads.value));discard();warn();controls();
  };
  minutes.onchange=()=>{discard();warn();controls();};
  gpu.onchange=()=>{
    if(ticket||pending||gpu.disabled){invalidate('The trial changed. Review the session again.');return;}
    warn();controls();
  };
  review.onclick=async()=>{
    if(!visible()||!setup.open||review.disabled||!valid(address.value)||!hasTime()||gpu.checked&&!gpuReady())return;
    const id=++revision;
    const request={action:'review',device:device.value,coin:coin.value,address:address.value,threads:Number(threads.value),minutes:Number(minutes.value)};
    if(gpu.checked)request.gpu=true;
    pending='review';warn();controls();
    try{
      const reply=await api('compute/pool',request);
      if(id!==revision)return;
      if(blocked||active(status)||!hasTime()||coin.value!==request.coin||address.value!==request.address||device.value!==request.device||
        gpu.checked!==!!request.gpu||gpu.checked&&!gpuReady()||
        Number(threads.value)!==request.threads||Number(minutes.value)!==request.minutes||!Number.isInteger(reply?.expires)||
        reply.expires<=Date.now()/1000||typeof reply.ticket!=='string'||!/^[0-9a-f]{64}$/i.test(reply.ticket))
        throw new Error('Invalid review');
      ticket={ticket:reply.ticket,expires:reply.expires,coin:request.coin,device:request.device,threads:request.threads,minutes:request.minutes,gpu:!!request.gpu};
      choice.textContent=clean(selected().label)+(ticket.gpu?' · CPU + GPU trial':'')+' · '+threads.value+' CPU threads'+(ticket.gpu?' + GTX 1060 · WildRig NG 30%':'')+
        ' · '+minutes.value+' minutes · '+request.coin+' on '+assets[request.coin].network;
      gpuTerms.hidden=gpuConsent.hidden=!ticket.gpu;
      destination.textContent=address.value;address.value='';
      expires.textContent='Review expires at '+new Date(ticket.expires*1000).toLocaleTimeString()+'.';
      expiry=setTimeout(()=>invalidate('Review expired. Check the address in Brave and review again.'),Math.min(2147483647,ticket.expires*1000-Date.now()));
    }catch{
      if(id===revision)invalidate('Local review failed. Check the worker, address and session limit before trying again.');
    }finally{
      pending='';controls();
    }
  };
  async function send(body){
    pending=body.action;discard();renderRates(null);warn();setup.open=false;controls();
    setup.hidden=true;badge.textContent=pending==='start'?'Starting':'Stopping';
    try{
      const reply=await api('compute/pool',body);
      if(!Object.hasOwn(labels,reply?.state))throw new Error('Missing status');
      pending='';
      render({pool:reply,stopped:blocked,devices:workers});
    }catch{
      clear();warn('No confirmation received. Check the worker or use Stop mining. No request will be retried.');
    }finally{
      pending='';controls();window.computeView?.refresh?.();
    }
  }
  cancel.onclick=()=>invalidate('');
  start.onclick=()=>{
    if(!visible()||!setup.open||start.disabled||!approved()||blocked||active(status)||!hasTime())return;
    void send({action:'start',ticket:ticket.ticket,confirmed:true});
  };
  stop.onclick=()=>{if(visible()&&active(status)&&!pending&&!stop.disabled)void send({action:'stop'});};
  setup.ontoggle=()=>{if(!setup.open){discard();controls();}};
  // Clear any transient destination, including reviews pending on another page.
  const leave=()=>{discard();renderRates(null);setup.open=false;warn();controls();};
  window.addEventListener('pagehide',leave);
  const observer=new MutationObserver(()=>{if($('compute-view').hidden||$('shell').hidden)leave();});
  for(const el of [$('compute-view'),$('shell')])observer.observe(el,{attributes:true,attributeFilter:['hidden']});
  return {render,clear,quote(value){quote=value;estimate();if(rateContext)renderRates(status);}};
})();
