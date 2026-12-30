// Assert-based self-check for the home dashboard law helpers (run: node tests/test_home_api.js)
const assert = require('node:assert');
const { lawTags, hasImpact, LIFECYCLE_CASE, LAW_TAGS } = require('../worker/api-server');

const impact = (headline, changes) => ({ affects_citizens: true, headline, changes });

assert.deepStrictEqual(lawTags(null), []);
assert.deepStrictEqual(lawTags({ affects_citizens: false, changes: [{ who: 'ФОП', before: 'a', after: 'b' }] }), []);

const business = lawTags(impact('Зміни для підприємців', [
  { who: 'фізичні особи-підприємці', before: 'a', after: 'b' },
]));
assert.ok(business.some(t => t.key === 'business'), 'ФОП має отримати тег бізнесу');

const capped = lawTags(impact(
  'фоп працівники пенсіонери військові діти інвалідність',
  [{ who: 'фоп працівники пенсіонери військові діти інвалідність', before: 'a', after: 'b' }],
));
assert.ok(capped.length <= 4, 'не більше 4 тегів на закон');

assert.ok(hasImpact({ citizen_impact: impact('h', [{ who: 'x', before: 'a', after: 'b' }]) }));
assert.ok(!hasImpact({ citizen_impact: impact('h', []) }));
assert.ok(!hasImpact({ citizen_impact: { affects_citizens: false, changes: [{ who: 'x' }] } }));

assert.ok(LAW_TAGS.some(t => t.key === 'citizens'));
assert.ok(LIFECYCLE_CASE.includes("'signed'") && LIFECYCLE_CASE.includes("'rejected'"));
assert.ok(LIFECYCLE_CASE.indexOf("'signed'") < LIFECYCLE_CASE.indexOf("'rejected'"),
  'підписаний закон має визначатися раніше за відхилений');

console.log('home api checks: OK');
process.exit(0);
