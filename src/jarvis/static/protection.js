'use strict';

// Counts and local health only. No remote requests, identity lookups or model tools.
window.jarvisProtection=(()=>{
  const get=k=>$('guard-'+k);
  const when=t=>new Date(t*1000).toLocaleString();
  const tags={
    jarvis_denied:['JARVIS blocked repeated requests','At least five requests failed local access checks within 15 minutes. Check recent app connections and expired keys. No access was granted by those requests.'],
    ssh_burst:['Repeated SSH failures','Five or more failures in 15 minutes. Compare the times with any retries or scheduled work.'],
    ssh_follow:['SSH failure followed by a sign-in','One address had both outcomes. Check whether the sign-in was yours.'],
    ssh_join:['Accepted SSH sign-in','Check the sign-in time against expected activity.'],
    ssh_blind:['SSH readings stopped','Check journal access. Missing readings can hide activity.'],
    link_change:['Connection changed','Check whether you switched networks or reconnected.'],
    weak_wifi:['Check Wi-Fi protection','Your profile may use an open network or WEP. Verify the router settings.'],
    link_errors:['Interface errors','Check the cable or signal. Errors alone do not establish an intrusion.'],
    link_drops:['Dropped packets','At least 25 drops in one interval. Check congestion and the connection.'],
    ufw_off:['UFW inactive','Verify which firewall manages this computer.'],
    apparmor_off:['AppArmor disabled','Check your distribution’s security settings.'],
    restart:['Restart requested','Save your work and schedule a restart.'],
    old_cache:['Update check overdue','The last recorded package list refresh is over a week old. Check Software Updater.'],
    disk:['Low disk space','The system disk is at least 90% full. Check available storage.'],
    units:['Failed system units','Review failed services in your system logs.'],
    new_devices:['New router entries','Open Devices to compare your saved list. A private address can change.'],
    peer_attention:['Paired PC needs attention','Open Devices and check the PC again for fresh readings.'],
    sample_error:['Reading unavailable','Try the check again.']
  };
  const steps={
    wifi:'Use WPA3 or WPA2 with a unique Wi-Fi password',
    admin:'Change the default router administrator password',
    firmware:'Check router firmware updates',
    remote:'Disable remote administration and WPS when unused',
    guest:'Separate visitors and smart devices from trusted PCs'
  };
  const wifi={sae:'WPA3 Personal (SAE)',owe:'Enhanced Open',wep:'WEP','open-or-wep':'Open or WEP','wpa-personal':'WPA Personal','wpa-enterprise':'WPA Enterprise'};
  const links={wifi:'Wi-Fi',ethernet:'Ethernet',vpn:'VPN',other:'Other'};
  const unknown='Unavailable';
  let area=false, summary=null, report=null, busy=false, pending=null, sequence=0, painted=0;
  const sensorLabels={host:'system health',network:'network',ssh:'SSH journal'};
  const priority=['ssh_follow','ssh_join','ssh_burst','jarvis_denied','weak_wifi','ssh_blind','sample_error'];
  const live=()=>['device','network','alerts'].includes(area);
  function coverage(s){
    const missing=(s.unavailable||[]).map(k=>sensorLabels[k]||k);
    if(s.fault||!s.time)return 'Fresh protection readings unavailable. Try refreshing.';
    return 'Checked '+when(s.time)+(missing.length?' · Unavailable — '+missing.join(', '):' · All three sources responded. Individual readings may be missing.');
  }
  function brief(s){
    const codes=s.fault?['sample_error']:s.active;
    const code=priority.find(k=>codes.includes(k))||codes[0];
    const count=codes.length+(s.unknown&&!s.storage_error?1:0);
    const headline=code?tags[code]?.[0]||'Check current alerts':
      count?'Unrecognized router entries':s.unavailable?.length?'Some checks are unavailable':'No flags in the latest available readings';
    get('brief').hidden=false;
    get('brief').dataset.attention=String(!!count||!!s.unavailable?.length);
    get('headline').textContent=headline+(count>1?' · '+(count-1)+' more':'');
    get('detail').textContent=get('coverage').textContent=coverage(s);
  }
  function grid(rows){
    const list=node('div',undefined,'guard-grid');
    for(const [name,val,attention] of rows){
      const cell=node('div');
      cell.append(node('span',name),node('strong',val??unknown,attention?'guard-risk':val==null?'guard-na':''));
      list.append(cell);
    }
    return list;
  }
  const yes=(b,on,off)=>b==null?null:b?on:off;
  function posture(h){
    const age=h.apt_lists_age_days;
    return grid([
      ['UFW',yes(h.ufw_active,'Active','Inactive'),h.ufw_active===false],
      ['AppArmor',yes(h.apparmor_enabled,'Enabled','Disabled'),h.apparmor_enabled===false],
      ['Restart requested',yes(h.reboot_required,'Yes','No'),h.reboot_required],
      ['Update index',age==null?null:age===0?'Today':age+' day'+(age===1?'':'s')+' ago',age>7],
      ['Failed system units',h.failed_units,h.failed_units>0],
      ['System disk used',h.root_used_pct==null?null:h.root_used_pct+'%',h.root_used_pct>=90]
    ]);
  }
  function rate(n){
    if(n==null)return null;
    if(n<1024)return n+' B/s';
    if(n<1048576)return (n/1024).toFixed(1)+' KiB/s';
    return (n/1048576).toFixed(1)+' MiB/s';
  }
  const inputs=[];
  for(const [key,text] of Object.entries(steps)){
    const label=node('label'),input=node('input'),date=node('small');
    input.type='checkbox';input.value=key;input.disabled=true;
    input.onchange=()=>change('checklist',{item:key,checked:input.checked});
    inputs.push({key,input,date});
    label.append(input,node('span',text),date);
    get('steps').append(label);
  }
  function controls(){
    const off=busy||!summary||summary.storage_error;
    get('watch').disabled=off;
    const filtered=!['all','unread'].includes(get('category').value);
    get('seen').disabled=off||!report?.unread||filtered;
    get('seen').title=filtered?'Choose All categories or Unread only before marking alerts read.':'Mark the displayed unread alerts as read';
    get('export').disabled=!report?.time||!!report?.fault;
    get('pin').disabled=get('export').disabled;
    for(const key of ['pc','network','alerts'])get(key+'-ask').disabled=!report?.time||!!report?.fault;
    for(const {input} of inputs)input.disabled=off||!report;
  }
  function update(s,n){
    if(n<painted)return;
    painted=n;summary=s;
    const warning=s.storage_error?'Protection settings unavailable. Check the permissions on your security folder.':
      s.fault?'Sampling failed. Fresh protection readings are unavailable.':'';
    get('error').textContent=warning;
    get('watch').textContent=s.watch?'Stop monitoring':'Start monitoring';
    get('history-mode').textContent=(s.watch?'Monitoring this PC every minute while JARVIS runs.':'Background monitoring is off.')+' Up to 64 dated alerts stay on this PC. Paired PCs and router lists are checked manually.';
    get('watch').title='Check this PC every minute while JARVIS runs. Only alert times and categories are recorded by the monitor.';
    get('status').textContent=(s.watch?'Monitoring on':'On demand')+(s.last?' · '+new Date(s.last*1000).toLocaleTimeString():'')+(s.unread?' · '+s.unread+' unread':' · View alerts');
    $('sec-alerts').textContent=s.unread?'Alerts ('+s.unread+')':'Alerts';
    markNavigation(s.unread,warning);
    controls();
  }
  function markNavigation(unread,warning){
    for(const el of document.querySelectorAll('#workspace-nav [data-view="security"],#security-emergency')){
      el.classList.toggle('guard-unread',!!unread||!!warning);
      el.title=warning||(unread?unread+' unread security alerts':el.id==='security-emergency'?'Start an emergency security check on this computer':'Security');
    }
  }
  function network(s){
    const l=s.link;
    get('link').replaceChildren(grid([
      ['Main route',yes(l.default_route,links[l.link_type]||'Present','None')],
      ['Wi-Fi profile',l.link_type==='wifi'?wifi[l.wifi_security]:l.link_type?'Not in use':null,s.active.includes('weak_wifi')],
      ['Received',rate(l.rx_bps)],['Sent',rate(l.tx_bps)],
      ['Errors',l.errors,l.errors>0],['Drops',l.drops,l.drops>=25]
    ]));
    get('interval').textContent=l.interval_s?'Changes over '+Math.round(l.interval_s)+' seconds.':'Rates need two recent samples on the same connection.';
    for(const {key,input,date} of inputs){
      input.checked=!!s.checklist[key];
      date.textContent=input.checked?when(s.checklist[key]):'';
    }
  }
  const scopes={loopback:'Loopback',link:'Link-local address',private:'Private address',global:'Public address',other:'Special address'};
  const methods={password:'Password',publickey:'Public key','keyboard-interactive':'Interactive',hostbased:'Host-based','gssapi-with-mic':'GSSAPI',other:'Other method'};
  const source=tag=>tag?'Source '+tag:'Ungrouped';
  function alerts(s){
    const list=get('attention'),ssh=s.ssh;
    const codes=s.unknown?[...s.active,'new_devices']:s.active;
    list.replaceChildren();
    for(const code of codes){
      const row=node('article');
      row.append(node('strong',code==='new_devices'?s.unknown+' unrecognized router entries':tags[code]?.[0]||'Check alert'),node('p',tags[code]?.[1]||'Refresh JARVIS for details.'));
      list.append(row);
    }
    if(!codes.length)list.append(node('p',s.fault?'Fresh checks unavailable.':'No current flags in the available readings. These checks cannot rule out an intrusion.'));
    get('counts').textContent=ssh?ssh.failed+' failed · '+ssh.accepted+' accepted':'Journal unavailable or incomplete';
    const groups=get('origins');
    groups.replaceChildren();
    for(const g of ssh?.groups||[]){
      const row=node('article');
      row.append(node('strong',source(g.source)+(scopes[g.scope]?' · '+scopes[g.scope]:'')),node('span',g.failed+' failed · '+g.accepted+' accepted'),
        node('p',(g.followed?'Failure before sign-in · ':'')+when(g.first)+(g.last!==g.first?' – '+when(g.last):'')));
      groups.append(row);
    }
    if(ssh&&!ssh.rows.length)groups.append(node('p','No matching events in readable logs.'));
    get('log').hidden=!ssh?.rows.length;
    if(get('log').open)timeline();
    historyList();
  }
  function historyList(){
    const history=get('history'),filter=get('category').value;
    if(!report||report.storage_error){
      history.replaceChildren(node('li','Alert history unavailable.'));
      get('total').textContent='';
      return;
    }
    const rows=report.events.filter(e=>{
      if(filter==='all')return true;
      if(filter==='unread')return e.id>report.seen;
      const group=/^(ssh_|jarvis_)/.test(e.code)?'access':
        /^(link_|weak_wifi|new_devices|peer_attention)/.test(e.code)?'connection':'system';
      return filter===group;
    });
    history.replaceChildren(...rows.map(e=>{
      const item=node('li');
      item.append(node('strong',(e.id>report.seen?'New · ':'')+(tags[e.code]?.[0]||'Check alert')),node('time',when(e.time)));
      return item;
    }));
    get('total').textContent=rows.length+' of '+report.events.length+' saved';
    if(!rows.length)history.append(node('li',report.events.length?'No alerts match this filter.':'No saved alerts yet.'));
  }
  get('category').onchange=()=>{historyList();controls();};
  function timeline(){
    get('timeline').replaceChildren(...(report?.ssh?.rows||[]).slice().reverse().map(e=>{
      const item=node('li');
      item.append(node('strong',source(e.source)+' · '+e.outcome+(methods[e.method]?' · '+methods[e.method]:'')),node('time',when(e.time)));
      return item;
    }));
  }
  get('log').ontoggle=()=>{if(get('log').open)timeline();else get('timeline').replaceChildren();};
  function paint(s,n){
    if(n<painted)return;
    // A failed collection can include a prior sample. Never label it current or export it.
    report=s.fault||!s.time?{...s,fault:true,host:{},link:{},ssh:null,active:['sample_error']}:s;
    update(s,n);
    $('sec-posture').replaceChildren(posture(report.host));
    network(report);alerts(report);brief(report);compare();
  }
  function clearReadings(){
    report=null;
    for(const key of ['link','attention','origins','timeline'])get(key).replaceChildren();
    $('sec-posture').replaceChildren();
    get('log').hidden=true;
    get('brief').hidden=true;
    get('headline').textContent=get('detail').textContent=get('interval').textContent='';
    get('counts').textContent=get('coverage').textContent='Readings unavailable';
    for(const {input,date} of inputs){input.checked=false;date.textContent='';}
    historyList();compare();
  }
  function unavailable(){
    summary=null;
    clearReadings();
    get('watch').textContent='Monitoring unavailable';
    get('status').textContent=get('history-mode').textContent='Monitoring status unavailable';
    get('error').textContent='Could not refresh protection. Check the local service and try again.';
    $('sec-alerts').textContent='Alerts';
    markNavigation(0,get('error').textContent);
    controls();
  }
  function metadata(s,n){
    if(n!==sequence)return;
    // A lightweight status response can supersede a full sample, even off the Alerts tab.
    if(report&&(s.fault||s.storage_error||s.last!==report.time||s.seq!==report.seq))clearReadings();
    update(s,n);
  }
  function visible(){return area&&!document.hidden&&!$('shell').hidden;}
  async function badge(){
    if(!state.token||document.hidden||$('shell').hidden||pending||busy)return;
    const n=++sequence;
    try{metadata(await api('defense/alerts'),n);}
    catch(_){if(n===sequence)unavailable();}
  }
  function refresh(){
    if(!visible()||busy||pending)return pending;
    const n=++sequence;
    pending=api('defense/protection').then(s=>{
      if(n===sequence)paint(s,n);
    }).catch(()=>{
      if(n!==sequence)return;
      unavailable();
    }).finally(()=>{pending=null;});
    return pending;
  }
  async function change(key,data){
    if(busy)return;
    busy=true;controls();
    const n=++sequence;
    let failed=false;
    // The write returns the committed state. Navigation can prevent any follow-up sample.
    try{metadata(await api('defense/'+key,data),n);}catch(_){failed=true;unavailable();}
    await pending;
    busy=false;controls();
    if(live())await refresh();
    else if(failed&&visible())await badge();
    if(failed)get('error').textContent='Change could not be saved. Check protection storage and try again.';
  }
  get('watch').onclick=()=>change('watch',{enabled:!summary.watch});
  get('seen').onclick=()=>change('seen',{through:report.seq});
  get('status').onclick=()=>$('sec-alerts').click();
  get('details').onclick=()=>$('sec-alerts').click();
  get('show-devices').onclick=()=>$('sec-devices').click();
  get('contain').onclick=()=>{
    $('sec-device').click();
    $('sec-remote').closest('section').scrollIntoView({block:'center'});
    $('sec-remote').focus({preventScroll:true});
  };
  // Keep only bounded counters and known state labels. Never retain the file,
  // journal entries, source tags or arbitrary strings from an earlier export.
  const fields=[
    ['SSH failures','ssh','failed',1000],['Accepted SSH','ssh','accepted',1000],
    ['UFW','host','ufw_active',['Inactive','Active']],
    ['AppArmor','host','apparmor_enabled',['Disabled','Enabled']],
    ['Restart requested','host','reboot_required',['No','Yes']],
    ['Failed units','host','failed_units',1000000],
    ['System disk','host','root_used_pct',100,'%'],
    ['Update index age','host','apt_lists_age_days',1000000,' days'],
    ['Main route','link','default_route',['Absent','Present']],
    ['Connection','link','link_type',links],['Wi-Fi profile','link','wifi_security',wifi]
  ];
  let baseline=null,version=0;
  const object=x=>x!==null&&typeof x==='object'&&!Array.isArray(x);
  function digest(s){
    if(!object(s)||!Number.isSafeInteger(s.time)||s.time<1||s.time>253402300799||
       !object(s.host)||!object(s.link)||!(s.ssh===null||object(s.ssh)))throw Error();
    const values=fields.map(([,section,key,rule,suffix])=>{
      const v=s[section]?.[key];
      if(v==null)return null;
      if(Array.isArray(rule)&&typeof v==='boolean')return rule[Number(v)];
      if(typeof rule==='number'&&Number.isSafeInteger(v)&&v>=0&&v<=rule)return String(v)+(suffix||'');
      if(object(rule)&&typeof v==='string'&&Object.hasOwn(rule,v))return rule[v];
      throw Error();
    });
    if(!values.some(x=>x!==null))throw Error();
    return {time:s.time,values};
  }
  function compare(){
    const box=get('difference');
    box.replaceChildren();
    get('clear').hidden=!baseline;
    if(!baseline)return;
    const note=get('comparing');
    note.textContent='Baseline · '+when(baseline.time);
    if(!report?.time||report.fault){note.textContent+=' · Waiting for fresh readings.';return;}
    if(report.time<baseline.time){note.textContent+=' · This file is newer than the current sample. Check the time and refresh.';return;}
    let now;
    try{now=digest(report);}catch(_){note.textContent+=' · Cannot compare this sample.';return;}
    if(now.time===baseline.time){note.textContent+=' · Waiting for the next sample.';return;}
    let count=0,unchanged=0,missing=0;
    const items=node('dl');
    for(const [i,old] of baseline.values.entries()){
      const next=now.values[i];
      if(old==null&&next==null){missing++;continue;}
      if(old===next){unchanged++;continue;}
      count++;
      items.append(node('dt',fields[i][0]),node('dd',(old??unknown)+' → '+(next??unknown)));
    }
    note.textContent+=' · Latest · '+when(now.time);
    box.append(node('strong',fields.length+' selected indicators · '+count+' changed · '+unchanged+' unchanged · '+missing+' unavailable in both'));
    if(count)box.append(items);
    box.append(node('p','SSH totals cover rolling 15-minute windows. They may overlap. A change in counts cannot identify new events or confirm an intrusion.'));
  }
  get('pin').onclick=()=>{
    if(!report?.time||report.fault)return;
    version++;
    try{baseline=digest(report);compare();}
    catch(_){baseline=null;compare();get('comparing').textContent='This sample cannot be used as a baseline.';}
  };
  get('open').onclick=()=>get('saved').click();
  get('saved').onchange=async()=>{
    const file=get('saved').files[0];get('saved').value='';
    if(!file)return;
    const n=++version;
    try{
      if(!file.size||file.size>1024*1024||!/[.]json$/i.test(file.name))throw Error();
      const data=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer()));
      if(n!==version)return;
      if(data?.format!=='jarvis-incident-1')throw Error();
      baseline=digest(data);compare();
    }catch(_){
      if(n!==version)return;
      baseline=null;compare();
      get('comparing').textContent='Choose a valid JARVIS evidence JSON file up to 1 MiB.';
    }
  };
  get('clear').onclick=()=>{version++;baseline=null;compare();get('comparing').textContent='Baseline cleared.';};
  get('export').onclick=()=>{
    if(!report?.time||report.fault)return;
    const {time,host,link,ssh,active,events,unavailable,storage_error}=report;
    const data={format:'jarvis-incident-1',time,host,link,ssh,active,events,unavailable,storage_error,
      note:'UTC epoch seconds. Readable SSH events over the last 15 minutes. Source aliases rotate on service restart and do not identify a person. Null means unavailable.'};
    const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
    const a=node('a');a.href=url;a.download='jarvis-incident-'+time+'.json';a.click();
    setTimeout(()=>URL.revokeObjectURL(url),30000);
  };
  for(const key of ['pc','network','alerts'])get(key+'-ask').onclick=()=>window.jarvisDefense.advice(key);
  function activate(view){
    const changed=area!==view;
    area=view;
    if(!visible())return;
    if(live())void refresh();
    else if(changed)void badge();
  }
  function initial(s){if(s&&!sequence)update(s,++sequence);}
  controls();
  pollVisible(15000,()=>{if(live())return refresh();},()=>{});
  pollVisible(60000,()=>{if(!live()&&(area||summary?.watch||summary?.unread||!summary))return badge();},()=>{});
  return {activate,refresh,posture,badge,initial};
})();
