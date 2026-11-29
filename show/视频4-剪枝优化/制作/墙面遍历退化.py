"""录制匿名房间原网格、局部三角面裁片和历史遍历事件的同一工作台视口。"""
from argparse import ArgumentParser
from pathlib import Path
import gzip
import json
import os
import subprocess
import tempfile

import numpy as np
from playwright.sync_api import sync_playwright
import trimesh

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
MODEL = REPO / 'competition/AI-Geometry-Models/anonymous-aj99_24d/scene.glb'
CHROME = Path(os.environ.get('ProgramFiles(x86)', 'C:/Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'
PROJECT = 'http://127.0.0.1:5288/project/c06900b7389141259bbd1f74123eaa10/?call=5'
FPS = 25
OUTPUT = HERE.parent / '墙面遍历退化.mp4'


def clip_triangles(mesh, low, high):
    """Clip each face against all six halfspaces, retaining the source surface."""
    out = []
    for face in mesh.triangles:
        polygon = list(face)
        for axis in range(3):
            for sign, plane in [(1, low[axis]), (-1, high[axis])]:
                if not polygon:
                    break
                clipped = []
                for v, w in zip(polygon, polygon[1:] + polygon[:1]):
                    v_in = sign * (v[axis]-plane) >= 0
                    w_in = sign * (w[axis]-plane) >= 0
                    if v_in:
                        clipped.append(v)
                    if v_in != w_in:
                        clipped.append(v + (w-v)*((plane-v[axis])/(w[axis]-v[axis])))
                polygon = clipped
        for i in range(1, len(polygon)-1):
            out.append([polygon[0], polygon[i], polygon[i+1]])
    return np.asarray(out).reshape(-1, 3)


def cell_min(origin, root_size, depth, morton):
    ijk = [sum(((morton >> (3*i+axis)) & 1) << i for i in range(depth)) for axis in range(3)]
    return origin + np.array(ijk)*root_size / 2**depth


def geometry():
    scene = trimesh.load(MODEL).to_geometry()
    scene.merge_vertices()
    scene.vertices = scene.vertices[:, [0, 2, 1]] * [1, -1, 1]
    scene.vertices -= scene.bounds[0]
    # Match geometry by dimensions so component enumeration can change between trimesh releases.
    def kind(m):
        ext = m.extents
        if np.allclose(ext, [.08, 1.2, .9], atol=.001):
            return 'frame'
        if np.allclose(ext, [.025, 1.04, .74], atol=.001):
            return 'drawing'
        if np.allclose(ext, [4.8, 4., .12], atol=.002):
            return 'floor'
        if ext[2] > 2.99:
            if ext[0] > 5:
                return 'south'
            return 'east' if m.centroid[0] > 4 else 'west'
        if np.allclose(ext, [1.4, .24, 1.4], atol=.002):
            return 'window'
        if np.allclose(ext, [1.28, .02, 1.28], atol=.002):
            return 'glass'
        return 'furniture'
    parts = [(kind(m), m) for m in scene.split(only_watertight=False)]
    frame = next(m for k, m in parts if k == 'frame')
    with gzip.open(HERE/'墙面遍历回执.json.gz', 'rt', encoding='utf8') as f:
        receipts = json.load(f)
    rec = receipts['829']
    origin = np.array(rec['root_origin_m'])
    scale = rec['root_size_m']
    clipped = []
    for d, m in [(2,6),(3,50),(4,404)]:
        low = cell_min(origin, scale, d, m)
        positions = clip_triangles(frame, low, low+scale/(2**d))
        clipped.append(positions.round(6).ravel().tolist())
    assert np.allclose(np.ptp(np.array(clipped[-1]).reshape(-1,3),axis=0), [.08,.33,.225],atol=.0001)
    return {
        'origin': origin.tolist(), 'size': scale,
        'parts': [[k, m.triangles.reshape(-1).round(6).tolist()] for k, m in parts],
        'clip': clipped,
        'coarse': [[e['depth'], e['morton'], e['action']] for e in receipts['814']['events']],
        'walk': [[e['depth'], e['morton'], e['action']] for e in rec['events']],
    }


def run(times, path):
    data = geometry()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=str(CHROME), headless=True,
            args=['--enable-unsafe-swiftshader', '--disable-background-timer-throttling'])
        page = browser.new_page(viewport={'width': 1280, 'height': 720},device_scale_factor=1.5)
        page.goto(PROJECT, wait_until='domcontentloaded')
        page.locator('.scene-tools').first.wait_for(timeout=45000)
        page.evaluate((HERE/'墙面遍历视口.js').read_text(encoding='utf-8'), data)
        def frame(t, out=None):
            page.evaluate('t=>window.renderInspection(t)', t)
            return page.screenshot(type='jpeg',quality=95,path=out,animations='allow',timeout=60000)
        if times is not None:
            for i,t in enumerate(times):
                fpath = path if len(times)==1 else path.with_name(f'{path.stem}-{i:02d}.jpg')
                frame(t, str(fpath))
        else:
            with tempfile.TemporaryDirectory(dir=path.parent,prefix='wall-render-') as tmp:
                result=Path(tmp)/'wall.mp4'
                cmd=['ffmpeg','-loglevel','error','-y','-f','image2pipe','-vcodec','mjpeg',
                    '-framerate',str(FPS),'-i','pipe:0','-an','-vf',
                    'scale=in_color_matrix=bt601:out_color_matrix=bt709:out_range=tv,setsar=1',
                    '-c:v','libx264','-threads','5','-preset','veryfast','-crf','16','-pix_fmt','yuv420p',
                    '-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709',
                    '-movflags','+faststart',str(result)]
                with subprocess.Popen(cmd,stdin=subprocess.PIPE) as proc:
                    try:
                        for i in range(18*FPS):
                            proc.stdin.write(frame(i/FPS))
                            if i%50==0:
                                print(f'{i} / {18*FPS}',flush=True)
                    finally:
                        proc.stdin.close()
                    if proc.wait():
                        raise RuntimeError('FFmpeg 未完成编码')
                result.replace(path)
        browser.close()


if __name__=='__main__':
    parser=ArgumentParser(description=__doc__)
    parser.add_argument('--preview',nargs='+',type=float)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    run(args.preview,args.output or (Path('preview.jpg') if args.preview else OUTPUT))
