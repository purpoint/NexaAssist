import React from 'react';
import ReactDOM from 'react-dom/client';

import App from './App';
import { GuestSupport } from './GuestSupport';
import { useApiKey } from './auth/useApiKey';
import { EvaluationDashboard } from './evaluation/EvaluationDashboard';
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
  const query = new URLSearchParams(window.location.search);
  if (query.get('evaluation') === '1') return <EvaluationDashboard />;
  const workspace = query.get('workspace');
  return configured || workspace === '1' ? <App /> : <GuestSupport />;
}

ReactDOM.createRoot(container).render(
  <React.StrictMode>
    <Entry />
  </React.StrictMode>,
);
