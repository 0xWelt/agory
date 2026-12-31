import { expect, test } from 'vite-plus/test';
import config from '../vite.config';

test('session requests and websocket upgrades retain the browser host in development', () => {
  const proxy = config.server?.proxy;
  expect(proxy?.['/api']).toMatchObject({ changeOrigin: false });
  expect(proxy?.['/ws']).toMatchObject({ changeOrigin: false, ws: true, rewriteWsOrigin: false });
});
