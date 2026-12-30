/** Which tables a search finds, and in which order. The words are in portal/search-words.txt. */
import list from '../../search-words.txt?raw';
import type { PublishedApi, Table, Term } from '../types';
import type { Tables } from './engine';

export interface Entry {
  line: number;
  typed: string[];
  finds: string[];
}
export interface Words {
  entries: Entry[];
  skip: Set<string>;
  /** What is wrong with the file, one line each. A test keeps this empty. */
  mistakes: string[];
}

/** "deliveries" and "delivery" are one word, and so are "boxes" and "box", "orders" and "order". */
function singular(word: string): string {
  if (word.length > 4 && word.endsWith('ies')) return `${word.slice(0, -3)}y`;
  if (word.length > 4 && /(s|x|ch|sh)es$/.test(word)) return word.slice(0, -2);
  return word.length > 3 && /[^s]s$/.test(word) ? word.slice(0, -1) : word;
}
const wordsOf = (text: string) => text.toLowerCase().split(/\s+/).filter(Boolean);
const same = (words: string[]) => words.map(singular).join(' ');

export function readWords(text: string): Words {
  const entries: Entry[] = [];
  const skip = new Set<string>();
  const mistakes: string[] = [];
  const seen = new Map<string, number>();
  const lines = text.replace(/\n$/, '').split('\n');
  for (const [index, content] of lines.entries()) {
    const line = index + 1;
    const wrong = (what: string) => mistakes.push(`portal/search-words.txt line ${line}: ${what}`);
    const items = (part: string) => {
      const found = part.split(',').map((item) => wordsOf(item).join(' '));
      if (found.some((item) => !item)) wrong('a word is missing before or after a comma or "->"');
      return found.filter(Boolean);
    };
    const once = (word: string) => {
      const key = same(wordsOf(word));
      const first = seen.get(key);
      if (first) wrong(`"${word}" is already in line ${first}`);
      else seen.set(key, line);
    };
    if (!content.trim()) wrong('empty line. Delete it, or start it with #');
    else if (content.startsWith('#')) continue;
    else if (content.startsWith('skip:')) {
      for (const word of items(content.slice('skip:'.length))) {
        once(word);
        skip.add(singular(word));
      }
    } else if (content.split('->').length !== 2) {
      wrong('not understood. Write: words people type -> words of a table');
    } else {
      const [typed = [], finds = []] = content.split('->').map(items);
      for (const word of typed) once(word);
      entries.push({ line, typed, finds });
    }
  }
  return { entries, skip, mistakes };
}

export const WORDS = readWords(list);

/** One thing that was asked for: what was typed, and what the list adds to it. */
interface Wanted {
  typed: string;
  /** Other forms of the word: its singular and its plural. */
  forms: string[];
  others: string[];
}

function wanted(text: string): Wanted[] {
  const typed = wordsOf(text)
    .map((word) => word.replace(/^[^\p{L}\p{N}_]+|[^\p{L}\p{N}_]+$/gu, ''))
    .filter(Boolean);
  const found: (Wanted & { skipped?: boolean })[] = [];
  for (let at = 0; at < typed.length; ) {
    // The longest entry of the list that starts here: "best products" before "best".
    let length = 0;
    let others: string[] = [];
    for (const entry of WORDS.entries)
      for (const phrase of entry.typed) {
        const parts = wordsOf(phrase);
        if (parts.length > length && same(parts) === same(typed.slice(at, at + parts.length))) {
          length = parts.length;
          others = entry.finds;
        }
      }
    const words = typed.slice(at, at + Math.max(length, 1)).join(' ');
    at += Math.max(length, 1);
    // A technical name, such as gross_amount or sales.orders, is looked for as it is written.
    const one = singular(words);
    const plural = one.replace(/([^aeiou])y$/, '$1ies');
    found.push({
      typed: words,
      forms: /[_.]/.test(words) ? [] : [one, plural],
      others,
      skipped: !length && WORDS.skip.has(one),
    });
  }
  const asked = found.filter((word) => !word.skipped);
  return asked.length > 0 ? asked : found;
}

/** Text to look in: as written, and as single words for the other forms and the list. */
const look = (text: string) => ({
  written: text.toLowerCase(),
  words: ` ${text.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ')}`,
});
type Look = ReturnType<typeof look>;
const starts = (text: Look, word: string) => text.words.includes(` ${word}`);

/** How one place of a table answers one word; null when it does not. */
function answer(text: Look, { typed, forms, others }: Wanted) {
  if (text.written.includes(typed)) return { exact: true, place: 0 };
  if (forms.some((form) => starts(text, form))) return { exact: false, place: 0 };
  const place = others.findIndex((other) => starts(text, other));
  return place < 0 ? null : { exact: false, place: place + 1 };
}

/**
 * Every word must be somewhere: in the name, the meaning, or a column. The order, the first rule that differs:
 * 1. more words in the name, as typed (or their singular or plural);
 * 2. more words in the name through the list;
 * 3. more words exactly as typed, anywhere;
 * 4. words of the list that stand earlier on their line;
 * 5. ready to use before clean, raw and the company systems.
 */
export function searchTables(tables: Table[], text: string, terms: Term[]): Table[] {
  const words = wanted(text);
  const score = (table: Table) => {
    const name = look(`${table.title} ${table.name}`);
    const told = terms
      .filter((term) => term.table === table.id)
      .map((term) => `${term.term} ${term.meaning}`);
    const columns = table.columns.map((column) => `${column.title} ${column.name} ${column.meaning}`);
    const rest = look([table.meaning, table.owner, table.domain, ...told, ...columns].join(' '));
    const points = [0, 0, 0, 0];
    const add = (rule: number, value: number) => {
      points[rule] = (points[rule] ?? 0) + value;
    };
    for (const word of words) {
      const inName = answer(name, word);
      const found = inName ?? answer(rest, word);
      if (!found) return null;
      if (inName) add(inName.place ? 1 : 0, 1);
      if (found.exact) add(2, 1);
      add(3, -found.place);
    }
    return points;
  };
  const layers = ['gold', 'silver', 'bronze', 'source'];
  return tables
    .flatMap((table) => {
      const points = score(table);
      return points ? [{ table, points }] : [];
    })
    .sort((a, b) => {
      const rule = a.points.findIndex((value, index) => value !== b.points[index]);
      return rule < 0
        ? layers.indexOf(a.table.layer) - layers.indexOf(b.table.layer)
        : (b.points[rule] ?? 0) - (a.points[rule] ?? 0);
    })
    .map(({ table }) => table);
}

/** The same search on APIs: the numbers of an API are what the columns are of a table. */
export function searchApis(apis: PublishedApi[], text: string, tables: Tables): PublishedApi[] {
  const byId = new Map(apis.map((api) => [api.id, api]));
  const looks = apis.map((api): Table => {
    const numbers = api.versions.filter((version) => !version.ended).flatMap((version) => version.numbers);
    return {
      ...{ id: api.id, name: api.name, title: api.title, meaning: api.meaning, owner: api.owner },
      ...{ domain: tables.get(api.table)?.domain ?? '', layer: 'gold', refresh: 'Every day', age: null },
      ...{ checks: [], inputs: [] },
      columns: numbers.map((number) => ({
        ...{ name: number.name, title: number.title, meaning: number.meaning ?? '' },
        ...{ type: 'number', from: [] },
      })),
    };
  });
  return searchTables(looks, text, []).flatMap((look) => byId.get(look.id) ?? []);
}
