import '@fontsource-variable/hanken-grotesk/wght.css';
import './style.css';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { PortalProvider } from './state';

const root = document.getElementById('root');
if (!root) throw new Error('No element with id root');
createRoot(root).render(
  <StrictMode>
    <PortalProvider>
      <App />
    </PortalProvider>
  </StrictMode>,
);
