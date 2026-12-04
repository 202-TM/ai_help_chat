'use strict';
const $ = id => document.getElementById(id);
let targetSignature='';
let snapshot = null, active = '', switching = false, nextView = null, busy = false, muted = false, audio;
let guideActive = false, guideStep = 0, restored = false, pendingPeer = '', initialDraft = null, draftTimer;
const call = (action, payload = {}) => {
  if (!window.Native) throw new Error('此页面需在 Android 安装版中运行；浏览器预览不接收消息。');
  const value = JSON.parse(Native.call(action, JSON.stringify(payload)));
  if (!value.ok) throw new Error(value.error || '操作失败，请重试');
  return value;
};
function feedback(text) { $('feedback').textContent = text; }
function option(value, text) { const el = document.createElement('option'); el.value = value; el.textContent = text; return el; }
const providers=window.CHAT_PROVIDERS;
$('model-provider').replaceChildren(...providers.map(p=>option(p.id,p.label)));
function fillModel(config) {
  const entry=providers.find(p=>p.id===config?.provider)||providers[0];
  $('model-provider').value=entry.id;$('model-base').value=config?.base||entry.base;
  $('model-base').readOnly=!entry.id.startsWith('custom_');$('model-name').value=config?.model||entry.model;
  $('model-redact').checked=config?.redact!==false;
}
$('model-provider').onchange=()=>{fillModel({provider:$('model-provider').value});$('key').value='';};
$('limit').replaceChildren(...Array.from({length:28},(_,i)=>option(String(i+3),String(i+3))));$('limit').value='10';
$('persona').replaceChildren(...window.CHAT_PERSONAS.map(persona => option(persona.id, persona.label)));
function selected() { return snapshot?.peers.find(peer => peer.id === active); }
function fillScope() {
  const scope = selected()?.session;
  const day = value => new Date(value + 8*3600000).toISOString().slice(0,10);
  $('from').value = scope?.dateFrom || day(Date.now()-29*86400000);
  $('to').value = scope?.dateTo || day(Date.now());
  $('listen').checked = scope ? scope.listenFrom > 0 : true;
  $('auto').checked = scope?.auto || false;
  const imported=active.startsWith('import:');$('listen').disabled=imported;$('auto').disabled=imported;
  if(imported){$('listen').checked=false;$('auto').checked=false;}
  $('limit').value = String(scope?.limit || 10);
  if (scope?.persona && window.CHAT_PERSONAS.some(p=>p.id===scope.persona)) $('persona').value = scope.persona;
  else $('persona').selectedIndex = 0;
  $('relation').value = scope?.relation || '';
  $('style').value = scope?.style || '';
  $('generate').disabled = !scope;
  $('save').disabled = !active;
  $('peer-note').textContent = active.startsWith('import:') ? '此会话只有导入的上下文，可直接生成；若要接收新消息，请将内容导入真实通知会话，不能在此开启监听。' : active ? `${selected().kind} · 独立通知身份 ${active.slice(0,8)}；同名会话分别配置。` : '等待通知；没有通知就无法建立可选择的会话列表。';
  renderReply();
}
let replySignature = '';
function renderReply() {
  const scope = selected()?.session;
  $('generation').textContent = scope?.status || '保存后等待新消息，也可以手动生成。';
  const loading = /生成回复|准备生成|合并连续/.test(scope?.status || '');
  $('progress').hidden = !loading;
  $('generate').disabled = !scope || loading;
  const signature = active + ':' + String(scope?.revision ?? '') + JSON.stringify(scope?.candidates || []);
  if (signature === replySignature) return;
  replySignature = signature;
  $('results').replaceChildren();
  (scope?.candidates || []).forEach((text, index) => {
    const article = document.createElement('article'), p = document.createElement('p'), button = document.createElement('button');
    p.textContent = text; button.textContent = '复制这条回复'; button.className = 'secondary';
    button.addEventListener('click', () => {
      try { call('copy', {id: active, index, revision:scope.revision, text}); feedback('已复制，请确认联系人后粘贴并手动发送。'); }
      catch (error) { feedback(error.message); }
    });
    article.append(p, button); $('results').append(article);
  });
}
let peerSignature = '';
function refresh() {
  if (document.hidden) return;
  try {
    snapshot = call('state');
    $('connection').textContent = !snapshot.granted ? '尚未授权通知访问 · 前往接入与设置' : snapshot.connected ? '本机接收服务已连接 · 仅处理已选择的会话' : '通知接收服务已断开 · 重新授权或检查系统后台限制';
    $('apps').textContent = `QQ：${snapshot.qqInstalled ? '已安装' : '未检测到'} / 微信：${snapshot.wechatInstalled ? '已安装' : '未检测到'}`;
    $('key-status').textContent = snapshot.model?.error || (snapshot.hasKey ? '密钥已加密保存，无需重新填写。' : '尚无可用密钥，请填写后保存。');
    if (!restored) {
      restored = true; fillModel(snapshot.model);
      muted=Boolean(snapshot.soundMuted);$('sound').setAttribute('aria-pressed',String(!muted));$('sound').textContent=muted?'静':'♪';
      initialDraft = snapshot.draft || {};
      pendingPeer = snapshot.setupComplete ? (snapshot.activePeer || '') : (initialDraft.id || snapshot.activePeer || '');
      const savedSource=snapshot.setupComplete?snapshot.peers.find(peer=>peer.id===pendingPeer)?.session?.source||initialDraft.source:initialDraft.source;
      if (['all','qq','wechat'].includes(savedSource)) $('source').value = savedSource;
      guideStep = Math.max(0, Math.min(3, Number(initialDraft.step || 0)));
      if (!snapshot.setupComplete) restoreDraft(initialDraft);
    }
    const peers = snapshot.peers.filter(peer => $('source').value === 'all' || peer.platform === $('source').value);
    if (pendingPeer && peers.some(peer => peer.id === pendingPeer)) {
      active = pendingPeer; pendingPeer = ''; fillScope();
      if (!snapshot.setupComplete) restoreDraft(initialDraft || {});
    }
    const signature = JSON.stringify(peers.map(peer => [peer.id, peer.name, peer.platform]));
    if (signature !== peerSignature) {
      peerSignature = signature;
      $('peer').replaceChildren(option('', '请选择一个会话'), ...peers.map(peer => option(peer.id, `${peer.platform === 'qq' ? 'QQ' : '微信'} · ${peer.name} · ${peer.id.slice(0,6)}`)));
      $('peer').value = peers.some(peer => peer.id === active) ? active : '';
      if (!$('peer').value && active) { active = ''; fillScope(); }
    }
    renderReply();
    updateTransfer();
    $('save').disabled=!active;
    $('setup-reminder').hidden = Boolean(snapshot.setupComplete || guideActive);
    if (!snapshot.guideSeen && !sessionStorageUnavailableOnce) { sessionStorageUnavailableOnce = true; openGuide(); }
    if (guideActive) updateGuide();
  } catch (error) { $('connection').textContent = error.message; $('save').disabled = true; }
}
let sessionStorageUnavailableOnce = false;
const mask = $('transition');
for (let i=0;i<112;i++) mask.append(document.createElement('span'));
async function showView(view) {
  nextView = view; if (switching) return;
  switching = true;
  const previousInert=document.body.inert, previousOverflow=document.documentElement.style.overflow;
  let focusTarget=null;
  document.body.inert=true;document.documentElement.style.overflow='hidden';
  try {
    while (nextView) {
      const target = nextView; nextView = null;
      const delay = matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 200;
      mask.classList.add('cover'); if (delay) await new Promise(resolve => setTimeout(resolve, delay));
      for (const name of ['sessions','settings','guide']) $(name).hidden = name !== target;
      document.querySelectorAll('[data-view]').forEach(button => { if (button.dataset.view === target) button.setAttribute('aria-current','page'); else button.removeAttribute('aria-current'); });
      window.scrollTo(0,0);focusTarget=$(target).querySelector('h2');focusTarget.tabIndex=-1;
      mask.classList.remove('cover'); if (delay) await new Promise(resolve => setTimeout(resolve, delay));
    }
  } finally {
    switching=false;mask.classList.remove('cover');document.body.inert=previousInert;
    document.documentElement.style.overflow=previousOverflow;
    if(!previousInert)focusTarget?.focus({preventScroll:true});
  }
}
let lastSound = 0;
function tick(event) {
  const button = event.target.closest('button');
  if (!button || button.disabled || button.hidden || !button.getClientRects().length || document.hidden || muted) return;
  if (event.type === 'keydown' && !['Enter',' '].includes(event.key)) return;
  const now = performance.now(); if (now-lastSound<90) return; lastSound=now;
  try {
    audio ||= new (window.AudioContext || window.webkitAudioContext)(); audio.resume().catch(()=>{});
    const t=audio.currentTime, oscillator=audio.createOscillator(), gain=audio.createGain();
    oscillator.type='sine'; oscillator.frequency.setValueAtTime(1100,t); oscillator.frequency.exponentialRampToValueAtTime(500,t+.018);
    gain.gain.setValueAtTime(.045,t); gain.gain.exponentialRampToValueAtTime(.0001,t+.018);
    oscillator.connect(gain).connect(audio.destination); oscillator.start(t); oscillator.stop(t+.023);
  } catch (_) { /* Optional audio never controls the operation. */ }
}
['pointerover','click','keydown'].forEach(name => document.addEventListener(name,tick));
$('sound').onclick=()=>{try{const nextMuted=!muted;call('uiPrefs',{soundMuted:nextMuted});muted=nextMuted;$('sound').setAttribute('aria-pressed',String(!muted));$('sound').textContent=muted?'静':'♪';}catch(error){feedback(error.message);}};
document.querySelectorAll('[data-view]').forEach(button=>button.addEventListener('click',()=>{
  try {
    if (guideActive) { persistDraft(); call('guideLater'); leaveGuide(button.dataset.view); }
    else showView(button.dataset.view);
  } catch(error) { $('guide-error').textContent=error.message; }
}));
$('source').onchange=()=>{peerSignature='';active='';pendingPeer='';refresh();fillScope();persistDraft();};
$('peer').onchange=()=>{active=$('peer').value;fillScope();feedback('');persistDraft();};
for (const [id,action] of [['permission','permission'],['get-key','getKey']]) $(id).onclick=()=>{try{persistDraft();call(action);}catch(error){feedback(error.message);}};
$('key-form').onsubmit=event=>{
  event.preventDefault(); try{call('key',{key:$('key').value.trim(),provider:$('model-provider').value,base:$('model-base').value.trim(),model:$('model-name').value.trim(),redact:$('model-redact').checked});$('key').value='';feedback('模型与密钥已加密保存；原会话无需重新配置。');refresh();}catch(error){feedback(error.message);}
};
$('scope-form').onsubmit=event=>{
  event.preventDefault();if(guideActive){$('guide-next').click();return;}if(busy)return;busy=true;
  try{
    validateScope();call('save',scopePayload());
    feedback('会话设置已保存，接下来只等待这个会话的新消息。');refresh();
  }catch(error){feedback(error.message);}finally{busy=false;}
};
$('generate').onclick=()=>{try{call('generate',{id:active});feedback('已请求生成。');setTimeout(refresh,200);}catch(error){feedback(error.message);}};
function scopePayload() {
  return {id:active,source:$('source').value,dateFrom:$('from').value,dateTo:$('to').value,limit:Number($('limit').value),persona:$('persona').value,relation:$('relation').value,style:$('style').value,listen:$('listen').checked,auto:$('auto').checked};
}
function restoreDraft(draft) {
  for (const [name,id] of [['dateFrom','from'],['dateTo','to'],['persona','persona'],['relation','relation'],['style','style'],['limit','limit']]) {
    if (draft[name] !== undefined && draft[name] !== '') $(id).value = String(draft[name]);
  }
  if (typeof draft.listen === 'boolean') $('listen').checked = draft.listen;
  if (typeof draft.auto === 'boolean') $('auto').checked = draft.auto;
}
function persistDraft() {
  if (!guideActive) return;
  call('setupDraft',{...scopePayload(),step:guideStep});
}
function validateScope() {
  if (!active || !selected()) { $('peer').focus(); throw new Error('请选择一个 QQ / 微信联系人或群。还没有列表时，请让对方发送一条显示内容的通知后继续。'); }
  if (!$('from').value || !$('to').value || $('from').value > $('to').value) { $('from').focus(); throw new Error('请填写有效的起止日期，开始日期不能晚于结束日期。'); }
  if ($('auto').checked && !$('listen').checked) { $('listen').focus(); throw new Error('自动生成需要持续接收新消息；请开启监听或改为手动生成。'); }
}
function updateGuide() {
  const names=['授权消息接收','配置模型密钥','配置会话与表达','确认并开始使用'];
  $('guide-progress').textContent=`${guideStep+1} / 4 · ${names[guideStep]}`;
  for (const [index,id] of ['guide-permission','guide-model','guide-session','guide-review'].entries()) $(id).hidden=index!==guideStep;
  $('guide-back').hidden=guideStep===0;
  $('guide-next').textContent=guideStep===3?'保存并开始使用':'保存并下一步';
  if (guideStep===3) {
    const persona=$('persona').selectedOptions[0]?.textContent || '自然本音';
    $('guide-summary').textContent=`通知：${snapshot?.granted&&snapshot?.connected?'已授权并连接':'尚未连接'}
模型密钥：${snapshot?.hasKey?'已保存':'待填写'}
会话：${selected()?.name || '未选择'}
初始历史：${$('from').value} 至 ${$('to').value}
上下文：最近 ${$('limit').value} 条
人格：${persona}
风格：${$('style').value || '沿用自然表达'}
新消息：${$('listen').checked?'持续接收':'暂停'}
生成方式：${$('auto').checked?'自动生成':'手动生成'}`;
  }
}
function openGuide() {
  if (snapshot?.setupComplete) guideStep=0;
  guideActive=true;
  $('guide-permission').append($('permission-card'));
  $('guide-model').append($('model-card'));
  $('guide-session').append($('source-fields'),$('scope-form'));
  $('save').hidden=true;$('setup-reminder').hidden=true;
  updateGuide();showView('guide');
}
function leaveGuide(view='sessions') {
  $('permission-home').append($('permission-card'));
  $('model-home').append($('model-card'));
  $('source-home').append($('source-fields'));
  $('scope-home').append($('scope-form'));
  $('save').hidden=false;guideActive=false;
  showView(view);refresh();
}
$('guide-reopen').onclick=openGuide;
$('resume-guide').onclick=openGuide;
$('guide-back').onclick=()=>{try{guideStep=Math.max(0,guideStep-1);persistDraft();updateGuide();$('guide-error').textContent='';window.scrollTo(0,0);}catch(error){$('guide-error').textContent=error.message;}};
$('guide-next').onclick=()=>{
  if(busy)return;busy=true;$('guide-next').disabled=true;
  try {
    snapshot=call('state');
    if(guideStep===0 && (!snapshot.granted || !snapshot.connected)) throw new Error('请先在本页打开系统通知授权；返回后等待显示“接收服务已连接”，再继续。');
    if(guideStep===1){
      if($('key').value.trim()||snapshot.hasKey){call('key',{key:$('key').value.trim(),provider:$('model-provider').value,base:$('model-base').value.trim(),model:$('model-name').value.trim(),redact:$('model-redact').checked});$('key').value='';snapshot=call('state');}
      if(!snapshot.hasKey){$('key').focus();throw new Error('请在本页填写并保存所选模型的 API Key。已有可用密钥时可以直接继续。');}
    }
    if(guideStep>=2)validateScope();
    if(guideStep===3){
      if(!snapshot.hasKey || !snapshot.granted || !snapshot.connected) throw new Error('密钥或消息接收尚未就绪，请返回对应步骤完成配置。');
      call('save',scopePayload());
      call('guideDone',{id:active});
      leaveGuide();feedback('配置已完成，已进入所选会话。接下来收到新消息即可按你的设置生成回复。');
    } else {
      guideStep++;persistDraft();updateGuide();$('guide-error').textContent='';window.scrollTo(0,0);
      $('guide-title').tabIndex=-1;$('guide-title').focus({preventScroll:true});
    }
  }catch(error){$('guide-error').textContent=error.message;}
  finally{busy=false;$('guide-next').disabled=false;}
};
$('guide-later').onclick=()=>{try{persistDraft();call('guideLater');leaveGuide();feedback('进度已保留；点“继续配置”即可接着完成。');}catch(error){$('guide-error').textContent=error.message;}};
for(const id of ['from','to','limit','persona','relation','style','listen','auto']) {
  $(id).addEventListener('input',()=>{clearTimeout(draftTimer);draftTimer=setTimeout(()=>{try{persistDraft();}catch(error){$('guide-error').textContent=error.message;}},250);});
}

