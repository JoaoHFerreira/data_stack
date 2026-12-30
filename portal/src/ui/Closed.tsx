import { People } from '../pages/People';
import { SignInMeaning, useMe, Who } from './SignIn';

/** Nobody is signed in, or somebody without a role that shows tables. An admin can still give roles here. */
export function Closed({ reason, onRetry }: { reason: string; onRetry: () => void }) {
  const { me, problem, again, signOut } = useMe(true, onRetry);
  return (
    <>
      <header className="top">
        <strong className="brand">Data portal</strong>
        <Who me={me} signOut={signOut} keeps />
      </header>
      <main>
        <div className="page">
          <header className="head">
            <h1>{me?.person ? 'No tables to show' : 'Sign in to see the data'}</h1>
            <p>{reason}</p>
          </header>
          {problem && (
            <p className="notice" role="alert">
              {problem}
            </p>
          )}
          {me?.person && (
            <div className="buttons">
              <button type="button" className="main" onClick={onRetry}>
                Try again
              </button>
            </div>
          )}
        </div>
        {me?.person && <People person={me.person} changed={again} />}
      </main>
      <footer>
        <SignInMeaning me={me} keeps />
      </footer>
    </>
  );
}
