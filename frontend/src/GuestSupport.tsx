import { useState } from 'react';
import { Welcome } from './conversation/Welcome';

const handbook = [
  { section: 'Shipping and delivery', terms: /\b(ship\w*|deliver\w*|international|domestic|parcel)\b/gi,
    passage: 'Standard shipping takes 3 to 5 business days domestically and 7 to 14 business days internationally.' },
  { section: 'Returns and refunds', terms: /\b(return\w*|refund\w*|exchange\w*)\b/gi,
    passage: 'Request a return within 30 days of delivery. Keep your order number and the original packaging.' },
  { section: 'Account access', terms: /\b(password|reset|login|sign-in)\b/gi,
    passage: 'Select Forgot password on the sign-in page and follow the reset link sent to your registered email address.' },
  { section: 'Payment issues', terms: /\b(payment|declined|card|billing)\b/gi,
    passage: 'Check your billing address and card details, then try again. If the payment is declined again, contact your card issuer.' },
];

export function GuestSupport() {
  const [question, setQuestion] = useState('');
  const [submitted, setSubmitted] = useState('');
  const matches = handbook.map(entry => ({entry, score: new Set(submitted.toLowerCase().match(entry.terms)).size}))
    .filter(hit => hit.score > 0).sort((a, b) => b.score - a.score);
  return <main style={{maxWidth: 740, margin: 'auto', padding: '32px 20px'}}>
    <header><strong>NexaAssist</strong> · Public support demo</header>
    <p>Explore the sample support handbook. Guest questions stay in this browser.</p>
    <Welcome guest onPrompt={setQuestion} />
    <form onSubmit={event => {event.preventDefault(); setSubmitted(question.trim());}}>
      <label htmlFor="guest-question">Your question</label>
      <textarea id="guest-question" rows={2} maxLength={1000} style={{display:'block', width:'100%', padding:12, margin:'8px 0'}}
        value={question} onChange={event => setQuestion(event.target.value)} />
      <button className="button button--primary" disabled={!question.trim()}>Ask the handbook</button>
    </form>
    <section aria-live="polite">{submitted && <>
      <h3>{submitted}</h3>
      {matches.length ? matches.filter(hit => hit.score === matches[0].score).map(({entry}) =>
        <article key={entry.section}><p>{entry.passage}</p><small>Source · Support handbook / {entry.section}</small></article>)
        : <p>The sample handbook has no matching passage. Try shipping, refunds, password resets, or payments.</p>}
    </>}</section>
    <p><a href="?workspace=1">Open connected workspace</a> · <a href="?evaluation=1">Engineering evaluation</a></p>
  </main>;
}
