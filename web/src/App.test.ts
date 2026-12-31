import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { expect, test } from 'vite-plus/test';
import { App } from './App';

test('shows the development state before connecting', () => {
  const html = renderToStaticMarkup(createElement(App));
  expect(html).toContain('Checking API');
  expect(html).toContain('Trading is not available yet.');
});
