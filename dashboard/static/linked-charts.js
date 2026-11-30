/* TradingView renders Watchtower bars. The stock connection belongs to the scanner. */
'use strict';
const sessionDate = new Intl.DateTimeFormat('en-CA', {timeZone:'America/New_York', year:'numeric', month:'2-digit', day:'2-digit'});
const sessionClock = new Intl.DateTimeFormat('en-GB', {timeZone:'America/New_York', hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23'});
const sessionOf = ts => sessionDate.format(ts*1000);
const clockOf = ts => sessionClock.format(ts*1000);
const bucketOf = (ts, interval) => Math.floor(ts / interval) * interval;

// Rows are [time,open,high,low,close,volume]. Incoming snapshots repeat an evolving
// one-second OHLCV row. Replace each second before aggregating to avoid double counting.
function groupBars(rows, key) {
  const result = [];
  for (const row of rows) {
    const slot = key(row[0]);
    if (slot === null) continue;
    const last = result.at(-1);
    if (last && last[0] === slot) {
      last[2] = Math.max(last[2],row[2]);
      last[3] = Math.min(last[3],row[3]);
      last[4] = row[4];
      last[5] += row[5];
    } else result.push([slot,...row.slice(1)]);
  }
  return result;
}

class ChartBook {
  constructor(day) {
    this.day=day;
    this.seconds=new Map();
    this.history=[];
    this.cutoff=0;
    this.signature='';
  }
  seed(rows, cutoff) {
    this.cutoff=cutoff;
    this.history=rows;
    for (const ts of this.seconds.keys()) if(ts<cutoff) this.seconds.delete(ts);
  }
  observe(rows) {
    const last=rows.at(-1);
    if (!last || last[0]<this.cutoff || sessionOf(last[0])!==this.day ||
        clockOf(last[0])<'04:00:00' || clockOf(last[0])>='20:00:00') return null;
    const signature=last.join('|');
    if (signature===this.signature) return null;
    // Frames carry overlapping histories. Only the last previously seen second can change.
    const floor=Math.max(this.cutoff,this.latestSecond??0);
    for(let i=rows.length-1;i>=0;i--) {
      const [stamp,close,high,low,open,volume]=rows[i];
      const ts=Math.floor(stamp);
      if(ts<floor) break;
      if (sessionOf(stamp)===this.day && clockOf(stamp)>='04:00:00' && clockOf(stamp)<'20:00:00')
        this.seconds.set(ts,[ts,open,high,low,close,volume??0]);
    }
    this.signature=signature;
    this.latestSecond=Math.floor(last[0]);
    return last;
  }
  bars() {
    const live=[...this.seconds.values()].sort((a,b)=>a[0]-b[0]);
    return this.history.concat(groupBars(live,t=>bucketOf(t,10)));
  }
}

// Each provider VWAP represents the eligible shares in exactly one completed bar.
// A missing positive-volume input breaks the cumulative series from that point on.
function sessionVwap(rows){
  let shares=0,notional=0;
  const points=[];
  for(const [time,,,,,volume,vw] of rows){
    if(volume===0)continue;
    if(!Number.isFinite(vw)||vw<=0||!Number.isFinite(volume)||volume<0)break;
    shares+=volume;notional+=volume*vw;
    points.push({time,value:notional/shares});
  }
  return points;
}
function vwapByInterval(points,interval,times){
  const data=[];let i=0;
  if(!points.length)return data;
  for(const time of times){
    if(time>=points.at(-1).time+60)break;
    while(i<points.length && points[i].time+60<=time+interval)i++;
    if(i)data.push({time,value:points[i-1].value});
  }
  return data;
}

// Advance from the last completed candle. Intrabar revisions replace the current state.
function studyStep(previous,close){
  const ema=(value,last,period)=>last==null?value:last+2/(period+1)*(value-last);
  const count=(previous?.count||0)+1;
  const fast=ema(close,previous?.fast,8),slow=ema(close,previous?.slow,21);
  const short=ema(close,previous?.short,12),long=ema(close,previous?.long,26);
  const macd=short-long;
  const signal=count>=26?ema(macd,previous?.signal,9):null;
  return {count,fast,slow,short,long,macd,signal};
}
function studyPoints(state,time){
  const point=(min,value)=>state.count>=min?{time,value}:{time};
  const histogram=point(34,state.macd-state.signal);
  if(histogram.value!==undefined)histogram.color=histogram.value>=0?'#28d893':'#ff5967';
  return [point(8,state.fast),point(21,state.slow),histogram,point(26,state.macd),point(34,state.signal)];
}
if(typeof module!=='undefined') module.exports={groupBars,ChartBook,bucketOf,studyStep,studyPoints,sessionVwap,vwapByInterval};
const chartIntervals=new Map([[10,'10s'],[30,'30s'],[60,'1m'],[120,'2m'],[300,'5m'],[900,'15m'],[1800,'30m'],[3600,'1h'],[86400,'1D']]);
const drawingCategories=[
  ['Lines, rays & levels',['trend','ray','horizontal','horizontalRay','extended','vertical','support','resistance']],
  ['Fibonacci & patterns',['fib','abcd']],
  ['Risk & measurement',['long','short','measure']],
  ['Annotations',['brush','text','upArrow','downArrow']]
];
function chartTime(value,interval,axis){
  if(interval!==86400)return clockOf(value).slice(0,axis && interval>=60?5:8);
  return typeof value==='number'?new Date(value*1000).toISOString().slice(0,10):chartAnchor(value,0)?.time||'';
}
if(typeof document!=='undefined') window.createLinkedCharts=function(getUser){
  const grid=document.getElementById('linked-grid'), status=document.getElementById('chart-status');
  const timing=document.getElementById('chart-timing'), notes=document.getElementById('chart-history-status');
  const samples=[]; let dropped=0;
  const unsaved=new Map();
  let preferencesRead=false;
  const storageKey=tag=>'wt.chart.v1:'+encodeURIComponent(getUser())+':'+tag;
  function read(tag,fallback){
    const key=storageKey(tag);
    if(unsaved.has(key))return unsaved.get(key);
    try{return JSON.parse(localStorage.getItem(key))??fallback;}
    catch{return fallback;}
  }
  function save(tag,value){
    const key=storageKey(tag);
    try{localStorage.setItem(key,JSON.stringify(value));unsaved.delete(key);}
    catch{unsaved.set(key,value);document.getElementById('drawing-storage').textContent='Browser storage unavailable. Changes last for this tab only.';}
  }
  const drawingTag=()=>(replay?'replay-drawings:':'drawings:')+ticker;
  const histories=new Map();
  let selectedDrawing=null;
  const historyKey=()=>storageKey(drawingTag());
  const selection={
    get id(){return selectedDrawing;},
    set(id){
      if(id===selectedDrawing)return;
      selectedDrawing=id;
      for(const pane of panes)pane.drawings.updateControls();
    },
    canUndo:()=>Boolean(histories.get(historyKey())?.length),
    undo:undoDrawing
  };
  function shapesFor(){
    const saved=read(drawingTag(),null);
    if(Array.isArray(saved))return saved.filter(s=>s && Object.hasOwn(drawingTools,s.kind) &&
      chartIntervals.has(s.interval) && Array.isArray(s.anchors) &&
      (drawingTools[s.kind].freehand?s.anchors.length>=2:s.anchors.length===drawingTools[s.kind].points) &&
      s.anchors.every(a=>a&&chartAnchor(a.time,a.price)));
    // Import the old per-interval format when a ticker first uses the new toolbar.
    const imported=[];
    for(const interval of chartIntervals.keys()){
      const old=read((replay?'replay-lines:':'lines:')+ticker+':'+interval,[]);
      if(!Array.isArray(old))continue;
      old.forEach((anchors,i)=>{
        if(!Array.isArray(anchors)||anchors.length!==2||!anchors.every(a=>a&&chartAnchor(a.time,a.price)))return;
        const flatDaily=interval===86400 && anchors[0].price===anchors[1].price;
        imported.push({id:'legacy-'+interval+'-'+i,kind:flatDaily?'horizontal':'trend',interval,anchors:flatDaily?[anchors[0]]:anchors});
      });
    }
    return imported;
  }
  function refreshDrawings(){
    const shapes=shapesFor(),levels=shapes.filter(s=>drawingTools[s.kind].level);
    if(!shapes.some(s=>s.id===selectedDrawing))selectedDrawing=null;
    const strip=document.getElementById('shared-levels');
    if(strip){
      strip.hidden=!levels.length;
      strip.textContent=levels.length?ticker+' levels · '+levels.map(s=>{
        const price=s.anchors[0].price;
        const tool=drawingTools[s.kind];
        return (tool.label||tool.name)+' $'+price.toFixed(price<1?4:2);
      }).join('  ·  '):'';
    }
    for(const pane of panes)pane.drawings.reload();
  }
  function writeShape(id,shape){
    if(!ticker)return;
    const shapes=shapesFor(),index=shapes.findIndex(s=>s.id===id);
    if(index<0 && !shape)return;
    const key=historyKey(),history=histories.get(key)||[];
    history.push({id,index,before:shapes[index]||null,after:shape});
    if(history.length>64)history.shift();
    histories.set(key,history);
    if(index<0 && shape)shapes.push(shape);
    if(index>=0){if(shape)shapes[index]=shape;else shapes.splice(index,1);}
    save(drawingTag(),shapes);refreshDrawings();
  }
  function undoDrawing(){
    const history=histories.get(historyKey()),edit=history?.pop();
    if(!edit)return;
    const shapes=shapesFor(),index=shapes.findIndex(s=>s.id===edit.id);
    if(JSON.stringify(shapes[index]||null)===JSON.stringify(edit.after)){
      if(index>=0)shapes.splice(index,1);
      if(edit.before)shapes.splice(edit.index,0,edit.before);
      save(drawingTag(),shapes);
    }else{history.length=0;}
    refreshDrawings();
  }
  const panes=[60,10,300,86400].map((interval,index)=>{
    const box=document.createElement('section'), heading=document.createElement('div');
    const title=document.createElement('b'), expand=document.createElement('button'), host=document.createElement('div');
    const tf=document.createElement('select'), draw=document.createElement('button'), undo=document.createElement('button');
    const remove=document.createElement('button'),tools=document.createElement('select');
    tools.setAttribute('aria-label','Drawing tool for pane '+(index+1));
    const hint=document.createElement('small');
    hint.className='drawing-hint';hint.setAttribute('aria-live','polite');
    tf.setAttribute('aria-label','Timeframe for pane '+(index+1));
    for(const [seconds,label] of chartIntervals)tf.add(new Option(label,String(seconds)));
    tf.value=String(interval);title.textContent='—';
    for(const button of [expand,draw,undo,remove]){button.type='button';button.className='quiet';}
    expand.textContent='Expand';draw.textContent='Draw';undo.textContent='Undo'; undo.disabled=true;
    draw.title='Use the selected drawing tool. Drag an existing line or endpoint to edit it.';
    undo.title='Undo your last drawing change for this ticker in this tab.';
    remove.textContent='Delete';remove.title='Click a drawing to select it, then delete it from all panes.';remove.disabled=true;
    host.className='linked-canvas';host.tabIndex=-1;
    heading.className='linked-heading';heading.append(title,tf,tools,draw,undo,remove,expand);box.append(heading,host,hint);grid.append(box);
    expand.onclick=()=>{
      const large=box.classList.toggle('expanded');
      for (const sibling of grid.children) if(sibling!==box)sibling.hidden=large;
      expand.textContent=large?'Restore':'Expand'; expand.setAttribute('aria-label',expand.textContent+' '+chartIntervals.get(p.interval)+' chart');
    };
    const daily=interval===86400;
    const chart=LightweightCharts.createChart(host,{
      autoSize:true, layout:{background:{color:'#111a24'},textColor:'#a7b8c8',fontSize:10},
      grid:{vertLines:{color:'#1e2b38'},horzLines:{color:'#24313f'}},
      timeScale:{timeVisible:!daily,secondsVisible:interval===10,borderVisible:false,
        tickMarkFormatter:(t,type)=>p.interval!==86400 && type<=LightweightCharts.TickMarkType.DayOfMonth?sessionOf(t).slice(5):chartTime(t,p.interval,true)},
      localization:{timeFormatter:t=>p.interval===86400?chartTime(t,p.interval,false):sessionOf(t)+' '+chartTime(t,p.interval,false)},rightPriceScale:{borderVisible:false}
    });
    const candle=chart.addSeries(LightweightCharts.CandlestickSeries,{
      upColor:'#16ed94',downColor:'#ff445c',wickUpColor:'#16ed94',wickDownColor:'#ff445c',borderVisible:false,priceLineVisible:false
    });
    candle.priceScale().applyOptions({scaleMargins:{top:.08,bottom:.24}});
    const volume=chart.addSeries(LightweightCharts.HistogramSeries,{priceScaleId:'v',priceFormat:{type:'volume'},priceLineVisible:false,lastValueVisible:false});
    volume.priceScale().applyOptions({scaleMargins:{top:.84,bottom:0}});
    const studyStyle={lastValueVisible:false,priceLineVisible:false,crosshairMarkerVisible:false,lineWidth:1};
    const line=(color,pane)=>chart.addSeries(LightweightCharts.LineSeries,{...studyStyle,color},pane);
    const studies=[line('#55d8ff',0),line('#ffd06e',0),
      chart.addSeries(LightweightCharts.HistogramSeries,{...studyStyle,priceFormat:{type:'price',precision:4,minMove:.0001}},1),
      line('#55d8ff',1),line('#ffd06e',1)];
    const vwap=line('#f2a4ff',0),closeLine=line('#69dcff',0);
    closeLine.applyOptions({visible:false});
    chart.panes()[0].setStretchFactor(3.5);
    const p={interval,chart,candle,volume,studies,vwap,closeLine,title,tf,host,box,expand,last:null,times:[]};
    const settings=document.createElement('button');
    settings.type='button';settings.className='quiet';settings.textContent='Indicators & style';
    heading.append(settings);
    settings.onclick=()=>openChartSettings(p);
    p.vwapStatus=document.createElement('small');p.vwapStatus.className='vwap-status';p.vwapStatus.hidden=true;
    box.append(p.vwapStatus);
    expand.setAttribute('aria-label','Expand '+chartIntervals.get(interval)+' chart');
    p.drawings=installTrendlines(p,{draw,tools,undo,remove,hint},shapesFor,writeShape,sourceTimes,selection);
    const toolbox=document.createElement('details'),toggle=document.createElement('summary'),palette=document.createElement('div');
    toolbox.className='drawing-toolbox';toggle.textContent='Toolbox';palette.className='drawing-palette';
    function addCategory(name,open=false){
      const group=document.createElement('details'),label=document.createElement('summary'),items=document.createElement('div');
      group.className='drawing-category';group.open=open;label.textContent=name;
      items.className='drawing-items';group.append(label,items);palette.append(group);
      return items;
    }
    for(const [name,ids] of drawingCategories){
      const items=addCategory(name,ids.includes('trend'));
      for(const id of ids){
        const b=document.createElement('button');b.type='button';b.textContent=drawingTools[id].name;
        b.onclick=()=>{if(!p.drawLocked){tools.value=id;tools.onchange();toolbox.open=false;}};
        items.append(b);
      }
    }
    const options=addCategory('Drawing controls');
    for(const [key,label] of [['magnet','Snap to OHLC'],['drawLocked','Lock drawings']]){
      const wrap=document.createElement('label'),check=document.createElement('input');
      check.type='checkbox';check.dataset.mode=key;wrap.append(check,' '+label);options.append(wrap);
      check.onchange=()=>{save(key,check.checked);panes.forEach(applyDrawingModes);};
    }
    toolbox.append(toggle,palette);heading.append(toolbox);p.palette=palette;tools.hidden=true;
    p.legend=document.createElement('div');p.legend.className='study-legend';box.insertBefore(p.legend,host);
    tf.onchange=()=>{
      setIntervalForPane(p,Number(tf.value));
      save('intervals',panes.map(pane=>pane.interval));
      if(book){render(true,p);updateVwap(p);refreshVwap();}
    };
    return p;
  });
  let ticker='',day='',book, daily=[], revision=0, cancellation,refreshAt=0,source='',baseline=true;
  let messages={}, lastFrame=null, replay=false, priorFive=null;
  const defaults={style:'candles',fast:true,slow:true,volume:true,macd:true,vwap:false};
  function applyDrawingModes(p){
    for(const check of p.palette.querySelectorAll('input')){
      const key=check.dataset.mode;p[key]=check.checked=read(key,false)===true;
    }
    for(const b of p.palette.querySelectorAll('button'))b.disabled=p.drawLocked;
    p.drawings.cancel();
  }
  function updateVwap(p){
    const active=Boolean(p.options?.vwap) && p.interval<86400;
    const points=book?.vwap||[];
    p.vwap.setData(active?vwapByInterval(points,p.interval,p.times):[]);
    p.vwapStatus.hidden=!active;
    if(active)p.vwapStatus.textContent=points.length
      ?'Session VWAP $'+points.at(-1).value.toFixed(p.places??2)+' · minute bars through '+clockOf(points.at(-1).time+60)+' ET'
      :replay?'Session VWAP unavailable in scanner replay':'Session VWAP waiting for verified volume history';
  }
  function applyOptions(p,input){
    const o={...defaults};
    if(['candles','hollow','line'].includes(input?.style))o.style=input.style;
    for(const key of ['fast','slow','volume','macd','vwap'])if(typeof input?.[key]==='boolean')o[key]=input[key];
    const wasMacd=p.options?.macd??true;
    p.options=o;
    p.legend.replaceChildren();
    for(const [key,name,cls] of [['fast','EMA 8','study-fast'],['slow','EMA 21','study-slow'],['volume','Volume',''],['macd','MACD 12/26/9','']]){
      if(o[key]){
        const item=document.createElement('span');item.textContent=name;item.className=cls;p.legend.append(item);
      }
    }
    const transparent='rgba(0,0,0,0)',line=o.style==='line';
    p.candle.applyOptions({upColor:o.style==='candles'?'#16ed94':transparent,downColor:line?transparent:'#ff445c',
      wickUpColor:line?transparent:'#16ed94',wickDownColor:line?transparent:'#ff445c',
      borderVisible:o.style==='hollow',borderUpColor:'#16ed94',borderDownColor:'#ff445c',lastValueVisible:!line});
    p.closeLine.applyOptions({visible:line,lastValueVisible:line});
    if(!line)p.closeLine.setData([]);
    p.volume.applyOptions({visible:o.volume});
    p.studies[0].applyOptions({visible:o.fast});p.studies[1].applyOptions({visible:o.slow});
    if(wasMacd!==o.macd){
      if(o.macd && p.chart.panes().length===1)p.chart.addPane();
      for(const study of p.studies.slice(2)){
        study.applyOptions({visible:o.macd});study.moveToPane(o.macd?1:0);
      }
      p.chart.panes()[0].setStretchFactor(3.5);
    }
    updateVwap(p);
    if(book && p.last)render(true,p);
  }
  const dialog=document.createElement('dialog');
  dialog.className='chart-settings';
  dialog.setAttribute('aria-label','Chart settings');
  dialog.innerHTML='<form method="dialog"><header><strong>Chart settings</strong><button value="close" aria-label="Close chart settings">Close</button></header>'+
    '<label>Chart style<select name="style"><option value="candles">Candles</option><option value="hollow">Hollow up candles</option><option value="line">Close line</option></select></label>'+
    '<fieldset><legend>Indicators</legend></fieldset>'+
    '<label>Saved indicator template<select name="templates"></select></label>'+
    '<div class="template-save"><label>Template name<input name="templateName" maxlength="60" autocomplete="off"></label><button type="button" name="saveTemplate">Save template</button></div>'+
    '<button type="button" name="refresh">Refresh chart history</button><output aria-live="polite"></output></form>';
  document.body.append(dialog);
  const form=dialog.querySelector('form'),fields=form.elements;
  const choices={fast:'EMA 8',slow:'EMA 21',volume:'Volume',macd:'MACD (12, 26, 9)',vwap:'Session VWAP · 4 a.m. ET (intraday)'};
  for(const [key,label] of Object.entries(choices)){
    const wrap=document.createElement('label'),check=document.createElement('input');
    check.type='checkbox';check.name=key;wrap.append(check,' '+label);form.querySelector('fieldset').append(wrap);
  }
  let editing=null;
  const templates=()=>new Map(read('study-templates',[]));
  function templateList(name=''){
    fields.templates.replaceChildren(new Option('Choose a template',''));
    for(const title of templates().keys())fields.templates.add(new Option(title,title));
    fields.templates.value=name;
  }
  function displayOptions(){
    fields.style.value=editing.options.style;
    for(const key of Object.keys(choices))fields[key].checked=editing.options[key];
    fields.vwap.disabled=editing.interval===86400;
  }
  function openChartSettings(p){
    editing=p;form.querySelector('strong').textContent=ticker+' · '+chartIntervals.get(p.interval)+' chart';
    displayOptions();templateList();fields.templateName.value='';form.querySelector('output').textContent='';
    fields.refresh.disabled=replay;dialog.showModal();
  }
  function persistOptions(){
    save('pane-studies',panes.map(p=>p.options));
  }
  form.onchange=e=>{
    const key=e.target.name;
    if(key==='templates'){
      const name=fields.templates.value,chosen=templates().get(name);
      if(chosen){applyOptions(editing,{...editing.options,...chosen});displayOptions();persistOptions();fields.templateName.value=name;}
    }else if(key==='style' || Object.hasOwn(choices,key)){
      applyOptions(editing,{...editing.options,[key]:key==='style'?fields.style.value:fields[key].checked});
      persistOptions();fields.templates.value='';
    }
    refreshVwap();
  };
  fields.saveTemplate.onclick=()=>{
    const name=fields.templateName.value.trim(),out=form.querySelector('output');
    if(!name){out.textContent='Enter a template name.';fields.templateName.focus();return;}
    const all=templates(),studies={};
    for(const key of Object.keys(choices))studies[key]=editing.options[key];
    all.set(name,studies);save('study-templates',[...all]);templateList(name);
    out.textContent=unsaved.has(storageKey('study-templates'))?'Saved for this tab only.':'Template saved in this browser.';
  };
  fields.refresh.onclick=()=>{
    if(replay || !ticker)return;
    cancellation.abort();cancellation=new AbortController();revision++;
    nextVwapAt=0;refreshVwap();
    for(const period of ['intraday','daily','prior5m'])load(period,revision);
    form.querySelector('output').textContent='Requested fresh history for '+ticker+'.';
  };
  dialog.addEventListener('close',()=>{editing=null;});
  const otherAxes=new Map();
  function sourceTimes(interval){
    const active=panes.find(p=>p.interval===interval);
    if(active)return active.times;
    const lastBucket=bucketOf(book.latestSecond||0,interval);
    const cached=otherAxes.get(interval);
    if(cached && cached.lastBucket===lastBucket)return cached.times;
    let times;
    if(interval===86400){
      times=daily.map(r=>intradayTime(r[0]));
      if(dailyCurrent)times.push(intradayTime(day));
    }else{
      const rows=(interval>=300 && priorFive?priorFive:[]).concat(book.bars());
      times=[...new Set(rows.map(r=>bucketOf(r[0],interval)))];
    }
    otherAxes.set(interval,{lastBucket,times});return times;
  }
  function resetView(p){
    p.last=null;p.loaded=false;
    p.candle.priceScale().setAutoScale(true);
    p.volume.priceScale().setAutoScale(true);
  }
  function setIntervalForPane(p,seconds){
    if(!chartIntervals.has(seconds))return;
    show([],p,true);p.interval=seconds;p.tf.value=String(seconds);
    p.expand.setAttribute('aria-label',p.expand.textContent+' '+chartIntervals.get(seconds)+' chart');
    p.chart.applyOptions({timeScale:{timeVisible:seconds!==86400,secondsVisible:seconds<60}});
    resetView(p);p.drawings.reload();
    updateVwap(p);
  }
  window.addEventListener('storage',e=>{
    if(e.key)histories.delete(e.key);else histories.clear();
    if(ticker && (!e.key || e.key===storageKey(drawingTag())))refreshDrawings();
    if(!e.key || ['drawLocked','magnet'].some(k=>e.key===storageKey(k)))panes.forEach(applyDrawingModes);
  });
  const ohlc = ([time,open,high,low,close])=>({time,open,high,low,close});
  const vol = ([time,open,,,close,value])=>({time,value,color:close>=open?'#27976b':'#c14a59'});
  function advanceStudies(p,row){
    if(p.studyTime!==row[0])p.previousStudy=p.currentStudy;
    p.studyTime=row[0];
    p.currentStudy=studyStep(p.previousStudy,row[4]);
    return studyPoints(p.currentStudy,row[0]);
  }
  function show(rows,p,reset) {
    const latest=rows.at(-1);
    if(latest){
      const places=latest[4]<1?4:2;
      if(p.places!==places){
        for(const series of [p.candle,p.closeLine,p.vwap])series.applyOptions({priceFormat:{type:'price',precision:places,minMove:10**-places}});
        p.places=places;
      }
    }
    if(reset || !p.last){
      p.candle.setData(rows.map(ohlc));p.volume.setData(rows.map(vol));
      if(p.options?.style==='line')p.closeLine.setData(rows.map(r=>({time:r[0],value:r[4]})));
      p.previousStudy=null;p.currentStudy=null;p.studyTime=null;
      const data=p.studies.map(()=>[]);
      for(const row of rows)advanceStudies(p,row).forEach((point,i)=>data[i].push(point));
      p.studies.forEach((series,i)=>series.setData(data[i]));
      p.times=rows.map(r=>intradayTime(r[0]));
      if(rows.length && (!p.last || (reset && !p.loaded)))p.chart.timeScale().setVisibleLogicalRange({from:Math.max(0,rows.length-55)-1,to:rows.length+8});
    }else{
      for(let i=rows.length-1;i>=0;i--) {
        if(rows[i][0]<=p.last[0] || i===0){
          for(const r of rows.slice(i)){
            if(r[0]<p.last[0] || (r[0]===p.last[0] && r.every((v,j)=>v===p.last[j])))continue;
            p.candle.update(ohlc(r));p.volume.update(vol(r));
            if(p.options?.style==='line')p.closeLine.update({time:r[0],value:r[4]});
            advanceStudies(p,r).forEach((point,j)=>p.studies[j].update(point));
            const time=intradayTime(r[0]);
            if(time>p.times.at(-1))p.times.push(time);
          }
          break;
        }
      }
    }
    p.last=rows.at(-1)||null;
  }
  let completed=[], dailyCurrent=null;
  let nextVwapAt=0;
  function refreshVwap(){
    if(!book||replay||Date.now()<nextVwapAt||!panes.some(p=>p.options?.vwap&&p.interval<86400))return;
    nextVwapAt=Date.now()+30000;
    load('vwap',revision);
  }
  function render(reset,onlyPane) {
    // Full history changes only on backfill. Each live frame re-aggregates the open
    // five-minute window plus any new bars and updates just the affected series tails.
    let rows=book.bars();
    if(reset){
      const rth=rows.filter(r=>{const t=clockOf(r[0]);return t>='09:30:00'&&t<'16:00:00';});
      const boundary=book.cutoff?bucketOf(book.cutoff,300):0;
      completed=groupBars(rth.filter(r=>r[0]<boundary),()=>day);
    }
    const tailStart=book.cutoff?bucketOf(book.cutoff,300):0;
    const tail=rows.slice(lowerBound(rows,tailStart));
    const partial=groupBars(tail.filter(r=>{const t=clockOf(r[0]);return t>='09:30:00'&&t<'16:00:00';}),()=>day);
    dailyCurrent=groupBars(completed.concat(partial),()=>day)[0];
    for(const p of panes){
      if(onlyPane && onlyPane!==p)continue;
      const start=bucketOf(book.cutoff,p.interval);
      const intra=reset?rows:rows.slice(lowerBound(rows,start));
      const sourceRows=reset && priorFive?.length && p.interval>=300 && p.interval<86400?priorFive.concat(intra):intra;
      const bars=p.interval===86400?(reset?daily.concat(dailyCurrent?[dailyCurrent]:[]):(dailyCurrent?[dailyCurrent]:daily.slice(-1))):
        p.interval===10?intra:groupBars(sourceRows,t=>bucketOf(t,p.interval));
      show(bars,p,reset);
    }
  }
  function lowerBound(rows,time){
    let low=0,high=rows.length;
    while(low<high){const mid=(low+high)>>>1;if(rows[mid][0]<time)low=mid+1;else high=mid;}
    return low;
  }
  function labels(){notes.textContent=Object.values(messages).join(' · ');}
  async function load(period, token){
    try{
      const res=await fetch('/api/trading/chart-history?'+new URLSearchParams({symbol:ticker,period}),{signal:cancellation.signal});
      if(!res.ok)throw Error('HTTP '+res.status);
      const data=await res.json();
      if(token!==revision || data.symbol!==ticker || data.session!==day)return;
      otherAxes.clear();
      if(period==='vwap'){
        if(data.cutoff<(book.vwapCutoff||0))return;
        book.vwapCutoff=data.cutoff;book.vwap=sessionVwap(data.bars);
        panes.forEach(updateVwap);delete messages.vwap;labels();return;
      }
      if(period==='prior5m'){
        priorFive=data.bars;
        messages[period]=priorFive.length?'5m and longer intraday charts from '+sessionOf(priorFive[0][0])+' · Drag right for older bars':'No prior 5m bars returned for the last 30 calendar days';
        for(const pane of panes)if(pane.interval>=300 && pane.interval<86400){render(true,pane);updateVwap(pane);}
        for(const pane of panes)pane.drawings.invalidate();
        labels();return;
      }
      if(period==='daily')daily=data.bars;
      else if(data.cutoff>=book.cutoff)book.seed(data.bars,data.cutoff);
      else return;
      messages[period]=period==='daily'?(daily.length?'Daily history through '+daily.at(-1)[0]:'No prior daily bars'):
        (data.bars.length?'Massive history through '+clockOf(data.cutoff)+' ET':'No completed history bars returned');
      render(true);
      if(period==='intraday')panes.forEach(updateVwap);
      for(const p of panes)if((p.interval===86400)===(period==='daily'))p.loaded=true;
    }catch(err){if(token!==revision || err.name==='AbortError')return;messages[period]=period+' history unavailable ('+err.message+')';}
    labels();
  }
  function select(symbol,session=sessionOf(Date.now()/1000),isReplay=false){
    if(dialog.open)dialog.close();
    cancellation?.abort(); cancellation=new AbortController();revision++;
    otherAxes.clear();
    selectedDrawing=null;
    ticker=symbol;day=session;book=new ChartBook(day);daily=[];priorFive=null;completed=[];dailyCurrent=null;replay=isReplay;lastFrame=null;baseline=true;
    if(!preferencesRead){
      const saved=read('intervals',[]);
      if(Array.isArray(saved))panes.forEach((p,i)=>{if(chartIntervals.has(saved[i]))setIntervalForPane(p,saved[i]);});
      preferencesRead=true;
      const savedOptions=read('pane-studies',[]);
      panes.forEach((p,i)=>{applyOptions(p,savedOptions?.[i]);applyDrawingModes(p);});
    }
    for(const p of panes){show([],p,true);resetView(p);p.title.textContent=symbol;updateVwap(p);}
    refreshDrawings();
    status.textContent='Waiting for the first eligible '+ticker+' trade'; timing.textContent='';
    messages=replay?{history:'Recorded scanner frames'}:{intraday:'Loading intraday history',daily:'Loading daily history'};labels();
    refreshAt=Date.now()+180000;nextVwapAt=0;refreshVwap();
    if(!replay){load('intraday',revision);load('daily',revision);load('prior5m',revision);}
  }
  function observe(frame){
    if(!ticker)return;
    const session=sessionOf(frame.preview_now||frame.sent_at||Date.now()/1000);
    if(session!==day || Boolean(frame.preview)!==replay)select(ticker,session,Boolean(frame.preview));
    refreshVwap();
    if(!replay && Date.now()>refreshAt){refreshAt=Date.now()+180000;load('intraday',revision);if(!daily.length)load('daily',revision);if(priorFive===null)load('prior5m',revision);}
    if(source && frame.chart_generation && frame.chart_generation!==source)select(ticker,session,replay);
    source=frame.chart_generation;
    if(frame.selected?.ticker!==ticker)return;
    const event=book.observe(frame.history||[]);
    if(!event){
      const row=frame.selected;
      if(!replay && ['Second aggregate close','Minute snapshot'].includes(row.price_kind) &&
          Number.isFinite(row.market_at) && (lastFrame===null || row.market_at>lastFrame)){
        const last=lastFrame===null?'No eligible trade received for this chart':'Last eligible trade '+clockOf(lastFrame)+' ET';
        status.textContent=last+' · Scanner: '+row.price_kind.toLowerCase()+' at '+clockOf(row.market_at)+' ET';
        timing.textContent='';
      }
      return;
    }
    render(false);
    const [ts,price]=event, slot=bucketOf(ts,10), token=revision, initial=baseline;
    baseline=false;lastFrame=ts;
    const tenSecond=panes.find(p=>p.interval===10 && !p.box.hidden);
    const bar=tenSecond?.last;
    status.textContent=(bar?'10s bar '+clockOf(slot)+' ET · ':'')+'Last trade '+clockOf(ts)+' ET · $'+Number(price).toFixed(price<1?4:2);
    if(!bar){timing.textContent='';return;}
    if(replay || document.hidden)return;
    requestAnimationFrame(()=>{
      if(token!==revision || document.hidden || lastFrame!==ts || tenSecond.interval!==10 || tenSecond.box.hidden)return;
      const callback=Date.now();
      timing.textContent=(initial?'Initial snapshot':'Chart update')+' · '+((callback-ts*1000)/1000).toFixed(2)+'s from trade to draw callback (clock-dependent)';
      if(samples.length>=50000){samples.splice(0,5000);dropped+=5000;}
      samples.push({symbol:ticker,bar_start:slot,trade_at:ts,last:price,bar_ohlcv:bar,draw_callback_ms:callback,initial_snapshot:initial});
    });
  }
  return {select,observe,reconnect:()=>{baseline=true;},exportTiming:()=>({samples,omitted:dropped})};
};

