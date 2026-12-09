'use strict'
const $ = id => document.getElementById(id)
const esc = s => String(s ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const enc = encodeURIComponent
const statusNames = {running:'运行中',queued:'等待中',ready:'已就绪',done:'已完成',paused:'已暂停',cancelled:'已取消',interrupted:'中断',error:'失败'}
const levels = ['正常','轻微','警告','严重']
const audioNames = {clips:'正式',previews:'试听',retries:'候选'}
const clock = ms => new Date(ms).toISOString().slice(11,23)
const key = t => enc(t.name)+'/'+t.lang
const busy = t => t && ['queued','running'].includes(t.status)
const file = (t,kind,index=0)=>'/api/file/'+key(t)+'/'+kind+'?index='+index
const current = ()=>pages[pos]
function summary(t){
  const phase=t.error||t.phase||statusNames[t.status]
  if(t.operation==='import'&&!hasGroups(t))return '已读取 '+t.total+' 条原始字幕 · 未分组'
  const unit=['import','group'].includes(t.operation)&&t.status==='ready'?' 组':''
  const notice=t.notice?.startsWith('模型不可用或分组校验失败')?'部分字幕已按标点分组，旧任务未记录具体原因。原始字幕可直接使用。':t.notice
  return [phase,t.done+' / '+t.total+unit,t.options?.source==='original'?'原始字幕':t.options?.source==='groups'?'生成句组':'',notice].filter(Boolean).join(' · ')
}
const btn = (op,title,disabled=false)=>'<button data-op="'+op+'" '+(disabled?'disabled':'')+'>'+title+'</button>'
const link = (t,kind,title)=>'<a href="'+file(t,kind)+'" download>'+title+'</a>'
const voiceName = s=>s.replace(/^voice_(\d+)\.wav$/,'官方音色 $1').replace(/(-[a-f0-9]{8})?\.wav$/,'')
let shared=null, saving=false
let info, tasks=[], pages=[], pos=0, view=null, timer, loading=0, page='studio', polling=false, pendingPlay=null
const positions=new Map()
function toast(msg){
  $('toast').textContent=msg
  $('toast').hidden=false
  clearTimeout(timer)
  timer=setTimeout(()=>$('toast').hidden=true,5200)
}
window.addEventListener('unhandledrejection',event=>toast(event.reason.message))
async function api(path,body){
  const options={headers:{'X-Workbench':'1'}}
  if(body!==undefined){
    options.method='POST'
    if(body instanceof FormData) options.body=body
    else {
      options.headers['Content-Type']='application/json'
      options.body=JSON.stringify(body)
    }
  }
  const response=await fetch('/api/'+path,options)
  if(!response.ok){
    const error=await response.json().catch(()=>({}))
    throw Error(typeof error.detail==='string'?error.detail:error.detail?.[0]?.msg||'请求失败 '+response.status)
  }
  return response.json()
}
function command(t,action,options={}){
  return api('task/'+key(t),{action,...options})
}
function play(url,name){
  const a=$('audio')
  playback=null
  a.onended=null
  a.src=url+(url.includes('?')?'&':'?')+'v='+Date.now()
  $('player').hidden=false
  $('playing').textContent=name
  a.play().catch(()=>toast('请点击播放器开始试听'))
}
$('close').onclick=stopPlayback
function options(selected){
  return info.voices.map(v=>'<option value="'+esc(v)+'" '+(v===selected?'selected':'')+'>'+esc(voiceName(v))+'</option>').join('')
}
function selectPage(id){
  page=id
  document.querySelectorAll('main>section').forEach(s=>s.hidden=s.id!==id)
  document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('on',b.dataset.page===id))
  if(id==='history') refresh()
  if(id==='studio') drawWindow()
}
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>selectPage(b.dataset.page))
function remember(){
  if(!view||!current()||key(view)!==key(current()))return
  const top=$('scroll').scrollTop
  const i=Math.max(0, offsets.findLastIndex(x=>x<=top))
  positions.set(key(current()),{i,offset:top-(offsets[i]||0)})
}
async function openAt(n){
  if(!pages[n]||saving) return
  remember()
  pos=n
  $('issues').checked=false

  await loadView()
}
async function loadView(){
  const token=++loading,t=current()
  if(!t){
    view=null
    restoreSettings()
    $('filename').textContent='未选择文件'
    $('count').textContent='0 / 0'

    $('prev').disabled=$('next').disabled=true
    draw()
    return
  }
  const data=await api('task/'+key(t))
  if(token!==loading) return
  view={...t,...data}
  shared??={...data.settings}
  restoreSettings()

  $('filename').textContent=t.name
  $('count').textContent=(pos+1)+' / '+pages.length
  $('prev').disabled=pos===0
  $('next').disabled=pos===pages.length-1
  draw()
  const saved=positions.get(key(t))
  $('scroll').scrollTop=saved?(offsets[saved.i]||0)+saved.offset:0
  drawWindow()
  if(pendingPlay?.key===key(t) && !lockedTask(data)){
    const p=pendingPlay
    pendingPlay=null
    if(!data.error && data.status==='ready') playChain(t,p.kind,p.indices,p.source)
  }
}
function playChain(t,kind,indices,source){
  const [i,...rest]=indices
  play(file(t,kind,i)+'&source='+(source||'groups'),'#'+(i+1)+' · '+audioNames[kind])
  if(source)playback={button:'trial',paused:false}
  paintControls()
  $('audio').onended=rest.length?()=>playChain(t,kind,rest,source):()=>{playback=null;paintControls()}
}
$('prev').onclick=()=>openAt(pos-1)
$('next').onclick=()=>openAt(pos+1)
function settingsUI(){
  $('speed').textContent=Number($('limit').value).toFixed(2)+'×'
  $('adaptive').hidden=$('mode').value!=='natural'
}
function settings(){
  const result={mode:$('mode').value,voice:$('voice').value}
  for(const id of ['limit','early','gap','threshold']){
    if(!$(id).value||!$(id).reportValidity()) throw Error('请检查高级参数')
    result[id]=Number($(id).value)
  }
  return result
}
$('limit').oninput=settingsUI
const settingIds=['mode','limit','early','gap','threshold']
function restoreSettings(){
  if(current())$('lang').value=current().lang
  const lang=$('lang').value
  if(shared&&!info.voices.includes(shared.voice))shared.voice=current()?.settings.voice||info.defaults[lang]
  $('voice').innerHTML=options(shared?.voice||info.defaults[lang])
  if(shared)for(const id of settingIds)$(id).value=shared[id]
  settingsUI()
}
async function syncList(lang,values){
  const items=pages.map(({name,lang,revision})=>({name,lang,revision}))
  const names=[...new Set(pages.map(t=>t.name))]
  const selected=current().name
  await api('settings',{items,lang,settings:values})
  await refresh(false)
  pages=names.map(name=>tasks.find(t=>t.name===name&&t.lang===lang))
  pos=names.indexOf(selected)
}
async function changeSettings(){
  if(saving)return
  const lang=$('lang').value,values=settings()
  saving=true
  remember()
  showProgress()
  try{
    if(current()&&lang!==current().lang)values.voice=info.defaults[lang]
    if(pages.length)await syncList(lang,values)
    shared=values

    await loadView()
  }catch(err){
    restoreSettings()
    throw err
  }finally{saving=false;showProgress()}
}
for(const id of ['voice',...settingIds])$(id).onchange=changeSettings
$('hear').onclick=()=>play('/api/voices/'+enc($('voice').value),voiceName($('voice').value))
$('lang').onchange=()=>{
  if(!current())$('voice').innerHTML=options(info.defaults[$('lang').value])
  return changeSettings()
}
async function upload(files){
  if(saving)return
  const values=settings()
  saving=true
  showProgress()
  const lang=$('lang').value, course=$('course').value
  const added=[],errors=[]
  $('add').disabled=true
  try{
    for(const f of files){
      const body=new FormData()
      body.append('file',f)
      const url='import?'+new URLSearchParams({lang,course})
      try{
        let result=await api(url,body)
        if(result.conflict){
          const choice=prompt(result.name+' 已存在且内容不同。输入 1 更新原任务，输入 2 新建任务，取消可跳过。','2')
          if(!['1','2'].includes(choice)) continue
          result=await api(url+'&conflict='+(choice==='1'?'update':'new'),body)
        }
        if(!added.includes(result.name)) added.push(result.name)
      }catch(e){errors.push(f.name+' · '+e.message)}
    }
    if(added.length){
      remember()
      await refresh(false)
      pages=added.map(name=>tasks.find(t=>t.name===name&&t.lang===lang)).filter(Boolean)
      pos=0
      shared=values
      try{await syncList(lang,values)}catch(err){errors.push(err.message)}

      $('issues').checked=false
      await loadView()
    }
    if(errors.length) toast(errors.join(' / '))
  }finally{saving=false;showProgress()}
}
$('add').onclick=()=>$('files').click()
$('files').onchange=e=>{upload([...e.target.files]);e.target.value=''}
$('pane').ondragover=e=>{e.preventDefault();$('pane').classList.add('drop')}
$('pane').ondragleave=()=>$('pane').classList.remove('drop')
$('pane').ondrop=e=>{e.preventDefault();$('pane').classList.remove('drop');upload([...e.dataTransfer.files])}

