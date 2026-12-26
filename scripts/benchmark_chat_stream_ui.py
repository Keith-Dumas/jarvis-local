"""Measure burst rendering in disposable Chromium, with the real chat UI and no network.

Pass --baseline-app /path/to/old/app.js to compare both scripts against identical
CSS, markup and fixtures. This measures frontend work, not model throughput.
"""

import argparse
import json
import statistics
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "src/jarvis/static"

FIXTURE = r"""() => {
  $('login').hidden=true;
  $('shell').hidden=false;
  selectWorkspace('chat',{focus:false, refresh:false});
  const encoder = new TextEncoder();
  const lines = events => encoder.encode(events.map(event => JSON.stringify(event)+'\n').join(''));
  const turn = {type:'turn', id:'t'};
  const stats = {type:'generation_stats', generated_tokens:50, tokens_per_second:33};
  const end = {type:'done'};
  const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
  const check = (value, message) => { if (!value) throw Error(message); };
  const reply = () => document.querySelector('.message.assistant .message-body');
  const fixture = {cancels:0};
  window.fetch = async (path, options) => {
    switch (path.split('?')[0]) {
      case '/api/chat': return Response.json({id:'mock', conversation_id:1});
      case '/api/approve':
        if (fixture.failApproval) throw Error('Approval request failed');
        await new Promise(resolve=>{fixture.finishApproval=resolve;});
        return Response.json({});
      case '/api/cancel':
        check(JSON.parse(options.body).id==='mock','Wrong job cancelled');
        fixture.cancels++;
        return Response.json({});
      case '/api/events/mock': return new Response(fixture.stream);
      case '/api/conversations':
        if (fixture.holdList) {
          fixture.holdList=false;
          return new Promise((resolve,reject)=>{fixture.list={resolve,reject};});
        }
        if (fixture.failChats) throw Error('Chat list unavailable');
        return Response.json({items:[],has_more:false});
      case '/api/conversations/1':
        if(fixture.failSaved)throw Error('Saved turn unavailable');
        return Response.json({
        id:1,title:'Demo',page:{has_older:false},
        messages:[{id:1,turn_id:'t',role:'assistant',content:fixture.expected,metadata:{}}],
        turns:[{id:'t',status:fixture.status,route:{},sources:[]}]
      });
      default: throw Error('Unexpected fetch: '+path);
    }
  };
  function start(stream,expected,status='complete') {
    Object.assign(fixture,{stream,expected,status,cancels:0});
    state.conversation=null;
    state.transcript=null;
    $('prompt').value='Synthetic';
    return send({preventDefault(){}});
  }
  window.measureBurst = async size => {
    const word = 'word ';
    const suffix = '🗃️ <img src=x onerror="throw Error()">';
    const stream = lines([turn,...Array(size-1).fill({type:'delta',text:word}),
      {type:'delta',text:suffix},{...stats,generated_tokens:size,final:true},end]);
    const expected = word.repeat(size-1)+suffix;
    await frame();
    const now = performance.now();
    await start(stream,expected);
    void $('messages').offsetHeight;
    const ms = performance.now()-now;
    check(reply().textContent===expected && !reply().childElementCount,'Reply text or escaping changed');
    check(document.querySelector('.generation-stats[data-final=true]'),'Missing final rate');
    check(document.querySelector('.response-feedback') && !state.busy,'Turn not saved');
    return ms;
  };
  // Separate the cost of repainting one growing multiline reply from that
  // of a burst delivered in a single frame. Force each flush to lay out.
  window.measureLines = count => {
    const pane=$('messages');
    pane.replaceChildren();
    const out=message('assistant',''), display=streamDisplay(pane);
    const line='const current = documents.get(item.id); // 🐝\n';
    const update=line.repeat(3);
    const start=performance.now();
    for(let i=0;i<count;i++){
      display.update(out,{type:'delta',text:update});
      display.flush();
    }
    display.close();
    const ms=performance.now()-start;
    const expected=update.repeat(count);
    check(out.textContent===expected && out.innerText===expected,'Live lines changed');
    const reference=message('assistant',expected);
    check(out.offsetHeight===reference.offsetHeight,'Live line wrapping changed');
    return ms;
  };
  window.measureHistory = count => {
    $('messages').replaceChildren();
    const page={has_older:true,next_before:10};
    const rows=5000;
    state.transcript={id:1,page,
      messages:Array.from({length:rows},(_,id)=>({id:id+10})),
      turns:Array.from({length:rows/2},(_,id)=>({id:'old-'+id}))};
    const batches=Array.from({length:count},(_,i)=>{
      const turn_id='saved-'+i,id=rows+10+2*i;
      return {id:1,title:'History',page:{has_older:false},
        messages:[{id,turn_id,role:'user',content:'Q'},{id:id+1,turn_id,role:'assistant',content:'A'}],
        turns:[{id:turn_id,sources:[],status:'complete'}]};
    });
    const start=performance.now();
    for(const batch of batches){
      const prompt=message('user','Q'),out=message('assistant','A');
      mergeSavedTurn(batch,batch.turns[0].id,prompt,out);
    }
    const ms=performance.now()-start;
    check(state.transcript.messages.length===rows+2*count &&
          state.transcript.messages.every((m,i)=>m.id===i+10) &&
          state.transcript.turns.length===rows/2+count && state.transcript.page===page,
          'Missing or reordered history');
    check(document.querySelectorAll('.response-feedback').length===count,'Missing ratings');
    return ms;
  };
  window.checkText = () => {
    const pane=$('messages');
    const input=['word 🐝 '.repeat(200),' end of line\n\nstart\n<em>escaped</em>\n',
      'x'.repeat(2048)+'\r','\n','\n','αβγ\n'.repeat(280),'tail','   '];
    for(const parts of [input,['line\n'.repeat(300),'end\n'],['line\n'.repeat(300),'end']]){
      pane.replaceChildren();
      const out=message('assistant',''), display=streamDisplay(pane);
      let expected='';
      for(const text of parts){
        display.update(out,{type:'delta',text});
        display.flush();
        expected+=text;
        check(out.textContent===expected && out.innerText===expected,'Spacing or wrapping changed');
        check(!out.querySelector('em'),'Unescaped reply');
      }
      display.close();
      const reference=message('assistant',expected);
      function copy(body){
        const selection=getSelection(), range=document.createRange();
        range.selectNodeContents(body); selection.removeAllRanges();selection.addRange(range);
        const text=selection.toString();selection.removeAllRanges();
        return text;
      }
      check(copy(out)===copy(reference),'Copy/paste whitespace changed');
      check(out.offsetHeight===reference.offsetHeight && pane.scrollWidth===pane.clientWidth,
            'Wrapped or blank line layout changed');
    }
  };
  window.checkStream = async () => {
    let controller;
    const body = new ReadableStream({start(c){controller=c;}});
    const long = 'line\n'.repeat(300);
    const pending = start(body,long+'🦊','cancelled');
    // The mock job response still decodes asynchronously. Start the two-paint
    // assertion only after send() has attached the event reader.
    for(let i=0; i<30 && !body.locked; i++)await frame();
    check(body.locked,'Event stream reader did not start');
    controller.enqueue(lines([turn,{type:'delta',text:long},stats]));
    await frame();
    await frame();
    check(reply().textContent===long && state.busy,'No live update');
    check(document.querySelector('.generation-stats[data-final=false]'),'No live rate');
    const pane = $('messages');
    check(pane.scrollTop>0,'No initial auto-follow');
    pane.scrollTo({top:0,behavior:'instant'});
    await frame();
    const bytes = lines([{type:'delta',text:'🦊'},{type:'error',error:'Stopped'}]);
    const split = bytes.indexOf(0xf0)+1;
    controller.enqueue(bytes.slice(0,split));
    controller.enqueue(bytes.slice(split));
    await frame();
    await frame();
    check(reply().textContent===fixture.expected,'Split Unicode lost during streaming');
    controller.close();
    await pending;
    await frame();
    check(pane.scrollTop===0,'Scrolled away from reader');
    check(reply().textContent===fixture.expected,'Split Unicode or end-of-stream flush failed');
    check(document.querySelector('.message.assistant .partial'),'Partial reply unmarked');
    check(!document.querySelector('.generation-stats,.response-feedback'),'Stale rate or rating');
    const stopped = start(lines([{type:'error',error:'Stopped'}]),'','cancelled');
    $('stop').click();
    await stopped;
    check(fixture.cancels===1 && $('prompt').value==='Synthetic' && !state.busy,
          'Stop before job assignment lost or draft missing');
    await start(lines([turn,{type:'error',error:'Stopped'}]),'','cancelled');
    check(!reply(),'Left a blank reply after cancellation');
    // A connection can drop between saving the answer and delivering its last
    // bytes. Only the canonical answer should be paired with feedback controls.
    for(const partial of ['','Head']){
      await start(lines([turn,{type:'delta',text:partial}]),'Head & tail <img src=x>');
      check(reply()?.textContent===fixture.expected && !reply().childElementCount &&
            document.querySelectorAll('.response-feedback').length===1,
            'Saved answer missing or rated against incomplete text');
      check($('notice').textContent.includes('complete reply saved'),'Missing recovery message');
    }
    // The next approval can arrive over NDJSON before the first POST completes.
    const first = {id:'first',digest:'a',name:'one',arguments:{},expires_in:120};
    const second = {...first,id:'second',digest:'b',name:'two'};
    approval(first);
    const decision = decide(false);
    approval(second);
    fixture.finishApproval();
    await decision;
    check(state.approval===second && !$('approval').hidden,'Lost next approval');
    fixture.failApproval=true;
    await decide(false).catch(error=>check(error.message==='Approval request failed',error));
    check(state.approval===second && !$('deny').disabled && !$('allow').disabled,
          'Approval left disabled after failed POST');
    const saved=()=>start(lines([turn,{type:'delta',text:'Saved'},end]),'Saved');
    // Keep the list pending until the saved reply is interactive. Use frames
    // only as a deadlock guard, not as a machine-dependent latency target.
    fixture.holdList=true;
    const pendingSave=saved();
    for(let i=0; i<30 && state.busy; i++)await frame();
    check(!state.busy && !$('prompt').disabled && fixture.list &&
          conversationList.getAttribute('aria-busy')==='true' &&
          document.querySelector('.response-feedback') &&
          state.transcript?.messages[0]?.content==='Saved','Slow list blocked the saved reply');
    fixture.list.reject(Error('Chat list unavailable'));
    await pendingSave; await frame();
    check(conversationListStatus.textContent.includes('Find chats') && !$('notice').textContent,
          'List error missing from sidebar or obscured the reply');
    fixture.holdList=true;
    await saved();
    await conversations();
    fixture.list.resolve(Response.json({items:[{id:2,title:'Stale'}],has_more:true}));
    await frame();
    check(!conversationList.querySelector('[data-conversation="2"]') && conversationMore.hidden,
          'Delayed list replaced a newer search');
    fixture.holdList=true;
    await saved();
    newConversation();
    const label=conversationListStatus.textContent;
    fixture.list.reject(Error('Previous chat failed'));
    await frame();
    check(state.conversation===null && !state.transcript && !$('notice').textContent &&
          conversationListStatus.textContent===label,'Late list error affected a new chat');
    fixture.failSaved=fixture.failChats=true;
    const error=await saved().then(()=>null,e=>e);
    check(!state.busy && error?.message==='Saved turn unavailable',
          'List error masked the save failure');
  };
}"""


