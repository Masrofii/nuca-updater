

const ZONES = __DATA__;
const GEN = __GEN__; // {data: last site-data update, pub: this copy's publish time}
// ---- theme (light/dark, remembered across visits) ----
(function(){
  const btn = document.getElementById('themeBtn');
  const apply = t => { document.documentElement.dataset.theme = t; if (btn) btn.textContent = t === 'dark' ? '☀️' : '🌙'; };
  let t = null;
  try { t = localStorage.getItem('nuca-theme'); } catch(e) {}
  if (!t && window.matchMedia) t = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  apply(t || 'light');
  if (btn) btn.addEventListener('click', () => {
    const nt = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem('nuca-theme', nt); } catch(e) {}
    apply(nt);
  });
})();
let cur = 'ALL', page = 1, mapZone = '3611';
const PAGE_SIZE = 60;
const fmt = n => n.toLocaleString('en-US',{maximumFractionDigits:0});
const fmt1 = n => (Math.round(n*10)/10).toLocaleString('en-US');
const fmt2 = n => n.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});

// global ranges across ALL zones (fair cross-zone comparison)
const ALLPLOTS0 = Object.values(ZONES).flatMap(z=>z.plots);
const G = { mnP: Math.min(...ALLPLOTS0.map(p=>p.price)), mxP: Math.max(...ALLPLOTS0.map(p=>p.price)),
            mnA: Math.min(...ALLPLOTS0.map(p=>p.area)), mxA: Math.max(...ALLPLOTS0.map(p=>p.area)) };
const EVC = [['services','توفر الخدمات',8],['prestige','رقي المنطقة',7],['resale','سهولة إعادة البيع',9],['build','إمكانية البناء قريباً',7],['location','جودة الموقع',9],['transport','المواصلات العامة',6],['goods','سلع بأسعار مناسبة',4],['climate','الجو العام',4]];
const CITY_W = 25/54; // city criteria compressed from 54 to 25 points (10 points moved to building conditions)
const COND_MAX = 2.0; // best built-area ratio (50% x 4 floors) earns the full 10 condition points

function prep(z){
  const ev = z.eval || {services:0,prestige:0,resale:0,build:0,location:0,transport:0,goods:0,climate:0};
  const cityRaw = EVC.reduce((s,[k])=>s+(ev[k]||0),0);
  const cityPts = cityRaw * CITY_W;
  const condPts = z.cond ? Math.round(z.cond.ratio/COND_MAX*10*10)/10 : 5;
  z.plots.forEach(p=>{
    p.zid = z.id; p.zname = z.name; p.city = z.city||''; p.ev = ev;
    p.zshort = (z.city? z.city.replace('مدينة ','')+' • ':'') + z.short;
    const dist = p.corner+p.garden+p.sea;
    const cCorn = Math.min(15,(p.corner/8)*15);
    const cGard = Math.min(12,(p.garden/8)*12) + (p.sea>0?3:0);
    const cVal = ((G.mxP-p.price)/(G.mxP-G.mnP))*25;
    const cArea = ((p.area-G.mnA)/(G.mxA-G.mnA))*13;
    p.comp = {corner:Math.round(cCorn*10)/10, garden:Math.round(cGard*10)/10, value:Math.round(cVal*10)/10, area:Math.round(cArea*10)/10, cond:condPts, cityRaw:Math.round(cityRaw*10)/10, city:Math.round(cityPts*10)/10};
    p.cond = z.cond || null;
    p.dist = dist;
    p.wind = p.dir==='NE' ? 4 : p.dir==='NW' ? 3 : (p.corner>0 ? 2 : (p.garden>0 ? 1 : 0)); // NE best, then NW (east matters more), then any corner, then garden-facing
    p.score = Math.round((cCorn+cGard+cVal+cArea+condPts+cityPts)*10)/10;
    p.egp = p.price * (z.egpMeter/p.base);
    const r=[];
    if(p.pre) r.push('متاحة — عليها حجز مبدئى قائم (حجز أولي، مش نهائي)'); else r.push('متاحة — بدون أي حجز (حرة بالكامل)');
    if(p.corner>0 && p.garden>0) r.push('ناصية + حدائق: واجهتان وتهوية متقاطعة للرياح الشمالية الغربية + إطلالة خضراء');
    else if(p.corner>0) r.push('ناصية: واجهتان، تهوية وإضاءة أفضل وفرصة تلقي الرياح الشمالية الغربية');
    else if(p.garden>0) r.push('مطلة على حدائق: إطلالة خضراء وهواء أنقى');
    if(p.dist===0) r.push('بدون تميز رسمي — تدفع السعر الأساسي فقط');
    if(z.cond){ const rt=z.cond.ratio, pct=Math.round(rt*100);
      if(rt>=1.9) r.push('اشتراطات بنائية قوية: نسبة بناء '+z.cond.build_pct+'% و'+z.cond.floors+' — مساحة بنائية '+pct+'% من الأرض');
      else if(rt<=1.4) r.push('اشتراطات بنائية أضعف: نسبة بناء '+z.cond.build_pct+'% و'+z.cond.floors+' — مساحة بنائية '+pct+'% فقط من الأرض');
      else r.push('اشتراطات بنائية متوسطة: نسبة بناء '+z.cond.build_pct+'% و'+z.cond.floors+' — مساحة بنائية '+pct+'% من الأرض'); }
    p.reasons = r.join(' • ');
  });
  return { mnP: Math.min(...z.plots.map(p=>p.price)), mxP: Math.max(...z.plots.map(p=>p.price)) };
}
const META={}; Object.values(ZONES).forEach(z=>META[z.id]=prep(z));
const allPlots = Object.values(ZONES).flatMap(z=>z.plots);
ZONES['ALL'] = {id:'ALL', name:'مقارنة عامة — كل القطع', plots: allPlots};
META['ALL'] = {mnP:G.mnP, mxP:G.mxP};
function assignRanks(plots){
  const ordered=[...plots].sort((a,b)=>b.score-a.score||((a.pre?1:0)-(b.pre?1:0)));
  ordered.forEach((p,i)=>{ p._r=i+1; });
  ordered.filter(p=>!p.pre).forEach((p,i)=>{ p._ra=i+1; });
}
Object.values(ZONES).filter(z=>z.id!=='ALL').forEach(z=>{ assignRanks(z.plots); z.plots.forEach(p=>{p.rankZone=p._r; p.rankZoneAvail=p._ra||null;}); });
assignRanks(allPlots); allPlots.forEach(p=>{p.rankGlobal=p._r; p.rankGlobalAvail=p._ra||null;});

