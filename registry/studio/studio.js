/* What every studio page shares: the tiles, the pictures people drop in, the
 * stage that shows the job and its result, and the gallery. A page defines its
 * tasks and how its results look, then calls studio(). */
const $=id=>document.getElementById(id)
const I={
 film:'<rect x="3" y="5" width="18" height="14" rx="2.5"/><path d="M10 9.200v5.600l4.800-2.800z"/>',
 pic:'<rect x="3" y="4" width="18" height="16" rx="2.500"/><circle cx="8.500" cy="9.500" r="1.600"/><path d="m4 17.500 5-4.500 3.500 3 3.500-3.500 4.500 4"/>',
 brush:'<path d="M4 20c0-3 1.600-4.500 3.600-4.500S11 17 11 18.200 9.800 20 8 20z"/><path d="M10 15.500 19 5.500"/>',
 star:'<path d="m12 3 1.900 5.100L19 10l-5.100 1.900L12 17l-1.900-5.100L5 10l5.100-1.900z"/><path d="M19 16v4M17 18h4"/>',
 up:'<path d="M12 16V5M7.500 9 12 4.500 16.500 9"/><path d="M4 16v3.500h16V16"/>',
 down:'<path d="M12 4.500V16M7.500 12l4.500 4.500L16.500 12"/><path d="M4 16v3.500h16V16"/>',
 again:'<path d="M19.500 12a7.500 7.500 0 1 1-2.200-5.300L19.500 9"/><path d="M19.500 4.500V9H15"/>',
 dice:'<rect x="4" y="4" width="16" height="16" rx="3.500"/><path d="M8.500 8.500v.01M15.500 8.500v.01M12 12v.01M8.500 15.500v.01M15.500 15.500v.01" stroke-width="2.600"/>',
 bin:'<path d="M5 7h14M10 7V4.500h4V7M7 7l.8 12.500h8.400L17 7"/>',
 folder:'<path d="M3.500 18V6.500a1.500 1.500 0 0 1 1.500-1.500h4.500l2 2.500H19a1.500 1.500 0 0 1 1.500 1.500v9a1.500 1.500 0 0 1-1.500 1.500H5A1.500 1.500 0 0 1 3.500 18z"/>',
 x:'<path d="m7 7 10 10M17 7 7 17"/>',
 cube:'<path d="m12 3 8 4.500v9L12 21l-8-4.500v-9z"/><path d="m4 7.500 8 4.500 8-4.500M12 12v9"/>',
 cubes:'<path d="m8 3.500 5 2.800v5.400l-5 2.800-5-2.800V6.300z"/><path d="m3 6.300 5 2.800 5-2.800M8 9.100v5.400"/><path d="m16 11 5 2.800v4.400L16 21l-5-2.800v-2"/><path d="M21 13.800 16 16.500V21"/>',
 note:'<path d="M9 18V6l10-2v12"/><circle cx="6.500" cy="18" r="2.500"/><circle cx="16.500" cy="16" r="2.500"/>',
 pen:'<path d="m5 19 1-4L16.500 4.500l3 3L9 18z"/><path d="M14 7l3 3"/>',
 horn:'<path d="M4 10v4M8 7v10M12 4v16M16 8v8M20 10.500v3"/>',
 cam:'<rect x="3" y="7.500" width="18" height="12" rx="2.500"/><path d="M8.500 7.500 10 4.500h4l1.500 3"/><circle cx="12" cy="13.500" r="3.300"/>',
 turn:'<path d="M4 12c0-2.200 3.600-4 8-4s8 1.800 8 4-3.600 4-8 4"/><path d="m14.500 13-3 3 3 3"/>'}
const svg=n=>`<svg viewBox="0 0 24 24" aria-hidden="true">${I[n]}</svg>`
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))
const clock=t=>{t=Math.max(0,Math.round(t));return `${Math.floor(t/60)}:${String(t%60).padStart(2,'0')}`}
const chip=(data,icon,name,magic)=>`<button type="button" class="chip${magic?' magic':''}" ${data}>${svg(icon)}${esc(name)}</button>`
const save=(file,name,label='Download',magic=true)=>`<a class="chip${magic?' magic':''}" href="files/${file}" download="${esc(name)}">${svg('down')}${label}</a>`
/* Words a result was made from, all of them, to read and to copy. On plain http
 a page has no clipboard, so copy() falls back to selecting them. */
const said=(text,name='Prompt')=>text?`<div class="said"><div class="q">${name}<button type="button" class="chip" data-copy="1">Copy</button></div><p>${esc(text)}</p></div>`:''
async function copy(b){const p=b.closest('.said').querySelector('p')
 try{await navigator.clipboard.writeText(p.textContent)}catch{const r=document.createRange();r.selectNodeContents(p);const g=getSelection();g.removeAllRanges();g.addRange(r);document.execCommand('copy');g.removeAllRanges()}
 b.textContent='Copied';setTimeout(()=>{b.textContent='Copy'},1500)}
