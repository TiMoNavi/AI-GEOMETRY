import { build } from 'esbuild';
import { copyFile, mkdir, access } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const root = fileURLToPath(new URL('../', import.meta.url));
export async function buildFilm(name = 'octree') {
  if (!/^[a-z0-9][a-z0-9_-]*$/i.test(name)) throw new Error('片名请使用字母、数字、连字符或下划线。');
  const dir = path.join(root, 'compositions', name);
  await access(path.join(dir, 'index.html'));
  const assets = path.join(dir, 'assets');
  await mkdir(assets, { recursive: true });
  const plugins = ['chair-search', 'opening-film'].includes(name) ? [{
    name: 'seek-driven-three',
    setup(builder) {
      builder.onResolve({ filter: /^three$/ }, () => ({ path: path.join(root, 'node_modules/three/src/Three.js') }));
      builder.onResolve({ filter: /[/]WebGLAnimation[.]js$/ }, () => ({ path: path.join(root, 'scripts/seek-only-animation.js') }));
    },
  }] : [];
  await build({
    entryPoints: [path.join(dir, 'scene.js')],
    outfile: path.join(assets, 'bundle.js'),
    bundle: true,
    format: 'iife',
    minify: true,
    legalComments: 'inline',
    target: 'chrome120',
    plugins,
    define: { 'Math.random': 'sceneRandom' },
    inject: [path.join(root, 'scripts/seeded-random.js')],
  });
  await copyFile(path.join(root, 'node_modules/gsap/dist/gsap.min.js'), path.join(assets, 'gsap.min.js'));
  await copyFile(path.join(root, 'fonts/NotoSansSC.ttf'), path.join(assets, 'NotoSansSC.ttf'));
  return dir;
}
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) await buildFilm(process.argv[2]);
