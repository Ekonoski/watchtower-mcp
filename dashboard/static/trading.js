/* Trading workspace. Display and local paper planning only; no broker API. */
function paperGeometry(entry, stop, target, budget) {
  const values=[entry,stop,target,budget].map(x=>Number(x));
  if(values.some(x=>!Number.isFinite(x)||x<=0)) return {error:'Enter four positive values.'};
  [entry,stop,target,budget]=values;
  if(stop>=entry) return {error:'For a long-share plan, stop must be below entry.'};
  if(target<=entry) return {error:'Target must be above entry.'};
  const risk=entry-stop,shares=Math.floor((budget+1e-10)/risk);
  if(shares<1) return {error:'Risk budget is smaller than one share of planned risk.'};
  return {risk,shares,rewardRisk:(target-entry)/risk,entry,stop,target,budget};
}
function frameTiming(frame, receivedWallMs, receivedMonoMs, callbackMonoMs) {
  if(frame.preview) return null; // Recorded event time cannot measure a live feed.
  const valid=v=>typeof v==='number'&&Number.isFinite(v);
  return {received_at_ms:receivedWallMs, version:frame.version,
    frame_age_ms:valid(frame.sent_at)?receivedWallMs-frame.sent_at*1000:null,
    latest_event_age_ms:valid(frame.market_at)?receivedWallMs-frame.market_at*1000:null,
    selected_event_age_ms:valid(frame.selected?.market_at)?receivedWallMs-frame.selected.market_at*1000:null,
    callback_ms:callbackMonoMs-receivedMonoMs};
}
function groupHeadlines(items){
  const groups=new Map();
  for(const item of items){
    const key=JSON.stringify(/^https?:\/\/[^/]+\/[^?#/]/i.test(item.url||'')
      ? [item.ticker,item.url,item.published_at]
      : [item.ticker,item.url||item.provider,item.headline,item.published_at]);
    const prior=groups.get(key);
    if(!prior){groups.set(key,{...item,sources:[item.provider]});continue;}
    const earliest=item.first_seen_at<prior.first_seen_at?item:prior;
    const evidence=[prior,item].find(row=>row.ticker_basis && row.ticker_basis!=='Provider ticker only');
    groups.set(key,{...earliest,ticker_basis:evidence?.ticker_basis||earliest.ticker_basis,provider_ticker:prior.provider_ticker||item.provider_ticker,sources:[...new Set([...prior.sources,item.provider])],
      tab_seen_at:Math.min(prior.tab_seen_at,item.tab_seen_at)});
  }
  return [...groups.values()];
}
function qualifyingUptick(prior,row){
  return !prior || (row.market_at>prior.market_at && row.price>prior.price);
}
function tickerNewsState(ticker, news, failed, now) {
  if(failed || news?.scanner_checks_enabled===false)
    return {state:'unavailable',label:'Feed unavailable',detail:failed?'News index refresh failed':'Targeted FMP feeds unavailable'};
  const routes=['FMP scanner stock','FMP scanner releases'];
  const checks=routes.map(route=>{
    const check=news?.scanner_checks?.[route]?.[ticker];
    return check && now-check.at<90 ? check : null;
  });
  const details=routes.map((route,i)=>route+' · '+(checks[i]?.state||'awaiting check')).join(' / ');
  if(checks.some(c=>c?.state==='failed'||c?.state==='incomplete'))
    return {state:'unavailable',label:'Feed incomplete',detail:details};
  if(checks.every(c=>c?.state==='checked'))
    return {state:'checked',label:'No FMP match',detail:details};
  if(checks.some(c=>c?.state==='checking'))
    return {state:'checking',label:'Checking news',detail:details};
  return {state:'waiting',label:'Awaiting check',detail:details};
}
if(typeof module!=='undefined') module.exports={paperGeometry,frameTiming,groupHeadlines,qualifyingUptick,tickerNewsState};
if(typeof document!=='undefined') (()=>{
  'use strict';
  const $=id=>document.getElementById(id),n=v=>v!==null&&v!==undefined&&Number.isFinite(Number(v));
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const price=v=>n(v)?'$'+Number(v).toFixed(Number(v)<1?4:2):'—';
  const pct=v=>n(v)?(Number(v)>0?'+':'')+Number(v).toFixed(2)+'%':'—';
  const color=v=>!n(v)?'':v>0?'green':v<0?'red':'';
  const compactNumber=new Intl.NumberFormat('en-US',{notation:'compact',maximumFractionDigits:2});
  const easternTime=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',hour12:false,hour:'2-digit',minute:'2-digit',second:'2-digit'});
  const number=v=>n(v)?compactNumber.format(v):'—';
  const et=v=>n(v)?easternTime.format(new Date(v*1000)):'—';
  let frame=null,selection='',stream=null,lastFrame=0,feed='leaders',contextRows=[],contextError='',contextToken=0;
  let locked=null,user='unidentified',key='',tabVisible=true,connectionLost=false,storageFailed=false;
  const timingSamples=[];let timingDropped=0;
  const discoveries=[],discoveryKeys=new Set();let discoveryOmitted=0;
  const discoveryClock='browser-'+Date.now()+'-'+Math.random().toString(36).slice(2);
  function report(text){$('plan-message').textContent=text;}
  function store(){storageFailed=false;if(!key)return;try{localStorage.setItem(key,JSON.stringify(locked));}catch{storageFailed=true;}}
  function loadPlan(){locked=null;if(key)try{locked=JSON.parse(localStorage.getItem(key)||'null');}catch{} applyPlan();}
  const inputs=['plan-entry','plan-stop','plan-target','plan-budget','plan-note'];
  function applyPlan(){
    const mapping=['entry','stop','target','budget','note'];
    inputs.forEach((id,i)=>{$(id).disabled=!!locked;$(id).value=locked?locked[mapping[i]]??'':'';});
    $('plan-state').textContent=locked?'Locked · '+selection:'Draft';$('lock-plan').hidden=!!locked;
    $('new-plan').hidden=!locked;$('export-plan').disabled=!locked;
    if(locked)report('Locked '+new Date(locked.locked_at).toLocaleTimeString()+'. Reference only; no order was sent.');
    else report('Long-share planning aid. Costs and slippage can increase loss.');
    updateGeometry();
    if(storageFailed)report('Browser storage unavailable. Changes exist only in this tab; export the locked plan.');
  }
  function updateGeometry(){
    const g=paperGeometry(...inputs.slice(0,4).map(id=>$(id).value));
    $('risk-share').textContent=g.error?'—':price(g.risk);
    $('risk-ratio').textContent=g.error?'—':g.rewardRisk.toFixed(2)+' : 1';
    $('risk-size').textContent=g.error?'—':g.shares.toLocaleString();
    return g;
  }
  const discover=Discover.create({select,repaint:renderRows});
  const bellLogKey='wt.bell-evidence.v1';
  let bellLog={events:[],omitted:0}, saveBellTimer;
  try{const prior=JSON.parse(sessionStorage.getItem(bellLogKey));
    if(Array.isArray(prior?.events))bellLog=prior;}catch{}
  function saveBellLog(){
    clearTimeout(saveBellTimer);saveBellTimer=null;
    try{sessionStorage.setItem(bellLogKey,JSON.stringify(bellLog));}catch{bellLog.storage_unavailable=true;}
  }
  window.addEventListener('pagehide',saveBellLog);
  function exposed(element){
    if(!element||document.hidden)return false;
    const box=element.getBoundingClientRect();
    if(box.width<=0||box.height<=0)return false;
    return element.contains(document.elementFromPoint(box.x+box.width/2,box.y+box.height/2));
  }
  function bellRow(ticker,bodyId){
    const body=$(bodyId);
    for(const row of body.rows){
      const button=row.cells[0]?.querySelector('button');
      if(button?.textContent!==ticker)continue;
      const cell=row.querySelector('[data-news-state]'),link=cell?.closest('a');
      const index=Array.from(body.closest('table').tHead.rows[0].cells).findIndex(th=>th.textContent.trim().toLowerCase().startsWith('price'));
      return {surface:bodyId,symbol_visible:exposed(button),badge_visible:exposed(cell),
        state:exposed(cell)?cell.dataset.newsState:null,label:exposed(cell)?cell.textContent:null,
        title:exposed(link)?link.getAttribute('aria-label'):null,url:exposed(link)?link.href:null,
        price:exposed(row.cells[index])?row.cells[index].textContent.split('$')[1]?.match(/^[\d.,]+/)?.[0]:null};
    }
    return {surface:bodyId,symbol_visible:false,badge_visible:false,state:null};
  }
  function recordBell(kind,hits,scheduledAt){
    const observed=Date.now();
    const readings=hits.map(hit=>({ticker:hit.ticker,trigger_price:hit.price,market_at:hit.market_at,
      panels:['mover-body','dock-body'].map(id=>bellRow(hit.ticker,id))}));
    bellLog.events.push({kind,scheduled_at_ms:scheduledAt,observed_at_ms:observed,
      frame_sent_at:frame?.sent_at,hidden:document.hidden,view:feed,band:$('price-band').value,readings});
    if(bellLog.events.length>500){bellLog.events.shift();bellLog.omitted++;}
    if(!saveBellTimer)saveBellTimer=setTimeout(saveBellLog,500);
  }
  let bellAudio=null,bellEnabled=false,previousMovers=null,lastBell=-Infinity;
  try{const tone=localStorage.getItem('wt.run-tone');if(['bell','double','soft'].includes(tone))$('run-tone').value=tone;}catch{}
  const bellVolume=$('bell-volume');
  try{
    const saved=localStorage.getItem('wt.bell-volume');
    if(saved!==null && Number.isFinite(Number(saved)))bellVolume.value=saved;
  }catch{}
  function showBellVolume(){$('bell-percent').textContent=bellVolume.value+'%';}
  showBellVolume();
  bellVolume.oninput=showBellVolume;
  bellVolume.onchange=()=>{try{localStorage.setItem('wt.bell-volume',bellVolume.value);}catch{}};
  async function prepareAudio(){
    try{bellAudio??=new AudioContext();await bellAudio.resume();return bellAudio.state==='running';}
    catch{return false;}
  }
  function ring(firstBurst=false,offset=0){
    if(bellAudio?.state!=='running'||Number(bellVolume.value)===0)return;
    const tone=$('run-tone').value,start=bellAudio.currentTime+offset;
    const level=Number(bellVolume.value)/100,soft=tone==='soft';
    const notes=firstBurst?[[0,1047],[.09,1397]]:tone==='double'?[[0,698],[.19,880]]:[[0,soft?523:784]];
    for(const [delay,note] of notes){
      for(const [multiple,weight,tail] of [[1,.55,.42],[2,.21,.26],[soft ? 3 : 2.76,soft ? .04 : .15,.17]]){
        const osc=bellAudio.createOscillator(),gain=bellAudio.createGain(),at=start+delay;
        const peak=weight*level;
        osc.frequency.value=note*multiple;
        gain.gain.setValueAtTime(.0001,at);gain.gain.linearRampToValueAtTime(peak,at+.008);
        gain.gain.exponentialRampToValueAtTime(peak*.30,at+tail*.40);
        gain.gain.exponentialRampToValueAtTime(.0001,at+tail);
        osc.connect(gain);gain.connect(bellAudio.destination);osc.start(at);osc.stop(at+tail+.01);
        osc.onended=()=>{osc.disconnect();gain.disconnect();};
      }
    }
  }
  $('preview-bell').onclick=async()=>{if(await prepareAudio())ring();else $('preview-bell').textContent='Audio unavailable · retry';};
  $('run-tone').onchange=()=>{try{localStorage.setItem('wt.run-tone',$('run-tone').value);}catch{}if(bellEnabled)ring();};
  let releaseBell=null;
  let burstEnabled=false, releaseBurst=null, lastBurstSymbol=null;
  function keepScannerOpen(){
    for(const link of document.querySelectorAll('.rail-link:not(.active), .header-tools a[href="/dashboard"]')){
      if(bellEnabled||burstEnabled)link.target='_blank';else link.removeAttribute('target');
    }
  }
  function setBurst(enabled){
    burstEnabled=enabled;
    $('burst-bell').setAttribute('aria-pressed',String(enabled));
    $('burst-bell').textContent=enabled?'Mute first-burst bell':'Enable first-burst bell';
    keepScannerOpen();connect();
    if(enabled)ring(true);
  }
  $('burst-bell').onclick=async()=>{
    if(burstEnabled){releaseBurst?.();releaseBurst=null;setBurst(false);return;}
    if(!await prepareAudio()){$('burst-bell').textContent='First-burst audio unavailable · retry';return;}
    if(!navigator.locks){setBurst(true);return;}
    await navigator.locks.request('watchtower-first-burst-audio',{ifAvailable:true},async lock=>{
      if(!lock){$('burst-bell').textContent='First-burst bell active in another window';return;}
      await new Promise(resolve=>{releaseBurst=resolve;setBurst(true);});
    });
  };
  $('burst-latest').onclick=()=>{if(lastBurstSymbol)select(lastBurstSymbol);};
  function observeBursts(){
    if(!burstEnabled || frame.preview || frame.state!=='receiving' || !Array.isArray(frame.first_bursts) ||
       !Number.isFinite(frame.sent_at) || Math.abs(Date.now()/1000-frame.sent_at)>5)return;
    frame.first_bursts.forEach((hit,index)=>{
      lastBurstSymbol=hit.ticker;
      $('burst-latest').hidden=false;
      $('burst-latest').textContent='Burst · '+hit.ticker+' $'+hit.price+' · '+et(hit.market_at);
      const offset=Math.min(index*.13,1);
      if(bellAudio?.state==='running'&&Number(bellVolume.value)>0){
        const scheduledAt=Date.now()+offset*1000;
        ring(true,offset);
        if(offset)setTimeout(()=>recordBell('first-burst',[hit],scheduledAt),offset*1000);
        else recordBell('first-burst',[hit],scheduledAt);
      }
    });
  }
  function setBell(enabled){
    bellEnabled=enabled;previousMovers=null;
    $('run-bell').setAttribute('aria-pressed',String(bellEnabled));
    $('run-bell').textContent=bellEnabled?'Mute run bell':'Enable run bell';
    keepScannerOpen();
    if(feed!=='fresh' && $('dock-position').value==='off')connect();
    if(bellEnabled)ring();
  }
  $('run-bell').onclick=async()=>{
    if(bellEnabled){releaseBell?.();releaseBell=null;setBell(false);return;}
    if(!await prepareAudio()){$('run-bell').textContent='Audio unavailable · retry';return;}
    if(!navigator.locks){setBell(true);return;}
    await navigator.locks.request('watchtower-moving-now-audio',{ifAvailable:true},async lock=>{
      if(!lock){$('run-bell').textContent='Bell active in another window · retry';return;}
      await new Promise(resolve=>{releaseBell=resolve;setBell(true);});
    });
  };
  function visibleInstrument(row){
    return !$('hide-etfs').checked || (row.security_type!=='ETF' && row.reference_context?.security_type!=='ETF');
  }
  function observeBell(){
    const current=frame.scanner?.[$('price-band').value]?.fresh?.rows;
    if(!bellEnabled || !current || frame.preview || frame.state!=='receiving' ||
        !Number.isFinite(frame.sent_at) || Math.abs(Date.now()/1000-frame.sent_at)>3){previousMovers=null;return;}
    const advanced=[];
    const next=new Map();
    for(const row of current){
      if(!visibleInstrument(row))continue;
      next.set(row.ticker,row);
      if(previousMovers && qualifyingUptick(previousMovers.get(row.ticker),row))advanced.push(row);
    }
    previousMovers=next;
    if(advanced.length && performance.now()-lastBell>=1000){
      const scheduledAt=Date.now();ring();lastBell=performance.now();
      if(bellAudio?.state==='running'&&Number(bellVolume.value)>0)recordBell('run',advanced,scheduledAt);
    }
  }
  const charts=discover.popped ? null : window.createLinkedCharts(()=>user);
  if(['all','up','down'].includes(discover.initialDirection))$('move-filter').value=discover.initialDirection;
  if([...$('price-band').options].some(o=>o.value===discover.initialBand))$('price-band').value=discover.initialBand;
  const tabs=[...document.querySelectorAll('[data-feed]')];
  if(tabs.some(b=>b.dataset.feed===discover.initialView)){
    feed=discover.initialView;tabs.forEach(b=>b.classList.toggle('on',b.dataset.feed===feed));
  }
  let countryRequest;
  const countryNames = new Intl.DisplayNames(['en'], {type:'region', fallback:'none'});
  async function showCountry(symbol){
    countryRequest?.abort();
    countryRequest = new AbortController();
    const badge = $('focus-country');
    badge.hidden = false;
    badge.textContent = 'HQ loading…';
    badge.removeAttribute('href');
    badge.title = 'Looking up issuer headquarters';
    try {
      const response = await fetch('/api/trading/profile-country?basis=hq&symbol='+encodeURIComponent(symbol), {signal:countryRequest.signal});
      if (!response.ok) throw Error('Profile unavailable');
      const data = await response.json();
      if (selection !== symbol || data.ticker !== symbol) return;
      const place = code => code && countryNames.of(code) ? countryNames.of(code)+' ('+code+')' : '';
      const hq = place(data.country), profile = place(data.profile_country);
      if(hq && (data.basis==='filing' || data.basis==='registry')){
        badge.textContent = data.main_operations_country ? 'Issuer HQ · '+hq+' · Main operations · '+place(data.main_operations_country) : 'HQ · '+hq;
        badge.href = data.source_url;
        const source = data.basis==='filing' ? 'Issuer filing reviewed '+data.reviewed_at : 'GLEIF headquarters record updated '+data.source_updated_at;
        badge.title = [source, data.incorporation_country && 'Incorporated in '+place(data.incorporation_country),
          profile && profile!==hq && 'Provider profile lists '+profile].filter(Boolean).join(' · ');
      }else if(data.basis==='fund'){
        badge.textContent = 'Fund'+(profile?' · Profile '+profile:'');
        badge.title = 'Fund profile country when available';
      }else{
        badge.textContent = profile?'Profile · '+profile+' · HQ unverified':'HQ unavailable';
        badge.title = data.basis==='registry_unavailable'?'Headquarters registry unavailable':'Issuer headquarters could not be confirmed';
      }
    } catch (error) {
      if (error.name !== 'AbortError' && selection === symbol){
        badge.textContent = 'HQ unavailable';
        badge.title = 'Company profile lookup failed';
      }
    }
  }
  function select(symbol){
    if(!/^[A-Z0-9.\-]{1,16}$/.test(symbol))return;
    if(discover.popped){selection=symbol;discover.send(symbol);renderRows();return;}
    if(symbol===selection)return;
    selection=symbol;key='wt.paper-plan.v1:'+user+':'+symbol;loadPlan();
    showCountry(symbol);
    $('focus-symbol').textContent=symbol;$('chart-link').href='https://www.tradingview.com/chart/?symbol='+encodeURIComponent(symbol);
    $('focus-price').textContent='—';$('focus-volume').textContent='—';$('focus-five').textContent='—';$('focus-stamp').textContent='—';$('volume-stamp').textContent='Timestamp unavailable';$('focus-change').textContent='Day change unavailable';$('focus-source').textContent='Waiting for selected data';
    $('high-volume-context').textContent='Known high and five-minute volume unavailable';
    charts.select(symbol,undefined,Boolean(frame?.preview));renderContext();showMarketNews();connect();renderRows();
  }
  let arrivalFrameAgeMs=null, previousVisibleFrame=null, largestFrameGap=0;
  let marketNews=null, newsLimit=10, newsPending=false, newsTimer, newsRetryAfter=0, newsRefreshFailed=false;
  let tabNewsTimes=new Map();
  const newsByTicker=new Map();
  function showMarketNews(){
    if(!marketNews)return;
    const stories=marketNews.articles.filter(r=>!$('news-selected').checked||r.ticker===selection);
    const status=Object.entries(marketNews.sources).map(([name,h])=>{
      if(!h.checked_at)return name+' waiting';
      const age=Math.max(0,Date.now()/1000-h.checked_at);
      return name+' '+et(h.checked_at)+' ET'+(h.error?' unavailable: '+h.error:h.on_demand?' · on demand':age>90?' stale':'')+
        (h.capped?' · page limit reached':'')+(h.invalid?' · '+h.invalid+' invalid items':'');
    });
    $('market-news-health').textContent=status.join(' · ')+' · '+Math.min(stories.length,newsLimit)+' of '+stories.length+' headlines (24h)';
    $('market-news-items').innerHTML=stories.slice(0,newsLimit).map(r=>
      '<p><strong>'+esc(r.ticker||'Market')+'</strong> '+(r.url?'<a target="_blank" rel="noopener" href="'+esc(r.url)+'">'+esc(r.headline)+'</a>':esc(r.headline))+
      '<small style="display:block">Published '+et(r.published_at)+' · Watchtower '+et(r.first_seen_at)+' · This tab '+et(r.tab_seen_at)+' ET · '+esc(r.sources.join(' / '))+(r.provider_ticker?' · Provider tagged '+esc(r.provider_ticker):'')+(r.initial_load?' · startup catch-up':'')+'</small></p>').join('');
    $('news-more').hidden=stories.length<=newsLimit;
  }
  async function refreshMarketNews(){
    if(newsPending||Date.now()<newsRetryAfter)return;
    clearTimeout(newsTimer);
    newsPending=true;
    try{
      const version=marketNews?.article_version;
      const res=await fetch('/api/trading/news'+(version?'?known_articles='+encodeURIComponent(version):''));
      if(!res.ok)throw Error('Market news unavailable ('+res.status+')');
      const data=await res.json(), arrived=Date.now()/1000, nextTimes=new Map();
      if(data.unchanged && version && version===data.article_version){
        marketNews.sources=data.sources;
        marketNews.scanner_checks=data.scanner_checks;
        marketNews.scanner_checks_enabled=data.scanner_checks_enabled;
        marketNews.revision=data.revision;
        newsRefreshFailed=false;
        showMarketNews();if(frame)renderRows();
        return;
      }
      for(const item of data.articles){
        const key=JSON.stringify([item.ticker,item.provider,item.url,item.headline,item.published_at]);
        item.tab_seen_at=tabNewsTimes.get(key)??arrived;
        nextTimes.set(key,item.tab_seen_at);
      }
      data.articles=groupHeadlines(data.articles).sort((a,b)=>b.published_at-a.published_at);
      newsRefreshFailed=false;
      marketNews=data;tabNewsTimes=nextTimes;
      newsByTicker.clear();
      for(const item of marketNews.articles){
        if(!item.ticker)continue;
        if(!newsByTicker.has(item.ticker))newsByTicker.set(item.ticker,[]);
        newsByTicker.get(item.ticker).push(item);
      }
      showMarketNews();renderContext();if(frame)renderRows();
    }catch(e){newsRefreshFailed=true;newsRetryAfter=Date.now()+5000;$('market-news-health').textContent='Cannot refresh market news. '+e.message;}
    finally{newsPending=false;newsTimer=setTimeout(refreshMarketNews,10000);}
  }
  $('news-selected').onchange=()=>{newsLimit=10;showMarketNews();};
  $('news-more').onclick=()=>{newsLimit+=25;showMarketNews();};
  function connect(){
    previousMovers=null;
    previousVisibleFrame=null;
    const started=performance.now();
    if(stream)stream.close();
    const params=new URLSearchParams({band:$('price-band').value,view:feed});
    if(feed!=='fresh' && (bellEnabled || $('dock-position').value!=='off'))params.set('movers','1');
    if($('hide-etfs').checked)params.set('hide_etfs','1');
    if(burstEnabled)params.set('bursts','1');
    if(selection && !discover.popped)params.set('symbol',selection);
    stream=new EventSource('/api/trading/stream?'+params);
    const currentStream=stream;
    stream.onopen=()=>{previousMovers=null;streamOpenedAt=performance.now();charts?.reconnect();};
    streamOpenedAt=started;
    stream.addEventListener('auth',()=>{stream.close();connectionLost=true;$('feed-state').textContent='Sign in required';$('feed-note').textContent='Open Account & research to sign in, then reload.';});
    stream.onmessage=event=>{
      if(stream!==currentStream)return;
      const receivedMono=performance.now(),receivedWall=Date.now();
      try{frame=JSON.parse(event.data);}catch{$('feed-state').textContent='Invalid response';return;}
      if(!frame.preview&&n(frame.market_news_revision)&&frame.market_news_revision!==marketNews?.revision)refreshMarketNews();
      const measuredFrame=frame;
      if(!frame.preview && !document.hidden){
        if(previousVisibleFrame!==null)largestFrameGap=Math.max(largestFrameGap,receivedMono-previousVisibleFrame);
        previousVisibleFrame=receivedMono;
        $('max-frame-gap').textContent=largestFrameGap?'Longest visible frame gap '+(largestFrameGap/1000).toFixed(2)+'s':'Measuring frame gaps';
      }
      arrivalFrameAgeMs=Number.isFinite(frame.sent_at)?receivedWall-frame.sent_at*1000:null;
      lastFrame=performance.now();connectionLost=false;
      if(frame.preview||frame.notice){$('preview-banner').hidden=false;$('preview-banner').textContent=frame.preview||frame.notice;}
      renderHealth();renderRows();renderFocus();
      observeBell();
      observeBursts();
      try{charts?.observe(frame);}catch(err){
        $('chart-status').textContent='Chart update unavailable';
        console.error('Linked chart update failed',err);
      }
      if(!selection && !discover.popped){const first=frame.scanner?.[$('price-band').value]?.[feed]?.rows?.find(visibleInstrument);if(first)select(first.ticker);}
      if(!document.hidden)requestAnimationFrame(()=>{
        if(document.hidden)return;
        const sample=frameTiming(measuredFrame,receivedWall,receivedMono,performance.now());
        if(!sample){$('browser-timing').textContent='Replay: live timing not measured';return;}
        timingSamples.push(sample);
        if(timingSamples.length>1000){timingSamples.shift();timingDropped++;}
        $('browser-timing').textContent=`Frame age ${sample.frame_age_ms===null?'unknown':Math.round(sample.frame_age_ms)+'ms'} (clock-dependent) · render callback ${sample.callback_ms.toFixed(1)}ms`;
      });
    };
    stream.onerror=()=>{connectionLost=true;$('feed-state').textContent='Disconnected';$('feed-state').className='amber';$('feed-note').textContent='Reconnecting. Displayed prices retain their original timestamps.';};
  }
  let streamOpenedAt=0;
  function recoverStalledStream(){
    // Even a quiet market gets server frames. An open but stalled SSE socket
    // doesn't trigger the browser's native retry until the transport closes.
    if(tabVisible && !frame?.preview && stream?.readyState===EventSource.OPEN &&
       performance.now()-Math.max(lastFrame,streamOpenedAt)>6500)connect();
  }
  function effectiveNow(){return frame?.preview&&frame.preview_now?frame.preview_now:Date.now()/1000;}
  function renderHealth(){
    if(!frame||connectionLost)return;
    const seconds=frame.received_at?Math.max(0,effectiveNow()-frame.received_at):null;
    const fresh=frame.state==='receiving'&&seconds!==null&&seconds<3;
    $('feed-state').textContent=frame.preview?'Recorded replay':fresh?'Receiving data':frame.state==='receiving'?'No recent market events':frame.state[0].toUpperCase()+frame.state.slice(1);
    const lateFrame=frame.state==='receiving'&&arrivalFrameAgeMs>2000;
    const timingConcern=fresh&&(lateFrame||(n(frame.lag_p95_ms)&&frame.lag_p95_ms>2000));
    if(timingConcern&&!frame.preview)$('feed-state').textContent='Timing needs review';
    $('feed-state').className=fresh&&!frame.preview&&!timingConcern?'green':'amber';
    $('feed-note').textContent=frame.preview?'Historical source; no live execution':lateFrame?
      'Latest frame arrived '+(arrivalFrameAgeMs/1000).toFixed(1)+'s after its server timestamp (includes clock offset).':
      timingConcern?'Apparent event age exceeds 2s; includes clock offset.':frame.reason;
    $('feed-lag').textContent=n(frame.lag_p95_ms)?Math.round(frame.lag_p95_ms)+' ms':'—';
    $('lag-count').textContent=frame.lag_sample_count?number(frame.lag_sample_count)+' measured trade arrivals':'No measured events';
    $('tracked').textContent=number(frame.tracked_count||0)+' observed';
    $('status-detail').textContent=frame.reason+' · '+(frame.invalid_events||0)+' rejected events · '+(frame.filtered_conditions||0)+' condition-filtered trades · '+(frame.dropped_symbols||0)+' symbols over capacity';
    const refs=frame.scanner_reference_status;
    if(refs)$('status-detail').textContent+=` · References: ${refs.status}; ${refs.loaded_count||0} loaded, ${refs.pending_count||0} queued, ${refs.failed_count||0} with errors, ${refs.deferred_count||0} deferred by cap`;
    const catalog=frame.float_catalog_status;
    if(catalog)$('status-detail').textContent+=` · Float catalog: ${catalog.status}, ${catalog.record_count||0} dated records, ${catalog.invalid_count||0} invalid`;
    const rec=frame.recording;
    if(rec)$('status-detail').textContent+=` · Server recording: ${rec.state}; ${rec.saved||0} saved, ${rec.pending||0} pending, ${rec.dropped||0} lost${rec.error?' · '+rec.error:''}`;
    if(rec?.lists)$('status-detail').textContent+=` · List recording: ${rec.lists.state}${rec.lists.error?' · '+rec.lists.error:''}`;
    if(rec?.continuation)$('status-detail').textContent+=` · Continuations: ${rec.continuation.state}, ${rec.continuation.runner_count??0} recent runners${rec.continuation.reason?' · '+rec.continuation.reason:''}`;
  }
  function sortablePanel(bodyId,keys,refresh){
    const header=$(bodyId).closest('table').tHead.rows[0];
    let sort=null;
    [...header.cells].forEach((th,i)=>{
      const button=document.createElement('button');
      th.scope='col';th.dataset.key=keys[i];th.dataset.label=th.textContent;
      button.type='button';button.title='Sort by '+th.textContent+'. Click again to reverse, then restore the original order.';
      th.replaceChildren(button);
    });
    const sync=Discover.bindSort(header,()=>sort,next=>{sort=next;refresh();});
    sync();
    return ()=>sort;
  }
  const recentSort=sortablePanel('recent-body',['symbol','market_at','news'],renderRows);
  const dockSort=sortablePanel('dock-body',['symbol','news','price','move_1m','market_at'],renderDock);
  const daySort=sortablePanel('day-body',['symbol','volume','price','age','first_at','observed_at','signal_price'],refreshDayLog);
  let recentSequence=0;
  function renderRecent(group,query,direction){
    const section=$('recent-movers'),body=$('recent-body');
    section.hidden=feed!=='fresh';
    section.parentElement.classList.toggle('with-recent',!section.hidden);
    if(section.hidden)return;
    const hits=group?.recent_movers,now=effectiveNow();
    const pending=new Map((hits||[]).filter(hit=>visibleInstrument(hit) && direction!=='down' && hit.ticker.includes(query) &&
      now-hit.market_at<300).map(hit=>[hit.ticker,hit]));
    const count=pending.size;
    // Keep surviving buttons and their order. New arrivals go below them.
    for(const tr of Array.from(body.rows)){
      const hit=pending.get(tr.dataset.ticker);
      if(hit){updateRecentRow(tr,hit,now);pending.delete(hit.ticker);}
      else tr.remove();
    }
    for(const hit of pending.values())updateRecentRow(body.insertRow(),hit,now);
    const original=[...body.rows].sort((a,b)=>a.firstSeenOrder-b.firstSeenOrder);
    const ordered=Discover.sortRows(original,recentSort(),(tr,key)=>tr.sortValues[key]);
    ordered.forEach((tr,i)=>{if(body.rows[i]!==tr)body.insertBefore(tr,body.rows[i]);});
    $('recent-empty').hidden=count>0;
    if(!count)$('recent-empty').textContent=Array.isArray(hits)?
      'No matching movers in the last five minutes.':'Recent mover history unavailable.';
  }
  function updateRecentRow(tr,hit,now){
    if(!tr.dataset.ticker){
      tr.firstSeenOrder=++recentSequence;
      tr.dataset.ticker=hit.ticker;
      const button=document.createElement('button');
      button.type='button';button.dataset.symbol=hit.ticker;button.textContent=hit.ticker;
      tr.insertCell().append(button);tr.insertCell();tr.insertCell();
      const badge=document.createElement('span');badge.className='etf-tag';badge.textContent='ETF';badge.title='Exchange-traded fund';tr.cells[0].append(badge);
    }
    tr.cells[0].lastElementChild.hidden=hit.security_type!=='ETF';
    tr.classList.toggle('selected',hit.ticker===selection);
    const signal=tr.cells[1],news=tr.cells[2];
    const signalHtml=price(hit.price)+' · '+pct(hit.move_1m)+'<small>'+et(hit.market_at)+' ET</small>';
    if(signal.rendered!==signalHtml){signal.innerHTML=signalHtml;signal.rendered=signalHtml;}
    const story=latestStory(hit.ticker,now);
    tr.sortValues={symbol:hit.ticker,market_at:hit.market_at,news:story?.published_at};
    const label=story?.headline || (frame.preview?'Recorded news unavailable':!marketNews || newsRefreshFailed?'News unavailable':'No matched headline');
    const href=story?.url && /^https?:\/\//i.test(story.url)?story.url:'';
    const age=Discover.newsAge(story,now);
    const stamp=age?age.label+' ago · '+et(story.published_at)+' ET · '+story.sources.join(' / '):'';
    if(news.headline===label && news.hrefValue===href && news.stamp===stamp)return;
    const headline=document.createElement(href?'a':'span');
    headline.className='recent-headline';headline.textContent=label;headline.title=label;
    if(href){headline.href=href;headline.target='_blank';headline.rel='noopener noreferrer';}
    const source=document.createElement('small');source.textContent=stamp;source.title=stamp;
    if(age)source.className='news-stamp '+age.band;
    news.replaceChildren(headline,source);
    Object.assign(news,{headline:label,hrefValue:href,stamp});
  }
  const primaryList=$('movers').closest('.table-scroll'),dock=$('mover-dock'),dockPosition=$('dock-position');
  const dragType='application/x-watchtower-moving-now';
  dock.querySelector('[draggable]').ondragstart=e=>e.dataTransfer.setData(dragType,'move');
  primaryList.ondragover=e=>{if(e.dataTransfer.types.includes(dragType))e.preventDefault();};
  primaryList.ondrop=e=>{
    if(!e.dataTransfer.types.includes(dragType))return;
    e.preventDefault();
    const rect=primaryList.getBoundingClientRect();
    dockPosition.value=e.clientY<rect.top+rect.height/2?'above':'below';
    dockPosition.onchange();
  };
  function latestStory(ticker,now){
    return frame?.preview?null:newsByTicker.get(ticker)?.find(s=>s.published_at<=now && now-s.published_at<=86400);
  }
  function newsCell(ticker,story,now){
    const [value,stamp,headline,band]=Discover.metric('news',{},null,story,now);
    if(!band){
      if(frame?.preview)return {html:'—',className:'missing',title:'Recorded news unavailable'};
      const status=tickerNewsState(ticker,marketNews,newsRefreshFailed,now);
      return {html:'<span class="news-state '+status.state+'" data-news-state="'+status.state+'">'+status.label+'</span>',
        className:'',title:status.detail};
    }
    const badge='<span data-news-state="matched" class="news-age '+band+'">'+esc(value)+'</span>';
    const link=/^https?:\/\//i.test(story.url)?'<a href="'+esc(story.url)+'" target="_blank" rel="noopener noreferrer" aria-label="'+esc(headline)+'">'+badge+'</a>':badge;
    const basis=story.ticker_basis?[story.ticker_basis,story.provider_ticker?'provider tagged '+story.provider_ticker:''].filter(Boolean).join(' · '):'';
    return {html:link+'<small>'+esc(stamp)+'</small>',className:'',title:['Latest headline',headline,basis].filter(Boolean).join(' · ')};
  }
  function renderDock(){
    dock.hidden=dockPosition.value==='off'||feed==='fresh';
    primaryList.classList.toggle('stacked-list',!dock.hidden);
    if(dock.hidden)return;
    if(dockPosition.value==='above'){
      if(primaryList.previousElementSibling!==dock)primaryList.before(dock);
    }else if(primaryList.nextElementSibling!==dock)primaryList.after(dock);
    const view=frame?.scanner?.[$('price-band').value]?.fresh;
    const now=effectiveNow();
    const rows=Discover.sortRows((view?.rows||[]).filter(visibleInstrument),dockSort(),(r,key)=>
      key==='symbol'?r.ticker:key==='news'?latestStory(r.ticker,now)?.published_at:r[key]);
    const stale=connectionLost||(!frame?.preview && (frame?.state!=='receiving'||Date.now()/1000-frame?.sent_at>3));
    $('dock-status').textContent=!view?'Waiting for feed':stale?'Feed interrupted':frame.preview?'Replay':
      rows.length?rows.length+' moving'+(view.omitted?' · '+view.omitted+' omitted':''):'No qualifying movers';
    const body=$('dock-body');
    const existing=new Map([...body.rows].map(tr=>[tr.dataset.symbol,tr]));
    rows.forEach((r,i)=>{
      let tr=existing.get(r.ticker);
      if(!tr){
        tr=document.createElement('tr');tr.dataset.symbol=r.ticker;
        const btn=document.createElement('button');btn.className='quiet';btn.textContent=r.ticker;
        tr.insertCell().append(btn);tr.insertCell();tr.insertCell();tr.insertCell();tr.insertCell();
      }
      existing.delete(r.ticker);
      const news=tr.cells[1],badge=newsCell(r.ticker,latestStory(r.ticker,now),now);
      if(news.rendered!==badge.html){news.innerHTML=badge.html;news.rendered=badge.html;}
      if(news.title!==badge.title)news.title=badge.title;
      if(news.className!==badge.className)news.className=badge.className;
      [price(r.price),pct(r.move_1m),et(r.market_at)].forEach((value,j)=>{
        if(tr.cells[j+2].textContent!==value)tr.cells[j+2].textContent=value;
      });
      if(body.rows[i]!==tr)body.insertBefore(tr,body.rows[i]||null);
    });
    for(const tr of existing.values())tr.remove();
  }
  function renderRows(){
    renderDock();
    if(!frame)return;
    const query=$('symbol-search').value.trim().toUpperCase(),direction=$('move-filter').value;
    const band=$('price-band').value, group=frame.scanner?.[band], view=group?.[feed];
    renderRecent(group,query,direction);
    const bounds=$('price-band').selectedOptions[0].dataset;
    const low=Number(bounds.min??0),high=Number(bounds.max??Infinity);
    let rows=feed==='alerts'?[...(frame.alerts||[])]:[...(view?.rows||[])];
    const dayRank=feed==='leaders'||feed==='companies';
    const field=dayRank?'chg_pct':feed==='alerts'?'move_pct':'move_1m';
    const hideEtfs=$('hide-etfs').checked;
    rows=rows.filter(r=>visibleInstrument(r)&&r.price>=low&&r.price<=high&&(!query||r.ticker.includes(query))&&
      (direction==='all'||(direction==='up'?r[field]>0:r[field]<0)));
    const now=effectiveNow();
    const hasLivePrice=r=>dayRank&&n(r.tape_at)&&n(r.tape_price);
    const storyFor=r=>latestStory(r.ticker,now);
    const contextFor=r=>feed==='alerts'?{...r,...r.reference_context}:r;
    const shortFor=r=>frame.preview||feed==='alerts'?null:discover.shortFor(r.ticker);
    rows=Discover.sortRows(rows,discover.sort,(r,key)=>{
      if(key==='symbol')return r.ticker;
      if(key==='price')return hasLivePrice(r)?r.tape_price:r.price;
      if(key==='move')return feed==='volume'?r.volume_5m?.volume:r[field];
      if(key==='age'){const at=hasLivePrice(r)?r.tape_at:r.market_at;return n(at)?now-at:null;}
      return Discover.metricValue(key,contextFor(r),shortFor(r),key==='news'?storyFor(r):null,now);
    });
    // Capture first display in the selected view only, with its filters.
    // Do not mislabel server events or off-screen lists as visible discoveries.
    const observedRows=rows.map(r=>({...r})),observedFrame=frame,observedFeed=feed;
    if(!document.hidden&&!frame.preview)requestAnimationFrame(()=>{
      if(document.hidden||feed!==observedFeed||$('price-band').value!==band||$('hide-etfs').checked!==hideEtfs||connectionLost)return;
      if(observedFrame.state!=='receiving')return;
      const when=new Date().toISOString();
      for(const r of observedRows){
        if(observedFeed==='continuation'&&!r.continuation?.price_is_live)continue;
        const family=observedFeed==='alerts'?
          (r.direction==='up'&&r.label==='5% / 5m'?'Squeeze Alert - Up 5% in 5min':
           r.direction==='up'&&r.label==='10% / 10m'?'Squeeze Alert - Up 10% in 10min':'Watchtower '+r.label+' '+r.direction):
          observedFeed==='leaders'?'Top Gainers':observedFeed==='companies'?'Common shares and ADR leaders':observedFeed==='volume'?'Top Volume 5 Minutes':'Watchtower experimental '+observedFeed;
        const key=[observedFrame.session_date,family,r.ticker,band,query,direction,hideEtfs].join('|');
        if(discoveryKeys.has(key))continue;
        // Bound both arrays and key storage; disclose observations refused at cap.
        if(discoveries.length>=10000){discoveryOmitted++;continue;}
        discoveryKeys.add(key);
        discoveries.push({session:observedFrame.session_date,ticker:r.ticker,family,
          observed_at:when,clock_id:discoveryClock,live:true,evidence:'browser_render_callback',
          source_ref:'Watchtower frame '+observedFrame.version,price:r.price,market_at:r.market_at,
          reference_context:r.reference_context||{float_reference:r.float_reference,rvol_5m:r.rvol_5m,reference_errors:r.reference_errors,inputs_observed_at:r.inputs_observed_at},
          filters:{band,query,direction,hideEtfs},rule_equivalence:'unverified',view:observedFeed});
      }
    });
    $('move-empty').hidden=rows.length>0;
    $('move-empty').querySelector('h3').textContent=query?'No match in this view':'No qualifying names';
    $('move-empty').querySelector('p').textContent='Select another view or price range. Enter a ticker to inspect it directly. Unknown history is not a zero reading.';
    discover.loadShort(rows,frame.preview || feed==='alerts');
    const body=$('mover-body');
    rows.forEach((r,index)=>{
      const hasTape=hasLivePrice(r);
      const priceStamp=hasTape?r.tape_at:r.market_at;
      const age=n(priceStamp)?effectiveNow()-priceStamp:null,stale=age===null||age>15;
      const held=feed==='focus'?`<small>${stale?'Stale price · ':''}${r.attention_state==='holding'?'Pullback / cooling':'Qualified'} · ${Math.max(0,r.hold_remaining_seconds-(effectiveNow()-frame.sent_at)).toFixed(0)}s hold</small>`:'';
      const continuation=feed==='continuation'?`<small>${esc(r.continuation?.state)} · ran ${esc(r.continuation?.runner_session)}</small><small>Catalyst / splits: check source</small>`:'';
      const oldPrice=['Minute snapshot','Second aggregate close'].includes(r.price_kind)?'<small>'+esc(r.price_kind)+'</small>':feed==='continuation'&&!r.continuation?.price_is_live?'<small>Historical / stale price</small>':'';
      const basis=dayRank&&oldPrice?`Rank ${price(r.price)} · ${et(r.market_at)} ET`:null;
      const detail=hasTape?'':oldPrice;
      const tr=body.rows[index]||body.insertRow();
      tr.className=r.ticker===selection?'selected':'';
      const cells=[
        `<button data-symbol="${esc(r.ticker)}">${esc(r.ticker)}</button>${contextFor(r).security_type==='ETF'?'<span class="etf-tag" title="Exchange-traded fund">ETF</span>':''}<small>${feed==='alerts'?esc(r.label):basis||(dayRank?'':n(r.chg_pct)?pct(r.chg_pct)+' day':'Day change unavailable')}</small>${held}${continuation}`,
        price(hasTape?r.tape_price:r.price)+detail,
        feed==='volume'?number(r.volume_5m?.volume):pct(r[field])
      ];
      const classes=['','',color(r[field])],titles=['','',''];
      if(feed==='fresh'){
        const badge=newsCell(r.ticker,storyFor(r),now);
        cells.splice(1,0,badge.html);classes.splice(1,0,badge.className);titles.splice(1,0,badge.title);
      }
      for(const col of discover.columns){
        if(col==='news'){
          if(feed==='fresh')continue;
          const badge=newsCell(r.ticker,storyFor(r),now);
          cells.push(badge.html);classes.push(badge.className);titles.push(badge.title);
        }else if(col==='age'){
          cells.push(age===null?'—':age.toFixed(1)+'s'+(stale?'<small>Stale</small>':''));
          classes.push(stale?'amber':'');titles.push(n(priceStamp)?et(priceStamp)+' ET':'Price timestamp unavailable');
        }else{
          const [value,stamp,title]=Discover.metric(col,contextFor(r),shortFor(r),null,now);
          cells.push(esc(value)+(stamp?'<small>'+esc(stamp)+'</small>':''));
          classes.push(value==='—'?'missing':'');
          titles.push(title||'');
        }
      }
      cells.forEach((html,i)=>{
        const td=tr.cells[i]||tr.insertCell();
        if(td.rendered!==html){td.innerHTML=html;td.rendered=html;}
        if(td.className!==classes[i])td.className=classes[i];
        if(td.title!==titles[i])td.title=titles[i];
      });
      while(tr.cells.length>cells.length)tr.deleteCell(-1);
    });
    while(body.rows.length>rows.length)body.deleteRow(-1);
    discover.setMoveTitle(dayRank?'DAY %':feed==='volume'?'5M VOL':feed==='alerts'?'MOVE':'1 MIN');
    const rule=feed==='volume'?'Completed observed five-minute aggregate window; not RVOL.':dayRank?'Day rank and price band use the latest aggregate close, or the observed trade until a bar is available. Price and age show the newer observation.':feed==='fresh'?'At least +3% in an observed minute; prices ≤15s old.':feed==='focus'?'Retain for 5 minutes after last +10% day or +3%/minute qualification; newest arrivals first.':'5 / 10 minute threshold history; these are past alerts.';
    $('coverage-note').textContent=`${rows.length} shown · ${view?.omitted??frame.alerts_omitted??0} omitted by cap. ${rule} ${group?.warming??0} warming one-minute histories; ${group?.missing_day_reference??0} missing prior closes. Thresholds are research defaults, not entry signals.`;
    if(feed==='companies'){
      const catalog=view?.catalog;
      $('coverage-note').textContent+=' Active US-listed common shares and common ADRs (Massive CS / ADRC). Catalog '+(catalog?.as_of?new Date(catalog.as_of*1000).toLocaleString():'pending')+'.';
      if(catalog?.status!=='available')$('coverage-note').textContent+=' Classification '+(catalog?.status||'loading')+'. '+(catalog?.error||'');
    }
    if(feed==='continuation')$('coverage-note').textContent=`${rows.length} shown · ${view?.omitted??0} omitted. Last 5 cached market sessions: prior +10% runner and ≥$1m approximate turnover. Momentum: +3%/1m. Volume: ≥10k/1m, ≥25k/5m and ≥2× local 5m average pace; not historical RVOL. History ${view?.history_status?.state||'loading'}; ${view?.history_status?.sessions?.join(', ')||view?.history_status?.reason||'waiting'}. News and splits unverified; research observations, not entries.`;
  }
  function renderFocus(){
    if(discover.popped)return;
    renderContext();
    const r=frame?.selected?.ticker===selection?frame.selected:null;
    if(!r){$('high-volume-context').textContent='Known high and five-minute volume unavailable';$('focus-source').textContent=selection?'No event received':'No selection';return;}
    $('high-volume-context').textContent='Known high '+price(r.known_high)+' · full HOD coverage unverified · 5m volume '+number(r.volume_5m?.volume)+' · '+(r.volume_5m?.as_of?et(r.volume_5m.as_of)+' ET':r.volume_5m?.status||'unavailable');
    $('focus-price').textContent=price(r.price);$('focus-change').textContent=n(r.chg_pct)?pct(r.chg_pct)+' vs prior close':'Day change unavailable';$('focus-change').className=color(r.chg_pct);
    $('focus-volume').textContent=number(r.volume);$('volume-stamp').textContent=r.volume_market_at?et(r.volume_market_at)+' ET · '+Math.max(0,effectiveNow()-r.volume_market_at).toFixed(1)+'s old':'Timestamp unavailable';$('focus-five').textContent=pct(r.move_5m);$('focus-five').className=color(r.move_5m);
    $('focus-stamp').textContent=et(r.market_at);$('focus-source').textContent=Math.max(0,effectiveNow()-r.market_at).toFixed(1)+'s since '+(r.price_kind==='Minute snapshot'?'minute start':r.price_kind==='Second aggregate close'?'aggregate close':'event');
  }
  async function loadContext(){
    const token=++contextToken;
    try{const r=await fetch('/api/momentum?scanner=all');if(!r.ok)throw Error('Context unavailable');const d=await r.json();if(token!==contextToken)return;if(d.error)throw Error(d.error);contextRows=d.rows||[];contextError='';}
    catch{contextError='Saved context unavailable';contextRows=[];}
    renderContext();
  }
  function renderContext(){
    const r=contextRows.find(r=>r.ticker===selection);
    const news=frame?.news?.ticker===selection?frame.news:null;
    const dateTime=v=>new Date(v*1000).toLocaleString('en-US',{timeZone:'America/New_York'});
    const stories=[...(newsByTicker.get(selection)||[]).slice(0,5),...(news?.articles||[])];
    // This panel merges both collection paths. Preserve the earliest actual receipt.
    const distinct=[...new Map(stories.sort((a,b)=>b.first_seen_at-a.first_seen_at)
      .map(r=>[(r.url||r.headline)+'|'+r.published_at,r])).values()]
      .sort((a,b)=>b.published_at-a.published_at);
    $('headline').textContent=distinct.length?'Latest provider headlines':news?.status==='available'?'No headlines returned by these feeds':'Provider news loading or unavailable';
    $('provider-news').innerHTML=distinct.map(a=>`<p>${a.url?`<a href="${esc(a.url)}" target="_blank" rel="noopener noreferrer">${esc(a.headline)}</a>`:esc(a.headline)}<small style="display:block;color:var(--muted)">${esc(a.provider)} · ${esc(a.publisher)} · ${esc(a.kind)}<br>Published ${esc(dateTime(a.published_at))} ET · First received ${esc(dateTime(a.first_seen_at))} ET<br>${esc(a.publication_timezone_note)}</small></p>`).join('');

    const live=frame?.selected?.ticker===selection?frame.selected:frame?.selected_reference?.ticker===selection?frame.selected_reference:null,f=live?.float_reference,rv=live?.rvol_5m;
    $('focus-etf').hidden=live?.security_type!=='ETF';
    $('stock-float').textContent=f?.label||(f?.value?number(f.value)+(f.status==='available'?'':' · check'):'Unavailable');
    $('float-source').textContent=f?.status==='not_applicable'?f.reason:f?.source?`${f.source} · effective ${f.effective_date_raw||'unknown'} · ${f.reason||'dated provider value'}${f.age_warning?' · '+f.age_warning:''}`:f?.reason||'No dated free-float reference';
    const floatValue=f?.metric==='free_float' && ['available','review'].includes(f.status) && f.value>0;
    $('chart-float').textContent='Free float '+(floatValue?number(f.value)+(f.status==='review'?' · review':'')+' · '+(f.effective_date_raw||'undated'):f?.label||'—');
    $('chart-float').title=$('float-source').textContent;
    const cap=frame?.selected_reference?.ticker===selection?frame.selected_reference.market_cap:null;
    $('chart-cap').textContent='Market cap '+(cap?.value>0?(cap.currency?.toUpperCase()==='USD'?'$':'')+number(cap.value)+(cap.currency?.toUpperCase()==='USD'?'':' '+(cap.currency||'currency unavailable')):'—');
    $('chart-cap').title=cap?.checked_at?cap.source+' · retrieved '+dateTime(cap.checked_at)+' ET':'Market cap unavailable';
    $('stock-rvol').textContent=rv?.status==='available'?rv.ratio.toFixed(2)+'x':'Unavailable';
    $('rvol-source').textContent=rv?.status==='available'?`5m ending ${et(rv.current.as_of)} ET / same clock over ${rv.baseline.sample_sessions} prior sessions · not verified as Warrior RVOL`:(rv?.reason||'Waiting for reference history and completed volume window');
    $('context-stamp').textContent=news?.checked_at?'News checked '+et(news.checked_at)+' ET':'News not checked';
    const alternate=f?.alternate?` Other provider: ${number(f.alternate.value)} (${f.alternate.source}, ${f.alternate.provider_date_raw||'undated'}).`:'';
    const errors=live?.reference_errors?Object.entries(live.reference_errors).map(([k,v])=>`${k}: ${v}`).join(' · '):'';
    $('context-note').textContent=(news?.note||'Provider news has not loaded.')+(news?.omitted_count?' '+news.omitted_count+' additional returned articles omitted.':'')+(news?.stale?' News refresh is stale.':'')+(news?.errors&&Object.keys(news.errors).length?' News source errors: '+Object.entries(news.errors).map(([k,v])=>k+': '+v).join(' · '):'')+alternate+(f?.review_reason?' '+f.review_reason:'')+(errors?' Reference gaps: '+errors:'');
  }
  $('plan-form').onsubmit=e=>{e.preventDefault();if(!selection){report('Choose a ticker first.');return;}const g=updateGeometry();if(g.error){report(g.error);return;}locked={...g,ticker:selection,note:$('plan-note').value,locked_at:new Date().toISOString(),type:'manual_paper_plan',source_market_at:frame?.selected?.market_at??null};store();applyPlan();};
  inputs.slice(0,4).forEach(id=>$(id).addEventListener('input',updateGeometry));
  $('new-plan').onclick=()=>{locked=null;store();applyPlan();};
  $('export-plan').onclick=()=>{if(!locked)return;const url=URL.createObjectURL(new Blob([JSON.stringify(locked,null,2)],{type:'application/json'})),a=document.createElement('a');a.href=url;a.download='watchtower-paper-plan-'+selection+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
  $('export-timing').onclick=()=>{
    const payload={exported_at:new Date().toISOString(),samples:timingSamples,omitted_samples:timingDropped,bell_evidence:bellLog,chart_updates:charts?.exportTiming() || {samples:[],omitted:0},
      note:'Last 1000 visible-tab frame samples. Wall-clock ages include clock offset; latest_event_age is the newest stream event, not all trades. Selected-event age includes inactivity. Monotonic callback time includes parsing and rendering work before requestAnimationFrame; it does not prove physical screen paint or Warrior parity.'};
    const url=URL.createObjectURL(new Blob([JSON.stringify(payload,null,2)],{type:'application/json'})),a=document.createElement('a');
    a.href=url;a.download='watchtower-browser-timing.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
  $('export-discovery').onclick=()=>{
    const payload={observations:discoveries,coverage:[],omitted_observation_attempts:discoveryOmitted,
      note:'First render-callback observation per session/family/ticker/filter, selected view only; not a physical-paint guarantee. Coverage is incomplete: UI caps, filters, warmup, reference gaps and unattended intervals must be reconciled before scoring misses. Alert names map published magnitude/time only, not exact Warrior eligibility. Do not mix filtered views in a full-universe comparison.'};
    const url=URL.createObjectURL(new Blob([JSON.stringify(payload,null,2)],{type:'application/json'})),a=document.createElement('a');
    a.href=url;a.download='watchtower-discovery-observations.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
  $('history-date').value=new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
  $('export-history').onclick=async()=>{
    const day=$('history-date').value;
    if(!day)return;
    $('export-history').disabled=true;
    $('history-status').textContent='Loading saved records…';
    try{
      let offset=0, records=[], page;
      do{
        const response=await fetch(`/api/trading/history?session=${encodeURIComponent(day)}&offset=${offset}`);
        if(!response.ok)throw new Error(response.status===401?'Sign in to export history':'History unavailable; no file exported');
        page=await response.json();records.push(...page.records);offset=page.next_offset;
      }while(offset!==null);
      const payload={...page,offset:0,next_offset:null,records,exported_at:new Date().toISOString()};
      const url=URL.createObjectURL(new Blob([JSON.stringify(payload,null,2)],{type:'application/json'})),a=document.createElement('a');
      a.href=url;a.download=`watchtower-server-history-${day}.json`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
      $('history-status').textContent=`Exported ${records.filter(r=>r.kind==='alert').length} alerts, ${records.filter(r=>r.kind==='list_snapshot').length} list snapshots, ${records.filter(r=>r.kind==='list_membership').length} membership changes plus coverage records. Check gaps before comparison.`;
    }catch(error){$('history-status').textContent=error.message;}
    finally{$('export-history').disabled=false;}
  };
  function changeView(){
    discover.rememberFilters(feed,$('price-band').value,$('move-filter').value);
    if(!frame?.preview)connect();
    renderRows();
  }
  $('dock-body').onclick=$('recent-body').onclick=$('mover-body').onclick=e=>{if(e.target.closest('a'))return;const button=e.target.closest('[data-symbol]');if(button)select(button.dataset.symbol);};
  dockPosition.onchange=()=>{
    discover.rememberFilters(feed,$('price-band').value,$('move-filter').value);
    const needsMovers=feed!=='fresh' && (bellEnabled || dockPosition.value!=='off');
    if(stream && !frame?.preview && new URL(stream.url,location.href).searchParams.has('movers')!==needsMovers)connect();
    renderRows();
  };
  let dayKey='',dayCursors=[0],dayNext=null,dayRun='',dayBusy=false;
  function logKey(){return [$('price-band').value,$('hide-etfs').checked,$('day-mode').value,daySort()?.key,daySort()?.direction].join('/');}
  async function refreshDayLog(){
    if(dayBusy||document.hidden||!$('day-movers').open)return;
    if(frame?.preview){$('day-status').textContent='Mover log unavailable in replay';$('day-body').replaceChildren();return;}
    const scope=logKey();
    if(scope!==dayKey){dayKey=scope;dayCursors=[0];dayNext=null;$('day-body').replaceChildren();}
    const cursor=dayCursors.at(-1);
    const params=new URLSearchParams({band:$('price-band').value,mode:$('day-mode').value,before:cursor});
    if($('hide-etfs').checked)params.set('hide_etfs','1');
    const sort=daySort();
    if(sort){params.set('sort',sort.key);params.set('direction',sort.direction);}
    dayBusy=true;
    try{
      const resp=await fetch('/api/trading/mover-log?'+params);
      if(!resp.ok)throw Error(resp.status);
      const data=await resp.json();
      if(scope!==logKey()||cursor!==dayCursors.at(-1)||frame?.preview)return;
      const run=data.session+'/'+data.run;
      if(dayRun && run!==dayRun){dayCursors=[0];dayNext=null;$('day-body').replaceChildren();if(cursor){dayRun=run;return;}}
      dayRun=run;dayNext=data.next;
      const now=Date.now()/1000,body=$('day-body'),names=$('day-mode').value==='names';
      const existing=new Map([...body.rows].map(row=>[row.dataset.id,row]));
      for(const [i,hit] of data.rows.entries()){
        const id=String(names?hit.first_sequence:hit.sequence);
        let tr=existing.get(id);existing.delete(id);
        if(!tr){
          tr=document.createElement('tr');tr.dataset.id=id;
          const btn=document.createElement('button');btn.type='button';btn.dataset.symbol=hit.ticker;btn.textContent=hit.ticker;
          tr.insertCell().append(btn);for(let j=0;j<6;j++)tr.insertCell();
        }
        const q=data.quotes[hit.ticker]||{};
        const volume=n(q.volume)?q.volume:hit.volume,volumeAt=n(q.volume)?q.volume_market_at:hit.volume_market_at;
        const cells=[number(volume),price(q.price),n(q.market_at)?Math.max(0,now-q.market_at).toFixed(0)+'s':'—',
          et(hit.first_at),et(hit.observed_at),price(hit.price)];
        cells.forEach((s,j)=>{if(tr.cells[j+1].textContent!==s)tr.cells[j+1].textContent=s;});
        tr.cells[1].title=n(volumeAt)?'Day volume as of '+et(volumeAt)+' ET':'Day volume unavailable';
        tr.cells[2].title=q.price_kind||'Latest observed price unavailable';
        tr.cells[5].title='Qualifying move '+pct(hit.move_1m)+' over one minute';
        if(body.rows[i]!==tr)body.insertBefore(tr,body.rows[i]||null);
      }
      for(const tr of existing.values())tr.remove();
      const state=data.stream_state;
      $('day-status').textContent=data.session+' · '+state+' · '+(data.rows.length?
        (sort?'Sorted by '+$('day-body').closest('table').querySelector('th[aria-sort]').dataset.label+' · '+sort.direction:names?'First-seen order':'Latest updates first'):'No recorded movers on this page')+' · Since worker start';
    }catch{$('day-status').textContent='Mover log unavailable · displayed values are from the last refresh';}
    finally{dayBusy=false;if(scope!==logKey())refreshDayLog();$('day-next').disabled=dayNext==null;$('day-back').disabled=dayCursors.length===1;}
  }
  $('day-body').onclick=$('mover-body').onclick;
  $('day-next').onclick=()=>{if(dayNext!=null&&!dayBusy){dayCursors.push(dayNext);dayNext=null;refreshDayLog();}};
  $('day-back').onclick=()=>{if(dayCursors.length>1&&!dayBusy){dayCursors.pop();refreshDayLog();}};
  $('day-mode').onchange=$('day-movers').ontoggle=refreshDayLog;
  setInterval(refreshDayLog,2000);
  $('symbol-search').oninput=renderRows;$('symbol-search').onkeydown=e=>{if(e.key==='Enter')select(e.target.value.trim().toUpperCase());};
  $('move-filter').onchange=()=>{discover.rememberFilters(feed,$('price-band').value,$('move-filter').value);renderRows();};
  $('price-band').onchange=changeView;
  $('hide-etfs').onchange=changeView;
  document.querySelectorAll('[data-feed]').forEach(b=>b.onclick=()=>{feed=b.dataset.feed;document.querySelectorAll('[data-feed]').forEach(x=>x.classList.toggle('on',x===b));changeView();});
  $('density').onclick=()=>{const compact=document.body.classList.toggle('compact');$('density').setAttribute('aria-pressed',String(compact));$('density').textContent=compact?'Comfortable view':'Compact view';};
  document.addEventListener('visibilitychange',()=>{tabVisible=!document.hidden;previousVisibleFrame=null;});
  setInterval(()=>{if(!tabVisible)return;$('clock').textContent=et(Date.now()/1000)+' ET';const elapsed=lastFrame?(performance.now()-lastFrame)/1000:null;$('frame-age').textContent=elapsed===null?'—':elapsed.toFixed(1)+'s ago';if(elapsed>3){$('feed-state').textContent='Browser stream interrupted';$('feed-state').className='amber';}else renderHealth();renderRows();renderFocus();},1000);
  if(!discover.popped)setInterval(loadContext,60000);
  setInterval(recoverStalledStream,1000);
  (async()=>{try{const r=await fetch('/api/me');if(!r.ok)throw Error('auth');const me=await r.json();user=me.username||'local';connect();if(!discover.popped)loadContext();refreshMarketNews();}catch{$('feed-state').textContent='Sign in required';$('feed-note').textContent='Use Account & research to sign in, then reload this workspace.';}})();
})();
