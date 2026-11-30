// @vitest-environment node

import { createServer as createHttpServer } from 'http';

import { createLogger, createServer } from 'vite';
import { afterEach, describe, expect, it, vi } from 'vitest';

import config from '../../vite.config';

afterEach(() => vi.restoreAllMocks());

describe('readiness proxy logging', () => {
  it('keeps startup refusals quiet while preserving errors and successful readiness', async () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
    const backend = createHttpServer((_request, response) => {
      response.setHeader('Content-Type', 'application/json');
      response.end(JSON.stringify({ ready: true }));
    });
    await new Promise<void>((resolve) => backend.listen(0, '127.0.0.1', resolve));
    const address = backend.address();
    if (!address || typeof address === 'string') {
      throw new Error('Synthetic backend did not get a TCP port');
    }
    await new Promise<void>((resolve) => backend.close(() => resolve()));

    const proxy = await createServer({
      ...config,
      configFile: false,
      envDir: false,
      plugins: [],
      optimizeDeps: { noDiscovery: true, include: [] },
      server: {
        host: '127.0.0.1',
        port: 0,
        hmr: false,
        watch: null,
        proxy: { '/api': { target: `http://localhost:${address.port}` } },
      },
    });
    try {
      await proxy.listen();
      const base = proxy.resolvedUrls?.local[0];
      expect(base).toBeTruthy();
      expect((await fetch(`${base}api/ready`)).status).toBe(500);
      expect(errors).not.toHaveBeenCalled();

      expect((await fetch(`${base}api/search`)).status).toBe(500);
      expect(errors).toHaveBeenCalledOnce();

      await new Promise<void>((resolve) => backend.listen(address.port, '127.0.0.1', resolve));
      expect(await (await fetch(`${base}api/ready`)).json()).toEqual({ ready: true });
    } finally {
      await proxy.close();
      if (backend.listening) {
        await new Promise<void>((resolve) => backend.close(() => resolve()));
      }
    }
  });

  it.each([
    ['ECONNRESET', '/api/ready'],
    ['ECONNREFUSED', '/api/ready-other'],
  ])('keeps %s visible for %s', (code, path) => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
    const logger = config.customLogger ?? createLogger();
    logger.error(`http proxy error: ${path}\nSynthetic stack`, {
      error: Object.assign(new Error('Synthetic proxy failure'), { code }),
    });
    expect(errors).toHaveBeenCalledOnce();
  });

  it('silences only aggregates consisting entirely of connection refusals', () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
    const logger = config.customLogger ?? createLogger();
    const refused = Object.assign(new Error('Synthetic refusal'), { code: 'ECONNREFUSED' });
    logger.error('http proxy error: /api/ready\nSynthetic stack', {
      error: Object.assign(new Error('Synthetic aggregate'), { errors: [refused, refused] }),
    });
    expect(errors).not.toHaveBeenCalled();
    logger.error('http proxy error: /api/ready\nSynthetic stack', {
      error: Object.assign(new Error('Synthetic aggregate'), {
        errors: [refused, new Error('Synthetic other failure')],
      }),
    });
    expect(errors).toHaveBeenCalledOnce();
  });
});
