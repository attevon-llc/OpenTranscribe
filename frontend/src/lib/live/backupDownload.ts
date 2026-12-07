/** Offers the browser's own recording of a lost session as a file (MDN: URL.createObjectURL). */
export function downloadBackup(backup: Blob, name: string): void {
  const url = URL.createObjectURL(backup);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
