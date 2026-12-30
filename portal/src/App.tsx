import { type ReactNode, useEffect, useRef } from 'react';
import { ApiPage } from './pages/ApiPage';
import { BringIn } from './pages/BringIn';
import { Create, RequestTable } from './pages/Create';
import { CreateApi } from './pages/CreateApi';
import { CreateGold } from './pages/CreateGold';
import { CreatePipeline } from './pages/CreatePipeline';
import { Data } from './pages/Data';
import { Help } from './pages/Help';
import { Home } from './pages/Home';
import { Lineage } from './pages/Lineage';
import { isBuilder, People } from './pages/People';
import { RequestApi } from './pages/RequestApi';
import { RequestGold } from './pages/RequestGold';
import { RealRequests, Requests } from './pages/Requests';
import { TablePage } from './pages/TablePage';
import { forgetEverything, SampleWorld, usePortal, useRoute, useSample } from './state';
import type { Role } from './types';
import { CombineNotice } from './ui/CombineNotice';
import { SignInMeaning, useMe, Who } from './ui/SignIn';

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
  ['api', (rest) => <ApiPage key={rest} id={rest} />],
  ['help', () => <Help />],
  ['people', () => <Home />],
  ['home', () => <Home />],
];
/** These have no connection yet: next to the real catalog they still work with the sample. */
const SAMPLE_PAGES = ['create', 'create-pipeline', 'create-gold', 'create-table', 'create-api', 'requests'];
/** With a tool that receives requests these are real, in place of the page with the same name above. */
const REAL_PAGES: Record<string, (rest: string) => ReactNode> = {
  create: () => <Create />,
  'create-pipeline': (rest) => <BringIn start={rest} />,
  'create-gold': (rest) => <RequestGold start={rest} />,
  'create-api': (rest) => <RequestApi start={rest} />,
  requests: () => <RealRequests />,
};
/** A file cannot be sent for real, so its page stays with the sample. */
const FILE = 'file';
const MENU = [
  ['home', 'Home'],
  ['data', 'Data'],
  ['create', 'Create'],
  ['lineage', 'Lineage'],
  ['requests', 'Requests'],
  ['help', 'Help'],
] as const;

interface AppProps {
  /** The tables of the one who left are still on the page. */
  onSignedOut?: () => void;
}
export function App({ onSignedOut }: AppProps) {
  const route = useRoute();
  const { role, setRole, catalog, tables, apis, has, away } = usePortal();
  const { requests, tables: sampleTables, apis: sampleApis } = useSample();
  const { me, problem, again, signOut } = useMe(catalog !== null && has('sign_in'), onSignedOut);
  const keeps = catalog !== null && has('people');
  const cannotSend = keeps && me?.person && !isBuilder(me.person);
  const main = useRef<HTMLElement>(null);
  const [name, page] = PAGES.find(([start]) => route === start || route.startsWith(`${start}-`)) ?? [
    'home',
    () => <Home />,
  ];
  const place = name === 'table' || name === 'api' ? 'data' : name.split('-')[0];
  const rest = route.slice(name.length + 1);
  // A page of the sample links to tables of the sample, and they open as such.
  const isSampleItem =
    !tables.has(rest) &&
    !apis.some((api) => api.id === rest) &&
    (sampleTables.has(rest) || sampleApis.some((api) => api.id === rest));
  const hasSources = has('oltp') || away('oltp') !== undefined;
  const receives = catalog !== null && has('code_host') && rest !== FILE;
  const real = receives && (name !== 'create-pipeline' || hasSources) ? REAL_PAGES[name] : undefined;
  // Without that tool, bringing data in is partly real with the source databases, and says itself which part.
  const partlyReal = name === 'create-pipeline' && hasSources && !has('code_host');
  const sample = catalog !== null && ((SAMPLE_PAGES.includes(name) && !partlyReal && !real) || isSampleItem);
  const waiting = catalog
    ? (catalog.proposals ?? []).filter(({ state }) => state === 'waiting').length
    : requests.filter((request) => request.stage !== 'Ready').length;
  const awayHost = away('code_host');
  const whySample =
    awayHost && name in REAL_PAGES
      ? `Requests cannot be sent now. ${awayHost}`
      : has('code_host') && rest === FILE
        ? 'A file cannot be sent for real yet.'
        : name === 'create-api'
          ? 'Nobody can ask for an API or a key here yet.'
          : 'This page is not connected yet.';
  useEffect(() => {
    scrollTo(0, 0);
    main.current?.focus({ preventScroll: true });
  }, [name === 'table' || name === 'api' ? route : name]);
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
        <Who me={me} signOut={signOut} keeps={keeps} />
      </header>
      <main ref={main} tabIndex={-1}>
        {problem && (
          <p className="notice" role="alert">
            {problem}
          </p>
        )}
        {keeps && name === 'people' ? (
          <People person={me?.person ?? null} changed={again} />
        ) : sample ? (
          <>
            <p className="sample" role="note">
              <strong>Sample.</strong> {whySample} The data is invented, and nobody receives what you send.{' '}
              <a href="#data">Go to the real tables</a>.{name === 'create-gold' && <CombineNotice />}
            </p>
            <SampleWorld>{page(rest)}</SampleWorld>
          </>
        ) : (
          <>
            {real && cannotSend && name.startsWith('create') && (
              <p className="notice">
                Only somebody with the role builder can send a request. <a href="#people">See your roles</a>
              </p>
            )}
            {(real ?? page)(rest)}
          </>
        )}
      </main>
      <footer>
        <SignInMeaning me={me} keeps={keeps} />
        {catalog
          ? `The tables come from the files of the platform${catalog.version ? ` (version ${catalog.version})` : ''}. What is not connected yet says so. `
          : 'Preview with sample data. Requests stay in this browser and nobody receives them. '}
        <button type="button" className="link" onClick={forgetEverything}>
          Reset the preview
        </button>
      </footer>
    </>
  );
}
