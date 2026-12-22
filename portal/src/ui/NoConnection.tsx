export const NoConnection = ({ reason, onRetry }: { reason: string; onRetry: () => void }) => (
  <main>
    <div className="page">
      <header className="head">
        <h1>The data cannot be read now</h1>
        <p>{reason}</p>
      </header>
      <button type="button" className="main" onClick={onRetry}>
        Try again
      </button>
    </div>
  </main>
);