def open_fixture(browser, static, app):
    page = browser.new_page(viewport={"width": 1400, "height": 900}, service_workers="block")
    assets = {"/" + p.name: p for p in static.iterdir() if p.suffix in {".js", ".css", ".svg"}}
    assets.update({"/": static / "index.html", "/app.js": app})

    def serve(route):
        path = assets.get(urlsplit(route.request.url).path)
        if path:
            route.fulfill(path=path)
        else:
            route.abort()

    page.route("**/*", serve)
    page.goto("http://127.0.0.1:11111/")
    page.evaluate(FIXTURE)
    devtools = page.context.new_cdp_session(page)
    devtools.send("Performance.enable")
    page.evaluate("measureBurst(128)")
    return page, devtools


def layouts(devtools):
    metrics = devtools.send("Performance.getMetrics")["metrics"]
    return next(metric["value"] for metric in metrics if metric["name"] == "LayoutCount")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-app", type=Path)
    parser.add_argument("--static-dir", type=Path, default=STATIC)
    parser.add_argument("--deltas", type=int, default=2048)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--paints", type=int, default=192)
    args = parser.parse_args()
    if args.deltas < 128 or args.runs < 1 or args.paints < 1:
        parser.error("Use at least 128 deltas, one paint and one run.")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        fixtures = {}
        if args.baseline_app:
            fixtures["baseline"] = open_fixture(browser, args.static_dir, args.baseline_app)
        fixtures["current"] = open_fixture(browser, args.static_dir, STATIC / "app.js")
        results = {name: [] for name in fixtures}
        for run in range(args.runs):
            for name in reversed(fixtures) if run % 2 else fixtures:
                page, devtools = fixtures[name]
                page.bring_to_front()
                before = layouts(devtools)
                elapsed = page.evaluate("size => measureBurst(size)", args.deltas)
                count = layouts(devtools) - before
                lines = page.evaluate("count => measureLines(count)", args.paints)
                history = page.evaluate("measureHistory(50)")
                results[name].append(
                    {
                        "ms": round(elapsed, 3),
                        "layouts": count,
                        "multiline_ms": round(lines, 3),
                        "history_50_appends_ms": round(history, 3),
                    }
                )
        current = fixtures["current"][0]
        current.bring_to_front()
        current.evaluate("checkStream()")
        for width in (1400, 390, 320):
            current.set_viewport_size({"width": width, "height": 900})
            current.evaluate("checkText()")
        browser.close()
    summary = {
        name: {
            "median_ms": statistics.median(sample["ms"] for sample in samples),
            "median_layouts": statistics.median(sample["layouts"] for sample in samples),
            "median_multiline_ms": statistics.median(sample["multiline_ms"] for sample in samples),
            "median_history_50_appends_ms": statistics.median(
                sample["history_50_appends_ms"] for sample in samples
            ),
            "runs": samples,
        }
        for name, samples in results.items()
    }
    print(json.dumps({"deltas": args.deltas, "paints": args.paints, **summary}, indent=2))
    assert summary["current"]["median_layouts"] < 40, "Expected bounded layout work per burst"


if __name__ == "__main__":
    main()
