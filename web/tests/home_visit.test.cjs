const {test} = require("node:test");
const assert = require("node:assert/strict");
const {classify, summarize} = require("../monitoring/home_visit.cjs");
const ack = {event_id: "web:third", replay_run_id: null, partition: 1, offset: 30};
const marks = {
  entry: {visit_id: "v", ms: 0},
  reflection: {visit_id: "v", ms: 2000, status: "applied", event_id: ack.event_id,
    position: {run_id: null, partition: 1, offset: 30}},
  response: {visit_id: "v", ms: 2200, request_id: "r", fallback: false},
  visible: {visit_id: "v", ms: 2500, request_id: "r", kind: "updated"},
};
test("홈 방문과 마지막 위치, 응답 ID가 모두 일치해야 성공한다", () => {
  assert.equal(classify(marks, ack), "visible");
  for (const [name, changes] of [["response", {fallback:true}], ["response",{request_id:"other"}],
    ["visible",{kind:"previous"}], ["entry",{visit_id:"other"}], ["reflection",{status:"timeout"}]]) {
    assert.notEqual(classify({...marks, [name]:{...marks[name], ...changes}}, ack), "visible");
  }
  assert.equal(classify(marks,{...ack,offset:29}),"different_action");
  assert.equal(classify({...marks, visible:undefined},ack),"not_visible");
});
test("실패 방문은 2.5초 초과로 포함하고 p95가 실패 구간이면 수치를 만들지 않는다", () => {
  const rows = Array(19).fill({outcome:"visible",marks});
  rows.push({outcome:"timeout"});
  assert.equal(summarize(rows).p95_ms,2500);
  assert.equal(summarize(rows).pass,true);
  rows.push({outcome:"previous_only"});
  assert.equal(summarize(rows).pass,false);
  assert.equal(summarize(rows).p95_ms,null);
  assert.equal(summarize(rows).failures,2);
});
