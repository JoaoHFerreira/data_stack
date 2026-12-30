import {
  createContext,
  type Dispatch,
  type ReactNode,
  type SetStateAction,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from 'react';
import { readCatalog } from './connection';
import { answers } from './lib/apis';
import type { Tables } from './lib/engine';
import { APIS, REQUESTS, TABLES, TERMS } from './samples/catalog';
import {
  type Catalog,
  type DataApi,
  type Kind,
  type PortalRequest,
  type Proposal,
  type Role,
  STAGES,
  type Table,
  type Term,
} from './types';

const PREFIX = 'data-portal-1-';

/** State that survives a reload, in this browser only. Works without storage too. */
export function useStored<T>(name: string, initial: T): [T, Dispatch<SetStateAction<T>>] {
  const [value, setValue] = useState<T>(() => {
    try {
      const saved = localStorage.getItem(PREFIX + name);
      return saved === null ? initial : (JSON.parse(saved) as T);
    } catch {
      return initial;
    }
  });
  useEffect(() => {
    try {
      localStorage.setItem(PREFIX + name, JSON.stringify(value));
    } catch {
      // Storage is full or switched off: the page goes on without it.
    }
  }, [name, value]);
  return [value, setValue];
}

export function forgetEverything() {
  try {
    for (const key of Object.keys(localStorage)) if (key.startsWith(PREFIX)) localStorage.removeItem(key);
  } catch {
    // Nothing was stored.
  }
  location.hash = 'home';
  location.reload();
}

/** The page is the part after #. Plain names only, so that a link can be shared. */
export function useRoute(): string {
  return useSyncExternalStore(
    (changed) => {
      addEventListener('hashchange', changed);
      return () => removeEventListener('hashchange', changed);
    },
    () => location.hash.slice(1) || 'home',
  );
}
export const go = (route: string) => {
  location.hash = route;
};

interface Portal {
  /** The real catalog of the platform. Null: everything on the page is a sample. */
  catalog: Catalog | null;
  /** Whether this part of the page has something to show. A sample has everything. */
  has: (kind: Kind) => boolean;
  /** Why a tool that is connected cannot be read now. */
  away: (kind: Kind) => string | undefined;
  /** The name of the connected tool of this kind, such as Airflow. */
  tool: (kind: Kind) => string;
  terms: Term[];
  tables: Tables;
  apis: DataApi[];
  requests: PortalRequest[];
  role: Role;
  setRole: (role: Role) => void;
  send: (request: Omit<PortalRequest, 'id' | 'sent' | 'stage'>) => void;
  /** Preview only: nobody reviews requests yet, so the person can play the reviewer. */
  advance: (id: string) => void;
  cancel: (id: string) => void;
  canRead: (table: Table) => boolean;
  /** The server made this proposal. The catalog has it from now on. */
  proposed: (proposal: Proposal) => void;
  /** Reads everything again. Fails with a sentence that a person can read. */
  readAgain: () => Promise<void>;
}

const find = ({ connections }: Catalog, kind: Kind) => connections.find((one) => one.kind === kind);

const Context = createContext<Portal | null>(null);
const SampleContext = createContext<Portal | null>(null);
export function usePortal(): Portal {
  const portal = useContext(Context);
  if (!portal) throw new Error('usePortal needs PortalProvider');
  return portal;
}

export function useSample(): Portal {
  const sample = useContext(SampleContext);
  if (!sample) throw new Error('useSample needs PortalProvider');
  return sample;
}

/** For the pages that are not connected yet: inside, everything is a sample. */
export const SampleWorld = ({ children }: { children: ReactNode }) => (
  <Context.Provider value={useSample()}>{children}</Context.Provider>
);

/** With a catalog the pages show the real tables, and nothing of the sample gets between them. */
export function PortalProvider({ children, catalog: first }: { children: ReactNode; catalog?: Catalog }) {
  const [catalog, setCatalog] = useState(first);
  const [requests, setRequests] = useStored<PortalRequest[]>('requests', REQUESTS);
  const [role, setRole] = useStored<Role>('role', 'business');

  const send = useCallback<Portal['send']>(
    (request) => {
      const now = new Date();
      setRequests((all) => [
        { ...request, id: `r${now.getTime()}`, sent: now.toISOString(), stage: 'Sent' },
        ...all,
      ]);
      go('requests');
    },
    [setRequests],
  );
  const advance = useCallback(
    (id: string) =>
      setRequests((all) =>
        all.map((request) => {
          const next = STAGES[STAGES.indexOf(request.stage) + 1];
          return request.id === id && next ? { ...request, stage: next } : request;
        }),
      ),
    [setRequests],
  );
  const cancel = useCallback(
    (id: string) => setRequests((all) => all.filter((request) => request.id !== id)),
    [setRequests],
  );

  const readAgain = useCallback(() => readCatalog().then(setCatalog), []);
  const proposed = useCallback((proposal: Proposal) => {
    setCatalog(
      (now) =>
        now && {
          ...now,
          proposals: [proposal, ...(now.proposals ?? []).filter(({ id }) => id !== proposal.id)],
        },
    );
    // When this fails, the page goes on with the proposal that it has.
    readCatalog().then(setCatalog, () => undefined);
  }, []);

  const sample = useMemo<Portal>(() => {
    const tables = new Map(TABLES.map((table) => [table.id, table]));
    const apis = [...APIS];
    for (const { tables: made = [], api, stage } of requests) {
      const ready = stage === 'Ready';
      for (const table of made) tables.set(table.id, { ...table, requested: !ready, age: ready ? 0 : null });
      if (api) apis.push({ ...api, requested: !ready });
    }
    const today = new Date().toISOString().slice(0, 10);
    const given = new Set(
      requests
        .filter(({ kind, stage, until }) => kind === 'access' && stage === 'Ready' && (until ?? '') >= today)
        .map((request) => request.table),
    );
    const canRead = (table: Table) => !table.restricted || given.has(table.id);
    const has = () => true;
    return {
      catalog: null,
      has,
      away: () => undefined,
      tool: () => 'The tool',
      terms: TERMS,
      tables,
      apis,
      requests,
      role,
      setRole,
      send,
      advance,
      cancel,
      canRead,
      proposed,
      readAgain,
    };
  }, [requests, role, setRole, send, advance, cancel, proposed, readAgain]);
  const real = useMemo<Portal | null>(
    () =>
      catalog
        ? {
            ...sample,
            catalog,
            has: (kind) => find(catalog, kind)?.state === 'connected',
            away: (kind) => find(catalog, kind)?.why,
            tool: (kind) => find(catalog, kind)?.title ?? 'The tool',
            terms: catalog.terms,
            tables: new Map(
              [...catalog.tables, ...(catalog.sourceTables ?? [])].map((table) => [table.id, table]),
            ),
            // The ones that still answer: an API that has ended uses no column.
            apis: (catalog.apis ?? []).filter(answers).map((api) => ({
              ...{ id: api.id, name: api.name, title: api.title, table: api.table, fields: api.columns },
              ...{ filters: [], audience: api.title, perMinute: 0 },
            })),
            requests: [],
            canRead: () => true,
          }
        : null,
    [catalog, sample],
  );

  return (
    <SampleContext.Provider value={sample}>
      <Context.Provider value={real ?? sample}>{children}</Context.Provider>
    </SampleContext.Provider>
  );
}
