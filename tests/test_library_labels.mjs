import test from 'node:test';
import assert from 'node:assert/strict';
import {
  bindLabelFilters,
  canonicalPeriod,
  matchesLabelFilters,
  sectorSummary,
} from '../src/pqrs_claro/static/recorrido/library-labels.js';

function fakeSelect(key) {
  const select = {
    dataset: {libraryLabel: key},
    options: [],
    value: '',
    disabled: true,
    replaceChildren(...items) { this.options = [...items]; },
    add(item) { this.options.push(item); },
  };
  return select;
}

test('unifica grafías de período en una sola opción y conserva Sin registrar y texto libre', () => {
  const prevOption = globalThis.Option;
  globalThis.Option = function Option(text, value = text) { return {text, value}; };
  try {
    assert.equal(canonicalPeriod('2027/2'), '2027-2');
    assert.equal(canonicalPeriod('2027\u20132'), '2027-2');
    assert.equal(canonicalPeriod('2027 - 2'), '2027-2');
    assert.equal(canonicalPeriod('2027-2'), '2027-2');
    assert.equal(canonicalPeriod('Vigencia permanente'), 'Vigencia permanente');
    assert.equal(canonicalPeriod('   '), null);

    const periodSelect = fakeSelect('period');
    const panel = {querySelectorAll: () => [periodSelect]};
    const sources = [
      {is_latest: true, sector: {topics: [], issuer: null, period: '2027/2'}},
      {is_latest: true, sector: {topics: [], issuer: null, period: '2027-2'}},
      {is_latest: true, sector: {topics: [], issuer: null, period: 'Vigencia permanente'}},
      {is_latest: true, sector: {topics: [], issuer: null, period: null}},
    ];
    const selected = {};
    bindLabelFilters(panel, sources, selected, () => {});
    assert.deepEqual(
      periodSelect.options.map(option => option.text),
      ['Todos', 'Sin registrar', '2027-2', 'Vigencia permanente'],
    );

    const matchSem2 = sources.filter(s => matchesLabelFilters(s.sector, {period: JSON.stringify('2027-2')}));
    assert.equal(matchSem2.length, 2);

    const matchSlash = sources.filter(s => matchesLabelFilters(s.sector, {period: JSON.stringify('2027/2')}));
    assert.equal(matchSlash.length, 2);

    const matchNull = sources.filter(s => matchesLabelFilters(s.sector, {period: 'null'}));
    assert.equal(matchNull.length, 1);
    assert.equal(matchNull[0].sector.period, null);

    const matchFree = sources.filter(
      s => matchesLabelFilters(s.sector, {period: JSON.stringify('Vigencia permanente')}),
    );
    assert.equal(matchFree.length, 1);
    assert.match(sectorSummary(sources[0].sector), /2027-2/);
    assert.doesNotMatch(sectorSummary(sources[0].sector), /2027\/2/);
  } finally {
    globalThis.Option = prevOption;
  }
});
