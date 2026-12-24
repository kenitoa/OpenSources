export const byId = id => document.getElementById(id);

export function text(id, value) {
  const node = byId(id);
  if (node.textContent !== value) node.textContent = value;
}

export function download(blob, filename) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1500);
}
