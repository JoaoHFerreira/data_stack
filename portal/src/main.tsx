import '@fontsource-variable/hanken-grotesk/wght.css';
import './style.css';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { hasServer, readCatalog } from './connection';
import { PortalProvider } from './state';
import { NoConnection } from './ui/NoConnection';

const root = document.getElementById('root');
if (!root) throw new Error('No element with id root');
const page = createRoot(root);

async function start() {
  try {
    const catalog = hasServer() ? await readCatalog() : undefined;
    page.render(
      <StrictMode>
        <PortalProvider catalog={catalog}>
          <App />
        </PortalProvider>
      </StrictMode>,
    );
  } catch (error) {
    // Never the sample instead: somebody would take it for real.
    page.render(<NoConnection reason={(error as Error).message} onRetry={start} />);
  }
}
start();
