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
const summary = t=>[t.error || t.phase || statusNames[t.status], t.done+' / '+t.total, t.notice].filter(Boolean).join(' · ')
const btn = (op,title,disabled=false)=>'<button data-op="'+op+'" '+(disabled?'disabled':'')+'>'+title+'</button>'
const link = (t,kind,title)=>'<a href="'+file(t,kind)+'" download>'+title+'</a>'
const voiceName = s=>s.replace(/^voice_(\d+)\.wav$/,'官方音色 $1').replace(/(-[a-f0-9]{8})?\.wav$/,'')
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
  a.onended=null
  a.src=url+(url.includes('?')?'&':'?')+'v='+Date.now()
  $('player').hidden=false
  $('playing').textContent=name
  a.play().catch(()=>toast('请点击播放器开始试听'))
}
$('close').onclick=()=>{$('audio').pause();$('player').hidden=true}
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
function persist(){
  localStorage.setItem('studio-v1',JSON.stringify({pages:pages.map(key),pos}))
}
function remember(){
  if(!current())return
  const top=$('scroll').scrollTop
  const i=Math.max(0, offsets.findLastIndex(x=>x<=top))
  positions.set(key(current()),{i,offset:top-(offsets[i]||0)})
}
async function openAt(n){
  if(!pages[n]) return
  remember()
  pos=n
  $('issues').checked=false
  persist()
  await loadView()
}
async function loadView(){
  const token=++loading,t=current()
  if(!t){
    view=null
    $('voice').innerHTML=options(info.defaults[$('lang').value])
    $('filename').textContent='未选择文件'
    $('count').textContent='0 / 0'
    $('smart').disabled=false
    $('prev').disabled=$('next').disabled=true
    draw()
    return
  }
  const data=await api('task/'+key(t))
  if(token!==loading) return
  view={...t,...data}
  $('lang').value=t.lang
  $('smart').checked=data.smart
  $('filename').textContent=t.name
  $('count').textContent=(pos+1)+' / '+pages.length
  $('prev').disabled=pos===0
  $('next').disabled=pos===pages.length-1
  $('voice').innerHTML=options(data.settings.voice)
  for(const id of ['mode','limit','early','gap','threshold']) $(id).value=data.settings[id]
  settingsUI()
  draw()
  const saved=positions.get(key(t))
  $('scroll').scrollTop=saved?(offsets[saved.i]||0)+saved.offset:0
  drawWindow()
  if(pendingPlay?.key===key(t) && !busy(data)){
    const p=pendingPlay
    pendingPlay=null
    if(!data.error && data.status==='ready') playChain(t,p.kind,p.indices)
  }
}
function playChain(t,kind,indices){
  const [i,...rest]=indices
  play(file(t,kind,i),'#'+(i+1)+' · '+audioNames[kind])
  $('audio').onended=rest.length?()=>playChain(t,kind,rest):null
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
for(const id of ['voice','mode','limit','early','gap','threshold']){
  $(id).onchange=async()=>{
    settingsUI()
    if(view && !busy(view)){
      await act('settings',{settings:settings()})
    }
  }
}
$('hear').onclick=()=>play('/api/voices/'+enc($('voice').value),voiceName($('voice').value))
$('lang').onchange=async()=>{
  const lang=$('lang').value
  if(!current()) return loadView()
  const t=current()
  if(t.lang===lang) return
  remember()
  try{
    await api('language/'+enc(t.name)+'/'+lang+'?smart='+$('smart').checked,{})
    await refresh(false)
    const next=tasks.find(x=>x.name===t.name&&x.lang===lang)
    pages[pos]=next
    persist()
    await loadView()
  }catch(e){$('lang').value=t.lang;throw e}
}
async function upload(files){
  const lang=$('lang').value, smart=$('smart').checked, course=$('course').value
  const added=[],errors=[]
  $('add').disabled=true
  try{
    for(const f of files){
      const body=new FormData()
      body.append('file',f)
      const url='import?'+new URLSearchParams({lang,smart,course})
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
      persist()
      $('issues').checked=false
      await loadView()
    }
    if(errors.length) toast(errors.join(' / '))
  }finally{$('add').disabled=false}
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
  $('groupTitle').textContent='生成句组 · '+groups.length+' 组'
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
  const g=view.groups[i],t=g.timing,locked=busy(view)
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
    '<select aria-label="句组音色" '+(locked?'disabled':'')+'><option value="">默认音色</option>'+options(g.voice)+'</select>'+
    btn('preview','生成试听',locked)+btn('regenerate','重生成',locked)+files+'</div></div></div>'
}
function drawWindow(){
  const sc=$('scroll')
  if(!visible.length || !sc.clientHeight) return
  const start=Math.max(0,offsets.findIndex(v=>v>=sc.scrollTop)-4)
  const end=Math.min(visible.length,Math.max(start+8,offsets.findLastIndex(v=>v<sc.scrollTop+sc.clientHeight)+5))
  if(range===start+':'+end) return
  range=start+':'+end
  $('rows').innerHTML='<div></div>'+visible.slice(start,end).map(row).join('')+'<div></div>'
  const children=$('rows').children
  for(let i=start;i<end;i++) heights[i]=children[i-start+1].offsetHeight
  const anchor=offsets.findLastIndex(x=>x<=sc.scrollTop)
  const delta=sc.scrollTop-offsets[anchor]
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
  if(!t) return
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
$('regroup').onclick=()=>{
  if(confirm('重新分组将替换本语言的手动编辑。继续吗？'))act('group',{flag:$('smart').checked})
}
$('trial').onclick=()=>{
  pendingPlay={key:key(view),kind:'previews',indices:view.groups.slice(0,3).map((_,i)=>i)}
  act('preview',{flag:true,settings:settings()})
}
$('generate').onclick=()=>act('render',{settings:settings(),flag:$('version').checked})
$('batch').onclick=async()=>{
  const list=pages.filter(t=>!busy(t)&&t.grouped)
  if(!list.length)return toast('暂时没有已分组的空闲任务')
  if(!confirm('按每份文件各自的设置生成 '+list.length+' 份，跳过 '+(pages.length-list.length)+' 份未就绪文件。继续吗？'))return
  for(const t of list) await command(t,'render',{flag:$('version').checked})
  await refresh()
}
function controls(t){
  if(busy(t)) return (t.status==='queued'?btn('up','↑')+btn('down','↓'):'')+btn('pause','暂停')+btn('cancel','取消')
  return ['paused','cancelled','error','interrupted'].includes(t.status)&&t.operation!=='missing'?btn('resume','继续'):''
}
function showProgress(){
  const t=current(), locked=!view||busy(t)||!view.grouped
  for(const id of ['trial','generate','mode','early','gap','threshold','limit','voice']) $(id).disabled=locked
  $('batch').disabled=!pages.some(x=>x.grouped&&!busy(x))
  $('regroup').disabled=!t||busy(t)
  $('status').textContent=t?summary(t):'等待上传'
  $('controls').innerHTML=t?controls(t):''
  $('progress').max=t?.total||1
  $('progress').value=t?.done||0
  const batch=pages.filter(p=>p.output).map(p=>[p.name,p.lang])
  $('downloads').innerHTML=!t?'':(t.grouped?link(t,'groups','分组字幕'):'')+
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
    if(index<0)index=pages.push(t)-1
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
  }else await command(t,op)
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
async function init(){
  await getInfo()
  await refresh(false)
  const saved=JSON.parse(localStorage.getItem('studio-v1')||'{}')
  pages=(saved.pages||[]).map(k=>tasks.find(t=>key(t)===k)).filter(Boolean)
  if(!pages.length && tasks.length)pages=[tasks[0]]
  pos=Math.max(0,Math.min(saved.pos||0,pages.length-1))
  settingsUI()
  await loadView()
  setInterval(async()=>{
    if(polling || document.hidden)return
    polling=true
    try{await refresh()}catch(e){toast(e.message)}finally{polling=false}
  },1600)
}
init()
