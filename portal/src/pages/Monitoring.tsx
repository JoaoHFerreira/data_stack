/** What the monitoring tool says: alerts in plain words, and how far the live tables are behind. */
import { usePortal } from '../state';
import type { Alert, Table } from '../types';
import { count } from '../ui/format';
import { NoTool } from '../ui/NoTool';

const when = new Intl.DateTimeFormat('en-GB', {
  day: 'numeric',
  month: 'short',
  hour: '2-digit',
  minute: '2-digit',
  timeZone: 'UTC',
});

function since(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? 'an unknown time' : `${when.format(date)} UTC`;
}

export function duration(seconds: number): string {
  if (seconds < 60) return count(seconds, 'second');
  if (seconds < 3600) return count(Math.round(seconds / 60), 'minute');
  if (seconds < 172_800) return count(Math.round(seconds / 3600), 'hour');
  return count(Math.round(seconds / 86_400), 'day');
}

function delayText({ delaySeconds, waiting }: NonNullable<Table['watch']>): string {
  if (delaySeconds === undefined) return 'Delay unknown';
  if (delaySeconds > 0) return `Changes have waited ${duration(delaySeconds)} to reach this table`;
  if (waiting) return `${count(waiting, 'change')} still to be written`;
  return 'No change is waiting to be written';
}

function AlertList({ alerts }: { alerts: Alert[] }) {
  const { tables } = usePortal();
  // The raw copies are of no use to a person who looks for numbers: their own page still has the alarm.
  const named = (alert: Alert) => alert.tables.filter((id) => tables.get(id)?.layer !== 'bronze');
  return (
    <ul className="rows">
      {alerts.map((alert) => (
        <li key={alert.id}>
          <strong>
            {alert.severity === 'critical' ? 'Urgent: ' : 'Check: '}
            {alert.means}
          </strong>
          <small>
            Since {since(alert.since)}. {alert.todo} {alert.summary}
          </small>
          {named(alert).length > 0 && (
            <small>
              Tables:{' '}
              {named(alert).map((id, index) => (
                <span key={id}>
                  {index > 0 && ', '}
                  <a href={`#table-${id}`}>{tables.get(id)?.title ?? id}</a>
                </span>
              ))}
            </small>
          )}
          {(alert.steps.length > 0 || alert.runbook) && (
            <details>
              <summary>How it is repaired (technical)</summary>
              <ol>
                {alert.steps.map((step) => (
                  <li key={step}>{step}</li>
                ))}
              </ol>
              {alert.runbook && (
                <a href={alert.runbook} rel="noreferrer" target="_blank">
                  The runbook for {alert.name}
                </a>
              )}
            </details>
          )}
        </li>
      ))}
    </ul>
  );
}

function MoreDashboards() {
  const more = usePortal().catalog?.monitoring?.dashboards;
  if (!more) return null;
  return (
    <p>
      <a href={more.link} rel="noreferrer" target="_blank">
        Open the dashboards in {more.title}
      </a>
    </p>
  );
}

/** Home: what is broken now, what cannot be told, and the delay of the live tables. */
export function PlatformAlerts() {
  const { catalog, has, tables, tool } = usePortal();
  // The sample has no monitoring of its own.
  if (!catalog) return null;
  const monitoring = catalog.monitoring;
  if (!has('monitoring') || !monitoring) {
    return (
      <section>
        <h2>Alarms of the platform</h2>
        <NoTool kind="monitoring">
          what is broken now, and how far live tables are behind. No alarm shown here does not mean that all
          works.
        </NoTool>
      </section>
    );
  }
  const live = [...tables.values()].filter((table) => table.watch && table.madeBy?.kind === 'change_stream');
  const { alerts, unknown, onlyYours } = monitoring;
  return (
    <section>
      <h2>Alarms of the platform</h2>
      {alerts.length === 0 && (
        <p>
          {unknown.length || onlyYours
            ? 'No alarm fires, but not everything can be seen.'
            : 'No alarm fires.'}
        </p>
      )}
      <AlertList alerts={alerts} />
      {onlyYours && <p className="quiet">You see only the alarms about tables that you may see.</p>}
      {unknown.length > 0 && (
        <div className="notice warn">
          <strong>Unknown: {tool('monitoring')} cannot tell</strong>
          <ul>
            {unknown.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ul>
        </div>
      )}
      {live.length > 0 && (
        <details open={live.some((table) => table.watch?.delaySeconds !== 0)}>
          <summary>How far the live tables are behind</summary>
          <ul className="rows">
            {live.map((table) => (
              <li key={table.id}>
                <a href={`#table-${table.id}`}>{table.title}</a>
                <small>{table.watch && delayText(table.watch)}</small>
              </li>
            ))}
          </ul>
        </details>
      )}
      <MoreDashboards />
    </section>
  );
}

/** One table: the alarms that name it, and for a live table its delay. */
export function TableAlerts({ table }: { table: Table }) {
  const { catalog, has } = usePortal();
  if (!catalog || !table.madeBy) return null;
  const live = table.madeBy.kind === 'change_stream';
  const { watch } = table;
  if (!has('monitoring') || !watch) {
    return (
      <NoTool kind="monitoring">alarms about this table{live ? ', and how far it is behind' : ''}.</NoTool>
    );
  }
  const alerts = catalog.monitoring?.alerts.filter((alert) => alert.tables.includes(table.id)) ?? [];
  return (
    <section>
      <h2>Alarms</h2>
      {live && <p>{delayText(watch)}.</p>}
      <AlertList alerts={alerts} />
      {alerts.length === 0 && watch.unknown.length === 0 && <p>No alarm names this table.</p>}
      {watch.unknown.length > 0 && <p className="notice warn">Unknown: {watch.unknown.join(' ')}</p>}
      <MoreDashboards />
    </section>
  );
}
