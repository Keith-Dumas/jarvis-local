'use strict';
// The calculator works from measured RandomX samples. Only Refresh rates invokes an API.
window.computeEarnings=(()=>{
  const host=$('compute-earnings');
  if(!host)return {render(){},clear(){}};
  const jump=$('earnings-jump');
  if(jump)jump.onclick=()=>{
    host.scrollIntoView({block:'start'});
    title.tabIndex=-1;
    title.focus({preventScroll:true});
  };
  const example={price:520,network:6.4};
  const workers=new Map();
  const card=node('section',undefined,'compute-card');
  const heading=node('div',undefined,'compute-row');
  const title=node('h3','Monero earnings estimate');
  title.id='earnings-title';
  card.setAttribute('aria-labelledby',title.id);
  heading.append(title,node('span','Offline tests earned CA$0.00','compute-state'));
  const empty=node('p','Run the RandomX benchmark on a worker PC to estimate earnings from its measured speed.','muted');
  const options=node('div',undefined,'compute-readings');
  const help=node('p',undefined,'muted');
  const metrics=node('dl');
  const calculation=node('p',undefined,'muted');
  calculation.id='earnings-note';
  calculation.setAttribute('role','status');
  const market=node('div',undefined,'compute-row');
  const quote=node('small',undefined,'muted');
  const refresh=node('button','Refresh rates','quiet');
  refresh.type='button';
  refresh.title='Get CAD prices for XMR, SOL and POL from CoinGecko and Monero network speed from P2Pool.';
  const feedback=node('p',undefined,'muted');
  feedback.setAttribute('role','status');
  feedback.hidden=true;
  market.append(quote,refresh);
  const details=node('details',undefined,'compute-component');
  const inputs=node('div',undefined,'compute-inputs');
  const breakdown=node('p',undefined,'muted');
  const disclaimer=node('p','Assumes 18 XMR per hour across the network. Prices, network speed and pool results vary. This benchmark estimate excludes currency conversion. It does not track your POL or SOL balance. Refresh requests only public rates from CoinGecko and P2Pool.','muted');
  details.append(node('summary','Edit rates, hours and costs'),inputs,breakdown,disclaimer);
  const panel=node('div',undefined,'compute-readings');
  const compare=node('details',undefined,'compute-component');
  const measure=node('div',undefined,'compute-inputs');
  const actual=node('output',undefined,'muted');
  actual.id='earnings-observed';
  function observed(id,label,min,max){
    const wrap=node('label',label),input=node('input');
    input.type='number';input.id='earnings-'+id;input.step='any';
    input.min=String(min);input.max=String(max);input.placeholder='Enter amount';
    input.inputMode='decimal';input.autocomplete='off';input.oninput=calculate;
    wrap.append(input);
    measure.append(wrap);
    return input;
  }
  const credit=observed('credit','Total pool credit (XMR)',0,1e6);
  const elapsed=observed('elapsed','Elapsed hours including downtime',0.0001,1e6);
  elapsed.placeholder='Enter hours';
  compare.append(node('summary','Compare a pool statement'),node('p',
    'Optional. Use a single period and the XMR credited after pool fees. This stays in this tab. No wallet details are needed.','muted'),measure,actual);
  panel.append(help,options,metrics,calculation,market,feedback,details,compare);
  card.append(heading,empty,panel);
  host.replaceChildren(card);
  host.hidden=true;

  const number=(n,digits=1)=>n.toLocaleString('en-CA',{maximumFractionDigits:digits});
  const cad=(n,digits=5)=>{
    const absolute=Math.abs(n);
    const small=absolute>0&&absolute<10**(-digits);
    return (n<0?'−':'')+(small?'<':'')+'CA$'+(small?10**(-digits):absolute).toFixed(digits);
  };
  const cents=n=>n===0?'0¢':(n<0?'−':'')+(Math.abs(n)<0.00001?'<0.001':Math.abs(n*100).toFixed(3))+'¢';
  function set(el,text){
    if(el.textContent!==text)el.textContent=text;
  }
  function metric(id,label){
    const cell=node('div',undefined,'compute-metric');
    const value=node('dd','—'),caption=node('small',undefined,'muted');
    value.id='earnings-'+id;
    cell.append(node('dt',label),value,caption);
    metrics.append(cell);
    return {value,caption};
  }
  const gross=metric('gross','Gross / active hour');
  const net=metric('net','Net / active hour');
  const month=metric('month','Net / 30 days');

  let saved=null, edits=0;
  const manual=new Set();
  function field(id,label,initial,min,max){
    const wrap=node('label',label),input=node('input');
    input.id='earnings-'+id;
    input.type='number';
    input.inputMode='decimal';
    input.step='any';
    input.min=String(min);
    input.max=String(max);
    input.required=initial!==null;
    if(initial===null)input.placeholder='Unknown';
    else input.value=String(initial);
    input.oninput=()=>{
      if(id==='price'||id==='network'){
        manual.add(id);
        edits++;
      }
      feedback.hidden=true;
      calculate();
    };
    wrap.append(input);
    inputs.append(wrap);
    return input;
  }
  const price=field('price','CA$ per XMR',example.price,0.000001,1e7);
  const network=field('network','Network speed (GH/s)',example.network,0.001,1e5);
  const hours=field('hours','Active hours per day',24,0,24);
  const fee=field('fee','Pool fee (%)',0,0,100);
  const rejected=field('rejected','Rejected work (%)',0,0,100);
  const tariff=field('tariff','Electricity (CA$/kWh)',0,0,1000);
  const watts=field('watts','Combined wall power (W)',null,0.01,1e7);
  const payout=field('payout','Payout threshold (XMR)',0.01,1e-8,1e5);
  const controls=[price,network,hours,fee,rejected,tariff,watts,payout];

  function acceptQuote(value,replace=false,requested=false){
    if(!Number.isSafeInteger(value?.at)||value.at<=0||value.at>Date.now()/1000+60||
       !Number.isFinite(value.price)||value.price<Number(price.min)||value.price>Number(price.max)||
       !Number.isFinite(value.network)||value.network<Number(network.min)||value.network>Number(network.max)||
       (!requested&&saved&&value.at<saved.at))return false;
    saved=value;
    if(replace)manual.clear();
    for(const [key,input] of [['price',price],['network',network]]){
      if(!manual.has(key)&&input.valueAsNumber!==value[key])input.value=String(value[key]);
    }
    return true;
  }
  function marketLabel(){
    const stale=saved&&Date.now()/1000-saved.at>=3600;
    const origin=!saved?'Example rates':(stale?'Stale rates':'Saved rates')+' · '+new Date(saved.at*1000).toLocaleString();
    const label=manual.size===2?'Manual rates':(manual.size?'Edited · ':'')+origin;
    quote.dataset.stale=String(Boolean(stale&&manual.size<2));
    const summary=price.validity.valid&&network.validity.valid ?
      ' · CA$'+number(price.valueAsNumber,6)+'/XMR · '+number(network.valueAsNumber,6)+' GH/s':'';
    set(quote,label+summary);
  }
  refresh.onclick=async()=>{
    if(refresh.disabled)return;
    const before=edits;
    refresh.disabled=true;
    set(refresh,'Refreshing…');
    feedback.hidden=true;
    try{
      const result=await api('compute/market',{action:'refresh'});
      if(!acceptQuote(result,before===edits,true))throw new Error();
      window.computePool?.quote?.(result);
      set(feedback,manual.size?'Rates refreshed. Kept the values you just edited.':'Rates refreshed from CoinGecko and P2Pool.');
      calculate();
    }catch{
      set(feedback,'Rates unavailable. Your current inputs are unchanged. You can enter rates manually below.');
    }finally{
      feedback.hidden=false;
      refresh.disabled=false;
      set(refresh,'Refresh rates');
    }
  };

  function createWorker(id){
    const row=node('div',undefined,'earning-worker'),label=node('label');
    const included=node('input'),name=node('span'),choice=node('select'),value=node('strong');
    included.type='checkbox';
    included.onchange=calculate;
    choice.onchange=calculate;
    label.append(included,name);
    row.append(label,choice,value);
    row.dataset.worker=id;
    options.append(row);
    return {row,included,name,choice,value};
  }
  let initialized=false;
  function syncWorkers(rates,devices){
    // Keep one fresh reading per PC and thread count. A missing selection never
    // silently redirects the same checkbox to a different test.
    const groups=new Map();
    for(const sample of rates){
      if(sample?.algorithm!=='RandomX (rx/0)'||typeof sample.device!=='string'||!sample.device||
         !Number.isSafeInteger(sample.threads)||sample.threads<1||
         !Number.isSafeInteger(sample.at)||sample.at<=0||
         !Number.isFinite(sample.hashes_per_second)||sample.hashes_per_second<=0||sample.hashes_per_second>1e10)continue;
      if(!groups.has(sample.device))groups.set(sample.device,new Map());
      const group=groups.get(sample.device);
      if((group.get(sample.threads)?.at||0)<sample.at)group.set(sample.threads,sample);
    }
    for(const [id,entry] of workers){
      if(!groups.has(id)){
        entry.row.remove();
        workers.delete(id);
      }
    }
    for(const [id,group] of groups){
      const entry=workers.get(id)||createWorker(id);
      const {included,name,choice}=entry;
      const device=devices.find(d=>d?.id===id);
      const label=device?.label||id;
      const readings=Array.from(group.values()).sort((a,b)=>b.hashes_per_second-a.hashes_per_second||a.threads-b.threads);
      const best=readings[0].threads;
      const prior=Number(choice.value);
      if(!entry.group)included.checked=!initialized&&groups.size===1;
      else if(!group.has(prior))included.checked=false;
      entry.group=group;
      entry.best=best;
      set(name,device?.dedicated===true?label+' · Mining only':label);
      included.setAttribute('aria-label','Include '+label);
      choice.setAttribute('aria-label','Measured speed for '+label);
      const signature=JSON.stringify(readings.map(s=>[s.threads,s.hashes_per_second,s.at]));
      if(entry.signature!==signature){
        choice.replaceChildren(...readings.map(sample=>{
          const date=new Date(sample.at*1000).toLocaleDateString();
          const speed=number(sample.hashes_per_second,2)+' H/s';
          const marker=sample.threads===best&&readings.length>1?' · Fastest':'';
          return new Option(sample.threads+' threads · '+speed+marker+' · '+date,String(sample.threads));
        }));
        choice.value=String(group.has(prior)?prior:best);
        entry.signature=signature;
      }
      workers.set(id,entry);
    }
    if(workers.size)initialized=true;
    panel.hidden=!workers.size;
    empty.hidden=!!workers.size;
  }

  function amount(cell,value,caption,digits=5){
    set(cell.value,value===null?'—':cad(value,digits));
    cell.value.dataset.sign=value===null||value===0?'':value<0?'negative':'positive';
    set(cell.caption,caption);
  }
  function calculate(){
    marketLabel();
    watts.required=tariff.valueAsNumber>0;
    for(const input of controls)input.setAttribute('aria-invalid',String(!input.validity.valid));
    const ratesOK=price.validity.valid&&network.validity.valid;
    const xmrPerHash=ratesOK?18/(network.valueAsNumber*1e9):0;
    let speed=0,count=0,fastest=true;
    for(const {included,group,choice,value,best} of workers.values()){
      const sample=group.get(Number(choice.value));
      const rate=sample?.hashes_per_second||0;
      set(value,ratesOK?cad(rate*xmrPerHash*price.valueAsNumber)+'/h':'—');
      if(included.checked&&sample){
        speed+=rate;
        count++;
        fastest=fastest&&best===sample.threads;
      }
    }
    set(help,workers.size===1&&count&&fastest?
      'Fastest measured test selected. Choose a thread count to compare gross rates.':
      'Check each PC to include it. Choose one measured speed per PC. Row estimates are gross per hour.');
    const hourly=speed*xmrPerHash;
    const before=count&&ratesOK?hourly*price.valueAsNumber:null;
    const feesOK=fee.validity.valid&&rejected.validity.valid;
    const after=before!==null&&feesOK?hourly*(1-fee.valueAsNumber/100)*(1-rejected.valueAsNumber/100):null;
    const powerOK=tariff.validity.valid&&watts.validity.valid;
    const cost=powerOK?(tariff.valueAsNumber===0?0:tariff.valueAsNumber*watts.valueAsNumber/1000):null;
    const income=after===null||cost===null?null:after*price.valueAsNumber-cost;
    const duration=hours.validity.valid?30*hours.valueAsNumber:null;
    if(jump){
      jump.hidden=false;
      set(jump,before===null?'Hourly estimate':'Est. '+cents(before)+' / h');
      jump.title='View the hourly Monero estimate from saved CPU tests';
    }
    const observedOK=credit.validity.valid&&elapsed.validity.valid&&price.validity.valid&&
      Number.isFinite(credit.valueAsNumber)&&Number.isFinite(elapsed.valueAsNumber);
    if(observedOK){
      const perHour=credit.valueAsNumber/elapsed.valueAsNumber;
      set(actual,'Reported credit per elapsed hour · '+perHour.toFixed(10)+' XMR · '+
        cad(perHour*price.valueAsNumber)+' at the selected price, before electricity and withdrawal costs.');
    }else set(actual,'Enter the credited amount, hours and a valid XMR price to see your hourly rate.');
    amount(gross,before,before===null?'':cents(before)+' · '+number(speed,2)+' H/s');
    amount(net,income,income===null?'':cents(income)+' after costs');
    amount(month,income===null||duration===null?null:income*duration,duration===null?'':number(hours.valueAsNumber,2)+' h/day',2);
    const problem=controls.some(el=>!el.validity.valid);
    let message;
    if(!count)message='Select at least one PC to calculate a total.';
    else if(watts.required&&!watts.validity.valid)message='Enter combined wall power in watts under costs to estimate net earnings.';
    else if(problem)message='Check the highlighted values under rates, hours and costs.';
    else message=count+(count===1?' PC':' PCs')+' · '+number(fee.valueAsNumber,3)+'% pool fee · '+
      number(rejected.valueAsNumber,3)+'% rejected · '+(cost===0?'Free electricity assumed':cad(cost)+'/h electricity');
    set(calculation,message);
    calculation.dataset.stale=String(!!count&&problem);
    let detail='Use the combined power at the wall for the selected PCs. GPU power alone misses other components.';
    if(after!==null&&duration!==null&&payout.validity.valid){
      const days=after*duration>0?Math.ceil(payout.valueAsNumber/(after*hours.valueAsNumber)):null;
      detail='After fees and rejected work, about '+(after*duration).toFixed(8)+' XMR in 30 days. '+
        (days?'Reaching '+payout.value+' XMR would take about '+number(days,0)+' days. ':'No payout at these inputs. ')+detail;
    }
    set(breakdown,detail);
  }

  return {
    render(data){
      if(!Array.isArray(data?.rates)){host.hidden=true;if(jump)jump.hidden=true;return;}
      const legacy=$('compute-estimate');
      if(legacy)legacy.hidden=true;
      syncWorkers(data.rates,Array.isArray(data.devices)?data.devices:[]);
      acceptQuote(data.market);
      calculate();
      host.hidden=false;
    },
    clear(){host.hidden=true;if(jump)jump.hidden=true;}
  };
})();
