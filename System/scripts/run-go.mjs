import { existsSync } from 'node:fs';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const portable = path.join(root, '.tools', 'go', 'bin', process.platform === 'win32' ? 'go.exe' : 'go');
const executable = process.env.DOTGER_GO || (existsSync(portable) ? portable : 'go');
const child = spawn(executable, process.argv.slice(2), {
  cwd: root,
  stdio: 'inherit',
  shell: false,
  env: { ...process.env, GOTOOLCHAIN: 'local' },
});
child.once('error', (error) => {
  process.stderr.write(`Go toolchain unavailable: ${error.message}\nRun scripts/bootstrap-go.ps1 on Windows or install the pinned Go version.\n`);
  process.exitCode = 1;
});
child.once('exit', (code) => { process.exitCode = code ?? 1; });
