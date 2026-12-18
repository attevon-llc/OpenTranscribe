/**
 * `UploadStepModel.svelte` had no test at all before #751, despite carrying the
 * one behaviour change in that issue with a real regression risk: the AI-summary
 * toggle's display polarity (issue plan §7.3). The component keeps `skipSummary`
 * as its wire-compatible prop (`false` = a summary IS generated) but presents a
 * positive `generateSummary` checkbox derived from it, so the checked state must
 * always be the OPPOSITE of `skipSummary`, and toggling it must round-trip.
 *
 * No `component.$on('change', …)` spy here: this codebase has no precedent for
 * asserting on a Svelte `createEventDispatcher` payload in a test (verified —
 * zero call sites), and Svelte 5's compiled component type has no callable
 * `$on` for a function component, so it doesn't type-check under `npm run
 * check` either. The round-trip is instead observed through the DOM: firing
 * `change` flips the internal `skipSummary`, which re-derives `generateSummary`,
 * which re-renders the checkbox's `checked` attribute — so asserting the
 * checkbox settles back to the state that implies the correct `skipSummary`
 * is an equivalent, DOM-only observation of the same behaviour.
 *
 * `$t` is mocked to return the raw key, which is what these tests assert on.
 *
 * The model picker renders read-only when the deployment owns the model choice
 * (`transcription.model_choice` off; the server ignores a requested model then).
 */
import { describe, it, expect, vi } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

// The picker reads the ASR catalog and status for its capability flags; a failed read is the
// documented "options without flags" path, so these tests state it rather than reach the network.
const asrApi = vi.hoisted(() => ({
  getProviders: vi.fn().mockRejectedValue(new Error('catalog not under test')),
  getStatus: vi.fn().mockRejectedValue(new Error('status not under test')),
}));
vi.mock('$lib/api/asrSettings', () => ({ ASRSettingsApi: asrApi }));

import UploadStepModel from './UploadStepModel.svelte';

function summaryCheckbox(container: HTMLElement) {
  return container.querySelector('[role="switch"]') as HTMLInputElement;
}

describe('UploadStepModel — AI summary toggle polarity (#751 item 3)', () => {
  it('defaults to CHECKED (summary generated) when skipSummary is false', () => {
    const { container } = render(UploadStepModel, { props: { skipSummary: false } });
    expect(summaryCheckbox(container).checked).toBe(true);
  });

  it('renders UNCHECKED when skipSummary is true', () => {
    const { container } = render(UploadStepModel, { props: { skipSummary: true } });
    expect(summaryCheckbox(container).checked).toBe(false);
  });

  it('unchecking the positive toggle settles back to unchecked (skipSummary flips to true)', async () => {
    const { container } = render(UploadStepModel, { props: { skipSummary: false } });
    const checkbox = summaryCheckbox(container);
    expect(checkbox.checked).toBe(true);

    checkbox.checked = false;
    await fireEvent.change(checkbox);

    // If the handler had NOT flipped `skipSummary` (the naive `bind:checked`
    // regression), the derived `generateSummary` would still be `true` and
    // Svelte would snap the checkbox back to checked on the next render.
    expect(checkbox.checked).toBe(false);
  });

  it('checking the positive toggle settles back to checked (skipSummary flips to false)', async () => {
    const { container } = render(UploadStepModel, { props: { skipSummary: true } });
    const checkbox = summaryCheckbox(container);
    expect(checkbox.checked).toBe(false);

    checkbox.checked = true;
    await fireEvent.change(checkbox);

    expect(checkbox.checked).toBe(true);
  });

  it('clicking the label text flips the switch', async () => {
    const { container, getByText } = render(UploadStepModel, { props: { skipSummary: false } });
    const sw = summaryCheckbox(container);
    expect(sw.checked).toBe(true);
    await fireEvent.click(getByText('upload.generateSummary'));
    expect(sw.checked).toBe(false);
  });

  it('the toggle label uses the positive copy key, not the retired negative one', () => {
    const { container } = render(UploadStepModel, { props: { skipSummary: false } });
    expect(container.textContent).toContain('upload.generateSummary');
    expect(container.textContent).toContain('upload.generateSummaryHint');
    expect(container.textContent).not.toContain('upload.skipSummary');
  });

  it('gives each model option one self-contained string, not a concatenated suffix (#751 item 2, #1220)', async () => {
    // The Fast option is offered only while the catalog lists its model as downloaded.
    const fast = { id: 'base', name: 'b', display_name: 'Base', downloaded: true };
    asrApi.getProviders.mockResolvedValueOnce({ providers: [{ id: 'local', models: [fast] }] });
    asrApi.getStatus.mockResolvedValueOnce({ deployment_mode: 'full', is_cloud_provider: false });
    const { container } = render(UploadStepModel, {
      props: { adminDefaultModel: 'large-v3-turbo' },
    });
    const texts = () => Array.from(container.querySelectorAll('option')).map((o) => o.textContent);
    await waitFor(() =>
      expect(texts().some((t) => t?.includes('uploader.fastProcessingOption'))).toBe(true)
    );
    const options = texts();
    expect(options.some((t) => t?.includes('uploader.highQualityOption'))).toBe(true);
    for (const text of options) {
      expect(text).not.toContain('Suffix');
      expect(text?.includes(' – ')).toBe(false);
    }
  });
});

describe('UploadStepModel', () => {
  it('offers the model select by default', () => {
    const { container } = render(UploadStepModel);
    expect(container.querySelector('#whisper-model-select')).not.toBeNull();
    expect(container.querySelector('[data-testid="model-managed"]')).toBeNull();
  });

  it('renders a read-only managed note when model choice is locked', () => {
    const { container } = render(UploadStepModel, { props: { modelChoiceEnabled: false } });
    expect(container.querySelector('#whisper-model-select')).toBeNull();
    expect(container.querySelector('[data-testid="model-managed"]')?.textContent).toBe(
      'uploader.modelManaged'
    );
  });
});
