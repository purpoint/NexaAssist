import { useState } from 'react';

import development from './data/final-development.json';
import heldOut from './data/final-held-out.json';
import './evaluation.css';

type Ratio = { numerator: number; denominator: number; value: number | null };
type Latency = { p50_ms: number | null; p95_ms: number | null };
type Trace = { name: string; kind: string; status: string; duration_ms: number };
type Scores = { queries: number; hit: Ratio; recall: number; mrr: number };
type Failure = {
  id: string;
  category: string;
  intent: string;
  expected: string[];
  ranked: string[];
  recall: number;
  error: string | null;
};
type Retrieval = Scores & {
  latency: Latency;
  by_category: Record<string, Scores>;
  failures: Failure[];
};
type ProviderReport = {
  version: number;
  mode: 'provider';
  split: string;
  model: string;
  intent: {
    accuracy: Ratio;
    macro_f1: number;
    by_intent: Record<string, { support: number; f1: number }>;
  };
  usage: {
    input_tokens: number;
    output_tokens: number;
    reported_calls: number;
    completed_calls: number;
    estimated_cost_usd: string | null;
  };
  latency: Latency;
  failures: { id: string; expected: string; actual: string | null; error: string | null }[];
  traces: Trace[];
};

const methods = { lexical: 'Lexical hashing', semantic: 'BGE semantic', hybrid: 'RRF hybrid' };
const checkNames: Record<string, string> = {
  policy: 'Policy compliance',
  escalation: 'Escalation accuracy',
  citation: 'Citation contract',
  tool: 'Tool outcome accuracy',
};

const percent = (value: number | null) => value === null ? 'Unavailable' : `${(100 * value).toFixed(1)}%`;
const time = (value: number | null) => value === null ? 'Unavailable' : `${value.toFixed(3)} ms`;
const count = ({ numerator, denominator }: Ratio) => `${numerator}/${denominator}`;

function TraceTable({ traces }: { traces: Trace[] }) {
  if (!traces.length) return <p>No recorded spans in this report.</p>;
  return <div className="evaluation-scroll"><table>
    <thead><tr><th>Span</th><th>Kind</th><th>Status</th><th>Duration</th></tr></thead>
    <tbody>{traces.map((trace, index) => <tr key={index}>
      <td><code>{trace.name}</code></td><td>{trace.kind}</td><td>{trace.status}</td>
      <td>{time(trace.duration_ms)}</td>
    </tr>)}</tbody>
  </table></div>;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0;
}

function nullableString(value: unknown): boolean {
  return value === null || typeof value === 'string';
}

function parseProvider(text: string): ProviderReport {
  const report: unknown = JSON.parse(text);
  if (!isRecord(report) || report.version !== 1 || report.mode !== 'provider'
      || typeof report.model !== 'string' || typeof report.split !== 'string') throw new Error();
  const { intent, usage, latency, failures, traces } = report;
  if (!isRecord(intent) || !isRecord(usage) || !isRecord(latency)
      || !Array.isArray(failures) || !Array.isArray(traces)) throw new Error();
  const { accuracy, by_intent: labels } = intent;
  if (!isRecord(accuracy) || !isNumber(accuracy.numerator) || !isNumber(accuracy.denominator)
      || !isNumber(accuracy.value) || !isNumber(intent.macro_f1) || !isRecord(labels)
      || !Object.values(labels).every(label => isRecord(label) && isNumber(label.support) && isNumber(label.f1))
      || ![usage.input_tokens, usage.output_tokens, usage.reported_calls, usage.completed_calls].every(isNumber)
      || !nullableString(usage.estimated_cost_usd)
      || ![latency.p50_ms, latency.p95_ms].every(value => value === null || isNumber(value))
      || !failures.every(row => isRecord(row) && typeof row.id === 'string'
           && typeof row.expected === 'string' && nullableString(row.actual) && nullableString(row.error))
      || !traces.every(row => isRecord(row) && typeof row.name === 'string' && typeof row.kind === 'string'
           && typeof row.status === 'string' && isNumber(row.duration_ms))) throw new Error();
  return report as ProviderReport;
}