const s={now:0,at:0,llm:null,jobs:[],results:[],shown:null,ready:true}

async function call(path,opt){
 const r=await fetch(path,opt)
 if(!(r.headers.get('content-type')||'').includes('json'))throw Error(r.redirected?'Sign in to the Hub again.':'The app is not answering.')
 const d=await r.json();if(!r.ok)throw Error(typeof d.detail==='string'?d.detail:'That did not work.');return d}
function fail(e){$('err').textContent=e?e.message||e:'';$('err').hidden=!e;if(e)$('err').scrollIntoView({block:'nearest'})}

/* ---- My files: where the Hub keeps each person's own. A result goes there when
 they add it, and what is there can go into a slot. */
const added=()=>JSON.parse(localStorage['added'+location.pathname]||'[]')
const addChip=r=>added().includes(r.id)?`<button type="button" class="chip" disabled>${svg('folder')}In my files</button>`:chip('data-add="1"','folder','Add to my files',true)
async function add(b,r){
 fail();b.disabled=true;b.lastChild.textContent='Adding…'
 try{const file=await fetch(`files/${r.file}`);if(!file.ok)throw Error('That result is gone.')
  const about={model:location.pathname.split('/')[2],prompt:page.words?page.words(r):r.sent||r.prompt,seed:r.seed,seconds:r.took}
  await call('/api/media',{method:'POST',body:new Blob([JSON.stringify(about),'\n',await file.blob()])})
  localStorage['added'+location.pathname]=JSON.stringify([...added().filter(id=>s.results.some(r=>r.id===id)),r.id])}
 catch(e){fail(e)} b.outerHTML=addChip(r)}
async function fromMine(kind,take){
 const d=document.createElement('dialog');d.className='card';d.onclose=()=>d.remove()
 d.innerHTML=`<div class="q">My files${chip('data-close="1"','x','Close')}</div><div class="tiles"></div>`
 document.body.append(d);d.showModal()
 const show=html=>{d.lastChild.innerHTML=html}
 d.onclick=async e=>{const b=e.target.closest('button');if(!b)return;d.close()
  if(b.dataset.file)try{const blob=await(await fetch(b.dataset.file)).blob();take(new File([blob],b.dataset.file.split('/').pop(),{type:blob.type}))}catch(x){fail(x)}}
 try{show((await call('/api/media')).files.filter(f=>f.kind===kind).map(f=>`<button type="button" class="tile" data-file="${f.path}" aria-label="${esc(f.prompt?.slice(0,80)||'Upload')}">${kind==='image'
  ?`<img loading="lazy" src="/api/media/${f.name}/thumb" alt="">`:`<video src="${f.path}#t=0.5" preload="metadata" muted></video>`}</button>`).join('')||'Nothing here yet.')}catch(x){show(esc(x.message))}}

/* ---- the tiles: {key:{group,icon,name}}; one group needs no heading */
function tiles(tasks,now){
 const groups=[...new Set(Object.values(tasks).map(t=>t.group||''))]
 $('tasks').innerHTML=groups.map(g=>`<div>${g?`<h2>${g}</h2>`:''}<div class="row">${Object.entries(tasks).filter(([,t])=>(t.group||'')===g)
  .map(([k,t])=>`<button type="button" class="task" data-task="${k}" aria-pressed="${k===now}">${svg(t.icon)}${t.name}</button>`).join('')}</div></div>`).join('')}
/* ---- rows of choices: [[value,label]] */
const picks=(name,options,now)=>options.map(([v,l])=>`<button type="button" class="pick" data-pick="${name}" data-value="${esc(v)}" aria-pressed="${String(v)===String(now)}">${l}</button>`).join('')
const shapes=(name,list,now)=>picks(name,list.map(r=>{const [w,h]=r.split(':').map(Number),k=26/Math.max(w,h);return [r,`<i style="width:${w*k}px;height:${h*k}px"></i>${r}`]}),now)
/* ---- sliders say their number */
function sliders(){for(const r of document.querySelectorAll('input[type=range]')){const show=()=>r.nextElementSibling.value=r.value;r.addEventListener('input',show);show()}}
const set=(id,v)=>{const e=$(id);e.value=v;e.dispatchEvent(new Event('input'))}

/* ---- "Improve with <model>": a link to the Hub when none is running */
const llmChip=(id,busy,label='Improve',none='Start a language model to improve this')=>s.llm
 ?`<button type="button" class="chip magic" id="${id}" ${busy?'disabled':''}>${svg('star')}${busy?'Writing…':`${label} with ${esc(s.llm.name)}`}</button>`
 :`<a class="chip" href="/">${svg('star')}${none}</a>`

