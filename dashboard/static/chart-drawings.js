'use strict';

// Times are actual chart bars. Business days use ISO dates; intraday bars use Unix seconds.
function chartAnchor(time, price) {
  if (time && typeof time === 'object') {
    const {year,month,day}=time;
    time=[year,String(month).padStart(2,'0'),String(day).padStart(2,'0')].join('-');
  }
  const validTime=Number.isFinite(time) || (typeof time==='string' && /^\d{4}-\d{2}-\d{2}$/.test(time));
  return validTime && Number.isFinite(price) ? {time,price} : null;
}

function installTrendlines(pane, buttons, linesFor, changeLines) {
  const {chart,candle,host}=pane;
  const {draw,undo,hint}=buttons;
  let armed=false, start=null, cursor=null, lines=[], repaint=()=>{};
  const renderer={draw(target){
    if(!lines.length && !start)return;
    target.useMediaCoordinateSpace(({context:ctx})=>{
      function position(a) {
        if (!a) return null;
        const x=chart.timeScale().timeToCoordinate(a.time), y=candle.priceToCoordinate(a.price);
        return Number.isFinite(x)&&Number.isFinite(y)?{x,y}:null;
      }
      function marker(a) {
        if(!a)return;
        ctx.beginPath();ctx.arc(a.x,a.y,2.7,0,Math.PI*2);ctx.fill();
      }
      function segment(a,b,preview) {
        const from=position(a),to=position(b);
        if(!from||!to)return;
        ctx.setLineDash(preview?[4,3]:[]);
        ctx.beginPath();ctx.moveTo(from.x,from.y);ctx.lineTo(to.x,to.y);ctx.stroke();
        marker(from);marker(to);
      }
      ctx.save();ctx.lineWidth=1.7;ctx.strokeStyle=ctx.fillStyle='#ffcc69';
      for(const [a,b] of lines)segment(a,b,false);
      if(start){marker(position(start));if(cursor)segment(start,cursor,true);}
      ctx.restore();
    });
  }};
  const views=[{zOrder:()=>'top',renderer:()=>renderer}];
  candle.attachPrimitive({attached:({requestUpdate})=>{repaint=requestUpdate;},paneViews:()=>views});
  function ui() {
    draw.setAttribute('aria-pressed',String(armed));
    draw.textContent=armed?'Cancel':'Trendline';
    host.classList.toggle('drawing-line',armed);
    undo.disabled=!lines.length;
    hint.textContent=armed?(start?'Click the second point · Esc cancels':'Click the first point · Esc cancels'):'';
    repaint();
  }
  function cancel(){armed=false;start=null;cursor=null;ui();}
  function reload(){lines=linesFor();cancel();}
  draw.onclick=()=>{
    if(armed){cancel();return;}
    armed=true;host.focus({preventScroll:true});ui();
  };
  function escape(event){if(event.key==='Escape' && armed)cancel();}
  document.addEventListener('keydown',escape);
  undo.onclick=()=>{if(lines.length)changeLines(list=>list.slice(0,-1));};
  function anchor(event){
    return event.point && event.time!==undefined ? chartAnchor(event.time,candle.coordinateToPrice(event.point.y)) : null;
  }
  chart.subscribeCrosshairMove(event=>{
    if(!armed||!start)return;
    cursor=anchor(event);repaint();
  });
  function placePoint(event){
    if(!armed)return;
    const a=anchor(event);
    if(!a)return;
    if(!start){start=a;ui();return;}
    if(start.time===a.time && start.price===a.price)return;
    const line=[start,a];
    changeLines(list=>list.concat([line]));
  }
  chart.subscribeClick(placePoint);
  chart.subscribeDblClick(event=>{if(start)placePoint(event);});
  return {reload,cancel};
}

if(typeof module!=='undefined')module.exports={chartAnchor};
