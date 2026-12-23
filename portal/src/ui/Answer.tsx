import { useEffect, useState } from 'react';
import { askServer } from '../connection';
import type { Value } from '../types';

/** What the query engine says to a recipe. */
export interface Result {
  rows: Value[][];
  /** There are more rows than these. */
  more: boolean;
  sql: string;
}

export type Answer<T> = { value?: T; problem?: string };

/** Asks the server, again when the question changes. An older answer is never shown for a newer question.
 * `path` null: there is no question yet. */
export function useAnswer<T>(
  path: string | null,
  question?: unknown,
  wait = 0,
): Answer<T> & { again: () => void } {
  const [tries, setTries] = useState(0);
  const [answer, setAnswer] = useState<Answer<T> & { key?: string }>({});
  const body = JSON.stringify(question);
  const key = `${path} ${body} ${tries}`;
  useEffect(() => {
    if (path === null) return;
    const leaving = new AbortController();
    const timer = setTimeout(
      () =>
        askServer<T>(path, body, leaving.signal).then(
          (value) => setAnswer({ value, key }),
          (error: Error) => !leaving.signal.aborted && setAnswer({ problem: error.message, key }),
        ),
      wait,
    );
    // The server stops the query when the connection closes.
    return () => {
      clearTimeout(timer);
      leaving.abort();
    };
  }, [path, body, key, wait]);
  return { ...(answer.key === key ? answer : {}), again: () => setTries(tries + 1) };
}

export function Waiting({
  answer,
  text = 'Asking...',
}: {
  answer: Answer<unknown> & { again: () => void };
  text?: string;
}) {
  if (!answer.problem) return <p role="status">{text}</p>;
  return (
    <div role="alert">
      <p className="notice warn">{answer.problem}</p>
      <button type="button" onClick={answer.again}>
        Ask again
      </button>
    </div>
  );
}
