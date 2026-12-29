import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createReadStream, existsSync, mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const portable = path.join(root, '.tools/go/bin', process.platform === 'win32' ? 'go.exe' : 'go');
const go = process.env.DOTGER_GO || (existsSync(portable) ? portable : 'go');
const outputArgument = process.argv.indexOf('--output');
const architectureArgument = process.argv.indexOf('--arch');
const architecture = architectureArgument === -1 ? 'amd64' : process.argv[architectureArgument + 1];
if (!['amd64', 'arm64'].includes(architecture)) throw new Error('--arch must be amd64 or arm64');
if (architecture === 'arm64' && (!process.argv.includes('--linux-only') || outputArgument === -1)) {
  throw new Error('ARM64 requires --linux-only and an explicit separate --output directory');
}
if (outputArgument !== -1 && !process.argv[outputArgument + 1]) throw new Error('--output requires a new workspace directory');
const outputRoot = outputArgument === -1 ? path.join(root, 'artifacts') : path.resolve(root, process.argv[outputArgument + 1]);
const outputRelative = path.relative(root, outputRoot);
if (!outputRelative || outputRelative.startsWith('..') || path.isAbsolute(outputRelative)) throw new Error('Build output must stay inside the workspace');
const targets = process.argv.includes('--linux-only') ? ['linux'] : [...new Set([process.platform === 'win32' ? 'windows' : 'linux', 'linux'])];
const commands = {
  'dotger-control': './apps/control',
  'dotger-worker': './apps/worker',
  'dotger-hostd': './services/hostd',
  'dotger-backup': './apps/backup',
  'dotger-fleet': './apps/fleet',
  'dotger-agent': './apps/agent',
  'dotger-bootcheck': './apps/bootcheck',
};
const manifest = { version: '0.1.0', builtAt: new Date().toISOString(), artifacts: [] };
for (const target of targets) {
  const outDir = path.join(outputRoot, 'bin', `${target}-${architecture}`);
  mkdirSync(outDir, { recursive: true });
  for (const [name, source] of Object.entries(commands)) {
    const output = path.join(outDir, name + (target === 'windows' ? '.exe' : ''));
    const result = spawnSync(go, ['build', '-trimpath', '-ldflags=-s -w', '-o', output, source], {
      cwd: root, stdio: 'inherit', shell: false,
      env: { ...process.env, GOTOOLCHAIN: 'local', CGO_ENABLED: '0', GOOS: target, GOARCH: architecture },
    });
    if (result.error) throw result.error;
    if (result.status !== 0) process.exit(result.status ?? 1);
    const hash = createHash('sha256');
    let bytes = 0;
    for await (const chunk of createReadStream(output)) {
      hash.update(chunk);
      bytes += chunk.length;
    }
    manifest.artifacts.push({ path: path.relative(root, output).replaceAll('\\', '/'), bytes, sha256: hash.digest('hex') });
    console.log(`Built ${target}/${architecture} ${name}`);
  }
}
mkdirSync(outputRoot, { recursive: true });
writeFileSync(path.join(outputRoot, 'build-manifest.json'), JSON.stringify(manifest, null, 2) + '\n');
