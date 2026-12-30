import '@fontsource-variable/hanken-grotesk/wght.css';
import './style.css';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { Start } from './Start';

const root = document.getElementById('root');
if (!root) throw new Error('No element with id root');
createRoot(root).render(
  <StrictMode>
    <Start />
  </StrictMode>,
);
