const assert=require('node:assert/strict');
const {frameTiming,groupHeadlines}=require('../dashboard/static/trading.js');
assert.equal(frameTiming({preview:'recorded'},1000,10,20),null);
const sample=frameTiming({sent_at:1,market_at:.8,selected:{market_at:.7},version:4},900,10,25);
assert.equal(sample.frame_age_ms,-100); // Preserve clock skew, never hide it with max(0).
assert.equal(sample.latest_event_age_ms,100);
assert.equal(sample.selected_event_age_ms,200);
assert.equal(sample.callback_ms,15);
assert.equal(frameTiming({},1000,10,20).frame_age_ms,null);
assert.equal(frameTiming({},1000,10,20).latest_event_age_ms,null);
const story={ticker:'GIL',url:'https://example.org/release',headline:'Release',published_at:100};
const merged=groupHeadlines([
  {...story,provider:'FMP releases',first_seen_at:500,tab_seen_at:502},
  {...story,provider:'TMX Newsfile',first_seen_at:110,tab_seen_at:115}
]);
assert.equal(merged.length,1);
assert.deepEqual(merged[0].sources,['FMP releases','TMX Newsfile']);
assert.equal(merged[0].first_seen_at,110);
assert.equal(merged[0].tab_seen_at,115);
const partner={...story,ticker:'GIXI',provider:'FMP stock',provider_ticker:'JYNT',
  ticker_basis:'Company identified in the release',first_seen_at:110,tab_seen_at:115};
const joined=groupHeadlines([partner,{...partner,headline:'Alternate edition',provider:'FMP burst stock',
  first_seen_at:500,tab_seen_at:502},{...partner,ticker:'OTHER'}]);
assert.equal(joined.length,2);
assert.equal(joined[0].first_seen_at,110);
assert.equal(joined[0].provider_ticker,'JYNT');
assert.deepEqual(joined[0].sources,['FMP stock','FMP burst stock']);
console.log('Browser timing tests passed');