/* ---- better words: fills `box` under a text field; `ask()` returns a promise of
 the new text. draw() again when the LLM or the task changes. */
function better(field,box,ask,{empty=false,label,none}={}){
 let before=null,busy=false
 const draw=()=>{box.innerHTML=llmChip('',busy,label,none)+(before!==null&&!busy?chip('data-undo="1"','again','Back to my words'):'')}
 box.onclick=async e=>{const b=e.target.closest('button');if(!b)return
  if(b.dataset.undo){field.value=before;before=null;return draw()}
  if(!empty&&!field.value.trim())return fail('Say what you want first.')
  fail();busy=true;draw();const mine=field.value
  try{const words=await ask();if(field.value===mine){before=mine;field.value=words}}catch(x){fail(x)}
  busy=false;draw()}
 return {draw,forget(){before=null;draw()}}}

/* ---- pictures (or videos) dropped in, one slot each: {box,name,hint}; slot.value is {file|id,url} */
const slots={}
function slot(key,{name='',kind='image',hint='',onchange=()=>{}}={}){
 const what=kind==='image'?'picture':'video';hint=hint||`Choose or drop a ${what}`
 const box=document.createElement('div');box.className='slot'
 const o=slots[key]={box,name,onchange,value:null,set(v){o.value=v;draw();onchange(v)}}
 const input=Object.assign(document.createElement('input'),{type:'file',accept:kind+'/*',hidden:true})
 const take=f=>{if(!f)return;if(!f.type.startsWith(kind+'/'))return fail(`That is not a ${what}.`);fail();o.set({file:f,url:URL.createObjectURL(f)})}
 input.onchange=()=>{take(input.files[0]);input.value=''}
 function draw(){
  box.innerHTML=`<button type="button" class="drop${o.value?' full checks':''}" aria-label="${esc(name||hint)}">${!o.value?svg('up')+esc(hint):kind==='image'?`<img src="${o.value.url}" alt="">`:`<video src="${o.value.url}" muted autoplay loop playsinline></video>`}</button>`
   +(o.value?`<button type="button" class="off" aria-label="Remove">${svg('x')}</button>${name?`<b>${esc(name)}</b>`:''}`:chip('','folder','From my files'))
  box.append(input)
  const d=box.firstChild;d.onclick=()=>input.click()
  d.ondragover=e=>{e.preventDefault();d.classList.add('over')};d.ondragleave=()=>d.classList.remove('over')
  d.ondrop=e=>{e.preventDefault();d.classList.remove('over');take(e.dataTransfer.files[0])}
  if(o.value)box.querySelector('.off').onclick=()=>o.set(null);else box.querySelector('.chip').onclick=()=>fromMine(kind,take)}
 draw();return o}
const attach=(f,field,o)=>{const v=o?.value;if(!v)return;if(v.file)f.set(field,v.file);else{f.set(field+'_result',v.id);if(v.role)f.set(field+'_role',v.role)}}

/* ---- the stage and the gallery.
 page = {name, icon, tasks, like(j): what makes two jobs take as long,
         result(r): its html, shown(r): after it is drawn, hidden(): before it goes,
         live(j): extra html while it runs, tick(j), tile(r): {img|text, tag}, act(dataset,r)} */
let page,drawn='',timer
const usual=j=>s.results.find(r=>page.like(r)===page.like(j))?.took
const current=()=>{const j=s.jobs.find(j=>j.id===s.shown)||(!s.results.some(r=>r.id===s.shown)&&s.jobs[0])
 return {j,r:s.results.find(r=>r.id===s.shown)||(!j&&s.results[0])}}
function stage(){
 const {j,r}=current(),key=j?`${j.id}${j.state}${j.ahead}`:r?r.id:'none'
 if(drawn!==key){page.hidden?.();const el=$('stage')
  if(j&&j.state==='running')el.innerHTML=`<div class="screen"><div class="busy"><h2 id="doing"></h2><b id="tick"></b><div class="bar" id="bar"><i></i></div><span id="left" class="words"></span></div></div>${page.live?.(j)||''}<div class="words">${esc(j.prompt)}</div><div class="acts">${chip(`data-drop="${j.id}"`,'bin','Stop')}</div>`
  else if(j&&j.state==='waiting')el.innerHTML=`<div class="screen"><div class="busy"><h2>${j.ahead>1?`${j.ahead} ahead of yours`:'Next in line'}</h2></div></div><div class="words">${esc(j.prompt)}</div><div class="acts">${chip(`data-drop="${j.id}"`,'bin','Cancel')}</div>`
  else if(j)el.innerHTML=`<div class="screen"><div class="busy"><h2>That did not work</h2><span class="err">${esc(j.error)}</span></div></div><div class="acts">${chip(`data-drop="${j.id}"`,'bin','Clear')}</div>`
  else if(!r)el.innerHTML=`<div class="screen"><div class="empty">${svg(page.icon)}Your result shows here</div></div>`
  else{el.innerHTML=page.result(r);if(!r.answer)el.querySelector('[data-del]').parentNode.insertAdjacentHTML('afterbegin',addChip(r))}
  drawn=key
  if(j?.state==='running')page.liveShown?.(j)
  if(!j&&r)page.shown?.(r)}
 if(j&&j.state==='running'){
  const t=s.now-j.started+(Date.now()-s.at)/1000,u=usual(j),p=j.progress||0,left=p>.08?t/p*(1-p):u?Math.max(0,u-t):0
  $('doing').textContent=j.doing||'Making it…';$('tick').textContent=clock(t)
  const done=p||(u?Math.min(.97,t/u):0);$('bar').hidden=!done;$('bar').firstChild.style.width=Math.min(98,done*100)+'%'
  $('left').textContent=left>1?`About ${clock(left)} left`:'';page.tick?.(j)}}
