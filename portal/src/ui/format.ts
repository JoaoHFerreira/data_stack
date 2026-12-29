import type { ColumnType, Layer, Row, Value } from '../types';

export const LAYERS: Record<Layer, { short: string; name: string; meaning: string }> = {
  source: { short: 'System', name: 'Company systems', meaning: 'Where the data is born' },
  bronze: { short: 'Raw', name: 'Raw copy', meaning: 'Bronze: an exact copy' },
  silver: { short: 'Clean', name: 'Clean', meaning: 'Silver: the tables to work with' },
  gold: { short: 'Ready to use', name: 'Ready to use', meaning: 'Gold: answers a question' },
};
export const LAYER_ORDER = ['source', 'bronze', 'silver', 'gold'] as const;

const euro = new Intl.NumberFormat('en-GB', { style: 'currency', currency: 'EUR' });
const number = new Intl.NumberFormat('en-GB', { maximumFractionDigits: 2 });
const share = new Intl.NumberFormat('en-GB', { style: 'percent', maximumFractionDigits: 1 });
const date = new Intl.DateTimeFormat('en-GB', {
  day: 'numeric',
  month: 'short',
  year: 'numeric',
  timeZone: 'UTC',
});

export function show(value: Value | undefined, type: ColumnType, name = ''): string {
  // Nothing to divide by is not 0%.
  if (value === null || value === undefined) return type === 'share' ? 'No value' : '–';
  if (type === 'share') return share.format(Number(value));
  if (type === 'money') return euro.format(Number(value));
  if (type === 'date') return date.format(new Date(`${value}T00:00:00Z`));
  // An order number is a name, not an amount: no thousands separator.
  if (type === 'number') return /(^|_)id$/.test(name) ? String(value) : number.format(Number(value));
  return String(value);
}

export const count = (n: number, one: string, many = `${one}s`) =>
  `${number.format(n)} ${n === 1 ? one : many}`;
export const showDay = (iso: string) => date.format(new Date(iso));
export const showTime = (iso: string) => `${showDay(iso)}, ${new Date(iso).toISOString().slice(11, 16)} UTC`;

export function ageText(age: number): string {
  if (age === 0) return 'just now';
  return age < 48 ? `${count(age, 'hour')} ago` : `${count(Math.round(age / 24), 'day')} ago`;
}

export const toCsv = (names: string[], rows: Row[]) =>
  [names, ...rows.map((row) => names.map((name) => row[name] ?? ''))]
    .map((cells) =>
      cells.map((cell) => (/[",\n]/.test(String(cell)) ? `"${String(cell).replaceAll('"', '""')}"` : cell)),
    )
    .map((cells) => cells.join(','))
    .join('\n');
