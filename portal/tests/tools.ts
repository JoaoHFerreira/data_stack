import type { Connection, Kind } from '../src/types';

const TITLES: Record<Kind, string> = {
  files: 'The files of the platform',
  lake: 'The lake',
  quality: 'The results of the checks',
  lineage: 'Lineage',
  oltp: 'The company systems',
  orchestrator: 'Airflow',
  monitoring: 'Prometheus',
  dataviz: 'Metabase',
  query_engine: 'Trino',
  code_host: 'GitHub',
  sign_in: 'OpenID Connect',
  people: 'People and roles',
};

/** `connections` of a catalog: the files and the kinds that answered, and why the others did not. */
export const tools = (connected: Kind[] = [], away: Partial<Record<Kind, string>> = {}): Connection[] => [
  ...(['files', ...connected] as Kind[]).map((kind) => ({
    kind,
    title: TITLES[kind],
    state: 'connected' as const,
  })),
  ...(Object.entries(away) as [Kind, string][]).map(([kind, why]) => ({
    kind,
    title: TITLES[kind],
    state: 'away' as const,
    why,
  })),
];
