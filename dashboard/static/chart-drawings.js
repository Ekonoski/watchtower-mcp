'use strict';

const drawingTools={
  trend:{name:'Trendline',points:2}, ray:{name:'Ray',points:2}, extended:{name:'Extended line',points:2},
  support:{name:'Support',points:1,level:true,color:'#67daba'},
  resistance:{name:'Resistance',points:1,level:true,color:'#ff9794'},
  horizontal:{name:'Horizontal line',points:1,level:true,label:'Level'},
  horizontalRay:{name:'Horizontal ray',points:1}, vertical:{name:'Vertical line',points:1}
};
function chartAnchor(time, price) {
  if(time && typeof time==='object')time=[time.year,String(time.month).padStart(2,'0'),String(time.day).padStart(2,'0')].join('-');
  if(!Number.isFinite(time) && !(typeof time==='string' && /^\d{4}-\d{2}-\d{2}$/.test(time) && Number.isFinite(Date.parse(time))))return null;
  return Number.isFinite(price)?{time,price}:null;
}
function asSeconds(t){return typeof t==='number'?t:Date.parse(chartAnchor(t,0).time)/1000;}
function isSharedLevel(kind){return kind==='horizontalRay'||Boolean(drawingTools[kind].level);}
// Daily bars use exchange dates. Intraday bars use Unix time, including premarket.
function intradayTime(t){
  if(typeof t==='number')return t;
  const noon=Date.parse(t+'T12:00:00Z')/1000;
  return noon+(4-Number(clockOf(noon).slice(0,2)))*3600;
}

// Future positions are timestamps, not indices that drift with every new candle.
// For a skipped timestamp between two real bars interpolate within the compressed gap.
function drawingCoordinates(p){
  const ts=p.chart.timeScale();
  function indexTime(i){return p.candle.dataByIndex(i)?.time;}
  function logicalX(index){
    const i=Math.floor(index),left=ts.logicalToCoordinate(i);
    if(left===null || index===i)return left;
    const right=ts.logicalToCoordinate(i+1);
    return right===null?null:left+(right-left)*(index-i);
  }
  function anchorAt(x,y){
    if(!p.last)return null;
    const i=ts.coordinateToLogical(x), last=ts.timeToIndex(p.last[0]);
    if(i===null||last===null)return null;
    const slot=Math.round(i);
    let time=indexTime(slot);
    if(time===undefined && slot>last){
      const projected=asSeconds(p.last[0])+(slot-last)*p.interval;
      time=p.interval===86400?new Date(projected*1000).toISOString().slice(0,10):projected;
    }
    return chartAnchor(time,p.candle.coordinateToPrice(y));
  }
  function xFor(t){
    if(!p.last)return null;
    // Retain sub-bar separation when two intraday anchors land on the same daily bar.
    if(p.interval===86400 && typeof t==='number'){
      const day=sessionOf(t),x=xFor(day);
      const left=ts.logicalToCoordinate(0),right=ts.logicalToCoordinate(1);
      if(x===null || left===null || right===null)return null;
      return x+(right-left)*(t-intradayTime(day))/(16*3600);
    }
    if(p.interval!==86400)t=intradayTime(t);
    const exact=ts.timeToCoordinate(t);
    if(exact!==null)return exact;
    const time=asSeconds(t), end=asSeconds(p.last[0]);
    const last=ts.timeToIndex(p.last[0]);
    if(last===null)return null;
    if(time>end)return logicalX(last+(time-end)/p.interval);
    const near=ts.timeToIndex(t,true);
    if(near===null)return null;
    const ref=indexTime(near);
    if(ref===undefined)return null;
    const n=asSeconds(ref), step=time<n?-1:1, neighbor=indexTime(near+step);
    // Extrapolate before the first loaded bar as well, allowing rays to enter the view.
    const span=neighbor===undefined?step*p.interval:asSeconds(neighbor)-n;
    return span?logicalX(near+step*(time-n)/span):null;
  }
  return {anchorAt,xFor};
}

