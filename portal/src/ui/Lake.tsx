// What the lake knows about one table: connections/lake.py of the server.
import { useEffect, useState } from 'react';
import { usePortal } from '../state';
import type { Column, Row, Table } from '../types';
import { ageText, count } from './format';
import { DataTable } from './parts';

export function loadedText(table: Table): string {
  if (table.unread) return table.unread;
  if (table.age !== null) return ageText(table.age);
  return table.changesOnly ? 'Not known' : 'Not yet';
}

const size = (bytes: number) => {
  const step = bytes < 1024 ? 0 : Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), 4);
  return `${(bytes / 1024 ** step).toFixed(step ? 1 : 0)} ${['bytes', 'KB', 'MB', 'GB', 'TB'][step]}`;
};

/** More entries for the list of facts of a table. */
export function LakeFacts({ table }: { table: Table }) {
  if (!table.lake) return null;
  const { rows, bytes } = table.lake;
  return (
    <>
      <div>
        <dt>Rows</dt>
        <dd>{rows === null ? 'Not known' : count(rows, 'row')}</dd>
      </div>
      <div>
        <dt>Size</dt>
        <dd>{size(bytes)}</dd>
      </div>
    </>
  );
}

interface Preview {
  columns: Column[];
  rows: Row[];
  hidden: number;
  why: string;
  note: string;
}

/** A few rows, asked only when the page is open. */
export function LakeRows({ table }: { table: Table }) {
  const reason = usePortal().away('lake');
  const [preview, setPreview] = useState<Preview | string | null>(null);
  useEffect(() => {
    const stop = new AbortController();
    setPreview(null);
    fetch(`api/lake/rows/${encodeURIComponent(table.id)}`, { signal: stop.signal })
      .then(async (answer) => {
        const body = await answer.json();
        setPreview(answer.ok ? body : (body.error ?? 'The rows cannot be read now.'));
      })
      .catch(() => {
        if (!stop.signal.aborted) setPreview('The rows cannot be read now.');
      });
    return () => stop.abort();
  }, [table.id]);
  if (reason) return null;
  return (
    <section>
      <h2>A look inside</h2>
      {preview === null && <p role="status">Reading a few rows…</p>}
      {typeof preview === 'string' && <p className="notice warn">{preview}</p>}
      {preview !== null && typeof preview !== 'string' && preview.why && <p>{preview.why}</p>}
      {preview !== null && typeof preview !== 'string' && !preview.why && (
        <>
          <DataTable
            caption={`Some rows of ${table.title}`}
            columns={preview.columns}
            rows={preview.rows}
            limit={preview.rows.length}
          />
          {preview.note && <p className="quiet">{preview.note}</p>}
          {preview.hidden > 0 && (
            <p className="quiet">
              {count(preview.hidden, 'column')} not shown: personal, technical, or nobody has described it.
            </p>
          )}
        </>
      )}
    </section>
  );
}
