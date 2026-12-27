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
  $('limit').value = String(scope?.limit || 10);
  if (scope?.persona && window.CHAT_PERSONAS.some(p=>p.id===scope.persona)) $('persona').value = scope.persona;
  else $('persona').selectedIndex = 0;
  $('relation').value = scope?.relation || '';
  $('style').value = scope?.style || '';
  $('user-goal').value = scope?.goal || '';
  $('user-draft').value = scope?.draft || '';
  $('generate').disabled = !scope;
  $('save').disabled = !active;
  renderPeerNote();
  renderReply();
}
function renderPeerNote() {
  const peer = selected();
  if (!active || !peer) {
    $('peer-note').textContent = '还没有会话：点“载入电脑当前对话”立即导入，或在收到通知后从列表选择。';
    return;
  }
  const scope = peer.session;
  const count = peer.messageCount || 0;
  const listening = Boolean(scope && scope.listenFrom > 0);
  $('peer-note').textContent = listening
    ? `${peer.kind} · 已累计 ${count} 条历史 · 增量监听中（请在 QQ/微信关闭该联系人免打扰，新消息会自动续写进历史）`
    : `${peer.kind} · 已累计 ${count} 条历史 · 监听已暂停（开启“持续接收新消息”并关闭该联系人免打扰后，新消息会持续增量记录）`;
}
let replySignature = '';
function renderReply() {
  renderPeerNote();
  const scope = selected()?.session;
  const contextCount = selected()?.messageCount || 0;
  $('generation').textContent = scope?.status || '保存后等待新消息，也可以手动生成。';
  const loading = /生成回复|准备生成|合并连续/.test(scope?.status || '');
  $('progress').hidden = !loading;
  if (scope && contextCount > 0 && !(scope.candidates || []).length && !loading)
    $('generation').textContent += ` · 已有 ${contextCount} 条上下文，可直接生成回复`;
  const coach = scope?.coaching || null;
  const coachLines = [];
  if (coach?.goal) coachLines.push(`本轮目的：${coach.goal}`);
  if (coach?.rewriteTip) coachLines.push(`话术改进：${coach.rewriteTip}`);
  if (coach?.dialogueGuide) coachLines.push(`对话引导：${coach.dialogueGuide}`);
  $('coaching').hidden = coachLines.length === 0;
  $('coaching').textContent = coachLines.join('\n');
  $('generate').disabled = !scope || loading;
  const signature = active + ':' + String(scope?.revision ?? '') + JSON.stringify(scope?.candidates || []);
  if (signature === replySignature) return;
  replySignature = signature;
  if (window.PersonalFrontendFold) $('results').querySelectorAll('[data-pf-fold]').forEach(el => window.PersonalFrontendFold.unmount(el));
  $('results').replaceChildren();
  (scope?.candidates || []).forEach((text, index) => {
    const article = document.createElement('article'), p = document.createElement('p'), button = document.createElement('button');
    article.dataset.pfFold = 'bubble-right';
    article.dataset.pfFoldVariant = String(index % 3);
    p.textContent = text; button.type = 'button'; button.textContent = '复制这条回复'; button.className = index === 0 ? 'primary' : 'secondary';
    button.addEventListener('click', () => {
      try { call('copy', {id: active, index, revision:scope.revision, text}); feedback('已复制，请确认联系人后粘贴并手动发送。'); }
      catch (error) { feedback(error.message); }
    });
    article.append(p, button); $('results').append(article);
  });
  if (window.PersonalFrontendFold) window.PersonalFrontendFold.mount($('results'));
}
let peerSignature = '';
function refresh() {
  if (document.hidden) return;
  try {
    snapshot = call('state');
    $('connection').textContent = !snapshot.granted ? '尚未授权通知访问 · 前往接入与设置' : snapshot.connected ? '本机接收服务已连接 · 仅处理已选择的会话' : '接收服务待系统唤醒 · 收到下一条新通知会自动连接，也可点“重新连接接收服务”';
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
    updateBridge();
    updateReleaseState();
    $('save').disabled=!active;
    $('setup-reminder').hidden = Boolean(snapshot.setupComplete || guideActive);
    if (!snapshot.guideSeen && !sessionStorageUnavailableOnce) { sessionStorageUnavailableOnce = true; openGuide(); }
    if (guideActive) updateGuide();
  } catch (error) { $('connection').textContent = error.message; $('save').disabled = true; }
}
let sessionStorageUnavailableOnce = false;
async function showView(view) {
  nextView = view; if (switching) return;
  switching = true;
  try {
    while (nextView) {
      const target = nextView; nextView = null;
      const swap = () => {
        for (const name of ['sessions','settings','guide']) $(name).hidden = name !== target;
        document.querySelectorAll('[data-view]').forEach(button => { if (button.dataset.view === target) button.setAttribute('aria-current','page'); else button.removeAttribute('aria-current'); });
        window.scrollTo(0,0);
        if (window.PersonalFrontendFold) window.PersonalFrontendFold.refresh();
      };
      if (window.PersonalFrontendTransition) {
        await window.PersonalFrontendTransition.play(swap);
        window.PersonalFrontendTransition.focus($(target).querySelector('h2'));
      } else {
        swap();
        const heading = $(target).querySelector('h2');
        if (heading) { heading.tabIndex = -1; heading.focus({preventScroll:true}); }
      }
    }
  } finally {
    switching = false;
  }
}
let lastHover = -Infinity;
function tick(event) {
  const button = event.target.closest('button');
  if (!button || button.disabled || button.closest('[hidden],[inert],[aria-disabled=true]') || !button.getClientRects().length || document.hidden || muted) return;
  if (event.type === 'pointerover') {
    if (event.pointerType !== 'mouse' || button.contains(event.relatedTarget)) return;
    const now = performance.now(); if (now - lastHover < 90) return; lastHover = now;
  }
  if (event.type === 'keydown' && !['Enter',' '].includes(event.key)) return;
  try {
    audio ||= new (window.AudioContext || window.webkitAudioContext)(); audio.resume().catch(()=>{});
    const t=audio.currentTime, oscillator=audio.createOscillator(), gain=audio.createGain();
    oscillator.type='sine'; oscillator.frequency.setValueAtTime(1100,t); oscillator.frequency.exponentialRampToValueAtTime(500,t+.018);
    gain.gain.setValueAtTime(.12,t); gain.gain.exponentialRampToValueAtTime(.001,t+.018);
    oscillator.connect(gain).connect(audio.destination); oscillator.start(t); oscillator.stop(t+.023);
  } catch (_) { /* Optional audio never controls the operation. */ }
}
['pointerover','click','keydown'].forEach(name => document.addEventListener(name,tick));
$('sound').onclick=()=>{try{const nextMuted=!muted;call('uiPrefs',{soundMuted:nextMuted});muted=nextMuted;$('sound').setAttribute('aria-pressed',String(!muted));$('sound').textContent=muted?'静':'♪';}catch(error){feedback(error.message);}};
const SCENES=[{id:'reading',short:'读',label:'纸上阅读'},{id:'workspace',short:'工',label:'效率工具'},{id:'studio',short:'夜',label:'暗色创作'},{id:'showcase',short:'漫',label:'创意漫志'}];
const themeBtn = $('theme-toggle');
if (themeBtn) {
  themeBtn.onclick = () => {
    const cur = document.documentElement.dataset.pfScene || 'reading';
    const next = SCENES[(SCENES.findIndex(s => s.id === cur) + 1) % SCENES.length];
    document.documentElement.dataset.pfScene = next.id;
    themeBtn.textContent = next.short;
    themeBtn.title = `切换场景配色（当前：${next.label}）`;
  };
}
document.querySelectorAll('[data-view]').forEach(button=>button.addEventListener('click',()=>{
  try {
    if (guideActive) { persistDraft(); call('guideLater'); leaveGuide(button.dataset.view); }
    else showView(button.dataset.view);
  } catch(error) { $('guide-error').textContent=error.message; }
}));
$('source').onchange=()=>{peerSignature='';active='';pendingPeer='';refresh();fillScope();persistDraft();};
$('peer').onchange=()=>{active=$('peer').value;fillScope();feedback('');persistDraft();};
for (const [id,action] of [['permission','permission'],['get-key','getKey']]) $(id).onclick=()=>{try{persistDraft();call(action);}catch(error){feedback(error.message);}};
$('rebind').onclick=()=>{try{call('rebind');feedback('已请求重新连接；若仍显示待唤醒，请在系统设置里关闭再打开本应用的通知访问。');setTimeout(refresh,800);}catch(error){feedback(error.message);}};
$('key-form').onsubmit=event=>{
  event.preventDefault(); try{call('key',{key:$('key').value.trim(),provider:$('model-provider').value,base:$('model-base').value.trim(),model:$('model-name').value.trim(),redact:$('model-redact').checked});$('key').value='';feedback('模型与密钥已加密保存；原会话无需重新配置。');refresh();}catch(error){feedback(error.message);}
};
$('scope-form').onsubmit=event=>{
  event.preventDefault();if(guideActive){$('guide-next').click();return;}if(busy)return;busy=true;
  try{
    validateScope();call('save',scopePayload());
    feedback('会话设置已保存；会从当前通知补齐已有上下文，补齐后可直接点“生成回复”。');refresh();
  }catch(error){feedback(error.message);}finally{busy=false;}
};
$('generate').onclick=()=>{try{call('generate',{id:active,goal:$('user-goal').value.trim(),draft:$('user-draft').value.trim()});feedback('已请求生成。');setTimeout(refresh,200);}catch(error){feedback(error.message);}};
$('clear-coach').onclick=()=>{$('user-goal').value='';$('user-draft').value='';feedback('已清空本轮目的与话术草稿。');};
function scopePayload() {
  return {id:active,source:$('source').value,dateFrom:$('from').value,dateTo:$('to').value,limit:Number($('limit').value),persona:$('persona').value,relation:$('relation').value,style:$('style').value,listen:$('listen').checked,auto:$('auto').checked,bridge:$('bridge-auto').checked};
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
window.addEventListener('pagehide',()=>{clearInterval(polling);clearTimeout(draftTimer);try{persistDraft();}catch(_){}audio?.close();if(window.PersonalFrontendFold)window.PersonalFrontendFold.destroy();});
fillScope();refresh();
if(window.PersonalFrontendFold)window.PersonalFrontendFold.mount();

function updateTransfer(){
  const targets=snapshot?.peers||[];const signature=JSON.stringify(targets.map(p=>[p.id,p.name]));
  if(signature!==targetSignature){targetSignature=signature;$('transfer-target').replaceChildren(option('','导入为独立会话（不接收通知）'),...targets.map(p=>option(p.id,`${p.platform==='qq'?'QQ':'微信'} · ${p.name} · ${p.id.slice(0,6)}`)));}
  $('transfer-target').value=active;
  const state=snapshot?.transfer;
  if(state) $('transfer-status').textContent=state.status||'尚未连接';
  $('transfer-pull').disabled=!!state?.busy;$('transfer-push').disabled=!!state?.busy||!selected()?.session;
  $('transfer-accept').disabled=!state?.packet;
}
let bridgeInitialized=false;
let bridgeImported='';
function updateBridge(){
  if(!bridgeInitialized){
    if(snapshot?.bridgeLink) $('bridge-link').value=snapshot.bridgeLink;
    $('bridge-auto').checked=snapshot?.bridgeAuto!==false;
    bridgeInitialized=true;
  }
  const state=snapshot?.transfer||{};
  if(state.importedId && state.importedId!==bridgeImported){
    bridgeImported=state.importedId;pendingPeer=state.importedId;peerSignature='';setTimeout(refresh,250);
  }
  $('bridge-status').textContent=state.importBusy?state.importStatus:(state.historyBusy?state.historyStatus:(state.importedId?state.importStatus:(state.historyStatus||(snapshot?.bridgeLink?'已保存电脑连接，等待同步':'尚未连接电脑'))));
  $('bridge-import').disabled=!!state.importBusy||!!state.historyBusy;
  $('bridge-sync').disabled=!!state.historyBusy||!!state.importBusy||!active;
  $('bridge-save').disabled=!!state.historyBusy;
}
$('bridge-import').onclick=()=>{
  try{
    const link=$('bridge-link').value.trim();
    if(!link)throw new Error('请先粘贴电脑生成的配对链接');
    call('bridgeSave',{link,auto:$('bridge-auto').checked});
    call('bridgeImportCurrent',{link});
    feedback('已请求载入电脑当前对话；完成后会自动切换到这个会话。');
    refresh();
  }catch(error){feedback(error.message);}
};
$('bridge-sync').onclick=()=>{
  try{
    const link=$('bridge-link').value.trim();
    if(!link)throw new Error('请先粘贴电脑生成的配对链接');
    call('bridgeSave',{link,auto:$('bridge-auto').checked});
    call('bridgeSync',{link,id:active});
    feedback('已请求从电脑同步当前会话历史；完成后会在下方显示补齐条数。');
    refresh();
  }catch(error){feedback(error.message);}
};
$('bridge-save').onclick=()=>{try{
  call('bridgeSave',{link:$('bridge-link').value.trim(),auto:$('bridge-auto').checked});
  feedback('电脑连接已保存在本机；以后选中同一联系人可直接同步。');
  refresh();
}catch(error){feedback(error.message);}};
$('bridge-forget').onclick=()=>{try{
  call('bridgeForget');$('bridge-link').value='';$('bridge-status').textContent='尚未连接电脑';
  feedback('已断开电脑连接；已同步的历史仍保留在手机。');
  refresh();
}catch(error){feedback(error.message);}};
$('bridge-link').onchange=()=>{try{
  call('bridgeSave',{link:$('bridge-link').value.trim(),auto:$('bridge-auto').checked});
}catch(error){feedback(error.message);}};
$('bridge-auto').onchange=()=>{try{
  call('bridgeSave',{link:$('bridge-link').value.trim(),auto:$('bridge-auto').checked});
}catch(error){feedback(error.message);}};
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

function updateReleaseState(){
  const info=snapshot?.update;
  if(!info)return;
  $('update-status').textContent=info.status||`当前版本 v${info.currentVersion||''}`;
  $('update-check').disabled=Boolean(info.busy);
  const url=info.apkUrl||info.releaseUrl||'';
  const show=Boolean(info.hasUpdate && url);
  $('update-download').hidden=!show;
  $('update-banner').hidden=!show;
  if(show){
    $('update-banner-text').textContent=`发现新版本 v${info.latestVersion}（当前 v${info.currentVersion}），可覆盖升级保留会话。`;
  }
}
$('update-check').onclick=()=>{try{call('checkUpdate');feedback('正在检查 GitHub 最新正式版…');setTimeout(refresh,400);}catch(error){feedback(error.message);}};
for(const id of ['update-download','update-banner-open'])$(id).onclick=()=>{
  try{
    const info=snapshot?.update||{};
    const url=info.apkUrl||info.releaseUrl||'';
    if(!url)throw new Error('暂无可下载的新版本链接');
    call('openUpdate',{url});
  }catch(error){feedback(error.message);}
};

$('transfer-target').onchange=()=>{active=$('transfer-target').value;pendingPeer='';const peer=selected();if(peer)$('source').value=peer.platform;peerSignature='';refresh();$('peer').value=active;fillScope();};
