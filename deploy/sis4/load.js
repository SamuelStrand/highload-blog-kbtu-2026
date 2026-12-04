import http from 'k6/http';
import exec from 'k6/execution';
import { Counter, Trend } from 'k6/metrics';

const fixture = JSON.parse(open('/fixture/config.json'));
const rate = Number(__ENV.RATE);
const peakSeconds = Number(__ENV.PEAK);
const warmSeconds = Number(__ENV.WARM);
const coolSeconds = Number(__ENV.COOL);
const latency = new Trend('success_latency', true);
const success = new Counter('successful');
const failure = new Counter('failed');
function phase(r, duration, start) {
  return {executor: 'constant-arrival-rate', rate:r, timeUnit:'1s', duration:duration+'s',
          startTime:start+'s', preAllocatedVUs:Math.max(10,Math.ceil(r/2)), maxVUs:Math.max(30,2*r),
          gracefulStop:'5s'};
}
const scenarios = {peak:phase(rate,peakSeconds,warmSeconds)};
if (warmSeconds) scenarios.warm = phase(Math.max(2,Math.ceil(rate/8)), warmSeconds,0);
if (coolSeconds) scenarios.cool = phase(2,coolSeconds,warmSeconds+peakSeconds);
// Start a new Service connection per iteration so newly ready pods receive traffic mid-peak.
export const options = {scenarios, noVUConnectionReuse:true, discardResponseBodies:true, summaryTrendStats:['avg','p(95)','p(99)'],
  thresholds:{'successful{phase:peak}':['count>=0'],'failed{phase:peak}':['count>=0'],
              'success_latency{phase:peak}':['p(99)>=0']},
  systemTags:['scenario','status','method','name','error_code']};
export default function () {
  const n=exec.scenario.iterationInTest, phase=exec.scenario.name;
  const index=Math.floor(n/10), post=fixture.posts[index%100], author=fixture.authors[index%10];
  const op=['point','feed','comments','point','feed','comments','point','feed','comments','write'][n%10];
  const base='http://api:8000/v1';
  const options={timeout:'4s',tags:{name:op}};
  let response;
  if (op==='write') {
    options.headers={'Authorization':'Bearer '+fixture.token,'Content-Type':'application/json',
                     'Idempotency-Key':__ENV.RUN+'-'+phase+'-'+n};
    response=http.post(base+'/posts',JSON.stringify({title:'SIS4 load',body:'x'.repeat(512)}),options);
  } else {
    const path=op==='feed'?'/authors/'+author+'/posts':'/posts/'+post+(op==='comments'?'/comments':'');
    response=http.get(base+path,options);
  }
  const ok=response.status===(op==='write'?201:200);
  const tags={phase};
  success.add(ok?1:0,tags); failure.add(ok?0:1,tags);
  if(ok) latency.add(response.timings.duration,tags);
}
export function handleSummary(data) {
  return {['/results/'+__ENV.RUN+'.json']:JSON.stringify(data)};
}
