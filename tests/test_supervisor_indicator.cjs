const assert = require('node:assert/strict');
const fs = require('node:fs');
const source = fs.readFileSync(require('node:path').join(__dirname, '../server/server.py'), 'utf8');
const start = source.indexOf('  function machineSupervisorIndicator(');
const end = source.indexOf('  function machineSupervisorActivityRows(', start);
const machineSupervisorActivityRows = session => session.rows || [];
const fmtDateLocal = value => value;
const dueStart = source.indexOf('  function machineSupervisorReviewDueMs(');
const dueEnd = source.indexOf('  function machineCardAlertMeta(', dueStart);
eval(source.slice(dueStart, dueEnd) + source.slice(start, end));
const at = (hour, minute = 0) => new Date(Date.UTC(2026, 9, 6, hour, minute));
const job = {job_code:'JOB', supervisor_review_due_at_utc:at(11).toISOString(), supervisor_rotation_count:1};
assert.equal(machineSupervisorIndicator(job, at(10, 59)).state, 'rotation-only');
assert.equal(machineSupervisorIndicator(job, at(11)).state, 'overdue');
const completed = {kind:'review', completed:true, at:at(9).toISOString()};
const reviewed = {...job, supervisor_review_due_at_utc:at(12).toISOString(), rows:[completed]};
assert.equal(machineSupervisorIndicator(reviewed, at(11, 59)).state, 'complete');
assert.equal(machineSupervisorIndicator(reviewed, at(12)).state, 'overdue');
const earlyAgain = {...reviewed, supervisor_review_due_at_utc:at(14).toISOString()};
assert.equal(machineSupervisorIndicator(earlyAgain, at(13, 59)).state, 'complete');
assert.equal(machineSupervisorIndicator(earlyAgain, at(14)).state, 'overdue');
assert.equal(machineSupervisorIndicator({...job, rows:[{kind:'review', at:at(10).toISOString()}]}, at(11)).state, 'overdue');
assert.equal(machineSupervisorIndicator({
  job_code:'JOB', job_started_at:at(8).toISOString(), supervisor_rotation_count:1
}, at(12)).state, 'rotation-only');
assert.equal(machineSupervisorIndicator({}, at(12)).state, 'pending');
assert.equal(machineSupervisorIndicator({...reviewed, rows:[completed, completed, completed]}, at(10)).reviewCount, 3);
console.log('PASS: dashboard uses the server supervisor review deadline');
