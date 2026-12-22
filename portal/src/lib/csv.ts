import type { SourceTable } from '../samples/sources';
import type { ColumnType, Row, Value } from '../types';
import { looksPersonal, slug } from './pipeline';

/** Reads comma or semicolon separated text, with quoted values. */
export function parseCsv(text: string): string[][] {
  const clean = text.replace(/^\uFEFF/, '').replaceAll('\r\n', '\n');
  const head = clean.split('\n', 1)[0] ?? '';
  const comma = head.split(';').length > head.split(',').length ? ';' : ',';
  const lines: string[][] = [];
  let line: string[] = [];
  let value = '';
  let quoted = false;
  for (let i = 0; i < clean.length; i += 1) {
    const char = clean[i] as string;
    if (quoted) {
      if (char !== '"') value += char;
      else if (clean[i + 1] === '"') {
        value += '"';
        i += 1;
      } else quoted = false;
    } else if (char === '"') quoted = true;
    else if (char === comma) {
      line.push(value.trim());
      value = '';
    } else if (char === '\n') {
      lines.push([...line, value.trim()]);
      line = [];
      value = '';
    } else value += char;
  }
  lines.push([...line, value.trim()]);
  return lines.filter((cells) => cells.some((cell) => cell !== ''));
}

const isNumber = (value: string) => /^-?\d+(\.\d+)?$/.test(value);
const isDate = (value: string) => /^\d{4}-\d\d-\d\d$/.test(value);

/** Turns a file into a table: finds the types, the key and the columns that look personal. */
export function readFile(fileName: string, text: string): { source: SourceTable; rows: Row[] } {
  const [head, ...body] = parseCsv(text);
  if (!head || body.length === 0) throw new Error('The file needs a line with names and at least one row.');
  const names = head.map((title, index) => slug(title) || `column_${index + 1}`);
  const twice = names.find((name, index) => names.indexOf(name) !== index);
  if (twice) throw new Error(`Two columns are called “${twice}”. Give each one its own name.`);
  const wrong = body.findIndex((cells) => cells.length !== head.length);
  if (wrong >= 0) {
    throw new Error(
      `Row ${wrong + 2} has ${body[wrong]?.length} values, but there are ${head.length} columns.`,
    );
  }
  const columns = names.map((name, index) => {
    const filled = body.map((cells) => cells[index] ?? '').filter((value) => value !== '');
    let type: ColumnType = 'text';
    if (filled.length && filled.every(isDate)) type = 'date';
    else if (filled.length && filled.every(isNumber)) {
      type = /price|amount|cost|total|value|revenue/.test(name) ? 'money' : 'number';
    }
    return { name, title: head[index] || name, type, meaning: '', personal: looksPersonal(name), key: false };
  });
  const first = columns[0];
  if (first && new Set(body.map((cells) => cells[0])).size === body.length) first.key = true;
  const rows = body.map((cells) =>
    Object.fromEntries(
      columns.map(({ name, type }, index): [string, Value] => {
        const cell = cells[index] ?? '';
        if (cell === '') return [name, null];
        return [name, type === 'number' || type === 'money' ? Number(cell) : cell];
      }),
    ),
  );
  const title = fileName.replace(/\.[^.]*$/, '');
  return {
    source: {
      name: slug(title) || 'my_file',
      title,
      system: 'Uploaded file',
      domain: '',
      owner: '',
      meaning: '',
      columns,
    },
    rows,
  };
}
