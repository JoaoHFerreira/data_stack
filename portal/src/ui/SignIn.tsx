import { useCallback, useEffect, useState } from 'react';
import { askServer } from '../connection';

interface Me {
  person: { name: string } | null;
  /** Why signing in did not work, once. The server wrote it, and never the provider. */
  problem?: string;
}

/** Who is there. Null: nobody asked yet, or signing in is not connected. */
export function useMe(connected: boolean) {
  const [me, setMe] = useState<Me | null>(null);
  const [problem, setProblem] = useState('');
  const ask = useCallback((path: string, body?: string) => {
    askServer<Me>(path, body).then(
      (answer) => {
        setMe(answer);
        // A second question gets no problem, and must not wipe the first answer.
        if (answer.problem || body) setProblem(answer.problem ?? '');
      },
      (error: Error) => setProblem(error.message),
    );
  }, []);
  useEffect(() => {
    if (connected) ask('api/sign_in/me');
  }, [connected, ask]);
  return { me, problem, signOut: () => ask('api/sign_in/end', '{}') };
}

export function Who({ me, signOut }: Pick<ReturnType<typeof useMe>, 'me' | 'signOut'>) {
  if (!me) return null;
  return (
    <p className="who">
      {me.person ? (
        <>
          <span>{me.person.name}</span>
          <button type="button" className="link" onClick={signOut}>
            Sign out
          </button>
        </>
      ) : (
        // A page of the server, not of this portal: it sends the browser to the provider.
        <a href="api/sign_in/start">Sign in</a>
      )}
    </p>
  );
}

/** What nobody may think: that signing in keeps others out. */
export function SignInMeaning({ me }: Pick<ReturnType<typeof useMe>, 'me'>) {
  if (!me) return null;
  return (
    <p>
      Signing in shows your name. It does not protect anything yet.
      {me.person &&
        ' Signing out here does not sign you out where you signed in: the next time you may come in without a password.'}
    </p>
  );
}
