const assert=require('node:assert/strict');
const {newsAge}=require('../dashboard/static/discover.js');
const {qualifyingUptick}=require('../dashboard/static/trading.js');
const now=1_800_000_000;
for(const [seconds,band,label] of [[0,'fresh','<1m'],[7199,'fresh','1h 59m'],
  [7200,'recent','2h 0m'],[43199,'recent','11h 59m'],[43200,'older','12h 0m'],[86400,'older','24h 0m']]){
  assert.deepEqual(newsAge({published_at:now-seconds,first_seen_at:now},now),{band,label});
}
for(const published_at of [now+1,now-86401,null,undefined,NaN]){
  assert.equal(newsAge({published_at},now),null);
}
const tick={market_at:100,price:3};
assert.equal(qualifyingUptick(undefined,tick),true);
assert.equal(qualifyingUptick(tick,{market_at:101,price:3.01}),true);
for(const update of [tick,{market_at:99,price:4},{market_at:101,price:3},{market_at:101,price:2.99}]){
  assert.equal(qualifyingUptick(tick,update),false);
}
console.log('Publication age, band boundaries, missing timestamps and repeat upticks passed.');
const {sortRows,metricValue}=require('../dashboard/static/discover.js');
const rows=[{volume:900},{volume:null},{volume:2000},{volume:0}];
for(const [direction,expected] of [['ascending',[0,900,2000,null]],['descending',[2000,900,0,null]]]){
  assert.deepEqual(sortRows(rows,{key:'volume',direction},(row,key)=>metricValue(key,row)).map(r=>r.volume),expected);
}
assert.equal(metricValue('rvol',{rvol_5m:{status:'unavailable',ratio:3}}),null);
assert.equal(metricValue('rvol',{rvol_5m:{status:'available',ratio:0}}),0);
assert.equal(metricValue('shortVol',{}, {reported_volume:80,short_volume:10}),.125);
