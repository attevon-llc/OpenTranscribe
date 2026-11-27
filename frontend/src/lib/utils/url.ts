/**
 * Builds the Flower (Celery monitoring) dashboard link. Flower is served under a path prefix
 * on the same origin as the app.
 *
 * The link is always same-origin: the Vite dev proxy and nginx attach Flower's basic-auth
 * header server-side, so the browser never handles Flower credentials.
 * `VITE_FLOWER_URL_PREFIX` has to equal the backend's `FLOWER_URL_PREFIX`.
 *
 * @returns `<origin>/<prefix>/` (prefix defaults to `flower`), or `''` when there is no window (SSR).
 */
export const getFlowerUrl = (): string => {
  if (typeof window === 'undefined') return '';

  const prefix = (import.meta.env.VITE_FLOWER_URL_PREFIX || 'flower').replace(/^\/+|\/+$/g, '');
  return `${window.location.origin}/${prefix}/`;
};
