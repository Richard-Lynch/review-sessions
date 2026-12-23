import type { Download } from '../ports/SessionsApi.ts';

/**
 * Saves `download` through a temporary link; the browser picks the type from the blob. The URL is
 * revoked a little later, not in the click's own tick, so the browser has started the download.
 */
export function save(
  download: Download,
  later: (done: () => void) => void = (done) => setTimeout(done, 60_000),
): void {
  const link = document.createElement('a');
  const url = URL.createObjectURL(download.blob);
  link.href = url;
  link.download = download.filename;
  link.click();
  later(() => {
    URL.revokeObjectURL(url);
  });
}
