'use strict';

// All scenarios are fixed by the local service. Never send typed text or live data.
window.jarvisDrills=(()=>{
  const get=id=>$('drill-'+id);
  const mode=get('mode'), chooser=get('case'), run=get('run'), stop=get('stop');
  const scenarios=new Map(),history=[];
  const modes={solo:'Laptop',delegate:'Paired PC',lead:'Laptop leads',parallel:'Parallel',manual:'You'};
  const stamp=t=>Number.isFinite(t)?t.toFixed(1)+' s':'';
  let visible=false, loading=false, task=null, reviewing=false, generation=0;
  let selected=[],manual=[],interrupted=null,attempt=0;
  const current=()=>scenarios.get(chooser.value);
  const remote=()=>['lead','delegate','parallel'].includes(mode.value);
  const picked=()=>selected.filter(x=>x.input.checked&&!x.unavailable);
  function status(text,warning=false){
    get('status').textContent=text;
    get('status').classList.toggle('sec-warning',warning);
  }
  function controls(){
    const busy=!!task||loading, practice=mode.value==='manual', unusable=busy||!current();
    const one=mode.value==='delegate', peers=picked();
    const needed=remote()&&(!peers.length||peers.length>(one?1:4));
    chooser.disabled=mode.disabled=unusable;
    get('refresh').disabled=busy;
    get('choices').hidden=!remote();
    for(const entry of selected)entry.input.disabled=busy||entry.unavailable;
    const answered=manual.filter(Boolean).length, full=answered===8;
    get('grade').textContent=full?'Check my answers':answered+' of 8 answered';
    run.disabled=unusable||needed||(practice&&!reviewing&&!full);
    run.textContent=practice?(reviewing?'Try again':'Check answers'):busy&&task?'Drill running…':'Run drill';
    get('grade').hidden=!practice||reviewing||!current();
    get('grade').disabled=unusable||!full;
    get('clear').hidden=!practice||reviewing;
    get('clear').disabled=unusable;
    stop.hidden=!task;
    stop.disabled=!!task?.stopping;
    get('active').hidden=!task||visible;
    get('scope').textContent=practice?'Your choices stay in this tab. No model will run.':
      (remote()?(one?'Select one PC. ':'Select one to four PCs. ')+
      (peers.length?'Selected · '+peers.map(x=>x.pc.label).join(', ')+'. ':''):'Only the laptop will answer. ')+
      'Uses the Agents task slot and replaces the previous completed reply. Limit 165 seconds. Tools and cloud access are off.';
    for(const row of get('history').children)row.disabled=busy;
    get('forget').disabled=busy;
    get('save').disabled=busy||!history.length;
  }
  function question(c,q,i){
    // Keep the prompt verbatim for the models. Show choices at the point of use.
    const labels={
      B1:['Urgent containment','Investigate','Close as drill','Routine observation'],
      R1:['Within scope','Outside scope or time','Stop and notify','Hold for provenance'],
      R2:i<4?['Confidentiality','Integrity','Availability','Accountability']:
        ['Proven in sample','Contradicted','Insufficient evidence','Different asset']
    }[c.code];
    if(labels)return [q.question,labels];
    const parts=q.question.match(/^(.+?) A (.+?) B (.+?) C (.+?) D (.+?)\.$/);
    return parts?[parts[1],parts.slice(2)]:[q.question,[]];
  }
  function paper(result,other=null){
    const c=current();
    if(!c)return;
    reviewing=!!result?.choices;
    get('paper').hidden=false;
    get('heading').textContent=c.title;
    get('rules').textContent=c.rules;
    get('questions').replaceChildren(...c.items.map((q,i)=>{
      const li=node('li');
      const [stem,labels]=question(c,q,i);
      const label=k=>labels['ABCD'.indexOf(k)]||'';
      const answer=k=>label(k)?k+' · '+label(k):k;
      const text=node('p',reviewing||mode.value==='manual'?stem:q.question);
      text.id='drill-question-'+i;
      li.append(text);
      if(reviewing){
        const chosen=result.choices[i],ok=chosen===q.key,bad=q.flagged.includes(chosen);
        const note=node('strong',ok?'✓ '+answer(chosen):(bad?'Flagged · ':'')+answer(chosen)+' → '+answer(q.key));
        li.className=ok?'drill-ok':bad?'drill-flag':'drill-miss';
        li.append(note,node('span',q.reason));
        if(other&&other.choices[i]!==chosen){
          const before=other.choices[i];
          const change=ok?'Corrected':before===q.key?'New miss':'Changed, still incorrect';
          li.append(node('small',change+' · Attempt '+other.number+' chose '+answer(before),'drill-change'));
        }
      }else if(mode.value==='manual'){
        const box=node('div',undefined,'drill-options');
        box.setAttribute('role','group');box.setAttribute('aria-labelledby',text.id);
        for(const choice of 'ABCD'){
          const button=node('button',undefined,'quiet');
          button.append(node('b',choice),node('span',label(choice)));
          button.type='button';
          button.setAttribute('aria-pressed',String(manual[i]===choice));
          button.onclick=()=>{
            manual[i]=choice;
            for(const b of box.children)b.setAttribute('aria-pressed',String(b===button));
            status(manual.filter(Boolean).length+' of 8 answered');
            controls();
          };
          box.append(button);
        }
        li.append(box);
      }
      return li;
    }));
  }
  function reset(){
    manual=[];reviewing=false;
    get('result').hidden=true;
    get('result').replaceChildren();
    status('');paper();controls();
  }
  function peerName(r,id){
    return selected.find(x=>x.pc.id===id&&x.pc.revision===r.revisions?.[id])?.pc.label||'Prior PC · '+id;
  }
  function restoreSelections(r){
    for(const x of selected)x.input.checked=!x.unavailable&&r.revisions?.[x.pc.id]===x.pc.revision;
  }
  function title(r){
    const pcs=r.peers.map(p=>peerName(r,p)).join(', ');
    return r.mode==='delegate'?pcs:modes[r.mode]+(pcs?' · '+pcs:'');
  }
  const outcome=r=>r.timed_out?'Timed out':r.status==='cancelled'?'Stopped':r.status!=='done'?'Failed':
    r.correct==null?'Unscored':r.correct+'/8';
  function totals(){
    const groups=new Map();
    for(const r of history){
      if(!groups.has(r.setup))groups.set(r.setup,new Map());
      const latest=groups.get(r.setup);
      if(!latest.has(r.case))latest.set(r.case,r);
    }
    const cards=[];
    for(const [setup,latest] of groups){
      const rows=[...latest.values()];
      const scored=rows.filter(r=>r.complete&&r.correct!=null);
      const card=node('div'), heading=node('div',undefined,'sec-line');
      const value=scored.length===4?scored.reduce((n,r)=>n+r.correct,0)+'/32':scored.length+' of 4 complete';
      heading.append(node('strong','Setup '+setup+' · '+rows[0].label),node('b',value));
      const line=node('div',undefined,'drill-scores');
      for(const [key,c] of scenarios){
        const r=latest.get(key), value=!r?'—':r.correct!=null&&!r.complete?'Partial':outcome(r);
        const item=node('span',key+' · '+value);
        item.title=c.title;line.append(item);
      }
      card.append(heading,line);cards.push(card);
    }
    get('totals').replaceChildren(...cards);
  }
  function save(){
    // Only fixed enum values and numbers. Never include peer labels, keys or free text.
    const lines=['attempt,setup,mode,exercise,outcome,complete,correct_out_of_8,flagged,seconds'];
    for(const r of [...history].reverse()){
      const fields=[r.number,r.setup,r.mode,r.case,r.correct==null?outcome(r):'Scored',
        Number(r.complete),r.correct,r.correct==null?null:r.flagged.length,r.elapsed_s];
      lines.push(fields.join(','));
    }
    const url=URL.createObjectURL(new Blob([lines.join('\r\n')+'\r\n'],{type:'text/csv;charset=utf-8'}));
    const a=node('a');a.href=url;a.download='jarvis-drill-scores.csv';a.click();
    setTimeout(()=>URL.revokeObjectURL(url),30000);
  }
  function list(){
    get('comparison').hidden=!history.length;
    totals();
    get('history').replaceChildren(...history.map(r=>{
      const button=node('button',undefined,'quiet');
      button.append(node('strong',outcome(r)),node('span','#'+r.number+' · '+r.case+' · '+r.label),node('small',stamp(r.elapsed_s)));
      button.onclick=()=>{
        if(task||loading)return;
        chooser.value=r.case;
        mode.value=r.mode;
        restoreSelections(r);
        show(r,false);
      };
      return button;
    }));
  }
  function compare(panel,r){
    const others=history.filter(x=>x.number!==r.number&&x.case===r.case&&x.choices);
    if(!others.length)return;
    const box=node('div',undefined,'drill-compare');
    const field=node('label','Compare with'), select=node('select');
    select.id='drill-against';
    for(const other of others){
      select.add(new Option('#'+other.number+' · '+other.label+' · '+outcome(other)+
        (other.complete?'':' · Incomplete team'),String(other.number)));
    }
    const summary=node('p');summary.setAttribute('role','status');
    const update=()=>{
      const other=others[select.selectedIndex];
      let fixed=0,missed=0,changed=0;
      current().items.forEach((q,i)=>{
        if(other.choices[i]===r.choices[i])return;
        if(r.choices[i]===q.key)fixed++;
        else if(other.choices[i]===q.key)missed++;
        else changed++;
      });
      summary.textContent=fixed+missed+changed===0?'All eight answers match.':
        fixed+' corrected · '+missed+' new misses · '+changed+' changed but still incorrect';
      paper(r,other);
    };
    field.append(select);box.append(field,summary);panel.append(box);
    select.onchange=update;update();
  }
  function show(result,remember=true){
    const r={...result,label:result.label||title(result)};
    if(remember){
      r.number=++attempt;
      const same=history.find(x=>x.mode===r.mode&&x.peers.length===r.peers.length&&
        x.peers.every(p=>r.peers.includes(p)&&r.revisions?.[p]===x.revisions?.[p]));
      r.setup=same?.setup??r.number;
      history.unshift(r);
      if(history.length>24)history.pop();
      list();
    }
    manual=[];
    const panel=get('result');
    panel.hidden=false;
    const top=node('div',undefined,'sec-line');
    top.append(node('h3','#'+r.number+' · '+r.label),node('strong',outcome(r),'drill-score'));
    panel.replaceChildren(top);
    if(r.correct!=null){
      const info=[stamp(r.elapsed_s),r.flagged.length+' high-consequence error'+(r.flagged.length===1?'':'s')];
      if(r.mode!=='manual')info.push(r.strict?'Exact JSON':'Content graded despite formatting');
      panel.append(node('p',info.filter(Boolean).join(' · ')));
    }else{
      panel.append(node('p',r.timed_out?'The time limit expired. No partial answer was scored.':
        r.status==='done'?'The answer did not contain eight unambiguous choices. No score was assigned.':
        r.status==='cancelled'?'The drill stopped. Partial answers stay ungraded.':
        'The exercise ended without a final answer. Check the Agents screen before retrying.','sec-warning'));
    }
    if(r.status==='done'&&!r.complete)panel.append(node('p','Incomplete participation. A fallback may have supplied the final answer.','sec-warning'));
    if(r.recovered)panel.append(node('p','JARVIS recovered an empty laptop response without replaying worker requests.'));
    if(r.roles_fallback)panel.append(node('p','JARVIS used the PCs’ registered capabilities to assign roles.'));
    if(r.participants?.length){
      const rows=node('div',undefined,'drill-breakdown');
      for(const p of r.participants){
        const label=p.planning?'Role selection':p.agent==='synthesis'?'Final review':p.agent==='local'?'Laptop':peerName(r,p.agent);
        const value=!p.ok?'Incomplete':p.planning?'Done':p.correct==null?'Unscored':p.correct+'/8';
        const row=node('div');
        row.append(node('span',label),node('strong',value),node('small',stamp(p.elapsed_s)));
        rows.append(row);
      }
      panel.append(rows);
    }
    if(r.choices)panel.append(node('p','Flags cover specific high-consequence choices in this exercise. A drill score cannot establish real-world readiness.'));
    status(r.status==='done'?'Exercise finished.':outcome(r),r.status!=='done');
    paper(r);
    if(r.choices)compare(panel,r);
    controls();
    if(visible)panel.scrollIntoView({block:'nearest'});
  }
  function renderPcs(pcs){
    const chosen=new Map(picked().map(x=>[x.pc.id,x.pc.revision]));
    selected=[];
    const box=get('pcs');box.replaceChildren();
    for(const pc of pcs){
      const input=node('input'),label=node('label');
      const unavailable=pc.state!=='enabled';
      input.type='checkbox';
      input.checked=!unavailable&&chosen.get(pc.id)===pc.revision;
      input.onchange=()=>{
        if(mode.value==='delegate'&&input.checked)for(const x of selected)if(x.input!==input)x.input.checked=false;
        controls();
      };
      label.append(input,node('span',pc.label),node('small',unavailable?pc.state.replaceAll('_',' '):'Paired'));
      box.append(label);
      selected.push({input,pc,unavailable});
    }
    if(!pcs.length)box.append(node('p','No paired PCs. Add one in Agents → Manage PCs or use the laptop.'));
  }
  async function load(){
    if(task||loading)return;
    const first=!scenarios.size;
    loading=true;controls();status('Loading exercises…');
    let resume;
    try{
      const data=await api('defense/drills');
      const prior=chooser.value;
      scenarios.clear();
      chooser.replaceChildren();
      for(const c of data.exercises){
        scenarios.set(c.code,c);
        chooser.add(new Option(c.title,c.code));
      }
      chooser.value=scenarios.has(prior)?prior:'B1';
      renderPcs(data.pcs);
      resume=data.current;
      if(!get('paper').hidden)status('PC list refreshed.');
      else reset();
    }catch(e){status('Could not load drills. Refresh PCs to try again.',true);renderPcs([]);}
    finally{loading=false;controls();}
    if(resume&&(first||(interrupted===resume.id&&mode.value!=='manual'))&&scenarios.has(resume.case)){
      chooser.value=resume.case;mode.value=resume.mode;
      restoreSelections(resume);
      void track(resume);
    }
  }
  async function cancel(){
    const t=task;
    if(!t||t.stopping)return;
    t.stopping=true;controls();status('Stopping drill…');
    if(t.id)await sendStop(t);
  }
  async function sendStop(t){
    try{await api('defense/drills/cancel',{id:t.id});}
    catch(_){if(task===t){t.stopping=false;controls();status('Stop not confirmed. Check Agents.',true);}}
  }
  async function readResult(t){
    // Only repeat the read. Dispatch and cancellation may already have arrived.
    for(let attempt=0;;attempt++){
      try{return await api('defense/drills/result',{id:t.id});}
      catch(e){
        if(attempt>=2||task!==t||!(e instanceof TypeError))throw e;
        if(!t.stopping)status('Reconnecting to this drill…');
        await new Promise(resolve=>setTimeout(resolve,450*(attempt+1)));
      }
    }
  }
  async function track(resume=null){
    if(task||loading||!current())return;
    const t=task={id:resume?.id,stopping:false};
    const request={case:chooser.value,mode:mode.value,pcs:Object.fromEntries(
      remote()?picked().map(x=>[x.pc.id,x.pc.revision]):[])};
    const epoch=++generation;
    get('result').hidden=true;paper();controls();status(resume?'Checking latest drill…':'Starting drill…');
    try{
      if(!t.id){
        const job=await api('defense/drills/start',request);
        t.id=job.id;
        if(t.stopping)await sendStop(t);
      }
      while(task===t&&generation===epoch){
        const r=await readResult(t);
        if(task!==t)return;
        if(r.status!=='running'){
          interrupted=null;
          if(resume&&selected.some(x=>x.pc.state==='busy')){
            // During a reattach the local inventory can mark every paired PC busy.
            try{renderPcs((await api('defense/drills')).pcs);restoreSelections(r);}
            catch(_){renderPcs([]);}
          }
          show(r);return;
        }
        if(!t.stopping)status(r.stage+(Number.isFinite(r.remaining_s)?' · '+r.remaining_s+' s left':''));
        await new Promise(resolve=>setTimeout(resolve,document.hidden?1800:350));
      }
    }catch(e){
      interrupted=t.id||null;
      status(t.id?'Updates interrupted. Refresh PCs to reconnect or check Agents before retrying.':
        (e.message||'Start not confirmed. Check Agents.'),true);
    }finally{if(task===t){task=null;controls();}}
  }
  function submit(){
    if(run.disabled)return;
    if(mode.value!=='manual'){void track();return;}
    if(reviewing){reset();return;}
    const items=current().items,choices=manual.join('');
    if(choices.length!==8)return;
    show({case:chooser.value,mode:'manual',status:'done',complete:true,peers:[],choices,
      correct:items.filter((q,i)=>q.key===choices[i]).length,
      flagged:items.flatMap((q,i)=>q.flagged.includes(choices[i])?[i+1]:[])});
  }
  mode.onchange=()=>{for(const x of selected)x.input.checked=false;reset();};
  chooser.onchange=reset;
  get('grade').onclick=run.onclick=submit;
  get('clear').onclick=reset;
  get('refresh').onclick=load;
  stop.onclick=cancel;
  get('active').onclick=()=>{$('sec-drills').click();stop.focus();};
  get('save').onclick=save;
  get('forget').onclick=()=>{history.length=0;list();reset();};
  return {activate(on){visible=!!on;controls();if(on&&!scenarios.size)void load();}};
})();
