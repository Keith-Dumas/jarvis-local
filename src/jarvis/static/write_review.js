'use strict';

// Only the pending approval contains text from the previous file. Remove it
// on close, including when the builder returns its panel to the chat view.
function clearWriteReview(){
  const review=document.getElementById('write-review');
  if(review){
    const raw=document.getElementById('approval-arguments');
    review.replaceWith(raw);
  }
}

function renderWriteReview(event){
  clearWriteReview();
  const data=event.write_review;
  if(event.name!=='write_file'||!data)return;
  const raw=document.getElementById('approval-arguments');
  const element=(tag,text,style)=>{
    const el=document.createElement(tag);
    if(text!==undefined)el.textContent=text;
    if(style)el.className=style;
    return el;
  };
  const visible=text=>text.replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]/g,
    ch=>'\\u'+ch.charCodeAt(0).toString(16).padStart(4,'0'));
  const box=element('section');
  box.id='write-review';
  box.setAttribute('aria-label','Review file changes');
  const title=element('div',undefined,'wr-heading');
  title.append(element('strong',data.create?'New file':'Replace file'),
    element('code',visible(event.arguments.path)));
  box.append(title);
  const summary=element('div',undefined,'wr-counts');
  if(data.added!==null){
    summary.append(element('span','+'+data.added.toLocaleString()+' added','wr-add'),
      element('span','−'+data.removed.toLocaleString()+' removed','wr-delete'));
  }
  const sizes=data.create?'':data.before.toLocaleString()+' → ';
  summary.append(element('span',sizes+data.after.toLocaleString()+' bytes'));
  box.append(summary);
  if(data.unchanged)box.append(element('p','The file contents are identical.'));
  if(data.notice)box.append(element('p',data.notice,'wr-warning'));
  if(data.truncated)box.append(element('p','Partial preview. Expand the exact request to check all proposed text.','wr-warning'));
  if(data.rows.length){
    const lines=element('div',undefined,'wr-lines');
    lines.setAttribute('role','region');
    lines.setAttribute('aria-label','File changes, previous and proposed line numbers');
    lines.tabIndex=0;
    for(const row of data.rows){
      if(row.kind==='gap'){
        lines.append(element('div','⋯','wr-gap'));
        continue;
      }
      const line=element('div',undefined,'wr-line wr-'+row.kind);
      const sign={add:'+',delete:'−',context:' ',proposed:'·'}[row.kind];
      line.append(element('span',row.old??''),element('span',row.new??''),
        element('span',sign),element('code',visible(row.text)));
      if(row.ending)line.lastElementChild.append(element('small',row.ending,'wr-end'));
      lines.append(line);
    }
    box.append(lines);
  }
  const request=element('details');
  request.append(element('summary','View exact request'));
  raw.textContent=visible(raw.textContent);
  raw.replaceWith(box);
  request.append(raw);
  box.append(request);
  document.getElementById('approval').scrollTop=0;
}