document.addEventListener('visibilitychange',()=>{if(document.hidden){try{persistDraft();}catch(_){}audio?.suspend();}else refresh();});
const polling=setInterval(refresh,1500);
window.addEventListener('pagehide',()=>{clearInterval(polling);clearTimeout(draftTimer);try{persistDraft();}catch(_){}audio?.close();mask.classList.remove('cover');});
fillScope();refresh();

function updateTransfer(){
  const targets=snapshot?.peers||[];const signature=JSON.stringify(targets.map(p=>[p.id,p.name]));
  if(signature!==targetSignature){targetSignature=signature;$('transfer-target').replaceChildren(option('','导入为独立会话（不接收通知）'),...targets.map(p=>option(p.id,`${p.platform==='qq'?'QQ':'微信'} · ${p.name} · ${p.id.slice(0,6)}`)));}
  $('transfer-target').value=active;
  const state=snapshot?.transfer;
  if(state) $('transfer-status').textContent=state.status||'尚未连接';
  $('transfer-pull').disabled=!!state?.busy;$('transfer-push').disabled=!!state?.busy||!selected()?.session;
  $('transfer-accept').disabled=!state?.packet;
}
$('transfer-export').onclick=()=>{try{
  const result=call('transferExport',{id:active});$('transfer-json').value=JSON.stringify(result.packet,null,2);
  feedback('已准备当前会话的设置与最多 500 条上下文，不包含密钥。请仅分享给信任的设备。');
}catch(error){feedback(error.message);}};
function applyPacket(packet){
  if(!$('transfer-confirm').checked)throw new Error('请先确认已核对接收对象；导入会替换其日期、人格和参考条数，并暂停监听与自动生成。');
  const result=call('transferImport',{packet,id:active});pendingPeer=result.id;$('source').value=packet.session.platform;peerSignature='';refresh();fillScope();
  $('transfer-confirm').checked=false;feedback('已导入并暂停自动生成。请检查范围、开启监听后保存；不会因导入调用模型。');
}
$('transfer-import').onclick=()=>{try{applyPacket(JSON.parse($('transfer-json').value));}catch(error){feedback(error.message);}};
$('transfer-accept').onclick=()=>{try{applyPacket(snapshot.transfer.packet);}catch(error){feedback(error.message);}};
for(const [id,action] of [['transfer-pull','lanPull'],['transfer-push','lanPush']])$(id).onclick=()=>{
  try{call(action,{link:$('transfer-link').value.trim(),id:active});refresh();}catch(error){feedback(error.message);}
};

$('mark-replied').onclick=()=>{try{call('markReplied',{id:active});refresh();feedback('已清除候选和待生成任务；没有发送消息。');}catch(error){feedback(error.message);}};

$('transfer-target').onchange=()=>{active=$('transfer-target').value;pendingPeer='';const peer=selected();if(peer)$('source').value=peer.platform;peerSignature='';refresh();$('peer').value=active;fillScope();};
