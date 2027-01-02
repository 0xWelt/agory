import { useState } from 'react';

export function ProtectedValue({ label, value }: { label: string; value: string }) {
  const [visible, toggle] = useState(false),
    [notice, report] = useState('');
  return (
    <div className="protected">
      <small>{label}</small>
      <code>{visible ? value : '••••••••' + (label === 'API Key' ? value.slice(-4) : '')}</code>
      <button type="button" onClick={() => toggle(!visible)}>
        {visible ? '隐藏' : '显示'}
      </button>
      <button
        type="button"
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(value);
            report('已复制');
          } catch {
            report('请显示后手动复制');
          }
        }}
      >
        复制
      </button>
      <small role="status">{notice}</small>
    </div>
  );
}
