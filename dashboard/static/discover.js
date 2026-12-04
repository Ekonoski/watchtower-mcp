/* Scanner preferences and dated reference columns. The quote stream stays separate. */
'use strict';
const Discover = (() => {
  const fields = {
    age:'Price age', volume:'Day volume', float:'Free float', recent:'5m volume',
    rvol:'5m RVOL', news:'News', interest:'Short interest', shortVol:'FINRA short vol %'
  };
  const defaults = ['age','volume','float'];
  const formatNumber = new Intl.NumberFormat('en-US',{notation:'compact',maximumFractionDigits:2});
  const dateET = new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York'});
  const atET = new Intl.DateTimeFormat('en-GB',{timeZone:'America/New_York',hour:'2-digit',minute:'2-digit',second:'2-digit'});
  const date = seconds => Number.isFinite(seconds) ? dateET.format(seconds*1000) : '';
  const time = seconds => Number.isFinite(seconds) ? atET.format(seconds*1000)+' ET' : '';
  const num = value => Number.isFinite(value) ? formatNumber.format(value) : '—';
  function newsAge(story,now){
    if(!Number.isFinite(story?.published_at)||!Number.isFinite(now))return null;
    const age=now-story.published_at;
    if(!Number.isFinite(age)||age<0||age>86400)return null;
    const minutes=Math.floor(age/60);
    return {band:age<7200?'fresh':age<43200?'recent':'older',
      label:minutes===0?'<1m':minutes<60?minutes+'m':Math.floor(minutes/60)+'h '+(minutes%60)+'m'};
  }
  function metric(column,row,short,story,now) {
    const f=row.float_reference, v=row.volume_5m, r=row.rvol_5m;
    switch(column) {
      case 'volume': return [num(row.volume),Number.isFinite(row.volume)?time(row.volume_market_at):'',
        Number.isFinite(row.volume)?row.volume.toLocaleString('en-US')+' shares · '+(row.volume_source||'Provider cumulative volume'):'Current-session volume unavailable'];
      case 'float':
        if(f?.status==='not_applicable')return [f.label,'',f.reason];
        if (!f || !['available','review'].includes(f.status) || f.metric!=='free_float')
          return ['—','',f?.reason || 'Dated free float unavailable'];
        return [num(f.value), (f.status==='review'?'Review · ':'')+(f.effective_date_raw||date(f.effective_at)),
          [f.source,f.reason,f.age_warning].filter(Boolean).join(' · ')];
      case 'recent': return [num(v?.volume),time(v?.as_of),v?.status || 'Five-minute volume unavailable'];
      case 'rvol': {
        const ready=r?.status==='available' && Number.isFinite(r.ratio);
        const detail=ready&&Number.isFinite(r.current?.volume)&&Number.isFinite(r.baseline?.mean_volume)?r.current.volume.toLocaleString('en-US')+' shares ÷ '+
          r.baseline.mean_volume.toLocaleString('en-US',{maximumFractionDigits:2})+' average shares at the same time over '+
          r.baseline.sample_sessions+' sessions · '+r.current.source+
          (r.baseline.split_actions?.length?' · Historical shares adjusted for '+r.baseline.split_actions.map(a=>a.date+' ('+a.new+' for '+a.old+')').join(', '):''):r?.reason;
        const help=ready?'Five-minute volume relative to the same-clock historical mean':'Five-minute volume comparison unavailable';
        return [ready?r.ratio.toFixed(2)+'×':r?.label||'—',time(r?.current?.as_of),detail||help];
      }
      case 'interest': return [num(short?.interest_shares),short?.interest_date || (Number.isFinite(short?.interest_shares)?'Report undated':''),
        short?.interest_date?'Shares short on the settlement date · FINRA via Massive':
        [short?.error || short?.interest_error,'Settlement date unavailable',short?.interest_checked?'Last saved lookup '+short.interest_checked:''].filter(Boolean).join(' · ')];
      case 'shortVol': return [short?.reported_volume>0 && Number.isFinite(short.short_volume)?
        (100*short.short_volume/short.reported_volume).toFixed(1)+'%':'—',short?.volume_date || '',
        short?.error || short?.volume_error || 'Short shares / total shares in the FINRA consolidated daily file'];
      case 'news': {
        const age=newsAge(story,now);
        return age?[age.label,time(story.published_at),story.headline,age.band]:['—','','No matched headline in the available feed'];
      }
    }
  }
  function bindSort(header,read,change,labelFor=th=>th.dataset.label){
    function sync(){
      const sort=read();
      for(const th of header.cells){
        const active=th.dataset.key===sort?.key;
        if(active)th.setAttribute('aria-sort',sort.direction);else th.removeAttribute('aria-sort');
        const label=labelFor(th)+(active?(sort.direction==='ascending'?' ↑':' ↓'):'');
        if(th.firstElementChild.textContent!==label)th.firstElementChild.textContent=label;
      }
      header.dataset.sortKey=sort?.key||'';header.dataset.sortDir=sort?.direction||'';
    }
    header.addEventListener('click',e=>{
      const key=e.target.closest('button')?.closest('th')?.dataset.key;
      if(!key)return;
      const first=['symbol','age'].includes(key)?'ascending':'descending',sort=read();
      const second=first==='ascending'?'descending':'ascending';
      change(sort?.key!==key?{key,direction:first}:sort.direction===first?{key,direction:second}:null);
      sync();
    });
    return sync;
  }
  function sortRows(rows,sort,valueFor){
    if(!sort)return rows;
    const values=rows.map(row=>({row,value:valueFor(row,sort.key)}));
    const missing=v=>v==null || (typeof v==='number'&&!Number.isFinite(v));
    values.sort((a,b)=>{
      if(missing(a.value)||missing(b.value))return Number(missing(a.value))-Number(missing(b.value));
      const cmp=typeof a.value==='string'?a.value.localeCompare(b.value):a.value-b.value;
      return sort.direction==='ascending'?cmp:-cmp;
    });
    return values.map(item=>item.row);
  }
  function metricValue(key,r,short,story,now){
    switch(key){
      case 'volume':return r.volume;
      case 'recent':return r.volume_5m?.volume;
      case 'rvol':return r.rvol_5m?.status==='available'?r.rvol_5m.ratio:null;
      case 'float':return ['available','review'].includes(r.float_reference?.status)&&r.float_reference.metric==='free_float'?r.float_reference.value:null;
      case 'interest':return short?.interest_shares;
      case 'shortVol':return short?.reported_volume>0 && Number.isFinite(short.short_volume)?short.short_volume/short.reported_volume:null;
      case 'news':return newsAge(story,now)?story.published_at:null;
    }
  }
  function create({select,repaint}) {
    const $=id=>document.getElementById(id);
    const params=new URLSearchParams(location.search), popped=params.get('panel')==='scanner';
    const storageKey='wt.discover.v1.'+(popped?'scanner':'desk');
    const presetKey='wt.discover.premarket.v1';
    let prefs={};
    try { prefs=JSON.parse(localStorage.getItem(storageKey))||{}; } catch {}
    function message(text){$('window-status').hidden=!text;$('window-status').textContent=text;}
    function save(){try{localStorage.setItem(storageKey,JSON.stringify(prefs));}catch{message('Preferences are available only in this window.');}}
    if(popped && params.get('restore')==='premarket'){
      const settings=savedLayout()?.scanner;
      if(settings){prefs={...prefs,...settings};save();}
      const url=new URL(location.href);url.searchParams.delete('restore');history.replaceState(null,'',url);
    }
    let columns=Array.isArray(prefs.columns)?Object.keys(fields).filter(k=>prefs.columns.includes(k)):defaults.slice();
    $('hide-etfs').checked=popped&&params.has('hide_etfs')?params.get('hide_etfs')==='1':prefs.hideEtfs===true;
    const header=$('movers').tHead.rows[0];
    const initialView=(popped && params.get('view'))||prefs.view;
    let movingNow=initialView==='fresh';
    let sort=prefs.sort||null;
    $('dock-position').value=['above','below'].includes(prefs.dock)?prefs.dock:'off';
    let moveTitle='1 MIN';
    const syncSort=bindSort(header,()=>sort,next=>{
      sort=next;prefs.sort=sort;save();repaint();
    },th=>th.dataset.key==='move'?moveTitle:th.dataset.label);
    const options=$('column-options');
    function applyColumns(){
      for(const [key,label] of Object.entries(fields)){
        let box=options.querySelector('input[value="'+key+'"]');
        if(!box){
          const item=document.createElement('label');box=document.createElement('input');
          box.type='checkbox';box.value=key;item.append(box,' '+label);options.append(item);
        }
        box.checked=columns.includes(key);
        box.parentElement.hidden=movingNow && key==='news';
      }
      header.replaceChildren();
      const labels={symbol:'SYMBOL',price:'PRICE',move:moveTitle,...fields};
      const keys=movingNow?['symbol','news','price','move',...columns.filter(key=>key!=='news')]:['symbol','price','move',...columns];
      if(sort&&!keys.includes(sort.key)){sort=null;prefs.sort=null;save();}
      for(const key of keys){
        const th=document.createElement('th'),button=document.createElement('button');
        th.scope='col';th.dataset.key=key;th.dataset.label=labels[key];button.type='button';
        button.title='Sort this list by '+labels[key]+'. Click again to reverse, then again for scanner order.';
        th.append(button);header.append(th);
      }
      syncSort();
    }
    function setColumns(keys){columns=keys;prefs.columns=keys;save();applyColumns();repaint();}
    options.onchange=()=>setColumns([...options.querySelectorAll('input:checked')].map(el=>el.value));
    $('reset-columns').onclick=()=>setColumns(defaults.slice());
    applyColumns();
    const layout=$('desk-layout');
    layout.value=['desk','scan','chart'].includes(prefs.layout)?prefs.layout:'desk';
    document.body.dataset.layout=layout.value;
    layout.onchange=()=>{prefs.layout=layout.value;document.body.dataset.layout=layout.value;save();};
    if(popped){
      document.body.classList.add('scanner-window');document.title='Watchtower | Discover';
      message(window.opener?'Ticker clicks update your linked trading desk.':'Standalone scanner · open a window from your desk to link charts.');
    }
    const presetButton=$('premarket-layout');
    function savedLayout(){
      try{return JSON.parse(localStorage.getItem(presetKey));}catch{return null;}
    }
    function snapshot(doc){
      const {sortKey,sortDir}=doc.querySelector('#movers thead tr').dataset;
      return {
        view:doc.querySelector('[data-feed].on').dataset.feed,
        band:doc.getElementById('price-band').value,
        hideEtfs:doc.getElementById('hide-etfs').checked,
        dock:doc.getElementById('dock-position').value,
        direction:doc.getElementById('move-filter').value,
        layout:doc.getElementById('desk-layout').value,
        sort:sortKey?{key:sortKey,direction:sortDir}:null,
        columns:[...doc.querySelectorAll('#column-options input:checked')].map(box=>box.value)
      };
    }
    function applySnapshot(settings){
      const tab=[...document.querySelectorAll('[data-feed]')].find(b=>b.dataset.feed===settings.view);
      if(!tab || !Array.isArray(settings.columns))return;
      sort=prefs.sort=settings.sort||null;
      setColumns(Object.keys(fields).filter(k=>settings.columns.includes(k)));
      layout.value=settings.layout;layout.onchange();
      $('price-band').value=settings.band;$('move-filter').value=settings.direction;
      $('hide-etfs').checked=settings.hideEtfs===true;
      $('dock-position').value=['above','below'].includes(settings.dock)?settings.dock:'off';
      tab.click();
    }
    function refreshPresetButton(){
      presetButton.textContent=popped?'Save premarket layout':'Open premarket ↗';
      presetButton.hidden=popped?!window.opener:!savedLayout();
    }
    refreshPresetButton();
    window.addEventListener('storage',e=>{if(e.key===presetKey || e.key===null)refreshPresetButton();});
    let presetWindow;
    function openScanner(settings,restore){
      const url=new URL(location.href);
      url.searchParams.set('panel','scanner');
      url.searchParams.set('band',settings.band);
      url.searchParams.set('hide_etfs',settings.hideEtfs?'1':'0');
      url.searchParams.set('view',settings.view);
      if(restore)url.searchParams.set('restore','premarket');
      const win=window.open(url,'_blank','popup,width=980,height=760,resizable=yes,scrollbars=yes');
      if(!win)message('Allow pop-ups for Watchtower to open a scanner window.');
      return win;
    }
    $('open-scanner').onclick=()=>openScanner(snapshot(document),false);
    presetButton.onclick=()=>{
      if(popped){
        try{
          const desk=window.opener;
          if(!desk || desk.closed || desk.location.origin!==location.origin)throw Error();
          const pair={desk:snapshot(desk.document),scanner:snapshot(document)};
          localStorage.setItem(presetKey,JSON.stringify(pair));
          desk.postMessage({type:'wt-premarket-saved'},location.origin);
          message('Premarket layout saved. Use Open premarket on your trading desk.');
        }catch{message('Could not save both windows. Open a scanner from your trading desk and try again.');}
        return;
      }
      const pair=savedLayout();
      if(!pair?.desk || !pair?.scanner)return;
      if(presetWindow && !presetWindow.closed){
        presetWindow.postMessage({type:'wt-restore-premarket'},location.origin);
        presetWindow.focus();
      }else{
        presetWindow=openScanner(pair.scanner,true);
        if(!presetWindow)return;
      }
      applySnapshot(pair.desk);
      message('Premarket layout opened.');
    };
    window.addEventListener('message',e=>{
      if(e.origin!==location.origin)return;
      if(!popped && e.source?.opener===window && e.data?.type==='wt-premarket-saved'){
        presetWindow=e.source;refreshPresetButton();
      }
      if(popped && e.source===window.opener && e.data?.type==='wt-restore-premarket'){
        const settings=savedLayout()?.scanner;
        if(settings)applySnapshot(settings);
      }
      if(!popped && e.origin===location.origin && e.source?.opener===window && e.data?.type==='wt-select-ticker'
         && typeof e.data.symbol==='string' && /^[A-Z0-9.\-]{1,16}$/.test(e.data.symbol))select(e.data.symbol);
    });
    function send(symbol){
      if(window.opener && !window.opener.closed){window.opener.postMessage({type:'wt-select-ticker',symbol},location.origin);message(symbol+' selected on your linked desk.');}
      else message('Linked desk unavailable. Open a new scanner window from your trading desk to reconnect.');
    }
    const shortCache=new Map();let inFlight=false,retryAfter=0;
    async function loadShort(rows,preview){
      if(preview || inFlight || Date.now()<retryAfter || !columns.some(k=>k==='interest'||k==='shortVol'))return;
      const now=Date.now();
      const symbols=[...new Set(rows.map(r=>r.ticker))].filter(s=>!shortCache.has(s)||shortCache.get(s).until<=now).slice(0,100);
      if(!symbols.length)return;
      inFlight=true;
      try{
        const res=await fetch('/api/trading/short-references?'+new URLSearchParams({symbols:symbols.join(',')}));
        if(!res.ok)throw Error('Short reference lookup unavailable (HTTP '+res.status+')');
        const data=await res.json();
        for(const s of symbols)shortCache.set(s,{value:data[s],until:now+300000});
      }catch(err){
        retryAfter=now+30000;
        for(const s of symbols)shortCache.set(s,{value:{error:err.message},until:retryAfter});
      }finally{inFlight=false;}
    }
    function rememberFilters(view,band,direction){
      if(movingNow!==(view==='fresh')){movingNow=view==='fresh';applyColumns();}
      const hideEtfs=$('hide-etfs').checked;
      Object.assign(prefs,{view,band,direction,hideEtfs,dock:$('dock-position').value});save();
      if(popped){
        const url=new URL(location.href);
        url.searchParams.set('view',view);url.searchParams.set('band',band);
        url.searchParams.set('hide_etfs',hideEtfs?'1':'0');
        history.replaceState(null,'',url);
      }
    }
    return {popped,send,loadShort,rememberFilters,shortFor:s=>shortCache.get(s)?.value,get columns(){return columns;},get sort(){return sort;},
      setMoveTitle(label){if(moveTitle!==label){moveTitle=label;syncSort();}},
      initialView,initialBand:(popped && params.get('band'))||prefs.band,
      initialDirection:prefs.direction};
  }
  return {create,metric,metricValue,newsAge,sortRows,bindSort};
})();
if(typeof module!=='undefined')module.exports=Discover;
