import { useState } from 'react';
import { searchApis, searchTables } from '../lib/search';
import { usePortal } from '../state';
import type { Layer, Role } from '../types';
import { ApiList } from '../ui/Apis';
import { count, LAYERS } from '../ui/format';
import { Empty, HealthMark, LayerTag } from '../ui/parts';

const START: Record<Role, Layer[]> = {
  business: ['gold'],
  analyst: ['gold', 'silver'],
  scientist: ['gold', 'silver', 'bronze'],
};
const CHOICES: Layer[] = ['gold', 'silver', 'bronze', 'source'];

function firstWords(): string {
  try {
    const words = sessionStorage.getItem('data-portal-search') ?? '';
    sessionStorage.removeItem('data-portal-search');
    return words;
  } catch {
    return '';
  }
}

export function Data() {
  const { tables, role, canRead, terms, has, catalog } = usePortal();
  const subjects = [...new Set([...tables.values()].map((table) => table.domain))].sort();
  const [text, setText] = useState(firstWords);
  const [layers, setLayers] = useState(START[role]);
  const [domain, setDomain] = useState('');
  const matches = searchTables([...tables.values()], text, terms).filter(
    (table) => !domain || table.domain === domain,
  );
  const shown = matches.filter((table) => layers.includes(table.layer));
  const elsewhere = matches.length - shown.length;
  const apis = searchApis(catalog?.apis ?? [], text, tables).filter(
    (api) => !domain || tables.get(api.table)?.domain === domain,
  );
  const toggle = (layer: Layer) =>
    setLayers((now) => (now.includes(layer) ? now.filter((item) => item !== layer) : [...now, layer]));
  return (
    <div className="page">
      <header className="head">
        <h1>Data</h1>
        <p>Start with “Ready to use”. Clean and raw tables have more detail, and need more care.</p>
      </header>
      <div className="filters">
        <input
          id="data-search"
          type="search"
          aria-label="Search tables and columns"
          placeholder="Search tables, columns and meanings"
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
        <select
          id="data-domain"
          aria-label="Subject"
          value={domain}
          onChange={(event) => setDomain(event.target.value)}
        >
          <option value="">All subjects</option>
          {subjects.map((name) => (
            <option key={name}>{name}</option>
          ))}
        </select>
        <fieldset>
          <legend className="sr">Kind of table</legend>
          {CHOICES.map((layer) => (
            <button
              key={layer}
              type="button"
              aria-pressed={layers.includes(layer)}
              onClick={() => toggle(layer)}
            >
              {LAYERS[layer].name}
            </button>
          ))}
        </fieldset>
      </div>
      <p className="quiet" role="status">
        {count(shown.length, 'table')}
        {elsewhere > 0 && (
          <>
            {' · '}
            <button type="button" className="link" onClick={() => setLayers(CHOICES)}>
              {elsewhere} more in other kinds
            </button>
          </>
        )}
      </p>
      <ul className="catalog">
        {shown.map((table) => (
          <li key={table.id} className={table.layer}>
            <div>
              <a href={`#table-${table.id}`}>{table.title}</a>
              <p>{table.meaning}</p>
            </div>
            <div>
              <LayerTag layer={table.layer} />
              {table.layer !== 'source' && has('lake') && <HealthMark table={table} />}
              {!canRead(table) && <span className="lock">Ask for access</span>}
              {table.notBroughtIn && <span className="lock">Not brought in yet</span>}
            </div>
            <small>{table.owner}</small>
          </li>
        ))}
      </ul>
      {shown.length === 0 && (
        <Empty>
          Nothing found{text && ` for “${text}”`}. <a href="#create-table">Ask for this data</a>
        </Empty>
      )}
      <ApiList title="APIs for programs" apis={apis} />
    </div>
  );
}
