'use strict';
// Laptop sessions have a separate review. A remote worker ticket is never reused here.
window.computeSpare=(()=>{
  const root=$('compute-spare');
  const active=row=>['testing','checking','starting','running','stopping','unconfirmed'].includes(row?.state);
  if(!root)return {render(){},clear(){},active};
  const labels={idle:'Off',testing:'Testing',checking:'Checking',starting:'Starting',running:'Mining',
    stopping:'Stopping',stopped:'Stopped',completed:'Completed',failed:'Failed',unconfirmed:'Unconfirmed'};
  const visible=()=>!root.hidden&&!$('compute-view').hidden&&!$('shell').hidden&&!document.hidden&&!!state.token;
  const known=row=>Object.hasOwn(labels,row?.state);
  const number=(value,suffix='')=>Number.isFinite(value)&&value>=0?
    value.toLocaleString(undefined,{maximumFractionDigits:1})+suffix:'—';
  const clean=value=>typeof value==='string'?value.replace(/(?:0x)?[0-9a-f]{36,}/gi,'[hidden]').slice(0,240):'';
  const button=(id,text,style='quiet')=>{
    const element=node('button',text,style);
    element.type='button';element.id='spare-'+id;
    return element;
  };
  const link=(text,path)=>{
    const a=node('a',text);
    a.href='https://unmineable.com/'+path;a.target='_blank';a.rel='noopener noreferrer';a.referrerPolicy='no-referrer';
    return a;
  };
  const card=node('section',undefined,'compute-card'), head=node('div',undefined,'compute-row');
  const title=node('h3','Spare laptop compute'),badge=node('span','','compute-state');
  const stop=button('stop','Stop laptop work');
  title.id='spare-title';card.setAttribute('aria-labelledby',title.id);
  badge.id='spare-state';badge.setAttribute('role','status');
  head.append(title,badge,stop);
  const detail=node('small',undefined,'muted'),error=node('small',undefined,'pool-error');
  detail.id='spare-detail';error.setAttribute('role','alert');error.hidden=true;
  const session=node('div',undefined,'pool-session'),caption=node('strong'),metrics=node('dl');
  const values=['Time left','Hash rate','Peak CPU','Accepted / rejected'].map(label=>{
    const pair=node('div'),value=node('dd');
    pair.append(node('dt',label),value);metrics.append(pair);
    return value;
  });
  const receipt=node('small','Accepted shares do not confirm a wallet payment.','muted');
  const gpuTemp=node('small','','muted');
  session.append(caption,metrics,gpuTemp,receipt);
  const setup=node('details'),summary=node('summary','Test this laptop or set up a POL session');
  const guide=node('p',undefined,'muted'),choice=node('span');
  guide.append(choice,'A separate desktop session can run at the same time. Laptop work stops if JARVIS needs it, AC power is disconnected or the CPU reaches 75 °C.');
  const limits=node('small','','muted'),gpuWarning=node('small','','pool-error');
  gpuWarning.setAttribute('role','status');
  const cooling=node('small','If the laptop is too warm, let it cool and choose Power Saver in Ubuntu’s power settings if available. JARVIS leaves power settings unchanged.','muted');
  const editor=node('div',undefined,'pool-editor'),cores=node('div',undefined,'spare-cores');
  const field=node('label','Laptop hardware'),threads=node('select'),test=button('test','Run offline test');
  threads.id='spare-threads';
  const gpuOption=new Option('RTX 4050 · 20% compute','gpu');
  threads.add(new Option('1 efficiency core','1'));threads.add(new Option('2 efficiency cores · shared limit','2'));
  field.append(threads);cores.append(field,test);
  const sample=node('small',undefined,'muted');sample.id='spare-sample';
  const sampleRow=node('div',undefined,'compute-row'),estimate=button('estimate','Estimate POL earnings');
  const source=node('small','Check public unMineable rates. Your speed and address stay local.','muted');
  const result=node('small');
  source.id='spare-estimate-source';estimate.setAttribute('aria-describedby',source.id);
  result.id='spare-estimate-result';result.setAttribute('role','status');
  sampleRow.append(sample,estimate);
  const form=node('div',undefined,'pool-editor');
  const addressLabel=node('label','Public POL deposit address on Polygon PoS'),address=node('input');
  address.type='text';address.id='spare-address';address.autocomplete='off';address.spellcheck=false;
  address.setAttribute('autocorrect','off');address.setAttribute('autocapitalize','off');
  address.placeholder='0x followed by 40 hex characters';
  address.setAttribute('aria-describedby','spare-hint spare-validation');
  addressLabel.append(address);
  const hint=node('small','In Brave Wallet, choose Deposit → POL on Polygon PoS. Copy only the public address. Never paste a private key or recovery phrase.','muted');
  hint.id='spare-hint';
  const validation=node('small',undefined,'pool-error');validation.id='spare-validation';validation.setAttribute('role','status');
  const review=button('review','Review 15-minute session','primary'),actions=node('div',undefined,'compute-row');
  actions.append(node('small','Review stays on this laptop. Mining stays off.','muted'),review);
  form.append(addressLabel,hint,validation,actions);
  editor.append(cores,limits,gpuWarning,sampleRow,source,result,form);

  const confirm=node('div',undefined,'pool-confirm'),plan=node('strong'),destination=node('code');
  const expires=node('small',undefined,'muted'),terms=node('small',undefined,'muted');
  destination.id='spare-destination';
  const developer=node('small','','muted');
  terms.append('The payout threshold is 3 POL. Platform fees are 1–10%. ',
    link('POL payout rules','coins/POL'),' · ',link('unMineable terms','support/article/term-and-conditions-platform-usage'));
  const privacy=node('small','','muted');
  const approvals=node('div',undefined,'pool-approvals');
  function check(id,text){
    const row=node('label'),input=node('input');
    input.type='checkbox';input.id='spare-'+id;input.autocomplete='off';input.onchange=controls;
    row.append(input,node('span',text));approvals.append(row);
    return input;
  }
  const checks=[
    check('match','I checked the full public address against Brave Wallet and verified Polygon PoS in the pool dashboard if I used this address before.'),
    check('eligible','I accept the unMineable terms, have reached the age of majority, am not a US person and am eligible to use the service.'),
    check('consent','')
  ];
  function describeReview(gpu){
    developer.textContent=gpu?
      'WildRig NG mines Quantus on the GPU. It contacts its publisher over HTTPS to check the developer fee. JARVIS stops GPU work if the fee is nonzero or unavailable, or if the GPU reaches 75 °C. CPU mining stays off.':
      'XMRig mines RandomX on the CPU and donates about 1% of mining time by default via a separate connection. The GPU stays free.';
    const host=gpu?'quantus.unmineable.com':'rx.unmineable.com';
    privacy.textContent='JARVIS pins the self-signed certificate for '+host+' observed on first use. No external certificate authority verified it. This session requires a fresh safety check. Closing the tab does not stop work.';
    checks[2].nextElementSibling.textContent='I allow this laptop to share its IP and my public address with unMineable over pinned TLS. I approve '+
      (gpu?'one GPU session and the separate WildRig publisher fee check.':'one CPU session and the separate XMRig developer connection.');
  }
  const commit=node('div',undefined,'compute-actions'),cancel=button('cancel','Cancel review');
  const start=button('start','Start laptop mining','primary');
  commit.append(cancel,start);confirm.append(plan,destination,expires,terms,developer,privacy,approvals,commit);
  setup.append(summary,guide,editor,confirm);
  card.append(head,session,detail,cooling,error,setup);root.replaceChildren(card);

  let status=null,blocked=true,pending='',ticket=null,expiry,revision=0;
  const count=()=>threads.value==='gpu'?'gpu':Number(threads.value);
  const hardware=n=>n==='gpu'?gpuOption.text:n===1?'1 efficiency core':'2 efficiency cores';
  const speed=row=>row.threads==='gpu'&&Number.isFinite(row.hashes_per_second)?
    number(row.hashes_per_second/1e6,' MH/s'):number(row.hashes_per_second,' H/s');
  const permitted=()=>!blocked&&status?.enabled===true&&status.available===true&&!active(status)&&
    ([1,2].includes(count())||count()==='gpu'&&status.gpu_enabled===true&&status.gpu_ready===true);
  const valid=()=>/^0x[0-9a-fA-F]{40}$/.test(address.value)&&!/^0x0{40}$/.test(address.value);
  const latest=()=>Array.isArray(status?.samples)&&status.samples.find(s=>s?.threads===count()&&
    Number.isSafeInteger(s.at)&&s.at>Date.now()/1000-86400&&s.at<=Date.now()/1000+60&&
    Number.isFinite(s.hashes_per_second)&&s.hashes_per_second>0);
  let quote=null,rateContext=null;
  const fresh=at=>Number.isSafeInteger(at)&&at<=Date.now()/1000+60&&at>Date.now()/1000-3600;
  const positive=n=>Number.isFinite(n)&&n>0;
  function earnings(s,rates){
    const gpu=s.threads==='gpu',rate=gpu?rates?.quantus:rates?.randomx;
    if(!fresh(rates?.at)||!positive(rate))return '';
    const daily=s.hashes_per_second/(gpu?1e6:1000)*rate,price=quote?.payouts?.POL;
    if(!positive(daily))return '';
    const cad=fresh(quote?.at)&&positive(price)&&positive(daily*price)?' · CA$'+(daily*price).toFixed(4)+'/day':'';
    return 'Gross estimate at test speed · '+daily.toLocaleString(undefined,{maximumSignificantDigits:5})+
      ' POL/day'+cad+', before fees, costs and downtime. Rates as of '+new Date(rates.at*1000).toLocaleTimeString()+'.';
  }
  function showEstimate(s){
    const key=s&&!setup.hidden&&!pending&&!ticket?JSON.stringify([s.threads,s.at,s.hashes_per_second]):null;
    if(rateContext?.key!==key)rateContext=null;
    estimate.hidden=source.hidden=!key;
    estimate.disabled=!!rateContext?.loading;
    const text=estimate.disabled?'Checking public rates…':rateContext?
      earnings(s,rateContext.rates)||'Rates expired or unavailable. Try again later.':'';
    result.hidden=!text;
    if(result.textContent!==text)result.textContent=text;
    return key;
  }
  estimate.onclick=async()=>{
    if(!visible()||!setup.open||estimate.disabled)return;
    const key=showEstimate(latest());
    if(!key)return;
    const request=rateContext={key,loading:true};
    showEstimate(latest());
    try{
      request.rates=await api('compute/market',{action:'pool-rates'});
    }catch{
      request.rates=null;
    }finally{
      request.loading=false;
      if(rateContext===request)showEstimate(latest());
    }
  };
  const matching=review=>review&&review.threads===count()&&review.sample===latest()?.at;
  const approved=()=>matching(ticket)&&ticket.expires>Date.now()/1000&&checks.every(c=>c.checked);
  function warn(message=''){
    error.hidden=!message;error.textContent=message;
  }
  function discard(){
    revision++;clearTimeout(expiry);ticket=null;
    for(const input of checks)input.checked=false;
    address.value='';address.removeAttribute('aria-invalid');
    plan.textContent=destination.textContent=expires.textContent=validation.textContent='';
  }
  function controls(){
    const live=active(status),ready=permitted()&&!pending,s=latest();
    stop.hidden=!live;stop.disabled=!!pending||status?.state==='stopping';
    setup.hidden=live||blocked||status?.enabled!==true||!!pending&&pending!=='host-review';
    threads.disabled=!!ticket||!!pending;
    test.disabled=!ready||!!ticket;
    editor.hidden=!!ticket;confirm.hidden=!ticket;
    const gpu=count()==='gpu';
    choice.textContent=status?.gpu_enabled===true?'Choose either laptop CPU or GPU. ':'';
    limits.textContent=gpu?'WildRig NG requests 20% GPU compute for Quantus and stops at 75 °C. CPU mining stays off.':
      'Both CPU settings share a limit of one core’s CPU time at low priority. The GPU stays free.';
    gpuWarning.hidden=!gpu||status?.gpu_ready===true;
    gpuWarning.textContent=gpuWarning.hidden?'':clean(status?.gpu_detail)||'The GPU is unavailable. Check its load and temperature.';
    cooling.hidden=blocked||!/(cool|temperature|hot|warm|75\s*°)/i.test(detail.textContent+gpuWarning.textContent);
    const text=s?'Offline test · '+speed(s)+' · peak CPU '+number(s.peak_cpu_c,' °C')+
      ' · '+new Date(s.at*1000).toLocaleString():'Run a test for this setting first. It takes up to 115 seconds, earns nothing and expires after 24 hours.';
    if(sample.textContent!==text)sample.textContent=text;
    showEstimate(s);
    form.hidden=!permitted()||!s;
    address.disabled=!ready||!!ticket||!s;
    validation.hidden=!validation.textContent;
    review.disabled=address.disabled||!valid();
    review.textContent=pending==='host-review'?'Reviewing…':'Review 15-minute session';
    start.disabled=!ready||!approved();
  }
  function show(row){
    badge.textContent=labels[row.state];badge.dataset.state=row.state;
    const setupNote=!row.enabled&&!active(row)?'See COMPUTE.md → Spare laptop compute for optional setup.':'';
    const message=[clean(row.detail)||(setupNote?'Laptop testing is not installed.':''),setupNote].filter(Boolean).join(' ');
    detail.textContent=blocked&&!active(row)?'Use Allow Compute again to enable laptop tests.':message;
    detail.hidden=!detail.textContent;
    session.hidden=!['pool','test'].includes(row.kind)||![1,2,'gpu'].includes(row.threads);
    if(session.hidden)return;
    const mining=row.kind==='pool';
    caption.textContent=(mining?'Laptop · POL on Polygon PoS':'Offline test')+' · '+hardware(row.threads);
    receipt.hidden=!mining;
    values[3].parentElement.hidden=!mining;
    const left=Number.isFinite(row.seconds_left)?Math.max(0,Math.ceil(row.seconds_left)):null;
    values[0].textContent=left===null?'—':Math.floor(left/60)+'m '+String(left%60).padStart(2,'0')+'s';
    values[1].textContent=speed(row);
    gpuTemp.hidden=row.threads!=='gpu'||!Number.isFinite(row.gpu_temp_c);
    gpuTemp.textContent=gpuTemp.hidden?'':'GPU temperature · '+number(row.gpu_temp_c,' °C');
    values[2].textContent=number(row.peak_cpu_c,' °C');
    values[3].textContent=number(row.accepted)+' / '+number(row.rejected);
  }
  function render(data){
    const next=data?.spare;
    if(!known(next)){clear();return;}
    blocked=data.stopped!==false;
    if(pending&&pending!=='host-review'&&!blocked)return;
    root.hidden=false;status=next;quote=data.market;
    if(next.gpu_enabled===true){
      if(!gpuOption.parentNode)threads.add(gpuOption);
    }else if(gpuOption.parentNode){
      if(count()==='gpu'){
        discard();warn('GPU access changed. Choose hardware again before continuing.');
        threads.selectedIndex=-1;
      }
      gpuOption.remove();
    }
    if(!permitted()||ticket&&(!matching(ticket)||ticket.expires<=Date.now()/1000)||address.value&&!latest()){
      const changed=!!ticket;
      discard();
      if(active(status)||blocked||status.enabled!==true)setup.open=false;
      if(changed)warn('Laptop readiness or test results changed. Check the setting and review again.');
    }
    show(status);controls();
  }
  function clear(){
    const uncertain=active(status)||!!pending&&pending!=='host-review';
    discard();blocked=true;setup.open=false;warn();quote=null;
    root.hidden=!uncertain;
    status=uncertain?{state:'unconfirmed',detail:'Refresh to check laptop work. It may still be active.'}:null;
    if(status)show(status);
    controls();
  }
  function leave(){discard();setup.open=false;warn();rateContext=null;controls();}
  setup.ontoggle=()=>{if(!setup.open){discard();rateContext=null;controls();}};
  window.addEventListener('pagehide',leave);
  const hiding=new MutationObserver(()=>{if($('shell').hidden||$('compute-view').hidden)leave();});
  for(const el of [$('shell'),$('compute-view')])hiding.observe(el,{attributes:true,attributeFilter:['hidden']});
  document.addEventListener('visibilitychange',()=>{if(document.hidden)leave();});
  cancel.onclick=()=>{discard();warn();controls();};
  threads.onchange=()=>{discard();warn();controls();};
  address.oninput=()=>{
    warn();
    // Discard overlong values in full, never truncate a key into a valid destination.
    const invalid=!!address.value&&!valid();
    if(invalid&&!/^(?:0|0x[0-9a-fA-F]{0,40})$/.test(address.value))address.value='';
    validation.textContent=invalid?'Use a public Polygon PoS address with 0x and 40 hex characters.':'';
    address.setAttribute('aria-invalid',String(invalid));controls();
  };
  review.onclick=async()=>{
    if(!visible()||!setup.open||review.disabled||!permitted()||!valid()||!latest())return;
    const id=++revision,proposal={threads:count(),sample:latest().at};
    const request={action:'host-review',threads:proposal.threads,address:address.value};
    pending=request.action;warn();controls();
    try{
      const reply=await api('compute/pool',request);
      if(id!==revision)return;
      if(!visible()||!setup.open||!permitted()||!matching(proposal)||address.value!==request.address||
        !Number.isSafeInteger(reply?.expires)||reply.expires<=Date.now()/1000||
        typeof reply.ticket!=='string'||!/^[0-9a-f]{64}$/i.test(reply.ticket))throw new Error('Invalid review');
      ticket={...proposal,token:reply.ticket,expires:reply.expires};
      describeReview(ticket.threads==='gpu');
      plan.textContent='This laptop · '+hardware(ticket.threads)+' · 15 minutes · POL on Polygon PoS';
      destination.textContent=address.value;address.value='';
      expires.textContent='Review expires at '+new Date(ticket.expires*1000).toLocaleTimeString()+'.';
      expiry=setTimeout(()=>{
        discard();warn('Review expired. Check the address and review again.');controls();
      },Math.min(2147483647,ticket.expires*1000-Date.now()));
    }catch{
      if(id===revision){discard();warn('Review failed. Check the address, test and laptop readiness.');}
    }finally{
      pending='';controls();
    }
  };
  async function send(body){
    const mining=body.action==='host-start';
    pending=body.action;discard();warn();setup.open=false;controls();setup.hidden=true;
    badge.textContent=pending==='host-stop'?'Stopping':'Starting';
    try{
      const reply=await api(mining?'compute/pool':'compute',body);
      const data=mining?{spare:reply,stopped:blocked}:reply;
      if(!known(data?.spare))throw new Error('Missing status');
      pending='';render(data);
    }catch{
      clear();warn('No confirmation received. Refresh or use Stop laptop work. The request will not be retried.');
    }finally{
      pending='';controls();window.computeView?.refresh?.();
    }
  }
  test.onclick=()=>{
    if(visible()&&setup.open&&!test.disabled&&permitted())void send({action:'host-test',threads:count()});
  };
  start.onclick=()=>{
    if(visible()&&setup.open&&!start.disabled&&permitted()&&approved())
      void send({action:'host-start',ticket:ticket.token,confirmed:true});
  };
  stop.onclick=()=>{
    if(visible()&&!pending&&active(status)&&!stop.disabled)void send({action:'host-stop'});
  };
  return {render,clear,active};
})();
