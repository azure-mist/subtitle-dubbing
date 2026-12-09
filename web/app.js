const $ = id => document.getElementById(id)
const paths = {
  history:'M3 12a9 9 0 1 0 2-6L3 9m0-5v5h5m4-2v5l3 2',
  reset:'M3 10a9 9 0 1 1 2 8M3 4v6h6',
  play:'M7 5l11 7-11 7z', pause:'M8 5v14M16 5v14',
  wave:'M3 10v4m4-8v12m5-15v18m5-13v8m4-6v4',
  upload:'M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5',
  headphones:'M3 15v-3a9 9 0 0 1 18 0v3M3 14h4v7H5a2 2 0 0 1-2-2zM21 14h-4v7h2a2 2 0 0 0 2-2z',
  remove:'M6 6l12 12M6 18 18 6'
}
function icon(name) {
  return '<svg class="icon" viewBox="0 0 24 24" fill="'+(name==='play'?'currentColor':'none')+'" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+paths[name]+'"/></svg>'
}
document.querySelectorAll('[data-icon]').forEach(b=>b.insertAdjacentHTML('afterbegin',icon(b.dataset.icon)))
const esc = value=>String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const clock = ms=>new Date(ms).toISOString().slice(11,23)
const labels = {queued:'等待中',running:'合成中',done:'已完成',stopped:'已停止',error:'生成失败'}
let tracks=[], active=0, page=0, lang='zh', voices=[], busy=false, current='', timer, notice
let historyItems=JSON.parse(localStorage.getItem('jobs')||'[]')
const audio=new Audio()
const pageSize=10

