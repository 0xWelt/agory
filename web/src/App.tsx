import { useEffect, useState } from 'react';

export function App() {
  const [status, setStatus] = useState('Checking API…');
  useEffect(() => {
    const request = new AbortController();
    fetch('/health', { signal: request.signal })
      .then(async (response) => {
        if (!response.ok || (await response.json()).status !== 'ok')
          throw new Error('Health check failed');
        setStatus('API online');
      })
      .catch(() => {
        if (!request.signal.aborted) setStatus('API unavailable');
      });
    return () => request.abort();
  }, []);
  return (
    <main className="mx-auto max-w-3xl px-8 py-24">
      <p className="font-mono text-sm text-teal-300" role="status">
        {status}
      </p>
      <h1 className="mt-6 text-6xl font-bold tracking-tight">Agory</h1>
      <p className="mt-4 text-slate-300">Virtual exchange · Development build</p>
      <p className="mt-2 text-slate-400">Trading is not available yet.</p>
    </main>
  );
}