function gallery(){
 $('gallery').hidden=!(s.results.length+s.jobs.length)
 const html=s.jobs.slice().reverse().map(j=>`<button class="tile wait" data-show="${j.id}" aria-pressed="${j.id===s.shown}">${{waiting:'Waiting',running:'Making it…',failed:'Did not work'}[j.state]}</button>`).join('')
  +s.results.map(r=>{const t=page.tile(r);return `<button class="tile${t.text?' song-tile':''}" ${t.style?`style="${t.style}"`:''} data-show="${r.id}" aria-pressed="${r.id===s.shown}" aria-label="${esc(t.alt||t.text)}">${t.img?`<img loading="lazy" src="${t.img}" alt="">`:esc(t.text)}${t.tag?`<span>${t.tag}</span>`:''}</button>`}).join('')
 if($('tiles').dataset.html!==html){$('tiles').innerHTML=html;$('tiles').dataset.html=html}}
async function refresh(){
 clearTimeout(timer)
 try{const d=await call('api/state'),llm=s.llm?.id,had=s.results.length
  Object.assign(s,d,{at:Date.now()})
  $('loading').hidden=s.ready
  if(s.shown===null)s.shown=s.jobs[0]?.id??s.results[0]?.id??null
  if(s.llm?.id!==llm)page.llm?.()
  if(s.results.length!==had||!s.seen)page.results?.()
  s.seen=true
  stage();gallery()}catch(e){console.warn(e)}
 timer=setTimeout(refresh,s.jobs.some(j=>j.state!=='failed')||!s.ready?2000:8000)}
/* Send the form; `body` is a FormData. */
async function run(body){
 fail();$('go').disabled=true
 try{const j=await call('api/run',{method:'POST',body});s.shown=j.id;await refresh();if(innerWidth<900)$('stage').scrollIntoView({behavior:'smooth'})}
 catch(e){fail(e)} $('go').disabled=false}
function studio(p){
 page=p
 document.body.insertAdjacentHTML('afterbegin',`<div class="wrap"><header><h1>${esc(p.name)}</h1><a href="/">Spark AI Hub</a></header>
 <div class="loading" id="loading" hidden>Loading the model. You can fill this in meanwhile.</div>
 <nav class="tasks" id="tasks" aria-label="What to make"></nav><div class="main" id="main"><section class="stage card" id="stage" aria-live="polite"></section></div>
 <section class="gallery" id="gallery" hidden><h2>Your results <small>Cleared when the app stops</small></h2><div class="tiles" id="tiles"></div></section></div>`)
 const form=$('form');form.className='card';$('main').prepend(form)
 form.insertAdjacentHTML('beforeend','<div class="err" id="err" role="alert" hidden></div><button class="go" id="go"></button>')
 $('tiles').onclick=e=>{const b=e.target.closest('[data-show]');if(b){s.shown=b.dataset.show;stage();gallery();$('stage').scrollIntoView({block:'nearest',behavior:'smooth'})}}
 $('stage').onclick=async e=>{const b=e.target.closest('button');if(!b)return;const d=b.dataset
  if(d.del||d.drop){try{await call(d.del?`api/results/${d.del}`:`api/jobs/${d.drop}`,{method:'DELETE'})}catch(x){fail(x)}
   const kept=d.drop;s.shown=null;await refresh();if(kept&&s.results.some(r=>r.id===kept)){s.shown=kept;stage();gallery()}}
  else if(d.copy)copy(b)
  else if(d.add)add(b,current().r)
  else page.act?.(d,current().r,b)}
 setInterval(()=>{if(s.jobs.some(j=>j.id===s.shown&&j.state==='running'))stage()},1000)
 sliders();refresh()}
/* Put a picked or made picture into a task and bring the form into view. */
const toForm=()=>$('form').scrollIntoView({block:'start',behavior:'smooth'})