let visible=[], offsets=[], source=new Map(), range='', heights=[], raf
function draw(){
  const groups=view?.groups||[],rows=view?.rows||[]
  source=new Map(rows.map(r=>[r.number,r]))
  visible=groups.map((g,i)=>i).filter(i=>!$('issues').checked||groups[i].timing?.level>=2||(view.settings.mode==='natural' && groups[i].timing?.over>view.settings.threshold))
  $('sourceTitle').textContent='原始字幕 · '+rows.length+' 条'
  $('groupTitle').textContent=view&&!hasGroups(view)?'未分组 · 可手动合并或开始分组':'生成句组 · '+groups.length+' 组'
  $('stats').textContent=groups.some(g=>g.timing)?levels.map((l,i)=>l+' '+groups.filter(g=>g.timing?.level===i).length).join('　'):''
  range=''
  $('rows').innerHTML=''
  if(!visible.length){
    $('rows').innerHTML='<div class="empty"><strong>'+(!view?'拖入字幕文件，开始配音':groups.length?'暂无警告或严重偏移':esc(summary(view)))+'</strong><span>'+(!view?'支持 SRT、VTT，可一次选择多个文件':view.grouped?'取消筛选可查看全部句组':'分组完成后自动显示原文与句组')+'</span></div>'
  }
  heights=visible.map(i=>Math.max(166,view.groups[i].ids.length*86))
  measure()
  drawWindow()
  showProgress()
}
function measure(){
  offsets=[0]
  for(const h of heights) offsets.push(offsets.at(-1)+h)
}
function row(i){
  const g=view.groups[i],t=g.timing,locked=lockedTask(view)
  const left=g.ids.map(n=>{
    const r=source.get(n)
    return '<div class="cue"><small>'+n+'　'+clock(r.start)+' → '+clock(r.end)+'</small>'+esc(r[view.lang])+'</div>'
  }).join('')
  const state=t?'<span class="tag l'+t.level+'">'+levels[t.level]+' · '+(t.offset>0?'+':'')+t.offset+' ms</span>'+(view.settings.mode==='natural'&&t.over>view.settings.threshold?'<span class="tag l2">超时 '+t.over+' ms</span>':''):''
  const detail=t?'<small>窗口 '+((g.end-g.start)/1000).toFixed(2)+' s　原声 '+(t.duration/1000).toFixed(2)+' s　'+t.speed+'×　实读 '+((t.end-t.start)/1000).toFixed(2)+' s</small>':''
  const files=g.files.map(k=>btn('play-'+k,(g.choice===k?'✓ ':'')+audioNames[k])+
    (g.choice!==k?btn('select-'+k,'采用',locked):'')).join('')
  return '<div class="pair" data-index="'+i+'"><div class="cell">'+left+'</div><div class="cell">'+
    '<div class="row"><small class="grow">#'+(i+1)+'　原字幕 '+g.ids[0]+(g.ids.length>1?'–'+g.ids.at(-1):'')+'</small>'+state+'</div>'+
    '<div class="line">'+esc(g.text)+'</div>'+detail+'<div class="row actions">'+
    btn('edit','编辑',locked)+btn('split','拆分',locked||g.ids.length===1)+btn('upmerge','向上合并',locked||!i)+btn('merge','向下合并',locked||i===view.groups.length-1)+
    '<select aria-label="句组音色" '+(locked?'disabled':'')+'><option value="">'+esc(voiceName(shared.voice))+'（跟随）</option>'+options(g.voice)+'</select>'+
    btn('preview','生成试听',locked)+btn('regenerate','重生成',locked)+files+'</div></div></div>'
}
function drawWindow(){
  const sc=$('scroll')
  if(!visible.length || !sc.clientHeight) return
  const start=Math.max(0,offsets.findIndex(v=>v>=sc.scrollTop)-4)
  const end=Math.min(visible.length,Math.max(start+8,offsets.findLastIndex(v=>v<sc.scrollTop+sc.clientHeight)+5))
  if(range===start+':'+end) return
  range=start+':'+end
  // Snapshot the anchor before replacing rows. Keep both spacers in the DOM
  // during layout so the browser cannot clamp a deep scroll to a short list.
  const top=sc.scrollTop
  const anchor=offsets.findLastIndex(x=>x<=top)
  const delta=top-offsets[anchor]
  const spacer=h=>'<div style="height:'+h+'px"></div>'
  $('rows').innerHTML=spacer(offsets[start])+visible.slice(start,end).map(row).join('')+spacer(offsets.at(-1)-offsets[end])
  const children=$('rows').children
  for(let i=start;i<end;i++) heights[i]=children[i-start+1].offsetHeight
  measure()
  children[0].style.height=offsets[start]+'px'
  children[children.length-1].style.height=(offsets.at(-1)-offsets[end])+'px'
  sc.scrollTop=offsets[anchor]+delta
}
$('scroll').onscroll=()=>{cancelAnimationFrame(raf);raf=requestAnimationFrame(drawWindow)}
window.onresize=()=>{range='';drawWindow()}
$('issues').onchange=()=>{$('scroll').scrollTop=0;draw()}
async function act(action,extra={}){
  const t=view
  if(!t||saving||key(t)!==key(current())) return
  if(['preview','regenerate'].includes(action))extra.settings=shared
  remember()
  await command(t,action,{revision:t.revision,...extra})
  await refresh(false)
  if(current()&&key(current())===key(t)) await loadView()
}
$('rows').onchange=e=>{
  if(e.target.matches('select')) act('voice',{index:Number(e.target.closest('.pair').dataset.index),value:e.target.value})
}
$('rows').onclick=e=>{
  const op=e.target.dataset.op
  if(!op)return
  const i=Number(e.target.closest('.pair').dataset.index),g=view.groups[i]
  if(op.startsWith('play-')) return play(file(view,op.slice(5),i),'#'+(i+1))
  if(op.startsWith('select-'))return act('select',{index:i,value:op.slice(7)})
  if(op==='edit'||op==='split'){
    const value=op==='edit'?prompt('编辑第 '+(i+1)+' 组',g.text):prompt('在原字幕编号后拆分，文本会恢复为对应原文。可选 '+g.ids.slice(0,-1).join('、'),g.ids[0])
    if(value!==null) return act(op,{index:i,value})
    return
  }
  if(op==='preview'||op==='regenerate') pendingPlay={key:key(view),kind:op==='preview'?'previews':'clips',indices:[i]}
  return act(op==='upmerge'?'merge':op,{index:op==='upmerge'?i-1:i})
}
const hasGroups=t=>t.has_groups??(t.smart&&t.grouped)
const lockedTask=t=>busy(t)||t?.status==='paused'
let selection=null, submitting=false, stopAction=null, playback=null
const titles={trial:'试听前 3 条',generate:'生成当前文件',batch:'全部开始配音'}
function activeSet(){
  const live=tasks.filter(t=>t.options?.button&&lockedTask(t))
  const t=live.find(x=>busy(x))||live[0]
  if(!t)return null
  const members=live.filter(x=>x.options.run_id===t.options.run_id)
  return {button:t.options.button,id:t.options.run_id,paused:members.every(x=>x.status==='paused'),
    stopping:members.some(x=>['正在停止','正在暂停'].includes(x.phase)),members}
}
function confirmStop(text,fn){
  $('stopHint').textContent=text
  stopAction=fn
  $('stopDialog').showModal()
}
$('keepRunning').onclick=()=>$('stopDialog').close()
$('stopNow').onclick=()=>{
  $('stopDialog').close()
  return stopAction()
}
const groupButtons={current:$('groupCurrent'),all:$('groupAll')}
function runningGroup(){
  const live=tasks.filter(t=>t.operation==='group'&&lockedTask(t))
  return live.find(t=>t.status==='running')||live[0]
}
async function groupFiles(scope){
  const running=runningGroup()
  if(running){
    const all=running.options.scope==='all'
    return confirmStop(all?'停止本批次正在分组和等待分组的文件？已完成的文件不受影响。':'停止当前文件分组？将保留开始前的内容。',
      ()=>running.options.run_id?setControl({id:running.options.run_id},'cancel'):taskControl(running,'cancel'))
  }
  const list=scope==='all'?[...pages]:[current()]
  const existing=list.filter(hasGroups).length
  const msg=scope==='all'?'将按工作台顺序对 '+list.length+' 个文件分别分组，统一使用当前配音语言。':'将对当前文件分组。'
  if((existing||scope==='all')&&!confirm(msg+(existing?'其中 '+existing+' 个文件已有句组，分组成功后将替换这些句组和手动编辑。':'')+'继续吗？'))return
  submitting=true
  paintControls()
  try{
    const items=list.map(({name,lang,revision})=>({name,lang,revision}))
    await api('group',{scope,items})
    remember()
    await refresh(false)
    await loadView()
  }finally{
    submitting=false
    showProgress()
  }
}
for(const [scope,button] of Object.entries(groupButtons))button.onclick=()=>groupFiles(scope)
function choose(button){
  if(submitting||activeSet()||runningGroup()||playback)return
  const list=button==='batch'?[...pages]:[current()]
  if(!list.length||list.some(t=>!t||!t.grouped||lockedTask(t)))return toast('请先完成或停止当前任务')
  const missing=list.filter(t=>!hasGroups(t))
  selection={button,list}
  $('pickTitle').textContent=titles[button]+' · 选择配音内容'
  $('scope').textContent=button==='batch'?'按列表顺序生成全部 '+list.length+' 个文件':list[0].name+' · '+list[0].lang.toUpperCase()
  $('pick').querySelector('[data-source="groups"]').disabled=!!missing.length
  $('groupHint').textContent=missing.length?(list.length>1?missing.length+' 个文件尚未分组':'当前文件尚未分组')+'，请先开始分组':'按右侧句组、编辑后的文本和音色朗读'
  $('pick').showModal()
}
$('dismiss').onclick=()=>$('pick').close()
$('pick').onclick=async e=>{
  const source=e.target.closest('[data-source]')?.dataset.source
  if(!source||submitting)return
  const {list,button}=selection
  $('pick').close()
  submitting=true
  showProgress()
  try{
    const items=list.map(({name,lang,revision})=>({name,lang,revision}))
    if(button==='trial'){
      const n=source==='original'?view.rows.length:view.groups.length
      pendingPlay={key:key(list[0]),kind:'previews',source,indices:Array.from({length:Math.min(3,n)},(_,i)=>i)}
    }
    await api('start',{items,button,source,settings:shared,version:$('version').checked})
    remember()
    await refresh(false)
    await loadView()
  }catch(err){pendingPlay=null;throw err}
  finally{submitting=false;showProgress()}
}
for(const id of Object.keys(titles))$(id).onclick=()=>choose(id)
function paintControls(){
  const t=current(),run=activeSet(),operation=run||playback
  const grouping=runningGroup()
  for(const [scope,button] of Object.entries(groupButtons)){
    const selected=t&&grouping&&(grouping.options.scope||'current')===scope
    const targets=scope==='all'?pages:[t]
    button.classList.toggle('danger',!!selected)
    button.disabled=saving||submitting||!!operation||(grouping?!selected||grouping.phase==='正在停止':
      !targets.length||targets.some(x=>!x?.grouped||lockedTask(x)))
    button.textContent=selected?(grouping.phase==='正在停止'?'正在停止':scope==='all'?'停止全部分组':'停止当前分组'):
      scope==='all'?'全部文件分组':'当前文件分组'
  }
  for(const button of Object.keys(titles)){
    const element=$(button),slot=element.parentNode
    const selected=t&&operation?.button===button
    element.hidden=selected
    element.disabled=saving||!!operation||!!grouping||submitting||(button==='batch'?!pages.length||pages.some(x=>lockedTask(x)||!x.grouped):!t||!t.grouped||lockedTask(t))
    let toggle=slot.querySelector('[data-toggle]')
    if(!selected){
      if(toggle){toggle.remove();slot.querySelector('.danger').remove()}
      continue
    }
    if(!toggle){
      toggle=document.createElement('button')
      toggle.dataset.toggle='1'
      toggle.className='primary'
      const stop=document.createElement('button')
      stop.textContent='停止'
      stop.className='danger'
      slot.append(toggle,stop)
    }
    const stop=slot.querySelector('.danger')
    toggle.disabled=stop.disabled=!!operation.stopping||submitting
    toggle.textContent=operation.stopping?(operation.members.find(t=>t.phase?.startsWith('正在'))?.phase||'处理中'):operation.paused?'继续':'暂停'
    toggle.onclick=()=>run?setControl(run,run.paused?'resume':'pause'):togglePlayback()
    stop.onclick=()=>confirmStop(run?'停止'+titles[button]+'？将停止本次操作中所有未完成的文件，保留已生成的片段。':'停止当前试听及后续播放？',()=>run?setControl(run,'cancel'):stopPlayback())
  }
}
function stopPlayback(){
  $('audio').onended=null
  $('audio').pause()
  playback=null
  $('player').hidden=true
  paintControls()
}
function togglePlayback(){
  const audio=$('audio')
  if(audio.paused)audio.play().catch(()=>toast('请在播放器中继续'))
  else audio.pause()
}
for(const event of ['pause','play','error'])$('audio').addEventListener(event,()=>{
  if(!playback)return
  if(event==='error')playback=null
  else playback.paused=$('audio').paused
  paintControls()
})
async function setControl(run,op){
  if(op==='cancel')pendingPlay=null
  await api('control/'+run.id+'/'+op,{})
  await refresh()
}
async function taskControl(t,op){
  if(op==='cancel'&&pendingPlay?.key===key(t))pendingPlay=null
  await command(t,op)
  await refresh()
}
function controls(t){
  if(busy(t)) return (t.status==='queued'?btn('up','↑')+btn('down','↓'):'')+btn('pause','暂停')+btn('cancel','停止')
  if(t.status==='paused')return btn('resume','继续')+btn('cancel','停止')
  return ['error','interrupted'].includes(t.status)&&t.operation!=='missing'?btn('resume','继续'):''
}
function showProgress(){
  const t=current(), locked=saving||submitting||pages.some(x=>lockedTask(x)||!x.grouped)
  for(const id of ['lang','version','voice',...settingIds]) $(id).disabled=locked
  $('add').disabled=saving
  $('prev').disabled=saving||pos===0
  $('next').disabled=saving||pos>=pages.length-1
  $('rows').inert=saving
  paintControls()
  const run=activeSet()
  const grouping=runningGroup()
  const active=run?.members.find(x=>x.status==='running')||run?.members[0]||grouping
  const groupLabel=grouping?.options.scope==='all'?'分组 '+(grouping.options.order+1)+' / '+grouping.options.size+' · ':''
  $('background').hidden=!t||!active||!!(t&&key(t)===key(active))
  $('background').textContent=active?'后台 · '+groupLabel+active.name+' · '+summary(active):''
  $('status').title=(t?.fallbacks||[]).map(f=>'第 '+f.start+'–'+f.end+' 条 · '+f.reason).join('\n')
  $('status').textContent=t?((active&&key(active)===key(t))?groupLabel:'')+t.name+' · '+summary(t):'等待上传'
  $('controls').innerHTML=t&&!run&&!(t.operation==='group'&&busy(t))?controls(t):''
  $('progress').max=t?.total||1
  $('progress').value=t?.done||0
  const batch=pages.filter(p=>p.output).map(p=>[p.name,p.lang])
  $('downloads').innerHTML=!t?'':(hasGroups(t)?link(t,'groups','分组字幕'):'')+
    (t.output?link(t,'output',t.dirty?'上次成品':'下载 WAV')+btn('listen','播放成品')+btn('outputs','成品目录'):'')+
    (t.output&&!t.dirty?link(t,'aligned','同步字幕'):'')+btn('runs','任务目录')+(batch.length>1?'<a href="/api/batch.zip?items='+enc(JSON.stringify(batch))+'" download>批量下载 ZIP</a>':'')
}
function manage(t,kind,confirm=false){
  return api('manage?'+new URLSearchParams({name:t?.name||'',kind,confirm}),{})
}
function drawTasks(){
  const choices=new Map([...$('tasks').querySelectorAll('.entry')].map(el=>[el.dataset.key,el.querySelector('select').value]))
  $('tasks').innerHTML=tasks.map(t=>'<article class="card entry" data-key="'+key(t)+'"><div class="row"><strong class="grow">'+esc(t.name)+' · '+t.lang.toUpperCase()+'</strong><span class="tag '+(t.error?'l3':'')+'">'+esc(summary(t))+'</span></div><div class="row">'+
    btn('open','打开任务')+controls(t)+btn('runs','任务目录')+
    (t.output?btn('outputs','成品目录')+link(t,'output','下载 WAV'):'')+
    '<span class="grow"></span><select aria-label="清理范围"><option value="previews">试听记录</option><option value="retries">未选候选</option><option value="intermediate">全部中间音频</option><option value="task">整个任务，保留成品</option><option value="all">整个任务和成品</option></select>'+btn('clean','清理',busy(t))+'</div></article>').join('')||'<div class="empty">还没有本地任务</div>'
  for(const entry of $('tasks').querySelectorAll('.entry'))if(choices.has(entry.dataset.key))entry.querySelector('select').value=choices.get(entry.dataset.key)
}
async function taskAction(e){
  const op=e.target.dataset.op
  if(!op)return
  const entry=e.target.closest('.entry')
  const t=entry?tasks.find(x=>key(x)===entry.dataset.key):current()
  if(!t)return refresh(false)
  if(op==='open'){
    let index=pages.findIndex(p=>key(p)===key(t))
    if(index<0&&current()?.lang===t.lang)index=pages.push(t)-1
    if(index<0){
      remember()
      pages=[t]
      pos=0
      shared={...t.settings}
      index=0
    }
    selectPage('studio')
    return openAt(index)
  }
  if(op==='listen')return play(file(t,'output'),t.output)
  if(['runs','outputs'].includes(op))return manage(t,op)
  if(op==='clean'){
    const menu=entry.querySelector('select'),kind=menu.value
    const {size}=await manage(t,kind)
    if(!confirm(t.name+' · 将清理中英文两种语言的'+menu.selectedOptions[0].text+'，预计释放 '+(size/1048576).toFixed(2)+' MB。删除后无法撤销，确认继续？'))return
    await manage(t,kind,true)
  }else if(op==='cancel')return confirmStop('停止 '+t.name+' 的任务？已完成的片段将保留。',()=>taskControl(t,op))
  else await command(t,op)
  await refresh(false)
  await loadView()
}
for(const id of ['tasks','controls','downloads'])$(id).onclick=taskAction
$('workspace').onclick=()=>manage(null,'root')
$('refresh').onclick=()=>refresh()
async function refresh(reload=true){
  const data=await api('tasks')
  const order=[data.active,...data.queue].filter(Boolean).map(([n,l])=>key({name:n,lang:l}))
  const rank=t=>order.includes(key(t))?order.indexOf(key(t)):Infinity
  tasks=data.tasks.sort((a,b)=>rank(a)-rank(b))
  const index=new Map(tasks.map(t=>[key(t),t]))
  if(!info)return
  const prev=current()
  pages=pages.map(t=>index.get(key(t))).filter(Boolean)
  pos=Math.max(0,Math.min(pos,pages.length-1))
  const now=current()
  if(page==='history'&&(!reload || !document.activeElement.matches('#tasks select')))drawTasks()
  showProgress()
  if(reload && (prev?.status!==now?.status || now?.revision!==view?.revision ||
      view?.status!==now?.status || (prev && now && key(prev)!==key(now)))){
    remember()
    await loadView()
  }
}
function drawVoices(){
  $('voices').innerHTML=info.voices.map((v,i)=>'<div class="entry card row" data-i="'+i+'"><strong class="grow">'+esc(voiceName(v))+'</strong>'+
    ['zh','en'].map(l=>btn(l,(info.defaults[l]===v?'✓ ':'设为')+(l==='zh'?'中文':'英文')+'默认',info.defaults[l]===v)).join('')+
    btn('play','试听')+(!/^voice_\d+\.wav$/.test(v)?btn('rename','重命名'):'')+'</div>').join('')
}
async function getInfo(){
  info=await api('info')
  $('service').textContent='● IndexTTS '+(info.online?'在线':'待启动')+'　'+info.model
  drawVoices()
}
$('voices').onclick=async e=>{
  const op=e.target.dataset.op
  if(!op)return
  const name=info.voices[Number(e.target.closest('.entry').dataset.i)]
  if(op==='play') return play('/api/voices/'+enc(name),voiceName(name))
  const params={name}
  if(op==='rename'){
    params.label=prompt('输入音色名称',voiceName(name))
    if(!params.label)return
  }else params.lang=op
  await api('voice?'+new URLSearchParams(params),{})
  await getInfo()
  await loadView()
}
$('importVoice').onclick=()=>$('audioFile').click()
$('audioFile').onchange=async e=>{
  if(!e.target.files.length)return
  const form=new FormData()
  form.append('file',e.target.files[0])
  e.target.value=''
  await api('voices',form)
  await getInfo()
  await loadView()
}
function offerRecovery(){
  const labels={group:'字幕分组',preview:'试听',render:'配音',regenerate:'重生成'}
  const batches=new Map()
  const token=t=>t.interruption||[key(t),t.revision,t.status,t.operation].join('|')
  const dismissed=new Set(JSON.parse(localStorage.getItem('studio-dismissed')||'[]'))
  const interrupted=tasks.filter(t=>['interrupted','error'].includes(t.status)&&labels[t.operation])
  for(const t of interrupted){
    if(dismissed.has(token(t)))continue
    const id=t.options?.run_id||key(t)
    if(!batches.has(id))batches.set(id,[])
    batches.get(id).push(t)
  }
  if(!batches.size)return
  const dialog=$('recovery')
  $('later').onclick=()=>dialog.close()
  dialog.onclose=()=>localStorage.setItem('studio-dismissed',JSON.stringify(interrupted.map(token)))
  for(const list of batches.values()){
    list.sort((a,b)=>(a.options?.order||0)-(b.options?.order||0))
    const section=document.createElement('section')
    for(const t of list){
      const title=document.createElement('strong'),reason=document.createElement('p')
      title.textContent=[t.name,t.lang==='zh'?'中文':'英文',labels[t.operation],t.done+' / '+t.total].join(' · ')
      reason.textContent=t.error||t.phase||'工作台退出前任务未完成，未记录具体原因'
      section.append(title,reason)
    }
    const resume=document.createElement('button')
    resume.className='primary'
    resume.textContent=list.length>1?'继续本批 '+list.length+' 个文件':'继续任务'
    resume.onclick=async()=>{
      const buttons=dialog.querySelectorAll('button')
      buttons.forEach(b=>b.disabled=true)
      try{
        await api('recover',list.map(({name,lang,revision,interruption})=>({name,lang,revision,interruption})))
        await refresh(false)
        pages=list.map(t=>tasks.find(x=>key(x)===key(t))).filter(Boolean)
        pos=0
        shared={...current().settings}
        $('version').checked=!!current().options?.version
        dialog.close()
        await loadView()
      }catch(err){
        const message=document.createElement('p')
        message.textContent=err.message
        section.append(message)
      }finally{buttons.forEach(b=>b.disabled=false)}
    }
    section.append(resume)
    $('interrupted').append(section)
  }
  dialog.showModal()
}
async function init(){
  await getInfo()
  await refresh(false)
  await loadView()
  offerRecovery()
  setInterval(async()=>{
    if(polling || saving || document.hidden)return
    polling=true
    try{await refresh()}catch(e){toast(e.message)}finally{polling=false}
  },1600)
}
init()
