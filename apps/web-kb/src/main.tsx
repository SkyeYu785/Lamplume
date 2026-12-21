import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { initTheme } from '@shared/theme';
import App from './App';
import '@shared/styles.css';
import './console.css';

initTheme();

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
