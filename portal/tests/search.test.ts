import { describe, expect, it } from 'vitest';
import { readWords, searchTables, WORDS } from '../src/lib/search';
import { TABLES } from '../src/samples/catalog';
import type { Table } from '../src/types';

const table = (title: string, meaning: string, layer: Table['layer'] = 'gold') =>
  ({ id: title, name: title.toLowerCase(), title, layer, meaning, columns: [] }) as unknown as Table;
const found = (tables: Table[], text: string) => searchTables(tables, text, []).map(({ title }) => title);

describe('the list of words', () => {
  it('has no mistake', () => {
    expect(WORDS.mistakes).toEqual([]);
  });

  it('says what is wrong, and in which line', () => {
    const file = [
      'revenue -> sales',
      'revenues -> money',
      '',
      'turnover sales',
      'income, -> sales',
      'skip: the, the',
    ];
    expect(readWords(`${file.join('\n')}\n`).mistakes).toEqual(
      [
        'line 2: "revenues" is already in line 1',
        'line 3: empty line. Delete it, or start it with #',
        'line 4: not understood. Write: words people type -> words of a table',
        'line 5: a word is missing before or after a comma or "->"',
        'line 6: "the" is already in line 6',
      ].map((mistake) => `portal/search-words.txt ${mistake}`),
    );
  });
});

describe('search', () => {
  it('puts the name before the meaning, and typed words before words of the list', () => {
    const tables = [
      table('Other', 'Revenue of a day'),
      table('Product sales', 'Units'),
      table('Daily sales', 'Money'),
      table('Revenue', 'Money'),
    ];
    expect(found(tables, 'revenue')).toEqual(['Revenue', 'Daily sales', 'Product sales', 'Other']);
  });

  it('finds a plural for a singular, and a singular for a plural', () => {
    const tables = [table('Delivery', 'One box of a category')];
    for (const words of ['deliveries', 'boxes', 'categories']) expect(found(tables, words)).toHaveLength(1);
  });

  it('keeps a technical name as it is written', () => {
    const tables = [table('Sales', 'gross_amount of a day')];
    expect(found(tables, 'gross_amount')).toEqual(['Sales']);
    expect(found(tables, 'gross_amounts')).toEqual([]);
  });

  it('keeps all tables without words, and searches the sample too', () => {
    expect(searchTables(TABLES, ' ', [])).toHaveLength(TABLES.length);
    expect(found(TABLES, 'revenue')[0]).toBe('Daily sales');
  });
});