// tabs
const tabsEl=document.getElementById('tabs');
[{id:'ALL',name:'🌍 مقارنة عامة',plots:allPlots},...Object.values(ZONES).filter(z=>z.id!=='ALL')].forEach(z=>{
  const b=document.createElement('button'); b.className='tab'+(String(z.id)===cur?' active':'');
  b.textContent = z.id==='ALL' ? z.name+' ('+z.plots.length+')' : (z.city? z.city.replace('مدينة ','')+' • ':'')+z.short+' ('+z.plots.length+')';
  b.onclick=()=>{cur=String(z.id); if(cur!=='ALL') mapZone=cur; page=1; initZone();};
  b.dataset.zid=z.id; tabsEl.appendChild(b);
});

// smooth pan/zoom with rAF
class PZ{
  constructor(box,img){ this.s=1; this.x=0; this.y=0; this.img=img; this.drag=null; this.ticking=false;
    box.querySelector('.zin').onclick=()=>{this.s=Math.min(6,this.s*1.3); this.apply();};
    box.querySelector('.zout').onclick=()=>{this.s=Math.max(1,this.s/1.3); if(this.s===1)this.x=this.y=0; this.apply();};
    box.querySelector('.zreset').onclick=()=>{this.s=1;this.x=this.y=0;this.apply();};
    box.addEventListener('pointerdown',e=>{this.drag={x:e.clientX-this.x,y:e.clientY-this.y}; box.setPointerCapture(e.pointerId);});
    box.addEventListener('pointermove',e=>{if(this.drag){this.x=e.clientX-this.drag.x; this.y=e.clientY-this.drag.y; this.apply();}});
    box.addEventListener('pointerup',()=>this.drag=null);
    box.addEventListener('pointercancel',()=>this.drag=null);
    box.addEventListener('wheel',e=>{e.preventDefault(); this.s=Math.min(6,Math.max(1,this.s*(e.deltaY<0?1.12:0.89))); if(this.s===1)this.x=this.y=0; this.apply();},{passive:false});
  }
  apply(){ if(this.ticking) return; this.ticking=true; requestAnimationFrame(()=>{ this.img.style.transform=`translate(${this.x}px,${this.y}px) scale(${this.s})`; this.ticking=false; }); }
}
function renderMap(){
  const chips=document.getElementById('mapChips');
  const zs = Object.values(ZONES).filter(z=>z.id!=='ALL');
  chips.style.display = cur==='ALL' ? 'flex':'none';
  if(cur==='ALL'){ chips.innerHTML = zs.map(z=>`<button class="${String(z.id)===mapZone?'active':''}" onclick="mapZone='${z.id}'; renderMap();">${z.short}</button>`).join(''); }
  const z = ZONES[cur==='ALL'? mapZone : cur];
  document.getElementById('maps').innerHTML = `<div class="maptitle">${z.city? z.city+' — ':''}${z.name} (Zone ${z.id})</div><div class="mapbox">
  <img src="${z.map}" alt="خريطة ${z.name}" decoding="async">
  <div class="wind">🧭 <b>الرياح السائدة: شمالية غربية ↘</b><br>الواجهات الشمالية والشمالية الغربية والنواصي هي الأفضل تهوية</div>
  <div class="mapbtns"><button class="zin">+</button><button class="zout">−</button><button class="zreset">⟲</button></div></div>`;
  const box=document.querySelector('#maps .mapbox'); new PZ(box, box.querySelector('img'));
  document.getElementById('mapnote').innerHTML = z.mapNote + ' <a target="_blank" rel="noopener" href="'+z.url+'">صفحة المنطقة في موقع الهيئة</a>';
}