function toast(message) {
  $('toast').textContent=message
  $('toast').hidden=false
  clearTimeout(notice)
  notice=setTimeout(()=>$('toast').hidden=true,5200)
}
async function api(path, options={}) {
  const response=await fetch('/api/'+path,options)
  const body=await response.json()
  if (!response.ok) throw Error(typeof body.detail==='string'?body.detail:body.detail?.[0]?.msg||'请求失败')
  return body
}
async function upload(path,file) {
  const data=new FormData()
  data.append('file',file)
  return api(path,{method:'POST',body:data})
}
function voiceOptions() {
  return voices.map(v=>'<option value="'+esc(v)+'">'+esc(v.replace(/^voice_(\d+).wav$/,'官方音色 $1').replace(/-[a-f0-9]{8}\.wav$/,''))+'</option>').join('')
}
let peaks=[], waveVersion=0
function draw() {
  const canvas=$('wave'), ctx=canvas.getContext('2d')
  ctx.clearRect(0,0,480,80)
  peaks.forEach((h,i)=>{
    ctx.fillStyle=i/peaks.length<audio.currentTime/audio.duration?'#6444cd':'#b3a2ea'
    ctx.fillRect(i*10,40-h,5,2*h)
  })
}
async function changeVoice() {
  const version=++waveVersion
  audio.pause()
  if (!$('voice').value) return
  audio.src='/api/voices/'+encodeURIComponent($('voice').value)
  try {
    const bytes=await (await fetch(audio.src)).arrayBuffer()
    const decoded=await new OfflineAudioContext(1,1,24000).decodeAudioData(bytes)
    if(version!==waveVersion) return
    const samples=decoded.getChannelData(0)
    const step=Math.floor(samples.length/48)
    peaks=Array.from({length:48},(_,i)=>{
      let max=0
      for(let j=i*step;j<(i+1)*step;j++) max=Math.max(max,Math.abs(samples[j]))
      return 3+Math.sqrt(max)*35
    })
    $('duration').textContent=clock(decoded.duration*1000).slice(4,8)
    draw()
  } catch {toast('音色预览加载失败')}
}
audio.ontimeupdate=draw
audio.onplay=()=>$('play').innerHTML=icon('pause')
audio.onpause=()=>$('play').innerHTML=icon('play')
$('play').onclick=()=>audio.paused?audio.play().catch(()=>toast('无法播放该音频')):audio.pause()
$('voice').onchange=changeVoice
$('upload').onclick=()=>$('audio').click()
$('audio').onchange=async e=>{
  const file=e.target.files[0]
  if(!file) return
  try {
    const {name}=await upload('voices',file)
    voices.push(name)
    $('voice').innerHTML=voiceOptions()
    $('voice').value=name
    changeVoice()
    preview()
    toast('音色已保存，参考音频最多使用前 30 秒')
  } catch(error){toast(error.message)}
  e.target.value=''
}
function settings() {
  $('limit').textContent=Number($('speed').value).toFixed(2)+'×'
  $('speedBox').hidden=$('mode').value!=='natural'
  $('explain').textContent={
    natural:'优先借用句间空白，必要时加速。超出上限时顺延并标记。',
    strict:'按时间码起读，长句加速到指定区间，短句留白。',
    free:'忽略原时间码，以自然语速朗读，句间停顿 0.2 秒。'
  }[$('mode').value]
}
$('mode').onchange=settings
$('speed').oninput=settings
function setLanguage(value) {
  lang=value
  document.querySelectorAll('[data-lang]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.lang===lang))
  page=0
  render()
}
document.querySelectorAll('[data-lang]').forEach(b=>b.onclick=()=>setLanguage(b.dataset.lang))
$('reset').onclick=()=>{
  $('mode').value='natural'
  $('speed').value=1.25
  $('voice').value='voice_03.wav'
  changeVoice()
  settings()
  setLanguage('zh')
}
const readable=track=>track.cues.filter(c=>c[lang].trim())
function actions() {
  const eligible=tracks.filter(t=>readable(t).length).length
  $('generate').disabled=busy||!eligible||!$('voice').value
  $('trial').disabled=busy||!tracks[active]||!readable(tracks[active]).length||!$('voice').value
  $('generate').innerHTML=icon('wave')+(busy?'正在处理':eligible>1?'批量生成 ('+eligible+')':'开始配音')
  $('summary').hidden=!tracks.length
  $('summary').textContent='可生成 '+eligible+' 份 · 共 '+tracks.reduce((n,t)=>n+readable(t).length,0)+' 句'+(eligible<tracks.length?' · 无选定语言的文件将跳过':'')
}
function queue() {
  $('count').textContent=tracks.length
  $('clear').hidden=!tracks.length
  $('demo').hidden=!!tracks.length
  $('drop').classList.toggle('compact',!!tracks.length)
  $('fileList').innerHTML=tracks.map((t,i)=>{
    const count=readable(t).length
    return '<div class="file '+(i===active?'active':'')+'"><button class="choose" data-track="'+i+'"><span class="ext">'+esc(t.name.split('.').pop().toUpperCase())+'</span><span class="filename"><b>'+esc(t.name)+'</b><small>'+clock(t.end).slice(0,8)+' · 选读 '+count+' / '+t.cues.length+' 句'+(count?'':' · 将跳过')+'</small></span></button><button class="quiet" aria-label="移除字幕" data-remove="'+i+'">'+icon('remove')+'</button></div>'
  }).join('')
  actions()
}
$('fileList').onclick=e=>{
  const b=e.target.closest('button')
  if(!b) return
  if(b.dataset.remove!==undefined) {
    const idx=Number(b.dataset.remove)
    tracks.splice(idx,1)
    active=Math.max(0,Math.min(active-(idx<active?1:0),tracks.length-1))
  } else active=Number(b.dataset.track)
  page=0
  render()
}
function preview() {
  const track=tracks[active]
  $('preview').hidden=!track
  if(!track) return
  $('selected').textContent=track.name
  $('tips').textContent='仅朗读下方文本，可直接修订。空白句跳过，默认音色跟随右侧设置。'
  const start=page*pageSize
  $('cues').innerHTML=track.cues.slice(start,start+pageSize).map((c,index)=>{
    const i=start+index
    return '<div class="cue" data-index="'+i+'"><div class="cueheader"><b>'+(i+1)+'</b> '+clock(c.start)+' – '+clock(c.end)+'<select aria-label="第 '+(i+1)+' 句音色"><option value="">默认音色</option>'+voiceOptions()+'</select><button class="link" '+(busy||!c[lang].trim()?'disabled':'')+'>重生成</button></div><textarea rows="1" aria-label="第 '+(i+1)+' 句选读文本" placeholder="该语言为空，跳过此句">'+esc(c[lang])+'</textarea></div>'
  }).join('')
  $('cues').querySelectorAll('.cue').forEach(row=>{
    const i=Number(row.dataset.index), cue=track.cues[i]
    const select=row.querySelector('select'), button=row.querySelector('button')
    select.value=cue.voice||''
    select.onchange=()=>cue.voice=select.value
    const area=row.querySelector('textarea')
    const resize=()=>{area.style.height='auto';area.style.height=(area.scrollHeight+3)+'px'}
    resize()
    area.oninput=()=>{
      cue[lang]=area.value
      button.disabled=busy||!cue[lang].trim()
      resize()
      queue()
    }
    button.onclick=()=>{
      cue.revision=crypto.randomUUID()
      startJob('single',i)
    }
  })
  $('prev').disabled=!page
  $('next').disabled=start+pageSize>=track.cues.length
  $('page').textContent=(page+1)+' / '+Math.ceil(track.cues.length/pageSize)
}
function render(){queue();preview()}
$('clear').onclick=()=>{tracks=[];active=page=0;render()}
function turnPage(delta){page+=delta;preview();$('preview').scrollIntoView({block:'start'})}
$('next').onclick=()=>turnPage(1)
$('prev').onclick=()=>turnPage(-1)
async function addFiles(files) {
  const errors=[], previous=tracks.length
  for(const file of files) {
    try {
      const t=await upload('parse',file)
      t.end=t.cues.reduce((end,c)=>Math.max(end,c.end),0)
      tracks.push(t)
    } catch(error){errors.push(file.name+' · '+error.message)}
  }
  if(tracks.length>previous){active=previous;page=0}
  render()
  if(errors.length)toast(errors.join('；'))
}
$('drop').onclick=()=>$('files').click()
$('files').onchange=e=>{addFiles([...e.target.files]);e.target.value=''}
$('drop').ondragover=e=>{e.preventDefault();$('drop').classList.add('drag')}
$('drop').ondragleave=()=>$('drop').classList.remove('drag')
$('drop').ondrop=e=>{e.preventDefault();$('drop').classList.remove('drag');addFiles([...e.dataTransfer.files])}
$('demo').onclick=()=>addFiles([new File(['1\n00:00:00,500 --> 00:00:04,500\n你好，欢迎回来。\nHello, welcome back.\n\n2\n00:00:05,000 --> 00:00:08,500\n我们明天见。\nSee you tomorrow.'], '双语示例.srt')])

function processing(value) {
  busy=value
  $('options').disabled=busy
  $('reset').disabled=busy
  $('history').disabled=busy
  actions()
  preview()
}
async function startJob(type,index) {
  if(busy)return
  const batch=[]
  for(const t of type==='all'?tracks:[tracks[active]]) {
    let cues=t.cues.map((c,i)=>({number:i+1,start:c.start,end:c.end,text:c[lang].trim(),
      revision:c.revision||'',voice:c.voice||$('voice').value})).filter(c=>c.text)
    if(type==='trial')cues=cues.slice(0,3)
    if(type==='single')cues=cues.filter(c=>c.number===index+1)
    if(!cues.length)continue
    if(type==='single'){cues[0].end-=cues[0].start;cues[0].start=0}
    batch.push({name:t.name,cues,end:type==='all'?t.end:cues.at(-1).end})
  }
  if(!batch.length)return
  processing(true)
  try {
    const data={lang,mode:$('mode').value,limit:Number($('speed').value),tracks:batch}
    const {id}=await api('jobs',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})
    current=id
    const title=({single:'单句重生成',trial:'试听',all:'配音'})[type]+' · '+(lang==='zh'?'中文':'英文')+' · '+batch[0].name+(batch.length>1?' 等 '+batch.length+' 份':'')
    historyItems.unshift({id,title,time:new Date().toLocaleString()})
    historyItems=historyItems.slice(0,60)
    localStorage.setItem('jobs',JSON.stringify(historyItems))
    await poll()
    $('results').scrollIntoView({behavior:'smooth',block:'nearest'})
  } catch(error){processing(false);toast(error.message)}
}
$('trial').onclick=()=>startJob('trial')
$('generate').onclick=()=>startJob('all')
$('stop').onclick=async()=>{
  try {await api('jobs/'+current+'/stop',{method:'POST'});toast('当前句完成后停止，已合成的句子会保留')}
  catch(error){toast(error.message)}
}
$('resume').onclick=async()=>{
  if(busy)return
  processing(true)
  try {
    const title=historyItems.find(h=>h.id===current)?.title||'继续配音'
    const {id}=await api('jobs/'+current+'/resume',{method:'POST'})
    current=id
    historyItems.unshift({id,title,time:new Date().toLocaleString()})
    localStorage.setItem('jobs',JSON.stringify(historyItems.slice(0,60)))
    await poll()
  } catch(error){processing(false);toast(error.message)}
}
async function poll() {
  clearTimeout(timer)
  const job=current
  try {
    const state=await api('jobs/'+job)
    if(current!==job)return
    const running=['running','queued'].includes(state.state)
    $('results').hidden=false
    $('stop').hidden=!running
    $('resume').hidden=!['stopped','error'].includes(state.state)
    $('zip').hidden=!state.zip
    const url='/api/jobs/'+job+'/download/'
    $('zip').href=url+'-1'
    $('resultTitle').textContent=(state.lang==='zh'?'中文':'英文')+' · '+labels[state.state]
    const container=$('progress')
    if(container.dataset.job!==job){container.replaceChildren();container.dataset.job=job}
    state.files.forEach((f,i)=>{
      let row=container.children[i]
      if(!row){row=document.createElement('article');container.append(row)}
      if(row.dataset.done)return
      const ready=f.state==='done'
      const status=state.state==='stopped'&&!ready?'已停止':labels[f.state]
      row.innerHTML='<div class="row"><b>'+esc(f.name)+'</b>'+(ready?'<a href="'+url+i+'" download="'+esc(f.output)+'">下载 WAV</a>':'')+'</div><div class="details">'+status+' · '+f.done+' / '+f.total+' 句</div>'+
        (f.error?'<div class="warn">'+esc(f.error)+'</div>':'')+
        (f.warnings.length?'<div class="warn">请复查时间轴，第 '+f.warnings.join('、')+' 句超时或顺延</div>':'')+
        (ready?'<audio controls preload="none" src="'+url+i+'"></audio>':'<progress value="'+f.done+'" max="'+f.total+'"></progress>')
      if(ready)row.dataset.done='1'
    })
    if(state.error)toast(state.error)
    if(busy!==running)processing(running)
    if(running)timer=setTimeout(poll,1300)
  } catch(error){toast(error.message);processing(false)}
}
$('history').onclick=()=>{
  $('past').innerHTML=historyItems.map((h,i)=>'<button data-id="'+i+'">'+esc(h.title)+'<small>'+esc(h.time)+'</small></button>').join('')||'还没有生成记录'
  document.querySelector('dialog').showModal()
}
$('close').onclick=()=>document.querySelector('dialog').close()
$('past').onclick=async e=>{
  const button=e.target.closest('button')
  if(!button)return
  current=historyItems[Number(button.dataset.id)].id
  $('close').click()
  await poll()
  $('results').scrollIntoView({block:'nearest'})
}
async function init(){
  settings()
  try{
    const info=await api('info')
    voices=info.voices
    $('voice').innerHTML=voiceOptions()
    $('voice').value=voices.includes('voice_03.wav')?'voice_03.wav':voices[0]
    $('engine').textContent=info.online?'IndexTTS 2.5 已连接':'生成时启动 IndexTTS'
    $('engine').classList.toggle('ready',info.online)
    changeVoice()
    render()
    if(historyItems.length){current=historyItems[0].id;await poll()}
  }catch(error){toast(error.message)}
}
init()
