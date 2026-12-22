import { type ReactNode, useEffect, useRef } from 'react';
import { Create, RequestTable } from './pages/Create';
import { CreateApi } from './pages/CreateApi';
import { CreateGold } from './pages/CreateGold';
import { CreatePipeline } from './pages/CreatePipeline';
import { Data } from './pages/Data';
import { Help } from './pages/Help';
import { Home } from './pages/Home';
import { Lineage } from './pages/Lineage';
import { Requests } from './pages/Requests';
import { TablePage } from './pages/TablePage';
import { forgetEverything, usePortal, useRoute } from './state';
import type { Role } from './types';

/** Longest name first: `create-gold-silver-orders` is the gold page, started with a table. */
const PAGES: [route: string, page: (rest: string) => ReactNode][] = [
  ['create-pipeline', (rest) => <CreatePipeline start={rest} />],
  ['create-gold', (rest) => <CreateGold start={rest} />],
  ['create-table', () => <RequestTable />],
  ['create-api', (rest) => <CreateApi start={rest} />],
  ['requests', () => <Requests />],
  ['lineage', (rest) => <Lineage id={rest} />],
  ['create', () => <Create />],
  ['table', (rest) => <TablePage key={rest} id={rest} />],
  ['data', () => <Data />],
  ['help', () => <Help />],
  ['home', () => <Home />],
];
const MENU = [
  ['home', 'Home'],
  ['data', 'Data'],
  ['create', 'Create'],
  ['lineage', 'Lineage'],
  ['requests', 'Requests'],
  ['help', 'Help'],
] as const;

export function App() {
  const route = useRoute();
  const { role, setRole, requests } = usePortal();
  const main = useRef<HTMLElement>(null);
  const [name, page] = PAGES.find(([start]) => route === start || route.startsWith(`${start}-`)) ?? [
    'home',
    () => <Home />,
  ];
  const place = name === 'table' ? 'data' : name.split('-')[0];
  const waiting = requests.filter((request) => request.stage !== 'Ready').length;
  useEffect(() => {
    scrollTo(0, 0);
    main.current?.focus({ preventScroll: true });
  }, [name === 'table' ? route : name]);
  return (
    <>
      <header className="top">
        <a href="#home" className="brand">
          <i aria-hidden="true">
            <b />
            <b />
            <b />
          </i>
          Data portal
        </a>
        <nav aria-label="Pages">
          {MENU.map(([to, title]) => (
            <a key={to} href={`#${to}`} aria-current={place === to ? 'page' : undefined}>
              {title}
              {to === 'requests' && waiting > 0 && <span>{waiting}</span>}
            </a>
          ))}
        </nav>
        <label>
          <span>I am a</span>
          <select id="role" value={role} onChange={(event) => setRole(event.target.value as Role)}>
            <option value="business">Business user</option>
            <option value="analyst">Data analyst</option>
            <option value="scientist">Data scientist</option>
          </select>
        </label>
      </header>
      <main ref={main} tabIndex={-1}>
        {page(route.slice(name.length + 1))}
      </main>
      <footer>
        Preview with sample data. Requests stay in this browser and nobody receives them.{' '}
        <button type="button" className="link" onClick={forgetEverything}>
          Reset the preview
        </button>
      </footer>
    </>
  );
}
