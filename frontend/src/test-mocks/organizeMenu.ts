import { fireEvent, render, screen } from '@testing-library/svelte';

type Toolbar = Parameters<typeof render>[0];

/** Mounts the gallery selection toolbar over `files` and opens its Organize menu. */
export async function openOrganizeMenu(toolbar: Toolbar, files: readonly object[] = []) {
  render(toolbar, { props: { files: files as never } });
  await fireEvent.click(
    screen.getByTitle('Add to collection or export transcripts for selected files')
  );
}
