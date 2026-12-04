const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../server/server.py'), 'utf8');
const start = source.indexOf('  async function openMachineCard(code){');
const end = source.indexOf('  // Use the stable grid', start);
assert.ok(start >= 0 && end > start);
const detail = {
  machine_code: 'M00009', job_code: '119034',
  product_pack_history_logs: [{pack_key: 'PACK-1'}],
  raw_material_logs: [{qty: 25}],
  pdr_downtime_logs: [{duration_seconds: 120}],
};
let latestState = {sessions: [{machine_code: 'M00009', summary_only: true}]};
const MACHINE_NAME_MAP = {};
const machineDetailOverlay = {classList: {contains: () => true}};
let activeMachineDetailCode = 'M00009';
const rendered = [];
const openMachineDetail = row => rendered.push(row);
const machineDetailSessionForDisplayedJob = row => row;
const window = {setTimeout, clearTimeout};
const approvedHandoff = {
  record_type: 'SHIFT_PARTIAL',
  reason: 'APPROVED_SHIFT_HANDOFF',
  review_status: 'APPROVED',
  job_key: 'handoff-1',
  approved_by: 'Supervisor',
  operator_name: 'Operator',
  approved_at_utc: '2026-12-03T22:36:57Z',
};
const fetch = async url => {
  if(url === '/api/finished-jobs/detail?job_key=handoff-1'){
    return {ok: true, json: async () => ({ok: true, item: approvedHandoff})};
  }
  assert.equal(url, '/api/active-sessions/M00009?dashboard=1');
  return {ok: true, json: async () => ({ok: true, item: detail})};
};
eval(source.slice(start, end));
const reviewStart = source.indexOf('  async function openMachineLatestPartialReview(');
const reviewEnd = source.indexOf('  function closeMachinePartials(', reviewStart);
assert.ok(reviewStart >= 0 && reviewEnd > reviewStart);
const recentMachinePartials = () => [approvedHandoff];
const firstValue = (...values) => values.find(Boolean);
const jobKeyOf = row => row.job_key;
const document = {querySelector: () => null};
const finishShiftViewSelect = null;
const overlayReviewContinueBtn = null;
const overlayReviewSubmitBtn = null;
const openedReviews = [];
const openApprovePrintOverlay = row => openedReviews.push(row);
const setOverlayStep = step => assert.equal(step, 'review');
const closeMachineDetail = () => {};
const alert = message => assert.fail(message);
eval(source.slice(reviewStart, reviewEnd));
(async () => {
  await openMachineCard('M00009');
  assert.equal(rendered.length, 2);
  const full = rendered.at(-1);
  assert.equal(full.summary_only, false);
  for (const key of ['product_pack_history_logs', 'raw_material_logs', 'pdr_downtime_logs']) {
    assert.deepEqual(full[key], detail[key]);
    assert.deepEqual(latestState.sessions[0][key], detail[key]);
  }
  console.log('PASS: machine detail loads pack, material, and downtime records from item response');
  await openMachineLatestPartialReview('M00009', null, 'handoff-1');
  assert.deepEqual(openedReviews, [approvedHandoff]);
  console.log('PASS: approval-only records from Machine Details open the Finish Shift review');
})().catch(error => {console.error(error); process.exitCode = 1;});
