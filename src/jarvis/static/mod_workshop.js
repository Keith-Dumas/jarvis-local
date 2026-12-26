'use strict';
// This file has no access to a guest session. File content is only sent to
// the same-origin owner endpoint after an explicit file picker selection.
window.mountModWorkshop=async({folder,body,panel,card,line,desc,say,builds,exit,kits,workshop,current})=>{
  const post=(name,data={})=>api('desktop/mod-'+name,data);
  const button=(id,text,run,cls='quiet')=>{
    const b=node('button',text,cls);b.type='button';if(id)b.id='mod-'+id;
    b.onclick=run;return b;
  };
  function field(label,el){
    const wrap=node('label',label);wrap.append(el);return wrap;
  }
  function input(id,value,limit=64){
    const el=node('input');el.type='text';el.autocomplete='off';el.spellcheck=false;
    if(id)el.id='mod-'+id;
    el.maxLength=limit;el.value=value;return el;
  }
  function row(...children){
    const el=node('div',undefined,'mod-grid');el.append(...children);return el;
  }
  let locked=false;
  async function run(message,fn){
    if(locked||!current())return;
    locked=true;say(message);
    const controls=[...body.querySelectorAll(':enabled:is(button,input,select,textarea)')];
    for(const el of controls)el.disabled=true;
    body.setAttribute('aria-busy','true');
    try{await fn();}
    catch(err){
      if(!current())return;
      say(err.message||'Check the settings and try again.',true);
      if(err.field)queueMicrotask(()=>{
        if(current()){err.field.focus({preventScroll:true});err.field.scrollIntoView({block:'center'});}
      });
    }
    finally{
      locked=false;controls.forEach(el=>el.disabled=false);
      if(current()){body.removeAttribute('aria-busy');refresh();}
    }
  }
  say('Loading supported game versions…');
  const [versions,saved]=await Promise.all([post('profiles'),folder?post('read',{folder}):null]);
  if(!current())return;
  say();
  const profile=node('select');profile.id='mod-profile';
  const brands={forge:'Forge',fabric:'Fabric',neoforge:'NeoForge',unknown:'Unknown'};
  for(const loader of ['forge','fabric']){
    for(const [game,version] of Object.entries(versions[loader])){
      profile.add(new Option(brands[loader]+' · '+game+'  ('+version+')',loader+':'+game));
    }
  }
  profile.value=saved?saved.loader+':'+saved.minecraft:'forge:26.2';
  const name=input('name',saved?.name||'My private mod');
  const modId=input('id',saved?.mod_id||'my_private_mod');
  let editedId=!!folder;
  modId.oninput=()=>{editedId=!!modId.value;};
  name.oninput=()=>{
    if(!editedId)modId.value=name.value.toLowerCase().replace(/[^a-z0-9]+/g,'_').replace(/^_+|_+$/g,'').slice(0,64);
  };
  profile.disabled=modId.disabled=!!folder;
  const dependency=input('dependency',saved?.dependency||'');
  dependency.placeholder='Leave blank for a standalone mod';
  const report=node('div',undefined,'mod-report');report.id='mod-report';report.hidden=true;
  const file=input('archive','');file.type='file';file.accept='.jar,.zip';
  const info=card(node('h3',folder?'Edit a private copy':'1. Match your game'),
      desc('Choose the Minecraft Java version and loader for your test profile.'),
      field('Game and loader',profile),row(field('Name',name),field('Mod ID',modId)));
  const addOn=node('details',undefined,'mod-addon');
  addOn.open=!!saved?.dependency;
  addOn.append(node('summary','Add to another mod or check a pack'),
    desc('Optional. Choose a mod JAR or CurseForge ZIP to check its requirements locally. The original stays untouched.'),
    field('Check a file',file),report,field('Required mod ID',dependency));
  const recipeList=node('div',undefined,'mod-list');
  const sample={inputs:['minecraft:gravel','minecraft:stick'],output:'minecraft:flint',count:2};
  const hint=desc('Example · 1 gravel + 1 stick → 2 flint');
  const instructions=desc('Use bare names for Minecraft items, like sand. For modded items, include the mod ID. Repeat an item for a second slot.');
  function refresh(){
    const empty=!recipeList.childElementCount;
    if(!locked)build.disabled=!!identified?.legacy;
    const starter=empty&&!folder&&!dependency.value.trim()&&!identified;
    hint.hidden=quick.hidden=!starter;
    if(starter)recipeActions.append(build);else actions.insertBefore(build,back);
    instructions.hidden=empty;
    build.textContent=folder?'Rebuild a copy':empty?'Build empty starter':'Build private mod';
    build.className=starter?'quiet':'primary';
    example.textContent=empty?'Edit example':'Add example';
    add.hidden=example.hidden=recipeList.childElementCount>=16;
  }
  function addRecipe(recipe){
    if(recipeList.childElementCount>=16){say('Use up to 16 recipes in a single project.',true);return;}
    const item=node('div',undefined,'mod-recipe');
    const inputs=input('',recipe?recipe.inputs.join(', '):'',1800);
    inputs.className='mod-inputs';inputs.placeholder='minecraft:gravel, minecraft:stick';
    const output=input('',recipe?.output||'',180);output.className='mod-output';output.placeholder='minecraft:flint';
    const count=input('',recipe?.count||1);count.className='mod-count';count.type='number';count.min=1;count.max=64;
    const remove=button('','Remove recipe',()=>{
      item.remove();refresh();add.focus();
    });
    item.append(field('Ingredients, separated by commas',inputs),
      row(field('Makes',output),field('Count',count)),line(remove));
    recipeList.append(item);refresh();return inputs;
  }
  const add=button('add-recipe','Add recipe',()=>addRecipe()?.focus());
  const example=button('example','Edit example',()=>addRecipe(sample)?.focus());
  const quick=button('quick','Build example',()=>compile(true),'primary');
  const recipeActions=line(example,add);
  const recipes=card(node('h3',folder?'Crafting recipes':'2. Choose a recipe'),
    instructions,recipeList,recipeActions);
  dependency.oninput=refresh;
  // Only resolve simple numeric releases. Snapshots, placeholders and
  // unfamiliar expressions still need the author's compatibility notes.
  function matches(version,rule){
    function compare(v){
      const a=version.split('.').map(Number),b=v.split('.').map(Number);
      for(let i=0;i<Math.max(a.length,b.length);i++){
        const delta=(a[i]||0)-(b[i]||0);
        if(delta)return delta;
      }
      return 0;
    }
    if(!rule)return null;
    const plain=rule.replace(/^\[([0-9.]+)\]$/,'$1');
    if(/^\d+(?:\.\d+)+$/.test(plain))return compare(plain)===0;
    const m=rule.match(/^([[(])(\d+(?:\.\d+)*)?,(\d+(?:\.\d+)*)?([\])])$/);
    if(m){
      if(m[2]&&compare(m[2])<(m[1]==='['?0:1))return false;
      if(m[3]&&compare(m[3])>(m[4]===']'?0:-1))return false;
      return true;
    }
    const groups=rule.split(' || ').map(group=>{
      const tests=group.split(' ').map(term=>{
        const prefix=term.match(/^(\d+(?:\.\d+)*)\.[xX*]$/);
        if(prefix)return (version+'.').startsWith(prefix[1]+'.');
        const op=term.match(/^(>=|<=|>|<|=)?(\d+(?:\.\d+)+)$/);
        if(!op)return null;
        const d=compare(op[2]);
        return {'>=':d>=0,'<=':d<=0,'>':d>0,'<':d<0,'=':d===0}[op[1]||'='];
      });
      return tests.includes(false)?false:tests.includes(null)?null:true;
    });
    return groups.includes(true)?true:groups.includes(null)?null:false;
  }
  let identified;
  file.onchange=()=>{
    const selected=file.files[0];file.value='';
    if(!selected)return;
    identified=null;report.replaceChildren();report.hidden=true;addOn.open=true;refresh();
    if(!/\.(jar|zip)$/i.test(selected.name)||!selected.size||selected.size>512*1024*1024){
      say('Choose a mod JAR or CurseForge ZIP up to 512 MiB.',true);return;
    }
    void run('Checking the archive without installing it…',async()=>{
      const res=await fetch('/api/desktop/mod-inspect',{method:'POST',headers:{
        'Authorization':'Bearer '+state.token,'Content-Type':'application/octet-stream'},body:selected});
      const details=await res.json();
      if(!current())return;
      if(!res.ok)throw Error(details.error||'Unable to read this mod.');
      identified=details;refresh();
      const choices=Object.keys(versions[details.loader]||{});
      const compatible=choices.filter(game=>matches(game,details.minecraft)===true);
      const single=compatible.length===1;
      if(!folder&&single&&!details.legacy)profile.value=details.loader+':'+compatible[0];
      report.hidden=false;report.replaceChildren(node('strong',(brands[details.loader]||'Unknown')+' · '+(details.minecraft||'Check the game version')));
      if(details.legacy){
        report.append(desc('Legacy Forge · inspection only. Use the matching Forge development kit to build for this release.'),
          desc(details.mods.map(mod=>mod.name+' · '+mod.id+(mod.version?' '+mod.version:'')).join(', ')));
      }else if(details.kind==='mod'){
        const original=node('select');original.id='mod-origin';
        for(const mod of details.mods)original.add(new Option(mod.name+' · '+mod.id+(mod.version?' '+mod.version:''),mod.id));
        report.append(field('Base mod',original),button('use','Use this mod ID',()=>{
          dependency.value=original.value;refresh();
          say('Check that the game version matches the original mod before building.');
        }));
      }else report.append(desc((details.project||'Modpack')+' · '+details.count+' catalog references. To require a particular mod, select its JAR.'));
      if(!details.legacy){
        if(!choices.length)report.append(desc('Inspection only. This loader is not available for builds.'));
        else if(!compatible.length&&choices.every(game=>matches(game,details.minecraft)===false))
          report.append(desc('No workshop profile matches this game version.'));
        else if(!single)report.append(desc('Check the game version above against the original mod’s requirements.'));
      }
      report.append(button('clear','Clear check',()=>{
        identified=null;report.replaceChildren();report.hidden=true;refresh();say('File check cleared. Review the required mod ID below.');
      }));
      say(details.legacy?'Clear the check to build for a supported version.':'Metadata read. Nothing was installed.');
    });
  };
  function ready(data,project){
    const workspace=$('workspace').textContent.replace(/\/$/,'');
    const filePath=relative=>workspace?workspace+'/'+relative:relative;
    const target=node('code',filePath(data.folder),'hub-value');
    target.id='mod-location';
    function artifact(relative,type){
      const filename=node('code',relative.split('/').pop(),'hub-value');
      const copy=button('copy-'+type,'Copy '+type.toUpperCase()+' path',async()=>{
        const path=filePath(relative);
        try{
          await navigator.clipboard.writeText(path);
          if(current())say(type.toUpperCase()+' path copied.');
        }catch{
          if(!current())return;
          filename.textContent=path;
          const range=document.createRange();range.selectNodeContents(filename);
          const selection=window.getSelection();selection.removeAllRanges();selection.addRange(range);
          say('Path selected. Use the copy command on your device.');
        }
      });
      return line(filename,copy);
    }
    const show=button('folder','Show in folder',()=>run('Opening the project folder…',async()=>{
      let id=data.reveal_id;
      if(!id){
        const shelf=await api('builds');
        if(!current())return;
        id=shelf.reveal&&shelf.builds.find(item=>item.entry===data.entry)?.id;
      }
      if(!id)throw Error('Use Copy JAR path or open the folder shown above.');
      await api('builds/reveal',{id});
      if(current())say('Look for the JAR alongside PrivateMod.java on your computer.');
    }),'primary');
    const edit=button('edit','Edit mod',()=>workshop(data.folder));
    const ask=button('ai','Ask JARVIS to edit',()=>{
      const err=continueShelfBuild(data.entry);
      if(err){say(err,true);return;}
      exit();$('prompt').focus();
    });
    const count=project.recipes.length;
    const summary=brands[project.loader]+' '+versions[project.loader][project.minecraft]+
      ' · Minecraft Java '+project.minecraft+' · '+count+(count===1?' recipe':' recipes');
    const result=card(node('h3',project.name+' compiled'),desc(summary),target,
      line(show,button('builds','My builds',()=>builds([data.entry]))));
    result.id='mod-result';
    const test=card(node('h3','Test in a new world'));
    if(data.pack){
      test.append(desc('In CurseForge, choose Import → Import Profile and select this ZIP. It already includes the JAR.'),
        artifact(data.pack,'zip'),desc('Already have a matching test profile? Instead, put this file in its mods folder.'));
    }else{
      test.append(desc('Put this JAR in the mods folder of a test profile with '+project.dependency+' and its dependencies installed.'));
    }
    test.append(artifact(data.jar,'jar'));
    if(count){
      const first=project.recipes[0];
      const item=id=>id.startsWith('minecraft:')?id.slice(10).replaceAll('_',' '):id;
      test.append(desc('Try in separate crafting slots, in any order. '+first.inputs.map(item).join(' + ')+' → '+first.count+' × '+item(first.output)+'.'));
    }else if(!folder)test.append(desc('This starter has no recipes. Choose Edit mod to add one.'));
    test.append(desc('Review the code before running it. JARVIS has not installed or tested the mod in Minecraft.'));
    body.replaceChildren(result,test,card(node('h3','Keep building'),
      desc('Each rebuild saves a fresh copy. Edit recipes here or ask JARVIS to change the Java source.'),
      line(edit,ask,button('new','New mod',()=>workshop()))));
    say();panel.scrollTop=0;
  }
  function invalid(field,message){throw Object.assign(Error(message),{field});}
  function recipeData(item,index,seen){
    const fields=item.querySelectorAll('input');
    const [ingredients,result,amount]=fields;
    const problem=(field,message)=>invalid(field,'Recipe '+(index+1)+' — '+message);
    const normalize=value=>{
      const id=value.trim();
      return !id||id.includes(':')?id:'minecraft:'+id;
    };
    const inputs=ingredients.value.split(',').map(normalize);
    const output=normalize(result.value);
    const count=Number(amount.value);
    if(inputs.length>9||inputs.includes(''))problem(ingredients,'Add 1–9 ingredients separated by commas.');
    if(!output)problem(result,'Enter the item to make, like flint.');
    if(!Number.isInteger(count)||count<1||count>64)problem(amount,'Choose a whole number from 1 to 64.');
    const key=JSON.stringify(inputs.slice().sort());
    if(seen.has(key))problem(ingredients,'These ingredients already appear in recipe '+seen.get(key)+'. Change or remove one recipe.');
    seen.set(key,index+1);
    return {inputs,output,count};
  }
  function compile(useSample){
    return run('Compiling locally…',async()=>{
      const [loader,minecraft]=profile.value.split(':');
      const required=dependency.value.trim();
      if(identified){
        if(identified.legacy)throw Error('Legacy Forge only supports inspection. Clear the check before building.');
        if(identified.loader!==loader||matches(minecraft,identified.minecraft)===false){
          throw Error('The checked file requires another loader or game version. Choose a matching profile or clear the file check.');
        }
        if(identified.kind==='mod'&&!identified.mods.some(m=>m.id===required)){
          throw Error('Select Use this mod ID for the add-on or clear the file check to build a standalone mod.');
        }
      }
      const seen=new Map();
      const recipes=useSample?[sample]:[...recipeList.children].map((item,index)=>recipeData(item,index,seen));
      const project={folder,loader,minecraft,recipes,mod_id:modId.value.trim(),
        name:name.value.trim(),dependency:required};
      const data=await post('build',project);
      if(current())ready(data,project);
    });
  }
  const build=button('build','Build private mod',()=>compile(false),'primary');
  const back=button('back','Projects',kits);
  const actions=line(hint,quick,back);
  actions.classList.add('mod-actions');
  for(const recipe of saved?.recipes||[])addRecipe(recipe);
  refresh();
  if(folder)info.append(desc('The existing Java file will be compiled into a new copy. The original stays in My builds.'));
  body.replaceChildren(info,addOn,recipes,actions);
  panel.scrollTop=0;
};
