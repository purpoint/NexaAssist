import React from 'react';
import ReactDOM from 'react-dom/client';

import App from './App';
import { GuestSupport } from './GuestSupport';
import { useApiKey } from './auth/useApiKey';
import './styles/tokens.css';
import './styles/base.css';
import './styles/shell.css';
import './styles/app.css';

const container = document.getElementById('root');

if (!container) {
  throw new Error('Root element #root not found in index.html');
}

function Entry() {
  const { configured } = useApiKey();
  const workspace = new URLSearchParams(window.location.search).get('workspace');
  return configured || workspace === '1' ? <App /> : <GuestSupport />;
}

ReactDOM.createRoot(container).render(
  <React.StrictMode>
    <Entry />
  </React.StrictMode>,
);
