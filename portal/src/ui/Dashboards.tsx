import { usePortal } from '../state';
import type { Table } from '../types';
import { NoTool } from './NoTool';

/** The dashboards that read a table, each with its link in Metabase. Only the real catalog has them. */
export function DashboardLinks({ table }: { table: Table }) {
  const { catalog, has } = usePortal();
  const dashboards = table.dashboards ?? [];
  if (!catalog || dashboards.length === 0) return null;
  // A link is shown only while Metabase answers: a stale address is not a link.
  const answering = has('metabase');
  return (
    <section>
      <h2>Dashboards that use it</h2>
      <ul>
        {dashboards.map((dashboard) => (
          <li key={dashboard.name}>
            {dashboard.name}{' '}
            {answering && dashboard.link ? (
              <a href={dashboard.link} rel="noreferrer" target="_blank">
                Open in Metabase
              </a>
            ) : answering && dashboard.link === null ? (
              <small>Not in Metabase yet</small>
            ) : null}
          </li>
        ))}
      </ul>
      {!answering && <NoTool part="metabase">the links to these dashboards.</NoTool>}
    </section>
  );
}
