import { usePortal } from '../state';
import type { Proposal } from '../types';
import { count, showTime } from './format';
import { Empty } from './parts';

const STATES: Record<Proposal['state'], [state: string, next: string]> = {
  waiting: ['Waits for a person', 'Somebody of the data team reviews this branch and merges it.'],
  accepted: [
    'In the platform',
    'A person merged it. The table has rows after somebody switched its pipeline on and it ran once.',
  ],
  refused: ['Refused', 'A person decided against it. Nothing was made.'],
};

function Item({ proposal, first }: { proposal: Proposal; first: boolean }) {
  const { tool } = usePortal();
  const [state, next] = STATES[proposal.state];
  return (
    <li>
      <details open={first}>
        <summary>
          <strong>{proposal.title}</strong>
          <span>{state}</span>
          <small>Sent {showTime(proposal.sent)}</small>
        </summary>
        <ul className="summary">
          <li>{next}</li>
          <li>
            Branch <code>{proposal.where}</code>
          </li>
          <li>
            {count(proposal.files.length, 'new file')}
            {proposal.files.map((file) => (
              <div key={file}>
                <code>{file}</code>
              </div>
            ))}
          </li>
        </ul>
        {proposal.link && (
          <div className="buttons">
            <a className="button" href={proposal.link} target="_blank" rel="noreferrer">
              Open in {tool('code_host')}
            </a>
          </div>
        )}
      </details>
    </li>
  );
}

/** The real requests: what this portal proposed, and what people did with it. */
export function Proposals() {
  const proposals = usePortal().catalog?.proposals ?? [];
  if (proposals.length === 0)
    return (
      <Empty>
        Nobody has asked for anything yet. <a href="#create">Create something</a>
      </Empty>
    );
  return (
    <ul className="requests">
      {proposals.map((proposal, index) => (
        <Item key={proposal.id} proposal={proposal} first={index === 0} />
      ))}
    </ul>
  );
}
