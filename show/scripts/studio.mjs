import path from 'node:path';
import { existsSync } from 'node:fs';
import { mkdir } from 'node:fs/promises';
import { spawnSync } from 'node:child_process';
import { root, buildFilm } from './build.mjs';

const [action, ...args] = process.argv.slice(2);
const name = args[0] && !args[0].startsWith('-') ? args.shift() : 'octree';
const dir = await buildFilm(name);
const env = { ...process.env };
if (process.platform === 'win32' && !env.HYPERFRAMES_BROWSER_PATH) {
  const candidates = [path.join(env.ProgramFiles || '', 'Google/Chrome/Application/chrome.exe'), path.join(env['ProgramFiles(x86)'] || '', 'Microsoft/Edge/Application/msedge.exe')];
  const browser = candidates.find(existsSync);
  if (browser) env.HYPERFRAMES_BROWSER_PATH = browser;
}
const cliArgs = [path.join(root, 'node_modules/hyperframes/bin/hyperframes.mjs'), action, dir];
if (action === 'preview' && !args.some(arg => arg === '--port' || arg.startsWith('--port='))) {
  cliArgs.push('--port', '18283');
}
if (action === 'render') {
  const out = path.join(root, 'renders');
  await mkdir(out, { recursive: true });
  cliArgs.push('--output', path.join(out, name + '.mp4'), '--workers', '1');
}
const result = spawnSync(process.execPath, [...cliArgs, ...args], { cwd: dir, env, stdio: 'inherit' });
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
