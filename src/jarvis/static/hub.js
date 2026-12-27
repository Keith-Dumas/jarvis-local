'use strict';
// Keep the owner controls and their service requests off the login/chat path.
(()=>{
  let loading;
  async function show(key,folder){
    if(!state.token||state.approval||$('shell').hidden||document.querySelector('dialog:modal'))return;
    if($('sidebar').classList.contains('open')){setWorkspaceMenu(false);$('menu').focus();}
    if(!loading)loading=new Promise((resolve,reject)=>{
      const script=node('script');script.src='/hub_controls.js';
      script.onload=resolve;script.onerror=reject;document.head.append(script);
    });
    try{
      await loading;
      window.openDesktopHub(key,folder);
    }catch{
      loading=null;
      const target=workspaceView==='home'?homeNotice:workspaceView==='chat'?$('notice'):$('workspace-notice');
      target.textContent='Unable to open this tool. Refresh JARVIS and try again.';
    }
  }
  window.openModWorkshop=folder=>show('mods',folder);
  window.openSceneExport=folder=>show('scene',folder);
  const create=$('prompt-studio-open');
  create.replaceChildren(uiIcon('spark',19),node('span','Create image'));
  const nav=(key,icon,label,fn)=>{
    const button=node('button',undefined,'workspace-link');button.type='button';
    button.id='nav-'+key;button.setAttribute('aria-haspopup','dialog');
    button.append(uiIcon(icon,19),node('span',label));button.onclick=fn;
    return button;
  };
  workspaceButtons.get('chat').after(nav('models','computers','Model Chat',launchModelChat));
  workspaceButtons.get('library').after(create);
  create.after(nav('server','share','Share with friends',()=>show('server')));
  // Keep the user's typed draft intact. Only the existing preview can start a build.
  function builder(){
    if(!selectWorkspace('agents',{focus:false}))return;
    const editor=$('agent-prompt');
    if(!editor || editor.disabled){notice('Finish the current task first.');return;}
    editor.focus();
    editor.scrollIntoView({block:'center'});
  }
  const row=node('div',undefined,'workspace-launch');
  const saved=node('button',undefined,'quiet');
  saved.type='button';
  saved.id='home-builds';
  saved.setAttribute('aria-haspopup','dialog');
  saved.append(uiIcon('projects',17),node('span','My builds'));
  saved.onclick=()=>{if(state.token&&!state.approval)openBuildShelf();};
  const pcs=node('button',undefined,'quiet'), add=node('button',undefined,'quiet');
  pcs.type=add.type='button';
  pcs.id='home-pcs';add.id='home-add-pc';
  pcs.setAttribute('aria-haspopup','dialog');add.setAttribute('aria-haspopup','dialog');
  pcs.append(uiIcon('computers',17),node('span','My PCs'));
  add.textContent='Add PC';
  pcs.onclick=()=>openComputerRoles();
  add.onclick=()=>window.addPC.open();
  const advisor=node('button',undefined,'quiet');
  advisor.type='button';
  advisor.id='home-advisor';
  advisor.title='Compare models and quantization for this computer';
  advisor.append(uiIcon('logo',17),node('span','Choose model'));
  advisor.onclick=()=>window.openModelAdvice();
  row.append(node('h3','Shortcuts'),advisor,pcs,add,saved);
  homeHero.append(row);
  const tools=node('div',undefined,'hub-actions');
  for(const [key,icon,title,detail] of [
    ['build','code','Build software','Write and check code'],
    ['mods','cube','Minecraft mods','Forge and Fabric recipes'],
    ['create','spark','Create image','Images, video and comics'],
    ['kits','projects','Start a project','3D scenes and templates'],
    ['ask','pages','Ask anywhere','Use text from any app'],
    ['server','share','Share with friends','Guest link and password']
  ]){
    const button=homeChoice('home-'+key,title,detail,icon,key==='build'?builder:()=>key==='create'?create.click():show(key));
    if(key!=='build')button.setAttribute('aria-haspopup','dialog');
    tools.append(button);
  }
  homeHero.append(tools);
})();
