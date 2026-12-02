'use strict';
// Offline reconstruction of issue #2364's six cases; execute only inside the CI sandbox.
const fs = require('node:fs');
const vm = require('node:vm');
const crypto = require('node:crypto');
const bytes = fs.readFileSync('/content.js');
const source = bytes.toString('utf8');
function extract(name) {
  const start = source.indexOf('  function ' + name + '(');
  const end = source.indexOf('\n  }', start);
  if (start < 0 || end <= start) throw Error('missing function: ' + name);
  return source.slice(start, end + 4);
}
const logic = extract('appAllowsHistoryRetry') + '\n' + extract('recoverConversationLoad') + '\nrecoverConversationLoad(now);';
const route = 'synthetic-conversation', now = 1000000;
const idle = {conversationId: route, at: now - 120000, until: 0, wanted: false};
const active = {...idle, at: now, wanted: true};
const cases = [
  ['fresh idle', {appHistoryRetry: idle}, 0],
  ['stale idle', {appHistoryRetry: {...idle, at: idle.at - 1}}, 0],
  ['no Bridge reply after timeout', {appHistoryAnsweredFor: null, appHistoryRetry: null, historyRouteSince: now - 60000}, 0],
  ['first Bridge pull failed before timeout', {appHistoryAnsweredFor: route, appHistoryRetry: null, historyRouteSince: now - 5000}, 0],
  ['fresh pending work', {appHistoryRetry: active}, 1],
  ['fresh pending work during provider hold', {appHistoryRetry: active, pendingHistoryRateLimit: {conversationId: route, retryAt: now + 1}}, 0]
];
const results = [];
for (const [name, state, expected] of cases) {
  let actual = 0;
  vm.runInNewContext(logic, {now, console: {info() {}},
    CLF_DOM: {conversationId: () => route, conversationLoadFailure: () => ({click() {actual++;}})},
    appHistoryRetry: null, appHistoryAnsweredFor: route, APP_HISTORY_FIRST_ANSWER_MS: 60000,
    APP_HISTORY_RETRY_FRESH_MS: 120000, historyRouteSince: now - 60000,
    historyRetryHeldToldAt: 0, stopRequestedAt: 0, pendingHistoryRateLimit: null,
    loadFailureRoute: route, loadFailureSince: now - 5000, loadFailureToldAt: now,
    loadFailureLastPress: 0, loadFailureRetries: 0, loadFailureLimited: false,
    LOAD_FAILURE_SETTLE_MS: 5000, LOAD_FAILURE_BACKOFF_MS: [0, 15000, 30000, 60000],
    LOAD_FAILURE_LIMITED_MEMORY_MS: 4500000, ...state}, {timeout: 1000});
  results.push({name, expected, actual});
}
console.log(JSON.stringify({node: process.version, source_sha256: crypto.createHash('sha256').update(bytes).digest('hex'),
  scenarios: results}));
