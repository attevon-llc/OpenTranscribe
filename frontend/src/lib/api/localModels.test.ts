import { describe, it, expect, vi, beforeEach } from 'vitest';

const mockInstance = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('$lib/axios', () => ({ default: mockInstance }));

import {
  cancelLocalModelInstall,
  getLocalModelCatalog,
  installLocalModel,
  uninstallLocalModel,
} from './localModels';

beforeEach(() => vi.clearAllMocks());

describe('local model library client', () => {
  it('reads the catalog from /admin/local-models', async () => {
    const doc = {
      models: [],
      engine_reachable: true,
      installing: null,
      active_model: 'x',
    };
    mockInstance.get.mockResolvedValue({ data: doc });
    await expect(getLocalModelCatalog()).resolves.toEqual(doc);
    expect(mockInstance.get).toHaveBeenCalledWith('/admin/local-models');
  });

  it('installs with exactly {model_id}', async () => {
    const state = { model_id: 'tiny.en', status: 'pulling' };
    mockInstance.post.mockResolvedValue({ data: state });
    await expect(installLocalModel('tiny.en')).resolves.toEqual(state);
    expect(mockInstance.post).toHaveBeenCalledWith('/admin/local-models/install', {
      model_id: 'tiny.en',
    });
  });

  it('sends the acknowledged licence of a restricted model', async () => {
    const state = { model_id: 'crisper', status: 'pulling' };
    mockInstance.post.mockResolvedValue({ data: state });
    await expect(installLocalModel('crisper', 'CC-BY-NC-4.0')).resolves.toEqual(state);
    expect(mockInstance.post).toHaveBeenCalledWith('/admin/local-models/install', {
      model_id: 'crisper',
      acknowledged_licence_id: 'CC-BY-NC-4.0',
    });
  });

  it('cancels the install of one model', async () => {
    const reply = { model_id: 'tiny.en', cancelled: true };
    mockInstance.post.mockResolvedValue({ data: reply });
    await expect(cancelLocalModelInstall('tiny.en')).resolves.toEqual(reply);
    expect(mockInstance.post).toHaveBeenCalledWith('/admin/local-models/install/cancel', {
      model_id: 'tiny.en',
    });
  });

  it('removes one installed model', async () => {
    const reply = { model_id: 'tiny.en', removed: true };
    mockInstance.post.mockResolvedValue({ data: reply });
    await expect(uninstallLocalModel('tiny.en')).resolves.toEqual(reply);
    expect(mockInstance.post).toHaveBeenCalledWith('/admin/local-models/uninstall', {
      model_id: 'tiny.en',
    });
  });
});
