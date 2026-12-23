import { useState } from 'react';
import { SampleWorld, usePortal } from '../state';
import { type PortalRequest, type RequestKind, STAGES } from '../types';
import { showDay } from '../ui/format';
import { Proposals } from '../ui/Proposals';
import { Empty } from '../ui/parts';

const KINDS: Record<RequestKind, string> = {
  pipeline: 'Pipeline',
  gold: 'Gold table',
  api: 'Data API',
  table: 'Missing data',
  access: 'Access',
};

function result({ kind, tables, api, table }: PortalRequest): [string, string] | null {
  if (kind === 'access' && table) return [`#table-${table}`, 'Open the table'];
  if (api) return [`#lineage-${api.id}`, 'See the API'];
  const last = tables?.at(-1);
  return last ? [`#table-${last.id}`, 'Open the table'] : null;
}

function Item({ request, first }: { request: PortalRequest; first: boolean }) {
  const { advance, cancel } = usePortal();
  const [sure, setSure] = useState(false);
  const now = STAGES.indexOf(request.stage);
  const done = request.stage === 'Ready';
  const link = result(request);
  return (
    <li>
      <details open={first}>
        <summary>
          <strong>{request.title}</strong>
          <span>{request.stage}</span>
          <small>
            {KINDS[request.kind]}, sent {showDay(request.sent)}
            {request.sample && ', sample'}
          </small>
        </summary>
        <ol className="stages">
          {STAGES.map((stage, index) => (
            <li
              key={stage}
              className={index <= now ? 'done' : ''}
              aria-current={index === now ? 'step' : undefined}
            >
              {stage}
            </li>
          ))}
        </ol>
        <div className="pair">
          <ul className="summary">
            {request.detail.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          {request.checks && (
            <ul className="checks">
              {request.checks.map((check) => (
                <li key={check.text} className={check.ok ? '' : 'warn'}>
                  {check.text}
                  {!check.ok && <small>Not yet: a person looks at this</small>}
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="buttons">
          {link && (
            <a className="button" href={link[0]}>
              {link[1]}
            </a>
          )}
          {!done && (
            <button type="button" onClick={() => advance(request.id)}>
              Preview: move to “{STAGES[now + 1]}”
            </button>
          )}
          {!done &&
            (sure ? (
              <button type="button" onClick={() => cancel(request.id)}>
                Yes, cancel this request
              </button>
            ) : (
              <button type="button" className="link" onClick={() => setSure(true)}>
                Cancel request
              </button>
            ))}
        </div>
      </details>
    </li>
  );
}

function SampleRequests() {
  const { requests } = usePortal();
  return (
    <>
      {requests.length === 0 && (
        <Empty>
          You have not asked for anything. <a href="#create">Create something</a>
        </Empty>
      )}
      <ul className="requests">
        {requests.map((request, index) => (
          <Item key={request.id} request={request} first={index === 0} />
        ))}
      </ul>
    </>
  );
}

const Head = () => (
  <header className="head">
    <h1>Requests</h1>
    <p>The portal checks each request first. Then the owner of the data decides.</p>
  </header>
);

export const Requests = () => (
  <div className="page">
    <Head />
    <SampleRequests />
  </div>
);

/** With a tool that receives requests: the real ones first, and then the sample, which nobody receives. */
export const RealRequests = () => (
  <div className="page">
    <Head />
    <Proposals />
    <section aria-labelledby="sample-requests">
      <h2 id="sample-requests">Sample requests</h2>
      <p className="sample inside" role="note">
        <strong>Sample.</strong> These are not real. They are in this browser only, and nobody receives them.
      </p>
      <SampleWorld>
        <SampleRequests />
      </SampleWorld>
    </section>
  </div>
);
