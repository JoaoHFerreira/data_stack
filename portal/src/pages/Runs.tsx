/** What the orchestrator did: the last run of the pipeline that makes a table. It never says how old the data is. */
import { usePortal } from '../state';
import type { Pipeline, Run, Step, Table } from '../types';
import { count } from '../ui/format';
import { NoTool } from '../ui/NoTool';

const time = new Intl.DateTimeFormat('en-GB', {
  day: 'numeric',
  month: 'short',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  timeZone: 'UTC',
});
const at = (iso: string) => `${time.format(new Date(iso))} UTC`;

function lasted(started: string, ended: string): string {
  const seconds = Math.max(Math.round((Date.parse(ended) - Date.parse(started)) / 1000), 0);
  if (seconds < 60) return count(seconds, 'second');
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return count(minutes, 'minute');
  return `${count(Math.floor(minutes / 60), 'hour')} ${count(minutes % 60, 'minute')}`;
}

function times({ started, ended }: Run): string {
  if (!started) return 'It has not started yet.';
  if (!ended) return `Started on ${at(started)}, not finished yet.`;
  return `Started on ${at(started)}, took ${lasted(started, ended)}.`;
}

const MARKS = {
  done: ['good', '✓', 'Succeeded'],
  failed: ['broken', '×', 'Failed'],
  blocked: ['broken', '×', 'Not made'],
  retry: ['late', '!', 'Waits to try again'],
  running: ['building', '…', 'Running now'],
  waiting: ['building', '…', 'Waits for its turn'],
  skipped: ['building', '–', 'Skipped'],
  late: ['late', '!', 'Did not start on time'],
  never: ['building', '–', 'Never ran'],
  unknown: ['building', '?', 'Unknown'],
} as const;
type Mark = keyof typeof MARKS;

function RunMark({ state }: { state: Mark }) {
  const [look, sign, text] = MARKS[state];
  return (
    <span className={`health ${look}`}>
      <i aria-hidden="true">{sign}</i>
      {text}
    </span>
  );
}

const Steps = ({ names }: { names: string[] }) => (
  <>
    {names.map((name, index) => (
      <span key={name}>
        {index > 0 && ', '}
        <code>{name}</code>
      </span>
    ))}
  </>
);

/** What the pipeline as a whole needs said, besides its state: only what is not normal. */
function Notes({ pipeline }: { pipeline: Pipeline }) {
  const { before, late, next, paused } = pipeline;
  return (
    <>
      {before === 'failed' && ' The run before it failed.'}
      {late && ` A run should have started on ${at(late)}, and did not.`}
      {next && ` The next one starts on ${at(next)}.`}
      {paused && ' The pipeline is switched off (paused): no run starts by itself.'}
    </>
  );
}

function stepText(step: Step, pipeline: Pipeline) {
  const failed = pipeline.failed ?? [];
  if (step.state === 'failed')
    return `The step that makes this table failed${step.tries > 1 ? `, ${step.tries} times` : ''}.`;
  if (step.state === 'blocked')
    return (
      <>
        This table was not made, because a step before it failed
        {failed.length > 0 && ': '}
        <Steps names={failed} />.
      </>
    );
  if (step.state === 'retry')
    return `The step that makes this table failed, and tries again by itself (try ${step.tries} of ${step.allowed}).`;
  if (step.state === 'running') return 'This table is being made now.';
  if (step.state === 'waiting') return 'This table is not made yet in this run.';
  if (step.state === 'skipped') return 'This run left this table out.';
  if (pipeline.run?.state === 'failed')
    return (
      <>
        This table was made. Another step of the pipeline failed
        {failed.length > 0 && ': '}
        <Steps names={failed} />.
      </>
    );
  return pipeline.run?.state === 'done'
    ? 'This table was made.'
    : 'This table was made. The rest of the pipeline is not finished.';
}

function RunOfTable({ pipeline, step }: { pipeline: Pipeline; step?: Step }) {
  const { run } = pipeline;
  const { tool } = usePortal();
  if (pipeline.unknown) return <p className="notice">We cannot tell: {pipeline.unknown}</p>;
  if (!run)
    return (
      <p>
        <RunMark state="never" /> The pipeline of this table has never run.
        <Notes pipeline={pipeline} />
      </p>
    );
  return (
    <>
      <p>
        <RunMark state={step?.state ?? 'unknown'} />{' '}
        {step
          ? stepText(step, pipeline)
          : `${tool('orchestrator')} does not say how the step that makes this table ended.`}
      </p>
      <p className="quiet">
        The pipeline: {MARKS[run.state][2].toLowerCase()}. {times(run)}
        <Notes pipeline={pipeline} />
        {step && (
          <>
            {' '}
            The step of this table is <code>{step.name}</code>.
          </>
        )}
      </p>
    </>
  );
}

