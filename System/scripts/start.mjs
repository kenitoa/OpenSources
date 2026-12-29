import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, openSync, closeSync, realpathSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { resolveLocalDataDirectory } from './local-data.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const platform = process.platform === 'win32' ? 'windows' : 'linux';
const suffix = process.platform === 'win32' ? '.exe' : '';
const release = process.env.DOTGER_RELEASE_DIR ? path.resolve(root, process.env.DOTGER_RELEASE_DIR) : undefined;
if (release && (path.relative(root, release).startsWith('..') || path.isAbsolute(path.relative(root, release)))) throw new Error('Release directory must stay inside the workspace.');
const bin = path.join(release || path.join(root, 'artifacts'), 'bin', `${platform}-amd64`);
const web = release ? path.join(release, 'web') : path.join(root, 'apps/web/dist');
if (!existsSync(path.join(web, 'index.html'))) throw new Error('Built web application is missing.');
const webDirectory = realpathSync.native(web);
for (const name of ['dotger-control', 'dotger-hostd']) {
  if (!existsSync(path.join(bin, name + suffix))) throw new Error('Run npm run build before starting Dotger.');
}
const data = resolveLocalDataDirectory(root);
mkdirSync(data, { recursive: true, mode: 0o700 });
// This launcher intentionally supports only loopback development transport.
// Installed Linux services use SO_PEERCRED over the protected Unix socket.
const token = path.join(data, 'config/broker.token');
const children = [];
let stopping = false;
function start(name, args) {
  const logPath = path.join(data, `${name}.log`);
  const fd = openSync(logPath, 'a', 0o600);
  const child = spawn(path.join(bin, name + suffix), args, { cwd: root, stdio: ['ignore', fd, fd], shell: false, windowsHide: true });
  closeSync(fd);
  children.push(child);
  child.once('error', error => { console.error(error.message); stop(1); });
  child.once('exit', code => { if (!stopping) { console.error(`${name} exited (${code}); inspect ${logPath}`); stop(code || 1); } });
}
function stop(code = 0) {
  if (stopping) return;
  stopping = true;
  for (const child of children) if (child.exitCode === null) child.kill('SIGTERM');
  process.exitCode = code;
}
process.on('SIGINT', () => stop());
process.on('SIGTERM', () => stop());
start('dotger-hostd', ['--dev-listen', '127.0.0.1:9812', '--token-file', token, '--data-dir', path.join(data, 'hostd'), '--docker-socket', process.env.DOTGER_DOCKER_SOCKET || '/var/run/docker.sock']);
// hostd writes its token before binding the listener. Wait for the actual health
// endpoint, rather than assuming a fixed startup delay is sufficient.
let healthy = false;
for (let attempt = 0; attempt < 100 && !stopping; attempt++) {
  try { const response = await fetch('http://127.0.0.1:9812/healthz', { signal: AbortSignal.timeout(500) }); healthy = response.ok && existsSync(token); } catch { /* startup pending */ }
  if (healthy) break;
  await new Promise(resolve => setTimeout(resolve, 100));
}
if (!healthy) {
  stop(1);
  throw new Error(`Broker did not become ready; inspect ${path.join(data, 'dotger-hostd.log')}.`);
}
start('dotger-control', ['--data-dir', data, '--listen', '127.0.0.1:8443', '--web-dir', webDirectory, '--broker-endpoint', 'http://127.0.0.1:9812', '--broker-token-file', token]);
console.log('Dotger local development: https://127.0.0.1:8443');
console.log(`First setup only: read ${path.join(data, 'config/pairing-token')}. For an initialized instance, sign in with your existing account. Logs: ${data}.`);
console.log('The local TLS certificate is self-signed. Windows development does not include Docker Engine; use the Debian VM for real containers.');
