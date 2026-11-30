'use strict';

const drawingTools={
  trend:{name:'Trendline',points:2}, ray:{name:'Ray',points:2}, extended:{name:'Extended line',points:2},
  fib:{name:'Fib retracement',points:2},measure:{name:'Measure',points:2},
  long:{name:'Long position',points:3},short:{name:'Short position',points:3},
  abcd:{name:'ABCD pattern',points:4},brush:{name:'Brush',freehand:true},
  text:{name:'Text',points:1},upArrow:{name:'Up arrow',points:1},downArrow:{name:'Down arrow',points:1},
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
// Daily bars use exchange dates. Intraday bars use Unix time, including premarket.
function intradayTime(t){
  if(typeof t==='number')return t;
  const noon=Date.parse(t+'T12:00:00Z')/1000;
  return noon+(4-Number(clockOf(noon).slice(0,2)))*3600;
}

// Fractional position on a specific candle series, with time gaps compressed exactly
// once. Every pane evaluates a trend's price against the series it was drawn on.
function candleIndex(times,t,step){
  const n=times.length;
  if(!n)return t/step;
  if(t<=times[0])return (t-times[0])/step;
  if(t>=times[n-1])return n-1+(t-times[n-1])/step;
  let lo=0,hi=n-1;
  while(hi-lo>1){const mid=(lo+hi)>>>1;if(times[mid]<=t)lo=mid;else hi=mid;}
  return lo+(t-times[lo])/(times[hi]-times[lo]);
}
function timeAtIndex(times,i,step){
  if(i<0)return times[0]+i*step;
  return i<times.length?times[i]:times.at(-1)+(i-times.length+1)*step;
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
    return logicalX(candleIndex(p.times,intradayTime(t),p.interval));
  }
  return {anchorAt,xFor,logicalX};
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

function installTrendlines(p,buttons,readShapes,writeShape,sourceTimes,selection){
  const {chart,candle,host}=p, {draw,tools,undo,remove,hint}=buttons;
  const {anchorAt,xFor,logicalX}=drawingCoordinates(p);
  let kind='horizontal',armed=false,start=null,middle=null,third=null,cursor=null,shapes=[],drag=null,stroke=null,repaint=()=>{};
  const fibLevels=[0,.236,.382,.5,.618,.786,1];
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
  function segments(s,w,h){
    if(s.kind==='brush'||s.kind==='abcd'){
      const points=s.anchors.map(point);
      return points.slice(1).flatMap((next,i)=>next&&points[i]?[[points[i],next]]:[]);
    }
    if(['text','upArrow','downArrow'].includes(s.kind)){
      const a=point(s.anchors[0]);
      return a?[[a,{x:a.x+(s.kind==='text'?Math.min(150,(s.text||'').length*6):12),y:a.y}]]:[];
    }
    if(['fib','measure','long','short'].includes(s.kind)){
      const [a,b,c]=s.anchors.map(point);
      if(!a||!b)return [];
      if(s.kind==='measure')return [[a,b]];
      if(s.kind==='fib')return fibLevels.map(r=>{
        const y=b.y+(a.y-b.y)*r;
        return [{x:Math.min(a.x,b.x),y},{x:w,y}];
      }).filter(([left])=>left.x<w);
      const right=Math.max(a.x+12,b.x,c?.x??b.x);
      return [a,b,c].filter(Boolean).map(v=>[{x:a.x,y:v.y},{x:right,y:v.y}]);
    }
    const ordinary=()=>{const line=geometry(s,w,h);return line?[line]:[];};
    if(s.interval===p.interval || s.anchors.length!==2 || !p.times?.length)return ordinary();
    const [a,b]=s.anchors,ta=intradayTime(a.time),tb=intradayTime(b.time);
    if(ta===tb)return ordinary();
    const source=sourceTimes(s.interval);
    const ia=candleIndex(source,ta,s.interval),ib=candleIndex(source,tb,s.interval);
    const range=chart.timeScale().getVisibleLogicalRange();
    if(!range || ia===ib)return [];
    const first=Math.floor(range.from)-1,last=Math.ceil(range.to)+1;
    let lo=timeAtIndex(p.times,first,p.interval),hi=timeAtIndex(p.times,last,p.interval);
    if(s.kind==='trend'){lo=Math.max(lo,Math.min(ta,tb));hi=Math.min(hi,Math.max(ta,tb));}
    if(s.kind==='ray'){if(tb>ta)lo=Math.max(lo,ta);else hi=Math.min(hi,ta);}
    if(hi<=lo)return [];
    const at=(t,x)=>({x,y:candle.priceToCoordinate(a.price+(b.price-a.price)*(candleIndex(source,t,s.interval)-ia)/(ib-ia))});
    let previous=at(lo,xFor(lo));const lines=[];
    function append(next){
      if(previous.y!==null && next.y!==null){
        const line=clippedSegment(previous,next,'trend',w,h);
        if(line)lines.push(line);
      }
      previous=next;
    }
    for(let i=first+1;i<last;i++){
      const t=timeAtIndex(p.times,i,p.interval);
      if(t>lo && t<hi)append(at(t,logicalX(i)));
    }
    append(at(hi,xFor(hi)));
    return lines;
  }
  function paint(ctx,s,w,h,preview){
    const lines=segments(s,w,h);
    const selected=Boolean(s.id && selection.id===s.id);
    ctx.lineWidth=selected?3:1.7;
    ctx.strokeStyle=ctx.fillStyle=drawingTools[s.kind].color||'#ffcc69';
    if(selected)ctx.strokeStyle=ctx.fillStyle='#e8f6ff';
    ctx.setLineDash(preview||s.kind==='horizontalRay'?[4,3]:[]);
    if(lines.length){
      ctx.font='10px sans-serif';
      if(s.kind==='long'||s.kind==='short'){
        const [entry,stop,target]=lines;
        const area=(line,color)=>{
          ctx.fillStyle=color;ctx.fillRect(entry[0].x,entry[0].y,entry[1].x-entry[0].x,line[0].y-entry[0].y);
        };
        area(stop,'rgba(255,84,104,.2)');if(target)area(target,'rgba(38,216,148,.2)');
        ctx.fillStyle=ctx.strokeStyle;
        if(target){
          const [e,sl,tp]=s.anchors.map(a=>a.price);
          ctx.fillText(Math.abs((tp-e)/(e-sl)).toFixed(2)+' R',Math.max(2,entry[0].x+3),entry[0].y-3);
        }
      }
      ctx.beginPath();
      for(const [from,to] of lines){ctx.moveTo(from.x,from.y);ctx.lineTo(to.x,to.y);}
      if(!['text','upArrow','downArrow'].includes(s.kind))ctx.stroke();
      if(s.kind==='abcd')s.anchors.forEach((anchor,i)=>{const pt=point(anchor);if(pt)ctx.fillText('ABCD'[i],pt.x+3,pt.y-3);});
      if(['text','upArrow','downArrow'].includes(s.kind)){
        const [pt]=lines[0];ctx.font=s.kind==='text'?'13px sans-serif':'bold 18px sans-serif';
        ctx.fillText(s.kind==='text'?(s.text||'Text'):s.kind==='upArrow'?'↑':'↓',pt.x,pt.y);
      }
      if(s.kind==='fib')lines.forEach(([v],i)=>ctx.fillText((fibLevels[i]*100).toFixed(1)+'%',Math.max(2,v.x+3),v.y-2));
      if(s.kind==='measure'){
        const [a,b]=s.anchors,change=b.price-a.price,elapsed=Math.round(Math.abs(intradayTime(b.time)-intradayTime(a.time)));
        const duration=elapsed>=60?Number((elapsed/60).toFixed(1))+' min':elapsed+' s';
        const percent=a.price?' ('+(100*change/a.price).toFixed(2)+'%)':'';
        ctx.fillText((change>=0?'+':'')+change.toFixed(a.price<1?4:2)+percent+' · '+duration,Math.max(2,Math.min(w-110,lines[0][1].x)),lines[0][1].y-4);
      }
      const [a]=lines[0];
      if(drawingTools[s.kind].level && a.y>=0 && a.y<=h){
        const price=s.anchors[0].price;
        ctx.font='10px sans-serif';
        const tool=drawingTools[s.kind];
        ctx.fillText((tool.label||tool.name)+' '+price.toFixed(price<1?4:2),a.x+5,Math.max(11,a.y-3));
      }
    }
    const handles=s.kind==='brush'?[s.anchors[0],s.anchors.at(-1)]:s.anchors;
    if(!drawingTools[s.kind].level)for(const anchor of handles){
      const at=point(anchor);if(at){ctx.beginPath();ctx.arc(at.x,at.y,2.8,0,2*Math.PI);ctx.fill();}
    }
  }
  const renderer={draw(target){
    if(!shapes.length&&!start&&!cursor&&!stroke)return;
    target.useMediaCoordinateSpace(({context:ctx,mediaSize:{width,height}})=>{
      ctx.save();ctx.lineWidth=1.7;
      for(const s of shapes)paint(ctx,drag?.id===s.id?drag.preview:s,width,height,false);
      if(stroke)paint(ctx,{kind:'brush',anchors:stroke.anchors,interval:p.interval},width,height,true);
      else if(armed && (start||cursor)){
        const anchors=[start,middle,third,cursor].filter(Boolean);
        paint(ctx,{kind,anchors,interval:p.interval},width,height,true);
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
    tools.disabled=draw.disabled=Boolean(p.drawLocked);
    undo.disabled=p.drawLocked || !selection.canUndo();
    remove.disabled=p.drawLocked || !selection.id;
    const instruction=kind==='horizontalRay'?'Click where the ray starts · extends right on all panes':drawingTools[kind].level?'Click a price for a full-width level on all panes':drawingTools[kind].points===1?'Click to place '+drawingTools[kind].name.toLowerCase():start?'Click the second point':'Click the first point';
    const position=kind==='long'||kind==='short';
    hint.textContent=armed?(kind==='brush'?'Drag to draw':kind==='abcd'?'Click point '+(third?'D':middle?'C':start?'B':'A'):position?(middle?'Click target':start?'Click stop':'Click entry'):instruction)+' · Esc cancels':'';
    repaint();
  }
  function cancel(){
    if(drag && host.hasPointerCapture(drag.pointer))host.releasePointerCapture(drag.pointer);
    if(stroke&&host.hasPointerCapture(stroke.pointer))host.releasePointerCapture(stroke.pointer);
    armed=false;start=null;middle=null;third=null;cursor=null;drag=null;stroke=null;ui();
  }
  function reload(){shapes=readShapes();cancel();}
  function arm(){selection.set(null);cancel();armed=true;host.focus({preventScroll:true});ui();}
  for(const [id,tool] of Object.entries(drawingTools))tools.add(new Option(tool.name,id));
  tools.value=kind;draw.title='Draw horizontal line';
  tools.onchange=()=>{if(drawingTools[tools.value]){kind=tools.value;arm();}};
  draw.onclick=()=>{if(armed)cancel();else arm();};
  undo.onclick=selection.undo;
  remove.onclick=()=>{if(selection.id)writeShape(selection.id,null);};
  host.addEventListener('keydown',e=>{
    if(e.key==='Escape')selection.set(null);
    if(e.key==='Delete' && selection.id && !e.repeat){e.preventDefault();remove.click();}
  });
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&(armed||drag))cancel();});
  function eventAnchor(e){
    if(!e.point || (e.paneIndex!=null && e.paneIndex!==0))return null;
    const a=e.time!==undefined?chartAnchor(e.time,candle.coordinateToPrice(e.point.y)):anchorAt(e.point.x,e.point.y);
    return snap(a);
  }
  function snap(a){
    if(!a || !p.magnet)return a;
    const i=chart.timeScale().timeToIndex(a.time),bar=i==null?null:candle.dataByIndex(i);
    if(!bar)return a;
    const nearest=[bar.open,bar.high,bar.low,bar.close].reduce((best,v)=>Math.abs(v-a.price)<Math.abs(best-a.price)?v:best);
    return Math.abs(candle.priceToCoordinate(nearest)-priceY(a))<=10?{...a,price:nearest}:a;
  }
  chart.subscribeCrosshairMove(e=>{if(armed){cursor=eventAnchor(e);repaint();}});
  function place(e){
    if(!armed||kind==='brush')return;
    const a=eventAnchor(e);if(!a)return;
    if(drawingTools[kind].points>=2 && !start){start=a;ui();return;}
    if(kind==='abcd' && !third){
      if(middle)third=a;else middle=a;
      ui();return;
    }
    if(drawingTools[kind].points===3){
      const direction=kind==='long'?1:-1;
      if(!middle){
        if(direction*(a.price-start.price)>=0){hint.textContent=kind==='long'?'Place the stop below entry':'Place the stop above entry';return;}
        middle=a;ui();return;
      }
      if(direction*(a.price-start.price)<=0){hint.textContent=kind==='long'?'Place the target above entry':'Place the target below entry';return;}
    }
    if(start && a.time===start.time && a.price===start.price)return;
    const id=crypto.randomUUID();
    const shape={id,kind,interval:p.interval,anchors:[start,middle,third,a].filter(Boolean)};
    if(kind==='text'){
      const content=window.prompt('Text for this chart annotation');
      if(!content?.trim()){cancel();return;}
      shape.text=content.trim();
    }
    writeShape(id,shape);
  }
  chart.subscribeClick(place);chart.subscribeDblClick(e=>{if(start)place(e);});

  function local(e){const r=host.getBoundingClientRect();return {x:e.clientX-r.left,y:e.clientY-r.top};}
  function hit(q){
    const hits=[],{width,height}=plot();if(q.x<0||q.y<0||q.x>width||q.y>height)return hits;
    for(const s of shapes.slice().reverse()){
      let best=Infinity,index=-1;
      if(!drawingTools[s.kind].level){
        for(let i=0;i<s.anchors.length;i++){
          const a=point(s.anchors[i]);if(!a)continue;
          const d=Math.hypot(a.x-q.x,a.y-q.y);
          if(d<=8 && d<best){best=d;index=i;}
        }
      }
      for(const seg of segments(s,width,height)){
        const d=distanceToSegment(q,seg);if(d<=5)best=Math.min(best,d);
      }
      if(Number.isFinite(best))hits.push({s,index,distance:best});
    }
    return hits.sort((a,b)=>a.distance-b.distance);
  }
  host.addEventListener('pointerdown',e=>{
    if(armed&&kind==='brush'&&e.button===0&&e.isPrimary){
      const q=local(e),{width,height}=plot();
      if(q.x<0||q.y<0||q.x>width||q.y>height)return;
      const a=anchorAt(q.x,q.y);if(!a)return;
      stroke={pointer:e.pointerId,anchors:[a],last:q};host.setPointerCapture(e.pointerId);
      e.preventDefault();e.stopImmediatePropagation();return;
    }
    if(p.drawLocked||armed||e.button!==0||!e.isPrimary)return;
    const at=local(e),hits=hit(at);
    if(!hits.length){selection.set(null);return;}
    const overlapping=hits.filter(h=>h.distance<=hits[0].distance+1);
    const current=overlapping.findIndex(h=>h.s.id===selection.id);
    const found=overlapping[Math.max(0,current)];
    const clickId=overlapping[(current+1)%overlapping.length].s.id;
    selection.set(found.s.id);host.focus({preventScroll:true});
    drag={id:found.s.id,original:found.s,preview:found.s,index:found.index,at,pointer:e.pointerId,clickId};
    e.preventDefault();e.stopImmediatePropagation();host.setPointerCapture(e.pointerId);
  },true);
  host.addEventListener('pointermove',e=>{
    if(stroke?.pointer===e.pointerId){
      e.preventDefault();e.stopImmediatePropagation();
      const q=local(e);
      if(Math.hypot(q.x-stroke.last.x,q.y-stroke.last.y)<4)return;
      const a=anchorAt(q.x,q.y);if(a){stroke.anchors.push(a);stroke.last=q;repaint();}return;
    }
    if(!drag||drag.pointer!==e.pointerId)return;
    e.preventDefault();e.stopImmediatePropagation();
    const q=local(e), {original,index,at}=drag;
    if(drag.preview===original && Math.hypot(q.x-at.x,q.y-at.y)<3)return;
    const anchors=original.anchors.map((a,i)=>{
      if(index>=0 && i!==index)return a;
      if(drawingTools[original.kind].level || q.x===at.x){
        const price=candle.coordinateToPrice(priceY(a)+q.y-at.y);
        return Number.isFinite(price)?{...a,price}:a;
      }
      const pos=point(a);
      return (pos && anchorAt(pos.x+q.x-at.x,pos.y+q.y-at.y))||a;
    });
    if(index>=0)anchors[index]=snap(anchors[index]);
    if(original.kind==='long'||original.kind==='short'){
      const [entry,stop,target]=anchors.map(a=>a.price),direction=original.kind==='long'?1:-1;
      if(direction*(entry-stop)<=0 || direction*(target-entry)<=0)return;
    }
    drag.preview={...original,anchors};repaint();
  },true);
  host.addEventListener('pointerup',e=>{
    if(stroke?.pointer===e.pointerId){
      e.preventDefault();e.stopImmediatePropagation();
      const id=crypto.randomUUID(),anchors=stroke.anchors;
      cancel();if(anchors.length>=2)writeShape(id,{id,kind:'brush',interval:p.interval,anchors});return;
    }
    if(!drag||drag.pointer!==e.pointerId)return;
    e.preventDefault();e.stopImmediatePropagation();
    const {id,preview,original,clickId}=drag;cancel();
    if(preview===original)selection.set(clickId);
    else writeShape(id,preview);
  },true);
  host.addEventListener('lostpointercapture',()=>{if(drag||stroke)cancel();});
  host.addEventListener('pointercancel',()=>{if(drag||stroke)cancel();});
  return {reload,cancel,updateControls:ui,invalidate:()=>repaint()};
}
if(typeof module!=='undefined')module.exports={chartAnchor,clippedSegment,drawingCoordinates};