const CITYNOTES = {
 'مدينة حدائق العاشر': 'مدينة جيل رابع (~39,400 فدان) انفصلت عن العاشر من رمضان سنة 2024/2025 وتطابق حدها الشمالي، على طريق القاهرة–الإسماعيلية الصحراوي. ملاصقة لمدينة صناعية كاملة الخدمات (مدارس وجامعة ومستشفيات ومولات) فالخدمات الأم قريبة، بينما خدماتها الداخلية ما زالت تتطور. أراضي غرب الحي 28 سُلمت فعلياً في فبراير–مارس 2025 فحركة البناء بدأت، وقرية المعرفة مخصص بها قطعة لجامعة. القطار الكهربائي الخفيف LRT يخدم منطقة العاشر ويربطها بالعاصمة الإدارية. الجو صحراوي: حرارة وأتربة أعلى نسبياً.',
 'مدينة سفنكس الجديدة': 'مدينة جيل رابع (~77 ألف فدان) تلتف حول مطار سفنكس الدولي، عند كم 55 طريق مصر–إسكندرية الصحراوي بين زايد وأكتوبر وقرب المتحف المصري الكبير. حي السليمانية من أرقى أحيائها (منتجع جولف قائم). الخدمات والمرافق ما زالت تُبنى، ولا توجد وسيلة نقل جماعي بعد — الاعتماد على المحاور والطرق. الطلب الاستثماري يتزايد مع المطار والمتحف، والأسعار ما زالت دون قلب الشيخ زايد.',
 'مدينة أكتوبر الجديدة': 'مدينة جيل رابع (~90–105 آلاف فدان) على طريق الواحات، ~10 دقائق من أكتوبر الحالية ومجاورة لحدائق أكتوبر. إسكان اجتماعي ضخم (151 ألف وحدة، نسبة كبيرة سُلمت وسُكنت) فالخدمات والأسواق تعمل وتتوسع وحركة البناء عالية. محطة «أكتوبر الجديدة» هي أولى محطات مونوريل غرب النيل (13 محطة حتى وادي النيل وتبادل مع مترو الخط الثالث) والتشغيل الكلي مستهدف 2027. الجو أكثر صحراوية: حرارة وأتربة أعلى نسبياً.'
};
function renderCityEval(){
  const zs = Object.values(ZONES).filter(z=>z.id!=='ALL');
  const cities = [...new Set(zs.map(z=>z.city))];
  document.getElementById('cityEval').innerHTML = cities.map(c=>{
    const cz = zs.filter(z=>z.city===c);
    return `<div class="panel" style="margin-bottom:13px"><div class="sec-h"><h2>${c}</h2></div>
    <div class="note" style="margin:0 0 12px">${CITYNOTES[c]||''}</div>
    <div class="picks">${cz.map(z=>{ const ev=z.eval, tot=EVC.reduce((s,[k])=>s+ev[k],0);
      return `<div class="pick" style="cursor:default"><div class="rk">تقييم المنطقة: ${fmt1(tot)} / 54 ← يُحتسب ${fmt1(tot*CITY_W)} / 25 نقطة</div><div class="no" style="font-size:16.5px">${z.short}</div><div class="meta">${EVC.map(([k,l,m])=>`${l}: <span class="scorebar"><i style="width:${ev[k]/m*100}%"></i></span> ${ev[k]}/${m}`).join('<br>')}${z.cond?'<br>اشتراطات البناء (لوحة المشروع الرسمية): نسبة بناء '+z.cond.build_pct+'% • '+z.cond.floors+' • ردود '+z.cond.set_f+' أمامي / '+z.cond.set_b+' خلفي / '+z.cond.set_s+' جانبي ← <b>'+fmt1(z.cond.ratio/COND_MAX*10)+' / 10</b> نقاط شروط بناء':''}</div></div>`;}).join('')}</div></div>`;
  }).join('') + '<div class="note">مصادر التقييم: أدلة سوق منشورة عن المدن الثلاث (Nawy وRE/MAX وAqarmap وحوار صحفي حديث مع رئيس جهاز أكتوبر الجديدة وأخبار تشغيل مونوريل غرب النيل). تقييم استرشادي قابل للتغير مع تطور الخدمات.</div>';
}

