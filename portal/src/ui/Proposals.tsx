import { useState } from 'react';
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

/** While it waits: how far the automatic checks are, when the tool can say it. */
const CHECKS: Record<NonNullable<Proposal['checks']>, [state: string, next: string]> = {
  running: [
    'Checks are running',
    'The automatic checks look at it now. Then somebody of the data team reviews it and merges it.',
  ],
  passed: [
    'Waits for a person',
    'All automatic checks passed. Somebody of the data team reviews it and merges it.',
  ],
  failed: [
    'A check failed',
    'It cannot go on like this. Ask somebody of the data team to look at it: they repair it, or close it.',
  ],
};
/** An API has no pipeline. */
const GIVEN = 'A person merged it. The API has a page under Data, and answers where somebody starts it.';
const isApi = ({ files }: Proposal) => files.every((file) => file.startsWith('analytics/apis/'));
const stateOf = ({ state, checks }: Proposal) =>
  state === 'waiting' && checks ? CHECKS[checks] : STATES[state];

function Item({ proposal, first }: { proposal: Proposal; first: boolean }) {
  const { tool } = usePortal();
  const [state, next] = stateOf(proposal);
  return (
    <li>
      <details open={first}>
        <summary>
          <strong>{proposal.title}</strong>
          <span>{state}</span>
          <small>Sent {showTime(proposal.sent)}</small>
        </summary>
        <ul className="summary">
          <li>{proposal.state === 'accepted' && isApi(proposal) ? GIVEN : next}</li>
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

function ReadAgain() {
  const { readAgain } = usePortal();
  const [reading, setReading] = useState(false);
  const [problem, setProblem] = useState('');
  const read = () => {
    setReading(true);
    setProblem('');
    readAgain()
      .catch((error: Error) => setProblem(error.message))
      .finally(() => setReading(false));
  };
  return (
    <div className="buttons">
      <button type="button" onClick={read} disabled={reading}>
        {reading ? 'Looking...' : 'Look again'}
      </button>
      {problem && (
        <p className="problem" role="alert">
          {problem} This is still what we saw before.
        </p>
      )}
    </div>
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
    <>
      <ul className="requests">
        {proposals.map((proposal, index) => (
          <Item key={proposal.id} proposal={proposal} first={index === 0} />
        ))}
      </ul>
      {proposals.some(({ state }) => state === 'waiting') && <ReadAgain />}
    </>
  );
}
