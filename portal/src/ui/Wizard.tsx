import { type ReactNode, useState } from 'react';

export interface Step {
  title: string;
  body: ReactNode;
  /** What is still missing, in words. Empty when the step is complete. */
  problem?: string | false;
}

interface Props {
  title: string;
  intro: string;
  steps: Step[];
  step: number;
  onStep: (step: number) => void;
  preview: ReactNode;
  previewTitle: string;
  sendLabel: string;
  onSend: () => void;
  /** Nothing can be sent now. The last step says why. */
  sendOff?: boolean;
  onReset: () => void;
}

/** One decision at a time on the left, the result so far on the right. */
export function Wizard({
  title,
  intro,
  steps,
  step: asked,
  onStep,
  preview,
  previewTitle,
  sendLabel,
  onSend,
  sendOff = false,
  onReset,
}: Props) {
  const [tried, setTried] = useState(false);
  // The first step that is not complete: nobody can jump over it. A stored draft can be past it, when the data
  // changed since.
  const firstOpen = steps.findIndex(({ problem }) => problem);
  const reachable = firstOpen < 0 ? steps.length - 1 : firstOpen;
  const step = Math.min(asked, reachable);
  const current = steps[step];
  if (!current) return null;
  const last = step === steps.length - 1;
  const move = (to: number) => {
    setTried(false);
    onStep(to);
    scrollTo({ top: 0 });
  };
  const next = () => {
    if (current.problem) setTried(true);
    else if (last) onSend();
    else move(step + 1);
  };
  return (
    <div className="page">
      <header className="head">
        <h1>{title}</h1>
        <p>{intro}</p>
      </header>
      <ol className="steps">
        {steps.map((item, index) => (
          <li key={item.title}>
            <button
              type="button"
              aria-current={index === step ? 'step' : undefined}
              disabled={index > reachable}
              onClick={() => move(index)}
            >
              <i aria-hidden="true">{index < step && !item.problem ? '✓' : index + 1}</i>
              {item.title}
            </button>
          </li>
        ))}
      </ol>
      <div className="split">
        <section aria-label={current.title}>
          {current.body}
          {tried && current.problem && (
            <p className="problem" role="alert">
              {current.problem}
            </p>
          )}
          <div className="buttons">
            {step > 0 && (
              <button type="button" onClick={() => move(step - 1)}>
                Back
              </button>
            )}
            <button type="button" className="main" onClick={next} disabled={last && sendOff}>
              {last ? sendLabel : 'Next'}
            </button>
            <button type="button" className="link" onClick={onReset}>
              Start again
            </button>
          </div>
        </section>
        <aside aria-label="Preview">
          <h2>{previewTitle}</h2>
          {preview}
        </aside>
      </div>
    </div>
  );
}
