/**
 * Serialises rendered DOM for a render-pin test: the markup a split must leave unchanged.
 * Scoped-style hashes (`svelte-abc123`) change when a component is split and carry no
 * rendering, so they are dropped, as are Svelte's empty anchor comments. Random modal ids and formatted dates follow
 * the host and the run, so they are masked. Imports no app module.
 */
export function pinHtml(root: Element): string {
  const html = root.innerHTML
    .replace(/<!---->|<!--\s*-->/g, '')
    .replace(/\s*\bsvelte-[a-z0-9]+\b/g, '')
    .replace(/\sclass=""/g, '')
    .replace(/(modal-title-)[a-z0-9]{6,}/g, '$1<id>')
    .replace(/\d{1,2}\/\d{1,2}\/\d{4}, \d{1,2}:\d{2}:\d{2} [AP]M/g, '<date>')
    .replace(/>\s+</g, '><')
    .replace(/\s{2,}/g, ' ');
  return html.replace(/></g, '>\n<');
}
