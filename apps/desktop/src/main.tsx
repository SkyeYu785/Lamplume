import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { initTheme } from '@shared/theme';
import App from './App';
import { ToastProvider } from './ui';
import './styles.css';

initTheme();

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ToastProvider>
      <App />
    </ToastProvider>
  </StrictMode>,
);
