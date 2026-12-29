import { statSync } from 'node:fs';
import path from 'node:path';

export function resolveLocalDataDirectory(root, override = process.env.DOTGER_DATA_DIR) {
  if (override) return path.resolve(root, override);

  const workspace = path.dirname(root);
  const hasWorkspaceLayout = path.basename(root) === 'System' &&
    ['Apps', 'Users', 'Storage'].every(name =>
      statSync(path.join(workspace, name), { throwIfNoEntry: false })?.isDirectory());

  return hasWorkspaceLayout ? path.join(workspace, 'Users', 'local') : path.join(root, '.runtime', 'local');
}
