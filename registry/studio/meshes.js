/* A 3D model on the stage: the viewer, the formats it downloads as, and the
 * picture it came from. A 3D studio spreads `mesh` into its page. */
let seen=null
const many=n=>Number(n).toLocaleString('en-US')
const at=(r,f,n)=>`api/results/${r.id}/model?format=${f}${n?`&faces=${n}`:''}`
const FEWER=[100000,40000,10000,5000,1000]
/* Ways to look at it, each with a ball that looks that way. A bare shape is its
 own clay, and has no colour to show. */
const LOOKS=[['model','Textured'],['clay','Shape'],['normals','Surface'],['colour','Colour'],
 ['lights/forest.exr','Forest'],['lights/sunset.exr','Sunset'],['lights/courtyard.exr','Courtyard']]
const look=()=>seen?.look(document.querySelector('.looks [aria-pressed=true]').dataset.look).catch(()=>fail('That light could not be loaded.'))
const looks=r=>(r.textured?LOOKS:[['model','Shape'],LOOKS[2],...LOOKS.slice(4)])
 .map(([v,name],i)=>`<button type="button" class="pick" data-look="${v}" aria-pressed="${!i}"><i class="ball ${name.toLowerCase()}"></i>${name}</button>`).join('')
const mesh={icon:'cube',
 result:r=>`<div class="screen tall"><div class="three" id="three"></div><span class="note" id="note">Opening it…</span></div>
 <div class="looks" role="group" aria-label="How to look at it">${looks(r)}</div>
 <div class="acts" id="formats">${['glb','obj','stl','ply'].map((f,i)=>`<a class="chip${i?'':' magic'}" data-format="${f}" href="${at(r,f)}" download>${svg('down')}${i?'':'Download '}${f.toUpperCase()}</a>`).join('')}${r.fewer?`<label class="chip">Triangles <input type="number" id="fewer" min="100" max="${r.faces}" step="1" list="fewers" placeholder="All ${many(r.faces)}"></label><datalist id="fewers">${FEWER.filter(n=>n<r.faces).map(n=>`<option value="${n}">`).join('')}</datalist>`:''}</div>
 <div class="acts">${chip(`data-again="${r.id}"`,'again','Try again')}${chip(`data-del="${r.id}"`,'bin','Delete')}</div>`,
 async shown(r){
  const box=$('three'),fewer=$('fewer')
  if(fewer)fewer.onchange=()=>{const n=Math.round(fewer.value)
   fewer.value=!n||n>=r.faces?'':Math.max(100,n)
   for(const a of $('formats').querySelectorAll('[data-format]'))a.href=at(r,a.dataset.format,fewer.value)}
  const {show}=await import('./viewer.js')
  if(!box.isConnected)return
  seen=show(box,`files/${r.file}`,{onReady:c=>{const n=$('note');if(n)n.textContent=`Drag to turn · ${many(c.triangles)} triangles`},
   onFail:()=>{const n=$('note');if(n)n.textContent='This browser cannot show it. Download it instead.'}});look()},
 hidden(){seen?.close();seen=null},
 live:j=>j.inputs?`<div class="from checks">${Object.values(j.inputs).map(f=>`<img src="files/${f}" alt="">`).join('')}</div>`:'',
 tile:r=>({img:`files/${r.id}.jpg`,alt:'3D model',tag:r.textured?'':'Shape only'}),
 act(d,r,b){
  if(d.look){for(const o of b.parentNode.children)o.setAttribute('aria-pressed',o===b);look()}
  if(d.again)page.again(r)}}
/* "Or try one of these", under an empty slot. */
function examples(box,o){
 const draw=()=>{box.hidden=!s.examples?.length||!!o.value
  if(!box.childElementCount&&s.examples)box.innerHTML=s.examples.map(n=>`<button type="button" class="checks" data-example="${esc(n)}" aria-label="Use this example"><img loading="lazy" src="examples/${encodeURIComponent(n)}" alt=""></button>`).join('')}
 box.onclick=async e=>{const b=e.target.closest('[data-example]');if(!b)return
  const url=`examples/${encodeURIComponent(b.dataset.example)}`
  const blob=await(await fetch(url)).blob();o.set({file:new File([blob],b.dataset.example,{type:blob.type}),url})}
 return draw}
