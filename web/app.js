'use strict';
const $ = id => document.getElementById(id);
const state = { overview:null, chat:null, page:1, data:null, selected:null, detail:null, matchedVariant:null, tab:'context', sourceEvent:null, searchController:null, detailController:null, sourceController:null, referenceRequest:0 };
const number = n => new Intl.NumberFormat('zh-TW').format(n);
const day = value => (value ? value.replaceAll('-', '/') : '—');
const ruleLabels = {
  normalized_body:'不同版本的空白或換行格式略有差異',
  media_placeholder:'手機與電腦的媒體標記不同',
  self_withdrawal_label:'撤回標記的顯示文字不同',
  call_duration:'通話時間格式不同',
  missed_call:'未接來電格式不同',
  cancelled_call:'取消通話格式不同',
  unanswered_call:'未接聽格式不同',
  payment_display:'付款通知的顯示方式不同',
  payment_name_variant:'付款通知姓名不同，兩版原文均保留',
  album_details:'電腦版補充相簿名稱或項目數',
  file_name:'電腦版補充檔名',
  note_contents:'手機版保留記事本全文',
  group_call_label:'群組通話顯示方式不同',
  system_format:'系統事件格式不同',
  system_actor_variant:'系統事件發話者欄位不同',
  mention_name_variant:'提及姓名顯示不同，兩版原文均保留',
  location_precision_variant:'位置網址或座標精度不同，兩版原文均保留'
};
function element(tag, className, text) { const node=document.createElement(tag);if(className)node.className=className;if(text!==undefined)node.textContent=text;return node; }
function clear(node) { node.replaceChildren(); }
function avatarLabel(chat, all=false) {
  if (all) return '全';
  const label = String(chat.label || chat.chat_id || '?').trim();
  const ascii = label.match(/^[A-Za-z0-9]{1,2}/);
  if (ascii) return ascii[0].toUpperCase();
  return Array.from(label)[0] || '?';
}
function highlighted(node,text,terms=[]) {
  clear(node);
  if(!text){node.append(element('span','empty-body','原檔內容空白'));return;}
  const escaped=terms.filter(Boolean).map(t=>t.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'));
  if(!escaped.length){node.textContent=text;return;}
  const pattern=new RegExp(escaped.join('|'),'giu');let last=0;let match;
  while((match=pattern.exec(text))!==null){node.append(document.createTextNode(text.slice(last,match.index)),element('mark','',match[0]));last=match.index+match[0].length;}
  node.append(document.createTextNode(text.slice(last)));
}
async function api(path,params={},signal) {
  const response=await fetch(path+'?'+new URLSearchParams(params),{signal,cache:'no-store'});
  const data=await response.json();if(!response.ok)throw new Error(data.error||'暫時無法讀取，請稍後再試。');return data;
}
function toast(text){$('toast').textContent=text;$('toast').hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('toast').hidden=true,2300);}
function showError(error){$('formError').textContent=error.message;$('formError').hidden=false;}
function setHash(message){const hash=message?'#'+new URLSearchParams({message:message.local_id,version:state.overview.archive_version}):'';history.replaceState(null,'',location.pathname+hash);}
function chatButton(chat,all=false){
  const button=element('button','chat-button');button.type='button';button.dataset.chat=chat.chat_id;
  const avatar=element('span','chat-avatar',avatarLabel(chat,all));avatar.setAttribute('aria-hidden','true');
  button.append(avatar,element('span','chat-name',chat.label),element('span','chat-count',number(chat.message_count)));
  button.setAttribute('aria-label',chat.label+'，'+number(chat.message_count)+'則');button.addEventListener('click',()=>chooseChat(chat.chat_id));return button;
}
function renderChats(){
  clear($('chatList'));for(const chat of state.overview.chats)$('chatList').append(chatButton(chat));
  const wrap=element('div','all-chats');wrap.append(chatButton({chat_id:'all',label:'全部對象',message_count:state.overview.message_count},true));$('chatList').append(wrap);
  $('chatCount').textContent=state.overview.chat_count;$('archiveCount').textContent=number(state.overview.message_count)+'則・'+state.overview.source_count+'份來源';
}
function chooseChat(id,search=true){
  state.chat=id;state.page=1;document.querySelectorAll('.chat-button').forEach(b=>{b.classList.toggle('active',b.dataset.chat===id);b.setAttribute('aria-pressed',String(b.dataset.chat===id));});
  const c=state.overview.chats.find(c=>c.chat_id===id);
  $('pageTitle').textContent=c?c.label+'的對話':'搜尋全部對象';
  $('pageSubtitle').textContent=c?`${day(c.first_date)} — ${day(c.last_date)} · ${number(c.message_count)}則${c.kind==='group'?'群組紀錄':'對話紀錄'}`:'跨對象搜尋時，每筆結果仍保留所屬聊天室與原始來源。';
  if(search)runSearch();
}
function closeDetail(resetHash=true,preserveReference=false){
  if(!preserveReference)state.referenceRequest++;
  state.detailController?.abort();state.sourceController?.abort();state.selected=null;state.detail=null;state.sourceEvent=null;
  document.body.classList.remove('detail-mode');$('detailContent').hidden=true;$('detailEmpty').hidden=false;document.querySelectorAll('.result-card').forEach(b=>b.classList.remove('selected'));if(resetHash)setHash(null);
}
function loading(node,label){clear(node);const row=element('div','loading-row');row.append(element('span','spinner'),document.createTextNode(label));node.append(row);}
async function runSearch(page=1,fromReference=false){
  if(!fromReference)state.referenceRequest++;
  $('formError').hidden=true;
  if(!state.chat){showError(new Error('請先在左側選擇要查詢的對象。'));return;}
  const start=$('startDate').value,end=$('endDate').value;
  if(start&&end&&start>end){showError(new Error('開始日期不能晚於結束日期。'));return;}
  state.page=page;state.searchController?.abort();const controller=new AbortController();state.searchController=controller;closeDetail(true,true);
  $('searchButton').disabled=true;$('results').setAttribute('aria-busy','true');$('pagination').hidden=true;$('resultsTitle').textContent='正在查詢';$('resultsMeta').textContent='';loading($('results'),'搜尋原始版本…');
  try{
    const data=await api('/api/search',{chat:state.chat,q:$('keyword').value,start,end,order:$('sortOrder').value,page,limit:40},controller.signal);
    if(state.searchController!==controller)return;
    if(data.archive_version!==state.overview.archive_version)throw new Error('資料版本已變更，請重新載入頁面。');
    state.data=data;renderResults();
  }catch(error){if(error.name!=='AbortError'){showError(error);clear($('results'));$('resultsTitle').textContent='查詢未完成';}}
  finally{if(state.searchController===controller&&!controller.signal.aborted){$('searchButton').disabled=false;$('results').setAttribute('aria-busy','false');}}
}
function renderResults(){
  const data=state.data;clear($('results'));$('resultsTitle').textContent='找到 '+number(data.total)+' 則紀錄';$('resultsMeta').textContent=data.terms.length?'搜尋各版原文':'依日期瀏覽';
  if(!data.results.length){const empty=element('div','empty-state');empty.append(element('h3','','沒有符合的紀錄'),element('p','','試著縮短關鍵字，或放寬日期範圍。'));$('results').append(empty);return;}
  data.results.forEach(item=>{
    const card=element('button','result-card');card.type='button';card.id='result-'+item.id;card.dataset.message=item.local_id;
    card.setAttribute('aria-label',item.chat_label+' '+item.date+' '+item.time+' '+(item.matched_sender||'系統訊息')+'，查看前後文及來源');
    const top=element('span','result-top'),speaker=element('span','result-speaker',item.matched_sender||'系統訊息');
    if(state.chat==='all')speaker.append(element('span','chat-pill',item.chat_label));
    top.append(speaker,element('span','result-date',day(item.date)+' '+item.time));
    const body=element('span','result-body');highlighted(body,item.excerpt,data.terms);
    const bottom=element('span','result-bottom'),sources=element('span','result-sources');(item.source_kinds||[]).forEach(kind=>sources.append(element('span','source-chip',kind)));
    bottom.append(sources,element('span','result-arrow','↗'));card.append(top,body,bottom);card.addEventListener('click',()=>openDetail(item.local_id,item.matched_variant_id));$('results').append(card);
  });
  $('pagination').hidden=false;$('pageLabel').textContent=`${data.page} / ${data.pages} 頁`;$('prevPage').disabled=data.page<=1;$('nextPage').disabled=data.page>=data.pages;
}
async function openDetail(id,matchedVariant=null,fromReference=false){
  if(!fromReference)state.referenceRequest++;
  state.detailController?.abort();state.sourceController?.abort();state.detailController=new AbortController();state.selected=id;state.matchedVariant=matchedVariant;state.detail=null;state.sourceEvent=null;
  document.body.classList.add('detail-mode');$('detailEmpty').hidden=true;$('detailContent').hidden=false;$('detailChat').textContent='讀取對話';$('detailDate').textContent='';$('messageReference').textContent='';loading($('contextMessages'),'載入前後文…');clear($('sourceChoices'));clear($('sourceContent'));clear($('matchedVersion'));$('matchedVersion').hidden=true;
  document.querySelectorAll('.result-card').forEach(b=>b.classList.toggle('selected',b.dataset.message===id));setTab('context');
  const count=$('contextSize').value;
  try{
    const data=await api('/api/message',{id,version:state.overview.archive_version,before:count,after:count},state.detailController.signal);
    if(state.selected!==id)return;state.detail=data;renderDetail();setHash(data.message);
    if(innerWidth<=960)$('detailPanel').scrollIntoView({block:'start',behavior:'smooth'});
  }catch(error){if(error.name!=='AbortError'&&state.selected===id){clear($('contextMessages'));$('contextMessages').append(element('p','error-text',error.message));}}
}
function renderDetail(){
  const data=state.detail,m=data.message,terms=state.data?.terms||[];
  $('detailChat').textContent=m.chat_label;$('detailDate').textContent=day(m.date)+' '+m.time;$('messageReference').textContent=m.local_id+' · '+m.archive_version;
  $('orderNotice').hidden=!m.order_status;clear($('contextMessages'));
  let currentDay='';
  data.context.forEach(item=>{
    if(item.date!==currentDay){currentDay=item.date;$('contextMessages').append(element('div','context-day',day(item.date)));}
    const row=element('article','context-item'+(item.local_id===m.local_id?' focused':''));
    const meta=element('div','context-meta');meta.append(element('strong','',item.sender||'系統訊息'),element('span','',item.time));if(item.local_id===m.local_id)meta.append(element('span','focus-label','選取訊息'));
    const body=element('div','context-body');highlighted(body,item.original_body,item.local_id===m.local_id?terms:[]);row.append(meta,body);$('contextMessages').append(row);
  });
  const hit=data.variants.find(v=>v.id===state.matchedVariant);
  $('matchedVersion').hidden=!(hit&&hit.id!==m.primary_variant_id);
  if(hit&&hit.id!==m.primary_variant_id){clear($('matchedVersion'));$('matchedVersion').className='matched-version';const body=element('pre');highlighted(body,hit.body,terms);$('matchedVersion').append(element('div','caption','搜尋命中的來源版本 · '+hit.sources.join('、')),body);}
  clear($('sourceChoices'));
  data.sources.forEach(source=>{const button=element('button','source-choice',source.kind_label+' · '+source.source_id);button.type='button';button.dataset.event=source.event_id;button.addEventListener('click',()=>loadSource(source.event_id));$('sourceChoices').append(button);});
  clear($('notesContent'));
  const labels=m.rules.filter(r=>ruleLabels[r]).map(r=>ruleLabels[r]);
  if(labels.length){const list=element('ul');labels.forEach(label=>list.append(element('li','',label)));$('notesContent').append(list);}
  if(m.editorial_notes)$('notesContent').append(element('div','',m.editorial_notes));
  if(!labels.length&&!m.editorial_notes)$('notesContent').append(element('p','muted','這則沒有額外的整併註記；各版原文仍可在「原始來源與版本」核對。'));
  const firstSource=(hit?data.sources.find(s=>s.variant_id===hit.id):null)||data.sources[0];if(firstSource)loadSource(firstSource.event_id);
  requestAnimationFrame(()=>{$('contextMessages').querySelector('.focused')?.scrollIntoView({block:'nearest'});});
}
function setTab(tab){
  state.tab=tab;document.querySelectorAll('[data-tab]').forEach(b=>b.setAttribute('aria-selected',String(b.dataset.tab===tab)));
  $('contextView').hidden=tab!=='context';$('sourcesView').hidden=tab!=='sources';$('notesView').hidden=tab!=='notes';
}
async function loadSource(eventId){
  state.sourceController?.abort();state.sourceController=new AbortController();state.sourceEvent=eventId;
  document.querySelectorAll('.source-choice').forEach(b=>b.classList.toggle('active',b.dataset.event===eventId));loading($('sourceContent'),'核對原始片段…');
  const messageId=state.selected;
  try{
    const source=await api('/api/source',{event:eventId},state.sourceController.signal);
    if(state.sourceEvent!==eventId||state.selected!==messageId)return;
    clear($('sourceContent'));const info=element('div','source-info');info.append(element('strong','',source.filename));
    const facts=element('div','source-facts');facts.append(element('span','',source.kind_label+' · '+source.event_id),element('span','',`原始行 ${source.line_start}–${source.line_end}`));info.append(facts);
    if(state.overview.allow_download){const download=element('a','source-download','下載此來源的原始TXT');download.href='/api/download?'+new URLSearchParams({source:source.source_id});info.append(download);}
    info.append(element('div','source-sha','片段 SHA256 '+source.raw_sha256));
    const original=element('div','source-original');highlighted(original,source.body,state.data?.terms||[]);
    const raw=element('div','raw-lines');source.lines.forEach(line=>{const row=element('div','raw-line'+(line.selected?' selected':''));row.append(element('span','line-number',String(line.number)),element('span','line-content',line.text||' '));raw.append(row);});
    $('sourceContent').append(info,element('h3','source-caption','這個來源的原文'),original,element('h3','source-caption','原始匯出行（含附近行）'),raw,element('div','source-sha',`位元組範圍 ${source.byte_start}–${source.byte_end}（右界不包含）`));
  }catch(error){if(error.name!=='AbortError'&&state.sourceEvent===eventId){clear($('sourceContent'));$('sourceContent').append(element('p','error-text',error.message));}}
}
async function copyReference(){
  if(!state.detail)return;const d=state.detail,m=d.message;const variant=d.variants.find(v=>v.id===state.matchedVariant)||d.variants.find(v=>v.id===m.primary_variant_id);const sources=d.sources.filter(s=>s.variant_id===variant.id);
  const value=`【LINE對話原文】${m.chat_label}｜${m.date} ${m.time}\n發話者：${variant.sender||'系統訊息'}\n${variant.body}\n\n引用：${m.archive_version} / ${m.local_id}\n來源：${sources.map(s=>`${s.kind_label} ${s.source_id} ${s.filename} 第${s.line_start}–${s.line_end}行`).join('\n')}\n`;
  try{await navigator.clipboard.writeText(value);toast('已複製原文與來源引用');}catch(error){toast('瀏覽器未允許複製，請在原文區選取複製。');}
}
$('searchForm').addEventListener('submit',event=>{event.preventDefault();runSearch();});
$('clearFilters').addEventListener('click',()=>{$('keyword').value='';$('startDate').value='';$('endDate').value='';$('sortOrder').value='newest';if(state.chat)runSearch();});
$('sortOrder').addEventListener('change',()=>{if(state.chat)runSearch();});
$('prevPage').addEventListener('click',()=>runSearch(state.page-1));$('nextPage').addEventListener('click',()=>runSearch(state.page+1));
$('closeDetail').addEventListener('click',()=>closeDetail());$('contextSize').addEventListener('change',()=>{if(state.selected)openDetail(state.selected,state.matchedVariant);});
document.querySelectorAll('[data-tab]').forEach(button=>button.addEventListener('click',()=>setTab(button.dataset.tab)));
$('copyReference').addEventListener('click',copyReference);
document.addEventListener('keydown',event=>{if(event.key==='Escape')closeDetail();if(event.key==='/'&&!['INPUT','TEXTAREA','SELECT'].includes(document.activeElement.tagName)){event.preventDefault();$('keyword').focus();}});
async function restoreReference(){
  if(!state.overview)return;
  const ticket=++state.referenceRequest,hash=new URLSearchParams(location.hash.slice(1)),id=hash.get('message'),version=hash.get('version');
  if(!id){closeDetail(false,true);return;}
  if(version&&version!==state.overview.archive_version){closeDetail(false);showError(new Error('這個引用屬於另一個資料版本，請重新搜尋。'));return;}
  const chat=id.split(':')[0];
  if(!state.overview.chats.some(c=>c.chat_id===chat)){closeDetail(false);showError(new Error('引用的聊天室不存在。'));return;}
  $('keyword').value='';$('startDate').value='';$('endDate').value='';$('sortOrder').value='newest';
  chooseChat(chat,false);await runSearch(1,true);
  if(ticket===state.referenceRequest)await openDetail(id,null,true);
}
window.addEventListener('hashchange',restoreReference);
(async()=>{
  try{state.overview=await api('/api/overview');renderChats();await restoreReference();}
  catch(error){showError(error);$('archiveCount').textContent='資料庫尚未就緒';}
})();