/** One table: how its last run went. */
export function LastRun({ table }: { table: Table }) {
  const { catalog, has, tool } = usePortal();
  // The sample has no runs, and no pipeline makes a table of a company system.
  if (!catalog || !table.madeBy) return null;
  const { kind, pipeline: id } = table.madeBy;
  const pipeline = catalog.pipelines?.find((one) => one.id === id);
  return (
    <section>
      <h2>Last run</h2>
      {kind === 'change_stream' ? (
        <p>
          There are no runs to show: no pipeline makes this table. Another program brings each change of the
          database here.
        </p>
      ) : !has('orchestrator') ? (
        <NoTool kind="orchestrator">when this table was last made, and whether that failed.</NoTool>
      ) : pipeline ? (
        <RunOfTable pipeline={pipeline} step={table.step} />
      ) : (
        <p className="notice">
          We cannot tell: {tool('orchestrator')} said nothing about the pipeline {id}.
        </p>
      )}
    </section>
  );
}

/** What a person must see first; undefined when there is nothing to look at. */
function attention({ run, late, failed, retrying }: Pipeline): Mark | undefined {
  if (failed || run?.state === 'failed') return 'failed';
  if (retrying) return 'retry';
  if (late) return 'late';
  if (run && run.state !== 'done') return run.state;
  return undefined;
}

function PipelineRow({ pipeline, mark, tables }: { pipeline: Pipeline; mark: Mark; tables: Table[] }) {
  const { failed, retrying, run } = pipeline;
  const hit = tables.filter(
    ({ step, layer }) => layer !== 'bronze' && step && ['failed', 'blocked', 'retry'].includes(step.state),
  );
  return (
    <li>
      <strong>{pipeline.id}</strong>
      <RunMark state={mark} />
      <small>
        {run ? times(run) : 'It has never run.'}
        <Notes pipeline={pipeline} />
        {failed && (
          <>
            {' '}
            Failed: <Steps names={failed} />.
          </>
        )}
        {retrying && (
          <>
            {' '}
            Tries again by itself: <Steps names={retrying} />.
          </>
        )}
        {hit.length > 0 && ' Not made in this run: '}
        {hit.map((table, index) => (
          <span key={table.id}>
            {index > 0 && ', '}
            <a href={`#table-${table.id}`}>{table.title}</a>
          </span>
        ))}
        {hit.length > 0 && '.'}
      </small>
    </li>
  );
}

const names = (pipelines: Pipeline[]) => pipelines.map(({ id }) => id).join(', ');

/** Home: the pipelines that failed, run now or are late; the others in one line per kind. */
export function PipelinesNow() {
  const { catalog, has, tables, tool } = usePortal();
  if (!catalog) return null;
  const all = catalog.pipelines ?? [];
  const known = all.filter(({ unknown }) => !unknown);
  const rows = known.flatMap((pipeline) => {
    const mark = attention(pipeline);
    return mark ? [{ pipeline, mark }] : [];
  });
  const quiet = known.filter((pipeline) => !attention(pipeline));
  const done = quiet.filter(({ run }) => run);
  const never = quiet.filter(({ run }) => !run);
  const unknown = all.filter((pipeline) => pipeline.unknown);
  const off = known.filter(({ paused }) => paused);
  return (
    <section>
      <h2>Runs of the pipelines</h2>
      {!has('orchestrator') ? (
        <NoTool kind="orchestrator">which pipelines failed, and which run now.</NoTool>
      ) : (
        <>
          <ul className="rows">
            {rows.map(({ pipeline, mark }) => (
              <PipelineRow
                key={pipeline.id}
                pipeline={pipeline}
                mark={mark}
                tables={[...tables.values()].filter(({ madeBy }) => madeBy?.pipeline === pipeline.id)}
              />
            ))}
          </ul>
          {all.length === 0 && <p>{tool('orchestrator')} has no pipelines.</p>}
          {done.length > 0 && <p>The last run succeeded: {names(done)}.</p>}
          {never.length > 0 && <p>Never ran: {names(never)}.</p>}
          {off.length > 0 && <p>Switched off, so no run starts by itself: {names(off)}.</p>}
          {unknown.map(({ id, unknown: why }) => (
            <p key={id}>
              We cannot tell for {id}: {why}
            </p>
          ))}
        </>
      )}
    </section>
  );
}
