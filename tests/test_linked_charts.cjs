const assert = require('node:assert/strict');
const {ChartBook,groupBars,bucketOf}=require('../dashboard/static/linked-charts.js');
const t=Date.parse('2026-12-01T07:01:00-05:00')/1000;
const b=new ChartBook('2026-12-01');
const early=[t+.15,5,5,5,5,10], revised=[t+.85,5.1,5.2,4.9,5,47];
b.observe([early]);b.observe([revised]);
assert.deepEqual(b.bars(),[[t,5,5.2,4.9,5.1,47]]);
assert.equal(b.observe([revised]),null);
const more=[t+9.9,5.3,5.3,5.3,5.3,3],next=[t+10.1,5.4,5.4,5.4,5.4,2];
b.observe([revised,more,next]);
assert.deepEqual(b.bars(),[[t,5,5.3,4.9,5.3,50],[t+10,5.4,5.4,5.4,5.4,2]]);
b.seed([[t,5,5.3,4.9,5.29,49]],t+10);
assert.deepEqual(groupBars(b.bars(),ts=>bucketOf(ts,60)),[[t,5,5.4,4.9,5.4,51]]);
assert.equal(b.observe([[t-86400,3,3,3,3,1]]),null);
const sparse=[t+90,6,6,6,6,20];b.observe([next,sparse]);
assert.equal(b.bars().length,3);
assert.equal(b.observe([[Date.parse('2026-12-01T20:10:00-05:00')/1000,8,8,8,8,1]]),null);
console.log('Linked chart OHLCV, sparse buckets, repeated snapshots, and backfill overlap passed.');
const {studyStep,studyPoints}=require('../dashboard/static/linked-charts.js');
let state;
for(let i=1;i<=34;i++){
  state=studyStep(state,10);
  const [fast,slow,hist,macd,signal]=studyPoints(state,i);
  assert.equal(fast.value,i>=8?10:undefined);assert.equal(slow.value,i>=21?10:undefined);
  assert.equal(macd.value,i>=26?0:undefined);assert.equal(signal.value,i>=34?0:undefined);
  assert.equal(hist.value,i>=34?0:undefined);
}
const jump=studyStep(state,11);
assert.equal(jump.fast,10+2/9);assert.equal(jump.slow,10+2/22);
assert.ok(Math.abs(jump.macd-(2/13-2/27))<1e-12);
assert.equal(jump.signal,jump.macd/5);

{
  const {sessionVwap,vwapByInterval}=require('../dashboard/static/linked-charts.js');
  const rows=[[600,1,4,1,2,70,2],[660,3,4,1,3,30,3],[720,2,2,2,2,0],
    [780,4,5,2,4,100,4],[840,5,5,5,5,5],[900,2,3,2,3,20,3]];
  const points=sessionVwap(rows);
  require('node:assert/strict').deepEqual(vwapByInterval(points,60,[600,660,780,840]),[{time:600,value:2},{time:660,value:2.3},{time:780,value:3.15}]);
  require('node:assert/strict').deepEqual(vwapByInterval(points,10,[600,650,710,830]),[{time:650,value:2},{time:710,value:2.3},{time:830,value:3.15}]);
}
