import { useState } from 'react';
import { askServer } from '../connection';
import { go, usePortal } from '../state';
import type { BringIn, BuildGold, GiveData, Preview, Proposal } from '../types';
import { useAnswer, Waiting } from './Answer';
import { count } from './format';
import { Code } from './parts';

/** The files of a request, checked by the server, and the way to send them. `ready`: the person is at the last step. */
export function useSending(
  request: BringIn | BuildGold | GiveData | undefined,
  ready: boolean,
  onSent: () => void,
) {
  const { proposed } = usePortal();
  const preview = useAnswer<Preview>(ready && request ? 'api/code_host/preview' : null, request);
  const [sending, setSending] = useState(false);
  const [refused, setRefused] = useState('');
  const send = async () => {
    setSending(true);
    setRefused('');
    try {
      const proposal = await askServer<Proposal>('api/code_host/propose', JSON.stringify(request));
      onSent();
      proposed(proposal);
      go('requests');
    } catch (error) {
      setRefused((error as Error).message);
    }
    setSending(false);
  };
  const off = sending || !preview.value || preview.value.problems.length > 0;
  return { preview, sending, refused, send, off };
}
type Sending = ReturnType<typeof useSending>;

const Files = ({ files }: Pick<Preview, 'files'>) => (
  <section aria-label="New files" className="files">
    <h3>{count(files.length, 'new file')}</h3>
    {files.map(({ path, content }) => (
      <details key={path}>
        <summary>
          <code>{path}</code>
        </summary>
        <Code>{content}</Code>
      </details>
    ))}
  </section>
);

/** The last step: what will be made, what is wrong with it, and what happens after sending. */
export function SendRequest({ state, after }: { state: Sending; after?: string }) {
  const { tool } = usePortal();
  const { preview, sending, refused } = state;
  if (!preview.value)
    return <Waiting answer={preview} text="The files are made and checked. One moment..." />;
  const { files, problems, warnings = [] } = preview.value;
  return (
    <>
      <Files files={files} />
      {problems.length > 0 ? (
        <div role="alert">
          <p className="problem">These files have a mistake, so they cannot be sent.</p>
          <ul className="summary">
            {problems.map((problem) => (
              <li key={problem}>{problem}</li>
            ))}
          </ul>
        </div>
      ) : (
        <>
          {warnings.map((warning) => (
            <p key={warning} className="notice warn">
              {warning}
            </p>
          ))}
          <h3>What happens when you send it</h3>
          <ul className="summary">
            <li>The files go on a new branch in {tool('code_host')}. Nothing changes on the main branch.</li>
            <li>The portal tells nobody. Ask somebody of the data team to look at the branch.</li>
            <li>
              {after ??
                'That person reviews the files, merges them, and switches the new pipeline on once. The table appears under Data after the merge, and has rows after its first run.'}
            </li>
          </ul>
        </>
      )}
      {sending && <p role="status">Sending...</p>}
      {refused && (
        <p className="problem" role="alert">
          Not sent. {refused} Your choices are still here.
        </p>
      )}
    </>
  );
}
