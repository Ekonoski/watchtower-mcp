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

