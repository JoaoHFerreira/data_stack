import { type ReactNode, useId, useState } from 'react';
import { type Health, health } from '../lib/lineage';
import type { Column, Layer, Row, Table } from '../types';
import { count, LAYERS, show } from './format';

export const LayerTag = ({ layer }: { layer: Layer }) => (
  <span className={`tag ${layer}`}>{LAYERS[layer].short}</span>
);

const HEALTH: Record<Exclude<Health, 'unknown'>, [sign: string, text: string]> = {
  good: ['✓', 'Up to date'],
  late: ['!', 'Late'],
  stopped: ['×', 'Last run stopped'],
  broken: ['×', 'Bad rows found'],
  building: ['…', 'Being built'],
};
export function HealthMark({ table }: { table: Table }) {
  const state = health(table);
  // Nothing to go by: no mark, and no tick.
  if (state === 'unknown') return null;
  const [sign, text] = HEALTH[state];
  return (
    <span className={`health ${state}`}>
      <i aria-hidden="true">{sign}</i>
      {text}
    </span>
  );
}

export function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: (id: string) => ReactNode;
}) {
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {children(id)}
      {hint && <small>{hint}</small>}
    </div>
  );
}

interface TextProps {
  label: string;
  value: string;
  onChange: (value: string) => void;
  hint?: string;
  long?: boolean;
  placeholder?: string;
}
export const TextField = ({ label, value, onChange, hint, long, placeholder }: TextProps) => (
  <Field label={label} hint={hint}>
    {(id) =>
      long ? (
        <textarea
          id={id}
          rows={3}
          value={value}
          placeholder={placeholder}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : (
        <input id={id} value={value} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} />
      )
    }
  </Field>
);

interface SelectProps<T extends string> {
  label: string;
  value: T | '';
  options: readonly (T | { value: T; label: string })[];
  onChange: (value: T) => void;
  /** Shown while nothing is chosen. */
  empty?: string;
  hint?: string;
}
export function SelectField<T extends string>({
  label,
  value,
  options,
  onChange,
  empty,
  hint,
}: SelectProps<T>) {
  return (
    <Field label={label} hint={hint}>
      {(id) => (
        <select id={id} value={value} onChange={(e) => onChange(e.target.value as T)}>
          {empty !== undefined && <option value="">{empty}</option>}
          {options.map((option) => {
            const item = typeof option === 'string' ? { value: option, label: option } : option;
            return (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            );
          })}
        </select>
      )}
    </Field>
  );
}

interface CheckProps {
  checked: boolean;
  onChange: (checked: boolean) => void;
  children: ReactNode;
  note?: ReactNode;
}
export const Tick = ({ checked, onChange, children, note }: CheckProps) => (
  <label className="tick">
    <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
    <span>{children}</span>
    {note && <small>{note}</small>}
  </label>
);

interface DataTableProps {
  columns: Column[];
  rows: Row[];
  limit?: number;
  caption: string;
  onExplain?: (index: number) => void;
  selected?: number | null;
}
export function DataTable({ columns, rows, limit = 8, caption, onExplain, selected }: DataTableProps) {
  const right = (column: Column) =>
    column.type === 'number' || column.type === 'money' ? 'right' : undefined;
  return (
    <>
      <div className="scroll">
        <table>
          <caption>{caption}</caption>
          <thead>
            <tr>
              {columns.map((column) => (
                <th key={column.name} className={right(column)}>
                  {column.title}
                </th>
              ))}
              {onExplain && <th>Where it comes from</th>}
            </tr>
          </thead>
          <tbody>
            {rows.slice(0, limit).map((row, index) => (
              <tr key={index} className={selected === index ? 'chosen' : undefined}>
                {columns.map((column) => (
                  <td key={column.name} className={right(column)}>
                    {show(row[column.name], column.type, column.name)}
                  </td>
                ))}
                {onExplain && (
                  <td>
                    <button type="button" className="link" onClick={() => onExplain(index)}>
                      Explain
                    </button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="quiet">
        {rows.length > limit ? `First ${limit} of ${count(rows.length, 'row')}` : count(rows.length, 'row')}
      </p>
    </>
  );
}

/** One number per label. The value is always written, so the picture needs no axis. */
export function Bars({ labels, value, rows }: { labels: Column[]; value: Column; rows: Row[] }) {
  const dated = labels.some(({ type, name }) => type === 'date' || name.endsWith('_month'));
  const best = dated ? rows : [...rows].sort((a, b) => Number(b[value.name]) - Number(a[value.name]));
  const shown = best.slice(0, 8);
  const most = Math.max(...shown.map((row) => Math.abs(Number(row[value.name]))), 0) || 1;
  return (
    <figure className="bars">
      <figcaption>
        {value.title}
        {rows.length > 8 && (dated ? ', newest first' : ', the 8 largest')}
      </figcaption>
      {shown.map((row, index) => {
        const label =
          labels.map((column) => show(row[column.name], column.type, column.name)).join(' · ') || 'All';
        const amount = Number(row[value.name] ?? 0);
        return (
          <div key={index} title={`${label}: ${show(row[value.name], value.type)}`}>
            <span>{label}</span>
            <b>
              <i style={{ width: `${(Math.max(amount, 0) / most) * 100}%` }} />
            </b>
            <em>{show(row[value.name], value.type)}</em>
          </div>
        );
      })}
    </figure>
  );
}

export function Code({ children }: { children: string }) {
  const [copied, setCopied] = useState('');
  return (
    <div className="code">
      <CopyButton text={children} onDone={setCopied} />
      {copied && <small role="status">{copied}</small>}
      <pre>
        <code>{children}</code>
      </pre>
    </div>
  );
}

export function CopyButton({
  text,
  onDone,
  children = 'Copy',
}: {
  text: string;
  onDone: (message: string) => void;
  children?: ReactNode;
}) {
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      onDone('Copied');
    } catch {
      onDone('This browser does not allow copying. Select the text instead.');
    }
  };
  return (
    <button type="button" className="small" onClick={copy}>
      {children}
    </button>
  );
}

export const Empty = ({ children }: { children: ReactNode }) => <p className="empty">{children}</p>;