// Clip the infinite/one-sided parametrization to the visible plot rectangle.
function clippedSegment(a,b,kind,w,h){
  const dx=b.x-a.x,dy=b.y-a.y;
  if(!dx&&!dy)return null;
  let lo=kind==='extended'?-Infinity:0,hi=kind==='trend'?1:Infinity;
  for(const [origin,delta,limit] of [[a.x,dx,w],[a.y,dy,h]]){
    if(!delta){if(origin<0||origin>limit)return null;continue;}
    const ends=[-origin/delta,(limit-origin)/delta];
    lo=Math.max(lo,Math.min(...ends));hi=Math.min(hi,Math.max(...ends));
    if(lo>hi)return null;
  }
  return [{x:a.x+lo*dx,y:a.y+lo*dy},{x:a.x+hi*dx,y:a.y+hi*dy}];
}
function distanceToSegment(q,[a,b]){
  const dx=b.x-a.x,dy=b.y-a.y,len=dx*dx+dy*dy;
  const t=len?Math.max(0,Math.min(1,((q.x-a.x)*dx+(q.y-a.y)*dy)/len)):0;
  return Math.hypot(q.x-a.x-t*dx,q.y-a.y-t*dy);
}

function installTrendlines(p,buttons,readShapes,writeShape){
  const {chart,candle,host}=p, {draw,tools,undo,hint}=buttons;
  const {anchorAt,xFor}=drawingCoordinates(p);
  let kind='horizontal',armed=false,start=null,cursor=null,shapes=[],drag=null,repaint=()=>{};
  const priceY=a=>candle.priceToCoordinate(a.price);
  const point=a=>{const x=xFor(a.time),y=priceY(a);return Number.isFinite(x)&&Number.isFinite(y)?{x,y}:null;};
  const plot=()=>chart.paneSize(0);
  function geometry(s,w,h){
    const a=s.anchors[0],y=priceY(a);
    if(!Number.isFinite(y))return null;
    if(drawingTools[s.kind].level)return [{x:0,y},{x:w,y}];
    const from=point(a);
    if(!from)return null;
    if(s.kind==='horizontalRay')return from.x<=w?[{x:Math.max(0,from.x),y},{x:w,y}]:null;
    if(s.kind==='vertical')return [{x:from.x,y:0},{x:from.x,y:h}];
    const to=s.anchors[1]&&point(s.anchors[1]);
    return to?clippedSegment(from,to,s.kind,w,h):null;
  }
  function paint(ctx,s,w,h,preview){
    const segment=geometry(s,w,h);
    ctx.strokeStyle=ctx.fillStyle=drawingTools[s.kind].color||'#ffcc69';
    ctx.setLineDash(preview||s.kind==='horizontalRay'?[4,3]:[]);
    if(segment){
      const [a,b]=segment;
      ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);ctx.stroke();
      if(isSharedLevel(s.kind) && a.y>=0 && a.y<=h){
        const price=s.anchors[0].price;
        ctx.font='10px sans-serif';
        const tool=drawingTools[s.kind];
        ctx.fillText((tool.label||tool.name)+' '+price.toFixed(price<1?4:2),a.x+5,Math.max(11,a.y-3));
      }
    }
    if(!drawingTools[s.kind].level)for(const anchor of s.anchors){
      const at=point(anchor);if(at){ctx.beginPath();ctx.arc(at.x,at.y,2.8,0,2*Math.PI);ctx.fill();}
    }
  }
  const renderer={draw(target){
    if(!shapes.length&&!start&&!cursor)return;
    target.useMediaCoordinateSpace(({context:ctx,mediaSize:{width,height}})=>{
      ctx.save();ctx.lineWidth=1.7;
      for(const s of shapes)paint(ctx,drag?.id===s.id?drag.preview:s,width,height,false);
      if(armed && (start||cursor)){
        const anchors=start?(cursor?[start,cursor]:[start]):[cursor];
        paint(ctx,{kind,anchors},width,height,true);
      }
      ctx.restore();
    });
  }};
  const views=[{zOrder:()=>'top',renderer:()=>renderer}];
  candle.attachPrimitive({attached:({requestUpdate})=>{repaint=requestUpdate;},paneViews:()=>views});
  function ui(){
    draw.setAttribute('aria-pressed',String(armed));draw.textContent=armed?'Cancel':'Draw';
    draw.title=armed?'Cancel this drawing':'Draw '+drawingTools[kind].name.toLowerCase();
    host.classList.toggle('drawing-line',armed);
    undo.disabled=!shapes.length;
    const instruction=kind==='horizontalRay'?'Click where the ray starts · extends right on all panes':drawingTools[kind].level?'Click a price for a full-width level on all panes':drawingTools[kind].points===1?'Click to place '+drawingTools[kind].name.toLowerCase():start?'Click the second point':'Click the first point';
    hint.textContent=armed?instruction+' · Esc cancels':'';
    repaint();
  }
  function cancel(){
    if(drag && host.hasPointerCapture(drag.pointer))host.releasePointerCapture(drag.pointer);
    armed=false;start=null;cursor=null;drag=null;ui();
  }
  function reload(){shapes=readShapes();cancel();}
  function arm(){cancel();armed=true;host.focus({preventScroll:true});ui();}
  for(const [id,tool] of Object.entries(drawingTools))tools.add(new Option(tool.name,id));
  tools.value=kind;draw.title='Draw horizontal line';
  tools.onchange=()=>{if(drawingTools[tools.value]){kind=tools.value;arm();}};
  draw.onclick=()=>{if(armed)cancel();else arm();};
  undo.onclick=()=>{if(shapes.length)writeShape(shapes.at(-1).id,null);};
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&(armed||drag))cancel();});
  function eventAnchor(e){
    if(!e.point)return null;
    return e.time!==undefined?chartAnchor(e.time,candle.coordinateToPrice(e.point.y)):anchorAt(e.point.x,e.point.y);
  }
  chart.subscribeCrosshairMove(e=>{if(armed){cursor=eventAnchor(e);repaint();}});
  function place(e){
    if(!armed)return;
    const a=eventAnchor(e);if(!a)return;
    if(drawingTools[kind].points===2 && !start){start=a;ui();return;}
    if(start && a.time===start.time && a.price===start.price)return;
    const id=crypto.randomUUID();
    writeShape(id,{id,kind,interval:p.interval,anchors:start?[start,a]:[a]});
  }
  chart.subscribeClick(place);chart.subscribeDblClick(e=>{if(start)place(e);});

  function local(e){const r=host.getBoundingClientRect();return {x:e.clientX-r.left,y:e.clientY-r.top};}
  function hit(q){
    const {width,height}=plot();if(q.x<0||q.y<0||q.x>width||q.y>height)return null;
    for(const s of shapes.slice().reverse()){
      if(!drawingTools[s.kind].level){
        for(let i=0;i<s.anchors.length;i++){
          const a=point(s.anchors[i]);if(a&&Math.hypot(a.x-q.x,a.y-q.y)<=8)return {s,index:i};
        }
      }
      const seg=geometry(s,width,height);
      if(seg&&distanceToSegment(q,seg)<=5)return {s,index:-1};
    }
    return null;
  }
  host.addEventListener('pointerdown',e=>{
    if(armed||e.button!==0||!e.isPrimary)return;
    const at=local(e),found=hit(at);if(!found)return;
    drag={id:found.s.id,original:found.s,preview:found.s,index:found.index,at,pointer:e.pointerId};
    e.preventDefault();e.stopImmediatePropagation();host.setPointerCapture(e.pointerId);
  },true);
  host.addEventListener('pointermove',e=>{
    if(!drag||drag.pointer!==e.pointerId)return;
    e.preventDefault();e.stopImmediatePropagation();
    const q=local(e), {original,index,at}=drag;
    const anchors=original.anchors.map((a,i)=>{
      if(index>=0 && i!==index)return a;
      if(drawingTools[original.kind].level || q.x===at.x){
        const price=candle.coordinateToPrice(priceY(a)+q.y-at.y);
        return Number.isFinite(price)?{...a,price}:a;
      }
      const pos=point(a);
      return (pos && anchorAt(pos.x+q.x-at.x,pos.y+q.y-at.y))||a;
    });
    drag.preview={...original,anchors};repaint();
  },true);
  host.addEventListener('pointerup',e=>{
    if(!drag||drag.pointer!==e.pointerId)return;
    e.preventDefault();e.stopImmediatePropagation();
    const {id,preview}=drag;cancel();writeShape(id,preview);
  },true);
  host.addEventListener('lostpointercapture',()=>{if(drag)cancel();});
  host.addEventListener('pointercancel',()=>{if(drag)cancel();});
  return {reload,cancel};
}
if(typeof module!=='undefined')module.exports={chartAnchor,clippedSegment,drawingCoordinates};