function initZone(){
  const z=ZONES[cur];
  document.querySelectorAll('.tab').forEach(t=>t.classList.toggle('active',t.dataset.zid===cur));
  const freeN=z.plots.filter(p=>!p.pre).length;
  document.getElementById('zoneHead').innerHTML = (cur==='ALL'
    ? `<h1>🌍 مقارنة عامة — كل القطع في خانة واحدة</h1><p>كل المناطق معاً • القيمة والمساحة بتتقاس على مستوى الكل (عدالة المقارنة) • اضغط أي قطعة يظهر ترتيبها وتفاصيلها</p>`
    : `<h1>${z.city? z.city+' — ':''}${z.name}</h1><p>Zone ${z.id} • اضغط على أي قطعة في الجدول يظهر ترتيبها وتفاصيلها • البيانات من موقع الهيئة الرسمي</p>`)
    + `<div class="kpis"><div class="kpi"><b>${z.plots.length}</b><span>إجمالي القطع</span></div><div class="kpi"><b>${freeN}</b><span>منها بدون حجز مبدئى</span></div>`
    + (cur==='ALL' ? `<div class="kpi"><b>${Object.values(ZONES).filter(x=>x.id!=='ALL').length}</b><span>منطقة في ${[...new Set(Object.values(ZONES).filter(x=>x.id!=='ALL').map(x=>x.city))].length} مدن</span></div><div class="kpi"><b>$${fmt(Math.min(...z.plots.map(p=>p.price)))}</b><span>أرخص قطعة</span></div>` : `<div class="kpi"><b>${fmt(z.egpMeter)} ج.م</b><span>سعر المتر المعلن بالجنيه</span></div><div class="kpi"><b>$${z.plots[0].base}</b><span>سعر المتر الأساسي</span></div>`)
    + `</div>`;
  renderMap();
  const m=META[cur], sl=document.getElementById('fMaxPrice');
  sl.min=Math.floor(m.mnP/500)*500; sl.max=Math.ceil(m.mxP/500)*500; sl.value=sl.max;
  document.getElementById('fMaxPriceNum').value=sl.max;
  document.getElementById('maxPriceVal').textContent='$'+fmt(+sl.max);
  document.querySelectorAll('.zonecol').forEach(e=>e.style.display = cur==='ALL' ? '' : 'none');
  renderCityEval(); renderPicks(); renderCorners(); renderPanel(); render();
}
function topPicks(){ return [...ZONES[cur].plots].sort((a,b)=>b.score-a.score||((a.pre?1:0)-(b.pre?1:0))).slice(0,5); }
function renderPicks(){
  document.getElementById('picks').innerHTML = topPicks().map((p,i)=>`<div class="pick" onclick="goToPlot(${p.zid},${p.plot})"><div class="rk">⭐ #${i+1} — ترتيبها العام ${p.rankGlobal}</div><div class="no">قطعة ${p.plot}${cur==='ALL'?' <small style="font-size:12px;color:var(--mut)">'+p.zshort+'</small>':''}</div><div class="meta">النقاط: <b>${p.score}</b> (قطعة ${fmt1(p.score-p.comp.city-p.comp.cond)} + بناء ${fmt1(p.comp.cond)} + مدينة ${fmt1(p.comp.city)}) • ${p.dist>0?('تميز $'+p.dist+'/م'):'بدون تميز رسمي'}<br>المساحة: ${fmt2(p.area)}م² • الدفعة: $${fmt(p.down)}<br><span class="pr">$${fmt(p.price)}</span> (≈ ${fmt(p.egp)} ج.م)<br>${p.reasons}</div></div>`).join('');
}
let sortKey=null;
const HEAD_SORT={plot:['plot','plotDesc'], score:['score','scoreAsc'], corner:['corner','cornerR'], wind:['wind','windR'], area:['areaDesc','areaAsc'], meter:['meterAsc','meterDesc'], price:['priceAsc','priceDesc'], egp:['egpAsc','egpDesc'], down:['downAsc','downDesc']};
function headSort(base){
  const pair=HEAD_SORT[base]; if(!pair) return;
  sortKey = (sortKey===pair[0]) ? pair[1] : pair[0];
  page=1; render();
}
function markSortHeaders(){
  document.querySelectorAll('th[data-sk]').forEach(th=>{
    const pair=HEAD_SORT[th.dataset.sk]; if(!pair) return;
    const on = sortKey===pair[0] || sortKey===pair[1];
    th.classList.toggle('sorted', on);
    const sp=th.querySelector('.sarr'); if(sp) sp.textContent = on ? (sortKey===pair[0]?' ▼':' ▲') : '';
  });
}
function windBadge(p){
  if(p.dir==='NE') return '<span class="badge b-ne">شمال شرق ★</span>';
  if(p.dir==='NW') return '<span class="badge b-nw">شمال غرب</span>';
  if(p.dir==='SE') return '<span class="badge b-s">جنوب شرق</span>';
  if(p.dir==='SW') return '<span class="badge b-s">جنوب غرب</span>';
  return p.wind===2 ? '<span class="badge b-w">تهوية متقاطعة</span>' : (p.wind===1 ? '<span class="badge b-g">هواء أنقى</span>' : '<span class="mut">عادية</span>');
}
function renderPanel(){
  const el=document.getElementById('panelBody'); if(!el) return;
  const zs=Object.values(ZONES).filter(z=>z.id!=='ALL');
  const tp=zs.reduce((s,z)=>s+z.plots.length,0), tc=zs.reduce((s,z)=>s+z.plots.filter(p=>p.corner>0).length,0), tpre=zs.reduce((s,z)=>s+z.plots.filter(p=>p.pre).length,0);
  const zts=GEN.zts||{}; const _tv=Object.values(zts); const _mx=_tv.length?Math.max(..._tv):0;
  const _stale=zs.filter(z=>zts[String(z.id)] && (_mx-zts[String(z.id)])>36*3600).map(z=>z.short);
  const staleNote=_stale.length? '<div class="note" style="margin-top:9px;color:#92400e">⚠️ مناطق بياناتها أقدم — آخر تحديث لها '+(GEN.staleDate||'')+': '+_stale.join(' • ')+'</div>' : '';
  el.innerHTML='<div class="kpis">'
   +'<div class="kpi"><b style="font-size:15px">'+GEN.data+'</b><span>📅 آخر تحديث لبيانات موقع الهيئة</span></div>'
   +'<div class="kpi"><b style="font-size:15px">'+(GEN.pub||'—')+'</b><span>☁️ آخر نشر لهذه النسخة</span></div>'
   +'<div class="kpi"><b>'+tp.toLocaleString('en-US')+'</b><span>قطعة في '+zs.length+' منطقة • '+tc+' ناصية • '+tpre+' حجز مبدئى</span></div>'
   +'<div class="kpi"><b>متزامن ✓</b><span>هذه النسخة مولّدة من آخر بيانات محفوظة</span></div></div>'
   + staleNote
   +'<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">'
   +'<a class="btn" target="_blank" rel="noopener" href="https://github.com/Masrofii/nuca-auto-update/actions/workflows/nuca-auto-update.yml">▶️ تشغيل تحديث الآن (GitHub)</a>'
   +'<a class="btn ghost" target="_blank" rel="noopener" href="https://github.com/Masrofii/nuca-auto-update">📦 ريبو التحديث التلقائي</a>'
   +'<button class="btn ghost" onclick="location.reload()">🔄 إعادة تحميل الصفحة</button></div>'
   +'<div class="note" style="margin-top:9px">التحديث التلقائي يعمل يومياً 8 صباحاً بتوقيت الرياض (سحب من موقع الهيئة ثم نشر) — زرار «تشغيل تحديث الآن» يفتح صفحة GitHub Actions لتشغيله يدوياً في أي وقت.</div>';
  const f=document.getElementById('footUpd'); if(f) f.textContent='آخر تحديث للبيانات: '+GEN.data+' • ';
}
function renderCorners(){
  const el=document.getElementById('cornersBoard'); if(!el) return;
  const groupsHTML=z=>{
    const cs=z.plots.filter(p=>p.corner>0);
    let h='';
    [['NE','🧭 شمال شرق — الأهم هوائياً'],['NW','🧭 شمال غرب'],['UNK','🧭 ناصية — الاتجاه لسه مش مُدخل'],['SE','🧭 جنوب شرق'],['SW','🧭 جنوب غرب']].forEach(([g,label])=>{
      const ps=cs.filter(p=>(p.dir||'UNK')===g).sort((a,b)=>b.area-a.area||b.score-a.score);
      if(!ps.length) return;
      h+='<h4 style="margin:13px 0 5px">'+label+' ('+ps.length+')</h4><div class="tblwrap" style="max-height:420px"><table><thead><tr><th>#</th><th>القطعة</th><th>الاتجاه</th><th>المساحة م²</th><th>الإجمالي $</th><th>الدفعة $</th><th>النقاط</th><th>الحالة</th></tr></thead><tbody>';
      h+=ps.map((p,i)=>'<tr data-zid="'+p.zid+'" data-plot="'+p.plot+'" style="cursor:pointer" title="اضغط لعرض تفاصيل القطعة"><td>'+(i+1)+'</td><td>'+(p.fav?'⭐ ':'')+'<b>'+p.plot+'</b></td><td>'+windBadge(p)+'</td><td>'+fmt2(p.area)+'</td><td>$'+fmt(p.price)+'</td><td>$'+fmt(p.down)+'</td><td><b>'+p.score+'</b></td><td><span class="badge b-av">متاحة</span>'+(p.pre?' <span class="badge b-g">حجز مبدئى</span>':'')+'</td></tr>').join('');
      h+='</tbody></table></div>';
    });
    return h;
  };
  if(cur==='ALL'){
    el.innerHTML='<div class="note" style="margin-bottom:6px">جداول نواصي كل المناطق — كل منطقة لوحدها، مرتبة: شمال شرق ثم شمال غرب (الشرق أهم)، وكل مجموعة بالمساحة الأكبر أولاً • اضغط اسم المنطقة لفتح جدولها، واضغط أي صف لعرض تفاصيل القطعة</div>'
      + Object.values(ZONES).filter(z=>z.id!=='ALL').map(z=>{
        const cs=z.plots.filter(p=>p.corner>0), known=cs.filter(p=>p.dir).length;
        return '<details '+(String(z.id)==='3795'?'open':'')+' style="margin-bottom:8px"><summary style="cursor:pointer;font-weight:800;font-size:15px;padding:6px 2px">'+(z.city?z.city.replace('مدينة ','')+' • ':'')+z.short+' — '+cs.length+' ناصية'+(known?' ('+known+' باتجاه معروف)':'')+'</summary>'+groupsHTML(z)+'</details>';
      }).join('');
    return;
  }
  const z=ZONES[cur], cs=z.plots.filter(p=>p.corner>0), known=cs.filter(p=>p.dir).length;
  el.innerHTML='<div class="note" style="margin-bottom:4px">نواصي '+z.short+': <b>'+cs.length+'</b> قطعة'+(known?' • الاتجاه معروف لـ <b>'+known+'</b> منها (من تجميعك من الخريطة)':' • اتجاهات النواصي مش مُدخلة للمنطقة دي لسه — ابعتها لي وأدخلها')+' • الترتيب: شمال شرق ثم شمال غرب (الشرق أهم)، وكل مجموعة مرتبة بالمساحة الأكبر أولاً • اضغط أي صف لعرض تفاصيل القطعة</div>'+groupsHTML(z);
}
function getFiltered(){
  const z=ZONES[cur];
  const q=document.getElementById('fSearch').value.trim();
  const show=document.getElementById('fShow').value;
  const maxP=+document.getElementById('fMaxPriceNum').value||Infinity;
  const maxD=+document.getElementById('fMaxDown').value||Infinity;
  const maxE=+document.getElementById('fMaxEgp').value? (+document.getElementById('fMaxEgp').value)*1e6 : Infinity;
  const mnA=+document.getElementById('fMinArea').value||-Infinity;
  const mxA=+document.getElementById('fMaxArea').value||Infinity;
  const fc=document.getElementById('fCorner').checked, fg=document.getElementById('fGarden').checked,
        fa=document.getElementById('fAnyDist').checked, fn=document.getElementById('fNoDist').checked;
  let ps=z.plots.filter(p=>
    (!q || String(p.plot).includes(q)) &&
    (show==='all' || (show==='free'? !p.pre : p.pre)) &&
    p.price<=maxP && p.down<=maxD && p.egp<=maxE && p.area>=mnA && p.area<=mxA &&
    (!fc || p.corner>0) && (!fg || p.garden>0) && (!fa || p.dist>0) && (!fn || p.dist===0)
  );
  const by={score:(a,b)=>b.score-a.score||((a.pre?1:0)-(b.pre?1:0)), scoreAsc:(a,b)=>a.score-b.score||((a.pre?1:0)-(b.pre?1:0)),
            dist:(a,b)=>b.dist-a.dist||b.score-a.score,
            corner:(a,b)=>b.corner-a.corner||b.garden-a.garden||b.sea-a.sea||b.score-a.score, cornerR:(a,b)=>a.corner-b.corner||a.garden-b.garden||a.sea-b.sea||b.score-a.score,
            wind:(a,b)=>b.wind-a.wind||b.score-a.score, windR:(a,b)=>a.wind-b.wind||b.score-a.score,
            priceAsc:(a,b)=>a.price-b.price, priceDesc:(a,b)=>b.price-a.price,
            downAsc:(a,b)=>a.down-b.down, downDesc:(a,b)=>b.down-a.down,
            meterAsc:(a,b)=>a.meter-b.meter, meterDesc:(a,b)=>b.meter-a.meter,
            areaDesc:(a,b)=>b.area-a.area, areaAsc:(a,b)=>a.area-b.area,
            egpAsc:(a,b)=>a.egp-b.egp, egpDesc:(a,b)=>b.egp-a.egp,
            plot:(a,b)=>a.plot-b.plot, plotDesc:(a,b)=>b.plot-a.plot};
  ps.sort(by[sortKey || document.getElementById('fSort').value] || by.score);
  return ps;
}
function badges(p){
  return `${p.corner>0?'<span class="badge b-c">ناصية +$'+p.corner+'</span> ':''}${p.garden>0?'<span class="badge b-g">حدائق +$'+p.garden+'</span> ':''}${p.sea>0?'<span class="badge b-g">بحر/نيل +$'+p.sea+'</span>':''}${p.dist===0?'<span class="mut">بدون تميز</span>':''}`;
}
let lastFiltered=[];
function render(){
  const ps=getFiltered(); lastFiltered=ps; markSortHeaders();
  const fr=ps.filter(p=>!p.pre);
  document.getElementById('stats').innerHTML =
   `الظاهر الآن: <b>${ps.length}</b> قطعة (كلها متاحة) • منها <b>${fr.length}</b> بدون حجز مبدئى` + (ps.length? ` • أرخصها: <b>$${fmt(Math.min(...ps.map(p=>p.price)))}</b> • الأولى بالترتيب الحالي: <b>قطعة ${ps[0].plot}</b>`:'');
  const pages=Math.max(1, Math.ceil(ps.length/PAGE_SIZE));
  if(page>pages) page=pages;
  const slice=ps.slice((page-1)*PAGE_SIZE, page*PAGE_SIZE);
  document.getElementById('tbody').innerHTML = slice.map((p,i)=>`<tr data-zid="${p.zid}" data-plot="${p.plot}" title="اضغط لعرض ترتيب وتفاصيل القطعة">
   <td>${(page-1)*PAGE_SIZE+i+1}</td><td>${p.fav?'⭐ ':''}<b>${p.plot}</b></td>
   ${cur==='ALL'?`<td style="white-space:normal;font-size:12px">${p.zshort}</td>`:''}
   <td><span class="rankpill">#${p.rankGlobal}</span></td>
   <td><div class="scorecell"><span class="scorebar"><i style="width:${p.score}%"></i></span><b>${p.score}</b></div></td>
   <td><span class="badge b-av">متاحة</span>${p.pre?' <span class="badge b-g">حجز مبدئى قائم</span>':''}</td>
   <td>${badges(p)}</td>
   <td>${windBadge(p)}</td>
   <td class="reasons">${p.reasons}</td>
   <td>${fmt2(p.area)}</td><td>$${p.meter}</td><td>$${fmt(p.price)}</td><td>${fmt(p.egp)}</td><td>$${fmt(p.down)}</td></tr>`).join('')
   || '<tr><td colspan="15" style="padding:22px;color:var(--mut)">لا توجد قطع مطابقة للفلاتر — خفف حد السعر أو وسع المساحة</td></tr>';
  document.getElementById('pager').innerHTML = ps.length>PAGE_SIZE ?
   `<button ${page<=1?'disabled':''} onclick="page--; render(); document.querySelector('.tblwrap').scrollTop=0;">→ السابق</button>
    <span>صفحة ${page} من ${pages} — عرض ${slice.length} من ${ps.length} قطعة</span>
    <button ${page>=pages?'disabled':''} onclick="page++; render(); document.querySelector('.tblwrap').scrollTop=0;">التالي ←</button>` : (ps.length? `<span>عرض ${ps.length} قطعة</span>`:'');
}
document.getElementById('cornersBoard').addEventListener('click',e=>{
  const tr=e.target.closest('tr[data-plot]'); if(!tr) return;
  openDetail(+tr.dataset.zid, +tr.dataset.plot);
});
document.getElementById('tbody').addEventListener('click',e=>{
  const tr=e.target.closest('tr[data-plot]'); if(!tr) return;
  openDetail(+tr.dataset.zid, +tr.dataset.plot);
});
function findPlot(zid,plot){ return ZONES[String(zid)].plots.find(p=>p.plot===plot); }
function openDetail(zid,plot){
  const p=findPlot(zid,plot); if(!p) return;
  const z=ZONES[String(zid)];
  const bar=(label,val,max)=>`<div class="bar">${label}: <b>${fmt1(val)}</b> / ${max}<div class="scorebar"><i style="width:${Math.min(100,val/max*100)}%"></i></div></div>`;
  document.getElementById('mbox').innerHTML = `
   <h3>قطعة ${p.plot} — ${z.name}</h3>
   <div class="mut" style="font-size:12.5px">${p.city} • Zone ${zid} • اضغط خارج البطاقة أو ✕ للإغلاق</div>
   <div class="rankbig">
     <div class="rstat"><b>#${p.rankZone}</b><span>ترتيبها في منطقتها (${z.plots.length})</span></div>
     <div class="rstat"><b>${p.rankZoneAvail? '#'+p.rankZoneAvail : '—'}</b><span>بين الحرة (بدون حجز مبدئى) في منطقتها</span></div>
     <div class="rstat"><b>#${p.rankGlobal}</b><span>ترتيبها العام (${allPlots.length})</span></div>
     <div class="rstat"><b>${p.rankGlobalAvail? '#'+p.rankGlobalAvail : '—'}</b><span>بين كل الحرة (بدون حجز مبدئى) (${allPlots.filter(x=>!x.pre).length})</span></div>
     <div class="rstat"><b>${p.score}</b><span>النقاط من 100</span></div>
   </div>
   <div><span class="badge b-av">متاحة للحجز</span> ${p.pre?'<span class="badge b-g">عليها حجز مبدئى قائم</span>':'<span class="badge b-av">بدون أي حجز — حرة بالكامل</span>'} ${badges(p)} ${windBadge(p)}</div>
   <div style="margin-top:11px;line-height:2;font-size:14px">
   المساحة: <b>${fmt2(p.area)} م²</b> • سعر المتر: الأساسي $${p.base} ← الإجمالي <b>$${p.meter}</b><br>
   السعر الإجمالي: <b>$${fmt(p.price)}</b> (≈ ${fmt(p.egp)} ج.م بسعر المتر المعلن ${fmt(z.egpMeter)} ج.م)<br>
   الدفعة المقدمة: <b>$${fmt(p.down)}</b></div>
   <h4 style="margin:14px 0 4px">نقاط القطعة نفسها — ${fmt1(p.score-p.comp.city-p.comp.cond)} / 65 (بتتقاس على مستوى كل المناطق)</h4>
   ${bar('النواصي',p.comp.corner,15)}${bar('الحدائق',p.comp.garden,12)}${bar('القيمة السعرية (أرخص إجمالي في الكل يكسب)',p.comp.value,25)}${bar('المساحة الجيدة (أكبر مساحة في الكل تكسب)',p.comp.area,13)}
   <h4 style="margin:14px 0 4px">شروط البناء في مشروع المنطقة — ${fmt1(p.comp.cond)} / 10 (من لوحة المشروع الرسمية)</h4>
   ${bar('المساحة البنائية = نسبة البناء × عدد الأدوار',p.comp.cond,10)}
   ${p.cond?'<div class="mut" style="font-size:13px">نسبة البناء '+p.cond.build_pct+'% • الأدوار: '+p.cond.floors+' • الردود: '+p.cond.set_f+'م أمامي / '+p.cond.set_b+'م خلفي / '+p.cond.set_s+'م جانبي — يعني تقدر تبني '+Math.round(p.cond.ratio*100)+'% من مساحة الأرض إجمالاً</div>':''}
   <h4 style="margin:14px 0 4px">نقاط المدينة والمنطقة — ${fmt1(p.comp.city)} / 25 (أصلها ${fmt1(p.comp.cityRaw)} / 54 مضغوطة)</h4>
   ${EVC.map(([k,l,m])=>bar(l,(p.ev[k]||0)*CITY_W, Math.round(m*CITY_W*10)/10)).join('')}
   <div class="note">كل القطع هنا من عرض «المتاحة فقط» في موقع الهيئة؛ المحجوزة نهائياً (غير متاحة) في عرض منفصل ومش مضمنة. التوفر مش نقاط، وعلامة «حجز مبدئى قائم» معلومة إضافية — عند تساوي النقاط تتقدم القطعة الحرة بالكامل.</div>
   <h4 style="margin:12px 0 4px">ليه الترتيب ده؟</h4>
   <div class="mut" style="line-height:1.9;font-size:13.5px">${p.reasons}</div>
   <div style="display:flex;gap:8px;margin-top:15px;flex-wrap:wrap">
     <button class="btn" onclick="goToPlot(${zid},${p.plot})">📍 اذهب لصفها في الجدول</button>
     <a class="btn ghost" target="_blank" rel="noopener" href="${z.url}">فتح صفحة المنطقة في موقع الهيئة</a>
     <button class="btn ghost" onclick="closeModal()">✕ إغلاق</button>
   </div>`;
  document.getElementById('modal').classList.add('open');
}
function closeModal(){ document.getElementById('modal').classList.remove('open'); }
document.getElementById('modal').addEventListener('click',e=>{ if(e.target.id==='modal') closeModal(); });
function goToPlot(zid,plot){
  closeModal();
  if(cur!=='ALL' && cur!==String(zid)){ cur=String(zid); mapZone=cur; }
  document.getElementById('fSearch').value='';
  document.getElementById('fShow').value='all';
  document.getElementById('fSort').value='score'; sortKey=null;
  ['fCorner','fGarden','fAnyDist','fNoDist'].forEach(id=>document.getElementById(id).checked=false);
  document.getElementById('fMaxDown').value=''; document.getElementById('fMaxEgp').value='';
  document.getElementById('fMinArea').value=''; document.getElementById('fMaxArea').value='';
  const m=META[cur]; document.getElementById('fMaxPriceNum').value=Math.ceil(m.mxP/500)*500; document.getElementById('fMaxPrice').value=Math.ceil(m.mxP/500)*500;
  // find the page containing the plot in score order
  const ps=getFiltered(); const idx=ps.findIndex(p=>p.zid===zid&&p.plot===plot);
  page = idx>=0 ? Math.floor(idx/PAGE_SIZE)+1 : 1;
  if(cur==='ALL' || cur===String(zid)) initZoneSoft();
  render();
  const tr=document.querySelector(`tr[data-zid="${zid}"][data-plot="${plot}"]`);
  if(tr){ tr.scrollIntoView({block:'center',behavior:'smooth'}); tr.classList.remove('flash'); void tr.offsetWidth; tr.classList.add('flash');
    setTimeout(()=>openDetail(zid,plot), 650); }
}
function initZoneSoft(){ // refresh header/tabs/map without resetting filters
  document.querySelectorAll('.tab').forEach(t=>t.classList.toggle('active',t.dataset.zid===cur));
  renderMap(); renderPicks(); renderCorners();
}
let deb=null;
function scheduleRender(){ clearTimeout(deb); deb=setTimeout(()=>{ page=1; render(); },120); }
document.querySelectorAll('th[data-sk]').forEach(th=>{ th.addEventListener('click',()=>headSort(th.dataset.sk)); });
document.getElementById('fSort').addEventListener('change',()=>{ sortKey=null; });
['fSearch','fSort','fShow','fMaxDown','fMaxEgp','fMinArea','fMaxArea','fCorner','fGarden','fAnyDist','fNoDist'].forEach(id=>{
  document.getElementById(id).addEventListener('input',scheduleRender);
  document.getElementById(id).addEventListener('change',scheduleRender);
});
const sl=document.getElementById('fMaxPrice'), nm=document.getElementById('fMaxPriceNum');
sl.addEventListener('input',()=>{nm.value=sl.value; document.getElementById('maxPriceVal').textContent='$'+fmt(+sl.value); scheduleRender();});
nm.addEventListener('input',()=>{sl.value=nm.value||sl.max; document.getElementById('maxPriceVal').textContent='$'+fmt(+nm.value||+sl.max); scheduleRender();});
document.getElementById('filterToggle').onclick=()=>{ document.getElementById('filtersPanel').classList.toggle('open'); };
document.getElementById('fReset').onclick=()=>{ location.reload(); };
document.getElementById('fCsv').onclick=()=>{
  const ps=lastFiltered;
  const head='المدينة,المنطقة,رقم المنطقة,القطعة,ترتيبها العام,ترتيبها في منطقتها,النقاط,نقاط القطعة,نقاط شروط البناء,نقاط المدينة,الحالة,المساحة,سعر المتر الأساسي,ناصية,حدائق,بحر/نيل,سعر المتر الإجمالي,الإجمالي دولار,الإجمالي جنيه تقريبي,الدفعة دولار,أسباب التميز\n';
  const body=ps.map(p=>[p.city,p.zname,p.zid,p.plot,p.rankGlobal,p.rankZone,p.score,fmt1(p.score-p.comp.city-p.comp.cond),fmt1(p.comp.cond),fmt1(p.comp.city),p.pre?'متاحة — حجز مبدئى قائم':'متاحة',p.area,p.base,p.corner,p.garden,p.sea,p.meter,Math.round(p.price),Math.round(p.egp),Math.round(p.down),'"'+p.reasons+'"'].join(',')).join('\n');
  const a=document.createElement('a'); a.href=URL.createObjectURL(new Blob(['\ufeff'+head+body],{type:'text/csv'}));
  a.download='nuca_'+cur+'_filtered.csv'; a.click(); URL.revokeObjectURL(a.href);
};
initZone();

