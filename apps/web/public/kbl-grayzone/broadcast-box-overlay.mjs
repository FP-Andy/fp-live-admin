// Use the exact labels already assigned by the 2D scene; never assign a P/R
// number to an unplaced image object or to a person from a different view.
export function broadcastBoxItems(boxes,bodies,width,height){
 const byId=new Map(bodies.map(body=>[body.id,body]));
 return boxes.flatMap(box=>{
  if(box.imageSource==='wide'||!Array.isArray(box.box)||box.box.length!==4||!box.box.every(Number.isFinite))return [];
  const [x1,y1,x2,y2]=box.box.map((v,i)=>Math.max(0,Math.min(i%2?height:width,v*(i%2?height:width))));
  if(x2<=x1||y2<=y1)return [];
  const body=byId.get(box.id);
  return [{id:box.id,label:body?.label||`미배치 ${box.id}`,color:body?.color||'#e5e7eb',placed:!!body,x1,y1,x2,y2}];
 });
}

export function drawBroadcastBoxes(svg,boxes,bodies,width,height,selectedId,onSelect){
 const ns='http://www.w3.org/2000/svg',create=(tag,attrs)=>{const el=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))el.setAttribute(k,String(v));return el;};
 svg.setAttribute('viewBox',`0 0 ${width} ${height}`);
 const items=broadcastBoxItems(boxes,bodies,width,height).sort((a,b)=>Number(a.id===selectedId)-Number(b.id===selectedId));
 svg.replaceChildren();
 for(const item of items){
  const selected=item.id===selectedId,g=create('g',{'aria-label':`${item.label} · ${item.id}${selected?' · 선택됨':''}`});
  const rect=create('rect',{x:item.x1,y:item.y1,width:item.x2-item.x1,height:item.y2-item.y1,fill:'transparent',stroke:selected?'#ffe046':item.color,'stroke-width':selected?9:6,'stroke-dasharray':item.placed?'':'12 8'});
  const text=create('text',{x:item.x1+3,y:Math.max(46,item.y1-8),fill:'#fff',stroke:'#101633','stroke-width':8,'paint-order':'stroke', 'font-size':46,'font-weight':700});text.textContent=item.label;
  const title=create('title',{});title.textContent=`${item.label} · ${item.id}`;g.append(title,rect,text);
  if(item.placed){g.setAttribute('role','button');g.setAttribute('tabindex','0');g.style.cursor='pointer';rect.style.pointerEvents='all';text.style.pointerEvents='all';const select=()=>onSelect(item.id);g.addEventListener('click',select);g.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();select();}});}
  svg.append(g);
 }
}
