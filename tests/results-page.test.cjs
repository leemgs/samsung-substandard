const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../docs/js/results.js'), 'utf8');
const start = source.indexOf('const SIZES =');
const end = source.indexOf('function syncUrl()');
assert.ok(start >= 0 && end > start);
function restore(search) {
  return vm.runInNewContext(source.slice(start, end) + '\nstate.page;', {
    location: { search },
    store: { get: () => null },
    URLSearchParams
  });
}
test('accept only safe positive integer page numbers', () => {
  assert.equal(restore('?page=2'), 2);
  for (const query of ['', '?page=0', '?page=-3', '?page=2.5',
    '?page=Infinity', '?page=NaN', '?page=9007199254740992']) {
    assert.equal(restore(query), 1, query);
  }
});