export function EvaluationDashboard() {
  const [split, setSplit] = useState<'development' | 'held-out'>('held-out');
  const [method, setMethod] = useState<keyof typeof methods>('lexical');
  const [provider, setProvider] = useState<ProviderReport | null>(null);
  const [importError, setImportError] = useState('');
  const data = split === 'development' ? development : heldOut;
  const retrieval: Record<keyof typeof methods, Retrieval> = data.retrieval;
  const compare = retrieval[method];
  const bestRecall = Math.max(...Object.values(retrieval).map(row => row.recall));

  async function importReport(file: File) {
    try {
      if (file.size > 2_000_000) throw new Error();
      setProvider(parseProvider(await file.text()));
      setImportError('');
    } catch {
      setProvider(null);
      setImportError('Choose a version 1 provider JSON report produced by the benchmark.');
    }
  }

  return <main className="evaluation">
    <nav aria-label="NexaAssist">
      <a href="?">Support handbook</a><a href="?workspace=1">Connected workspace</a>
    </nav>
    <header>
      <p className="evaluation-subtitle">NexaAssist engineering</p>
      <h1>Evaluation dashboard</h1>
      <p>Recorded offline benchmarks on synthetic support requests.</p>
    </header>
    <div className="evaluation-controls">
      <label>Dataset split
        <select value={split} onChange={event => setSplit(event.target.value === 'development' ? 'development' : 'held-out')}>
          <option value="held-out">Held-out</option><option value="development">Development</option>
        </select>
      </label>
      <span>Dataset SHA-256 <code title={data.dataset_sha256}>{data.dataset_sha256.slice(0, 12)}</code></span>
    </div>
    <div className="evaluation-cards">
      <article><span>Support cases</span><strong>{data.cases}</strong></article>
      <article><span>Retrieval queries</span><strong>{compare.queries}</strong></article>
      <article><span>Best Recall@{data.k}</span><strong>{percent(bestRecall)}</strong></article>
      <article><span>Policy compliance</span><strong>{count(data.checks.policy)}</strong></article>
    </div>
    <section>
      <h2>Retrieval comparison</h2>
      <p>Exact cosine search. Latency includes query embedding and ranking on the benchmark machine.</p>
      <div className="evaluation-scroll"><table>
        <thead><tr><th>Method</th><th>Hit@{data.k}</th><th>Recall@{data.k}</th><th>MRR@{data.k}</th><th>p50</th><th>p95</th></tr></thead>
        <tbody>{(Object.keys(methods) as (keyof typeof methods)[]).map(key => {
          const row = retrieval[key];
          return <tr key={key}>
            <th scope="row">{methods[key]}</th><td>{percent(row.hit.value)}</td>
            <td><meter min={0} max={1} value={row.recall} aria-label={`${methods[key]} recall`} /> {percent(row.recall)}</td>
            <td>{row.mrr.toFixed(3)}</td><td>{time(row.latency.p50_ms)}</td><td>{time(row.latency.p95_ms)}</td>
          </tr>;
        })}</tbody>
      </table></div>
      <div className="evaluation-controls"><label>Inspect retrieval method
        <select value={method} onChange={event => setMethod(event.target.value as keyof typeof methods)}>
          {Object.entries(methods).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </select>
      </label></div>
      <div className="evaluation-scroll"><table>
        <thead><tr><th>Category</th><th>Queries</th><th>Hit@{data.k}</th><th>Recall@{data.k}</th><th>MRR@{data.k}</th></tr></thead>
        <tbody>{Object.entries(compare.by_category).map(([category, row]) => <tr key={category}>
          <th scope="row">{category}</th><td>{row.queries}</td><td>{percent(row.hit.value)}</td>
          <td>{percent(row.recall)}</td><td>{row.mrr.toFixed(3)}</td>
        </tr>)}</tbody>
      </table></div>
      <details open><summary>Failed or incomplete retrieval cases ({compare.failures.length})</summary>
        {compare.failures.length ? <div className="evaluation-scroll"><table>
          <thead><tr><th>Case</th><th>Category</th><th>Missing passages</th><th>Ranked passages</th></tr></thead>
          <tbody>{compare.failures.map(row => <tr key={row.id}>
            <th scope="row"><code>{row.id}</code></th><td>{row.category}</td>
            <td>{row.expected.filter(id => !row.ranked.includes(id)).join(', ')}</td>
            <td>{row.ranked.join(', ') || row.error || 'None'}</td>
          </tr>)}</tbody>
        </table></div> : <p>All labeled passages were retrieved for this method and split.</p>}
      </details>
    </section>
    <section>
      <h2>Offline component checks</h2>
      <div className="evaluation-cards">{Object.entries(data.checks).map(([name, score]) =>
        <article key={name}><span>{checkNames[name]}</span><strong>{count(score)}</strong></article>)}</div>
      <p>Tool execution success {count(data.tool_execution)}. Rejections are deliberate negative cases.</p>
      <ul>{Object.entries(data.tool_outcomes).map(([name, total]) => <li key={name}>{name.replace(/_/g, ' ')} · {total}</li>)}</ul>
      {data.failures.length > 0 && <ul>{data.failures.map(failure => <li key={failure}>{failure}</li>)}</ul>}
      <details><summary>Sanitized execution traces ({data.traces.length})</summary><TraceTable traces={data.traces} /></details>
    </section>
    <section>
      <h2>Provider evaluation</h2>
      <p>Import a recorded provider run to view intent accuracy, latency, tokens and estimated cost. The dashboard sends no model requests.</p>
      <label className="evaluation-upload">Provider report (.json)
        <input type="file" accept=".json,application/json"
          onChange={event => { const file = event.target.files?.[0]; if (file) void importReport(file); }} />
      </label>
      {importError && <p role="alert">{importError}</p>}
      {provider ? <>
        <p>Recorded run · {provider.model} · {provider.split}</p>
        <div className="evaluation-cards">
          <article><span>Intent accuracy</span><strong>{count(provider.intent.accuracy)}</strong></article>
          <article><span>Macro F1</span><strong>{percent(provider.intent.macro_f1)}</strong></article>
          <article><span>p50 / p95</span><strong>{time(provider.latency.p50_ms)} / {time(provider.latency.p95_ms)}</strong></article>
          <article><span>Estimated cost</span><strong>{provider.usage.estimated_cost_usd === null ? 'Unavailable' : `$${provider.usage.estimated_cost_usd}`}</strong></article>
        </div>
        <p>{provider.usage.input_tokens.toLocaleString()} input / {provider.usage.output_tokens.toLocaleString()} output tokens reported across {provider.usage.reported_calls}/{provider.usage.completed_calls} completed calls.</p>
        <div className="evaluation-scroll"><table>
          <thead><tr><th>Intent</th><th>Labeled cases</th><th>F1</th></tr></thead>
          <tbody>{Object.entries(provider.intent.by_intent).map(([name, label]) => <tr key={name}>
            <th scope="row">{name.replace(/_/g, ' ')}</th><td>{label.support}</td><td>{percent(label.f1)}</td>
          </tr>)}</tbody>
        </table></div>
        <details><summary>Failed classifications ({provider.failures.length})</summary>
          <ul>{provider.failures.map(row => <li key={row.id}>{row.id} · expected {row.expected} · {row.actual ?? row.error ?? 'No classification'}</li>)}</ul>
        </details>
        <details><summary>Sanitized provider traces ({provider.traces.length})</summary><TraceTable traces={provider.traces} /></details>
      </> : <p>No provider measurements loaded.</p>}
    </section>
  </main>;
}
