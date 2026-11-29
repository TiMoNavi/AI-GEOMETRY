"""Render the 21–36 s sequence. Run with Python, Pillow, OpenCV, trimesh, moderngl and ffmpeg.

Use --preview <seconds> <png-path> for a still. The room is the verified GLB from
call 104 of the same run as the two window sections, in metres. Only the grid
and bounding boxes are illustrative overlays. Production retains the source
coordinates, including the gap in the 16 measured segments at z=1.598.
"""
from functools import lru_cache
from itertools import product
from pathlib import Path
import argparse
import json
import math
import sqlite3
import subprocess

import cv2
import moderngl
import numpy as np
import trimesh
from PIL import Image, ImageDraw, ImageFont


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
MODEL = ROOT / 'outputs/geometry-optimization-20261129/ai06/task06/files/export-104.glb'
DB = ROOT / '.angrid/optimization-ai06-20261129/work.sqlite3.documents/calls.sqlite3'
CJK = Path('C:/Windows/Fonts/msyh.ttc')
BOLD = Path('C:/Windows/Fonts/msyhbd.ttc')
MONO = Path('C:/Windows/Fonts/consola.ttf')
W, H = 1920, 1080
FPS = 25
WHITE, MUTE, CYAN, GOLD = (227,240,245), (153,178,188), (109,232,232), (250,187,108)
DIM = (45,67,78)


def ease(t, start, end):
    u = np.clip((t-start)/(end-start), 0., 1.)
    return float(u*u*(3.-2.*u))


def mix(a,b,u):
    return tuple(round(x+(y-x)*u) for x,y in zip(a,b))


@lru_cache(maxsize=128)
def text_sprite(s, size, style):
    font=ImageFont.truetype(str({'bold': BOLD, 'body': CJK, 'mono': MONO}[style]),size)
    bounds=font.getbbox(s, anchor='lt')
    mask=Image.new('L',(max(1,bounds[2]-bounds[0]+2),max(1,bounds[3]-bounds[1]+2)))
    ImageDraw.Draw(mask).text((1-bounds[0],1-bounds[1]),s,font=font,fill=255,anchor='lt')
    return np.asarray(mask)


def label(im, x, y, s, size, color=WHITE, style='body', anchor='left', opacity=1.):
    if opacity<=0: return
    mask=text_sprite(s,size,style)
    h,w=mask.shape
    x=int(x - (w/2 if anchor=='center' else w if anchor=='right' else 0))
    y=int(y)
    x0,x1=max(0,x),min(W,x+w)
    y0,y1=max(0,y),min(H,y+h)
    if x1<=x0 or y1<=y0: return
    a=mask[y0-y:y1-y,x0-x:x1-x,None].astype(np.float32)*(opacity/255.)
    dest=im[y0:y1,x0:x1]
    dest[:]=dest*(1.-a)+a*np.asarray(color)


def line(im,a,b,col,width=1):
    cv2.line(im,tuple(np.rint(a).astype(int)),tuple(np.rint(b).astype(int)),col,width,cv2.LINE_AA)


def path(im,pts,col,width=1,closed=False):
    cv2.polylines(im,[np.rint(pts).astype(np.int32)],closed,col,width,cv2.LINE_AA)


def circle(im,p,r,col,width=1):
    cv2.circle(im,tuple(np.rint(p).astype(int)),round(r),col,width,cv2.LINE_AA)


def dotted(im, a,b,col, dash=8, gap=7):
    a=np.array(a); v=np.array(b)-a; length=np.linalg.norm(v)
    for s in np.arange(0,length,dash+gap):
        line(im,a+v*(s/length),a+v*(min(length,s+dash)/length),col)


def bracket(im,x0,y0,x1,y1,color,span=14):
    for x,s in [(x0,1),(x1,-1)]:
        for y,d in [(y0,1),(y1,-1)]:
            path(im,[(x+s*span,y),(x,y),(x,y+d*span)],color,2)


def backdrop(chart=False):
    yy,xx=np.ogrid[:H,:W]
    g=np.exp(-((xx-(1170 if chart else 725))/1020)**2-((yy-490)/580)**2)
    noise=np.random.default_rng(132).random((H,W))*.85
    base=(8,13,21) if chart else (11,22,31)
    im=np.stack([np.asarray(base[i]+g*(5,11,15)[i]+noise,dtype=np.uint8) for i in range(3)],axis=2)
    return im


VS='''#version 330
in vec3 position; in vec3 normal; in float material;
uniform mat4 camera;
out vec3 p; flat out vec3 n; flat out int m;
void main(){ p=position; n=normal; m=int(material+0.5); gl_Position=camera*vec4(position,1.); }
'''
FS='''#version 330
in vec3 p; flat in vec3 n; flat in int m;
uniform int mode;
uniform float fine, detail, scan, strong;
out vec4 color;
float grid(vec2 uv, float stepSize) {
    vec2 q=uv/stepSize;
    vec2 edges=abs(fract(q-.5)-.5)/max(fwidth(q),vec2(.0001));
    return 1.-smoothstep(.28,1.10,min(edges.x,edges.y));
}
void main(){
    // The near right wall is cut away above the sill so the chair and rear window are visible.
    if(mode==0 && ((m==4 && p.z>.105) || m==30 || m==31)) discard;
    if(mode==1 && m!=3 && m!=20 && m!=21) discard;
    if(mode==2 && m!=1 && m!=3) discard;
    vec3 a=abs(n);
    vec2 uv = a.z>.7 ? p.xy-vec2(4.4,-2.) : a.x>.7 ? p.yz-vec2(-2.,0.) : p.xz-vec2(4.4,0.);
    vec3 materialCol=vec3(.32,.49,.56);
    if(m==1) materialCol=vec3(.26,.44,.48);
    if(m==2) materialCol=vec3(.27,.42,.48);
    if(m==4) materialCol=vec3(.28,.42,.46);
    if(m>=5 && m<=12) materialCol=(m==11)?vec3(.39,.43,.41):vec3(.48,.62,.62);
    if(m==20) materialCol=vec3(.55,.87,.85);
    if(m==21) materialCol=vec3(.12,.31,.35);
    if(m==40) materialCol=vec3(.88,.65,.39);
    float light=.68+.30*max(n.z,0.)+.13*max(-n.y,0.)+.08*max(n.x,0.);
    vec3 c=materialCol*light;
    if(m<=4) {
        float coarse=grid(uv, mode==2 ? 1.35:.675);
        float medium=grid(uv,.3375);
        float small=grid(uv,.16875);
        float r=length(p.xz-vec2(7.3,1.60));
        float focus=mode==1 ? 1.-smoothstep(.55,1.65,abs(r-.79)) : 0.;
        float g=max(coarse,max(medium*(mode==1 ? detail*focus:fine),small*(mode==1 ? detail*detail*focus:fine)*.92));
        c*=1.-.26*g;
        c+=vec3(.22,.39,.41)*g*(.64+.69*strong+.30*focus);
        c*=.91+.09*clamp(.3*p.z+.15*(2.-p.y),0.,1.);
        if(mode==1){
            c+=vec3(.14,.31,.28)*exp(-pow((r-scan)*9.,2.))*detail;
        }
    }
    color=vec4(c,1.);
}
'''


class Camera:
    def __init__(self, rect, center, eye, scale):
        self.x,self.y,self.w,self.h=rect
        self.center=np.array(center,dtype=float)
        direction=np.array(eye,dtype=float)
        direction/=np.linalg.norm(direction)
        right=np.cross([0,0,1],direction)
        right/=np.linalg.norm(right)
        up=np.cross(direction,right)
        self.px=np.stack((right,-up))*scale
        m=np.eye(4)
        m[:3,:3]=np.stack((right*2*scale/self.w,up*2*scale/self.h,-direction/18))
        m[:3,3]=-m[:3,:3]@self.center
        self.matrix=m.T.astype('f4')

    def project(self,points):
        return (np.asarray(points)-self.center)@self.px.T+[self.x+self.w/2,self.y+self.h/2]


class Renderer:
    def __init__(self):
        self.bg=backdrop()
        self.dark=backdrop(True)
        self.gl=moderngl.create_standalone_context()
        self.gl.enable(moderngl.DEPTH_TEST)
        self.program=self.gl.program(vertex_shader=VS,fragment_shader=FS)
        data=[]
        self.bounds={}
        model=trimesh.load(MODEL)
        for node in sorted(model.graph.nodes_geometry):
            transform,geom=model.graph[node]
            mesh=model.geometry[geom].copy()
            mesh.apply_transform(transform)
            vertices=mesh.vertices[:,(0,2,1)].copy()
            vertices[:,1]*=-1
            self.bounds[node]=np.array([vertices.min(0),vertices.max(0)])
            tri=vertices[mesh.faces]
            norms=np.cross(tri[:,1]-tri[:,0],tri[:,2]-tri[:,0])
            norms/=np.linalg.norm(norms,axis=1)[:,None]
            data.append(np.column_stack((tri.reshape(-1,3),np.repeat(norms,3,axis=0),
                                         np.full(3*len(tri),int(node[1:])))))
        buffer=self.gl.buffer(np.vstack(data).astype('f4').tobytes())
        self.geometry=self.gl.vertex_array(self.program,[(buffer,'3f 3f 1f','position','normal','material')])
        self.targets={}
        with sqlite3.connect(DB.resolve().as_uri()+'?mode=ro',uri=True) as c:
            def section(i):
                j=json.loads(c.execute('select body from calls where id=?',(i,)).fetchone()[0])
                return np.array(j['visualization']['evidence']['segments'])
            self.horizontal=section(95)
        assert self.horizontal.shape==(16,2,3) and np.allclose(self.horizontal[:,:,2],1.598)

    def object(self,im,cam,mode,fine=0.,detail=0.,scan=0.,feather=0.):
        sz=(cam.w,cam.h)
        if sz not in self.targets:
            self.targets[sz]=(self.gl.simple_framebuffer(sz,components=4,samples=4),
                              self.gl.simple_framebuffer(sz,components=4))
        fbo,res=self.targets[sz]
        fbo.use()
        fbo.clear(0.,0.,0.,0.,depth=1.)
        p=self.program
        p['camera'].write(cam.matrix.tobytes())
        for k,v in [('mode',mode),('fine',fine),('detail',detail),('scan',scan),('strong',float(mode==2))]:
            p[k].value=v
        self.geometry.render()
        self.gl.copy_framebuffer(res,fbo)
        pixels=np.frombuffer(res.read(components=4,alignment=1),np.uint8).reshape(cam.h,cam.w,4)[::-1]
        src=pixels[:,:,:3]
        mask=pixels[:,:,3]
        dst=im[cam.y:cam.y+cam.h,cam.x:cam.x+cam.w]
        if feather:
            y,x=np.ogrid[:cam.h,:cam.w]
            fade=np.minimum(np.minimum(x,cam.w-1-x)/feather,np.minimum(y,cam.h-1-y)/feather).clip(0,1)
            a=(mask.astype(np.float32)*fade/255.)[:,:,None]
            dst[:]=dst*(1-a)+src*a
        else:
            np.copyto(dst,src,where=(mask>100)[:,:,None])


def bounds_box(im,cam,bounds,col,amount):
    if amount<=0: return
    lo,hi=bounds
    corners=np.array([np.where(k,hi,lo) for k in product([0,1],repeat=3)])
    pts=cam.project(corners)
    for i in range(8):
        for bit in (1,2,4):
            j=i^bit
            if i<j:
                dst=pts[i]+(pts[j]-pts[i])*amount
                line(im,pts[i],dst,col,1 if i in (2,3) else 2)


def section_strip(im, r, progress):
    x0,x1,y=1120,1820,812
    # Same scale on x and y. The short wall-thickness dimension is fully preserved.
    scale=(x1-x0)/5.8
    segments=r.horizontal.copy()
    segments[:,:,0]=x0+(segments[:,:,0]-4.4)*scale
    segments[:,:,1]=y-(segments[:,:,1]-2.0)*scale
    for pts in segments[:,:,:2]:
        line(im,pts[0],pts[1],mix(DIM,CYAN,progress),2)
    a=x0+(6.50991810664-4.4)*scale
    b=x0+(8.09008189336-4.4)*scale
    dotted(im,(a+8,y-12),(b-8,y-12),mix(DIM,MUTE,progress),3,8)
    for x in (a,b):
        line(im,(x,y+8),(x,y+26),mix(DIM,GOLD,progress))
    label(im,(a+b)/2,y+27,'贯穿空段',25,GOLD,anchor='center',opacity=progress)
    label(im,x0,894,'回执 #95',25,WHITE,'body',opacity=progress)
    label(im,x1,896,'Z = 1.598 m',24,MUTE,'mono',anchor='right',opacity=progress)


def pane_header(im, x, title, metadata):
    line(im,(x,90),(x+43,90),CYAN,3)
    label(im,x+58,77,metadata,24,MUTE)
    label(im,x,125,title,62,WHITE,'bold')


def first(r,t):
    im=r.bg.copy()
    pane_header(im,80,'端侧粗格预览','第 06 题  /  圆窗房间')
    pane_header(im,1092,'局部细粒度计算','C003  /  后墙洞口')
    line(im,(1044,76),(1044,933),DIM)
    cam=Camera((38,204,976,680),(7.28,.12,1.36),
               (.47-.055*ease(t,0,4.5),-1,.60),109)
    r.object(im,cam,0)
    corner=cam.project([[6.42,2,.73],[8.20,2,2.50]])
    bracket(im,corner[0,0]-7,corner[1,1]-8,corner[1,0]+7,corner[0,1]+8,CYAN)
    path(im,[(corner[1,0]+10,corner[1,1]-6),(corner[1,0]+56,corner[1,1]-55),
             (951,corner[1,1]-55)],(96,148,156))
    label(im,951,corner[1,1]-91,'后墙洞口',23,MUTE,anchor='right')
    width_y=895
    line(im,(204,width_y),(818,width_y),DIM)
    for x in (204,818): line(im,(x,width_y-7),(x,width_y+7),MUTE)
    label(im,511,width_y+16,'房间净宽  5.4 m',27,MUTE,anchor='center')

    p=ease(t,.35,3.35)
    cam2=Camera((1090,232,754,482),(7.30,2.08,1.60),(.25-.13*p,-1,.17-.10*p),194+38*p)
    r.object(im,cam2,1,detail=ease(t,.45,2.55),scan=2.55-p*2.14,feather=46.)
    for depth,(start,size,ax,az) in enumerate([
            (.35,1.28,7.25,1.10),(1.05,.64,7.89,1.10),(1.64,.32,7.89,1.42)]):
        k=ease(t,start,start+.42)
        if k:
            anchor=[ax,1.955,az]
            points=cam2.project([[anchor[0],anchor[1],anchor[2]],
                                 [anchor[0]+size,anchor[1],anchor[2]],
                                 [anchor[0]+size,anchor[1],anchor[2]+size],
                                 [anchor[0],anchor[1],anchor[2]+size]])
            col=mix((56,90,95), (136,226,222) if depth<2 else GOLD,k)
            path(im,points,col,1 if depth<2 else 2,True)
    q=ease(t,1.95,3.25)
    if q:
        ya=int(cam2.project([7.3,1.96,1.598])[1])
        dotted(im,(1117,ya),(1820,ya),mix(DIM,GOLD,q),7,8)
    section_strip(im,r,.25+.75*ease(t,1.75,3.27))
    return im


def second(r,t):
    im=r.bg.copy()
    pane_header(im,80,'父子层级','第 06 题  /  包围框')
    pane_header(im,1092,'平面粗格合并','C001 + C003  /  地板与后墙')
    line(im,(1044,76),(1044,933),DIM)
    k=ease(t,.0,2.25)
    cam=Camera((33,207,977,667),(7.2,.15,1.34),(.43+.085*k,-1,.59+.09*k),106-5*k)
    r.object(im,cam,0,fine=1-ease(t,1.0,3.2))
    parent=np.array([[4.37,-2,-.12],[10.2,2.22,3.]])
    bounds_box(im,cam,parent,(113,188,196),ease(t,0,.86))
    for node,when in [('C040',.52),('C020',.88),('C011',1.20)]:
        bounds_box(im,cam,r.bounds[node],GOLD,ease(t,when,when+.60))
    # A two-level tree stays physically separate from the measured model edges.
    label(im,135,858,'房间',30,WHITE,'bold')
    for x,word,start in [(363,'椅子',.52),(549,'窗框',.88),(737,'门扇',1.20)]:
        amt=ease(t,start,start+.60)
        if amt:
            path(im,[(216,873),(x,873),(x,894)],mix(DIM,GOLD,amt))
            circle(im,(x,895),3,GOLD,-1)
            label(im,x,906,word,25,GOLD,anchor='center',opacity=amt)
    c2=Camera((1078,220,788,592),(7.22,.17,1.25),(.29+.08*k,-1,.64+.06*k),91)
    merge=ease(t,.93,3.50)
    r.object(im,c2,2,fine=1.-merge)
    label(im,1110,859,'细网格',26,mix(WHITE,MUTE,merge))
    label(im,1818,859,'粗网格',26,mix(MUTE,CYAN,merge),anchor='right')
    line(im,(1230,875),(1712,875),DIM,2)
    line(im,(1230,875),(1230+482*merge,875),CYAN,2)
    circle(im,(1230+482*merge,875),5,CYAN,-1)
    return im


def tiny_screen(im,p,angle,col):
    x,y=p
    skew=angle*16
    quad=np.array([[x-37,y-27+skew],[x+37,y-27-skew],[x+37,y+27-skew],[x-37,y+27+skew]])
    path(im,quad,col,2,True)
    peak=[x+18*angle,y-11]
    path(im,[[x-28,y+12],[x-5,y+14],peak,[x+29,y+4]],col)
    line(im,(x-5,y+13),(x-5,y+2),col)


def topology(im,x,y,col):
    def p(u,v):
        return (x+u*54+v*22,y+v*30-.44*u*u*12+u*8-math.cos(u*2.1)*v*6)
    for v in (-1,-.5,0,.5,1):
        path(im,[p(u,v) for u in np.linspace(-1,1,24)],col,2 if abs(v)==1 else 1)
    for u in (-1,-.5,0,.5,1):
        path(im,[p(u,v) for v in np.linspace(-1,1,12)],col,2 if abs(u)==1 else 1)
    for u,v in product((-1,1),repeat=2): circle(im,p(u,v),4,col,-1)


def cube(im,x,y,s,col,t):
    a=.56+.10*math.sin(t*.5)
    ex=np.array([math.cos(a),math.sin(a)*.56])*s
    ey=np.array([-math.sin(a),math.cos(a)*.56])*s
    ez=np.array([0.,-s*.92])
    base=np.array([x,y])-(ex+ey+ez)/2
    proj=lambda i,j,k: base+i*ex+j*ey+k*ez
    for pts,shade in [([proj(0,1,0),proj(1,1,0),proj(1,1,1),proj(0,1,1)],(.09,.22,.24)),
                      ([proj(1,0,0),proj(1,1,0),proj(1,1,1),proj(1,0,1)],(.06,.15,.17)),
                      ([proj(0,0,1),proj(1,0,1),proj(1,1,1),proj(0,1,1)],(.14,.31,.32))]:
        cv2.fillConvexPoly(im,np.rint(pts).astype('i4'),tuple(round(c*255) for c in shade),cv2.LINE_AA)
        path(im,pts,col,2,True)
    for u in (1/3,2/3):
        for b,e in [((u,0,1),(u,1,1)),((0,u,1),(1,u,1)),((u,1,0),(u,1,1)),
                    ((0,1,u),(1,1,u)),((1,u,0),(1,u,1)),((1,0,u),(1,1,u))]:
            line(im,proj(*b),proj(*e),mix(DIM,col,.52))


def third(r,t):
    im=r.dark.copy()
    line(im,(90,92),(134,92),CYAN,3)
    label(im,155,78,'技术路线示意',25,MUTE)
    label(im,88,129,'大模型的三维交互',63,WHITE,'bold')
    # Qualitative matrix: diagram axes distinguish input representations and interaction modes.
    x0,x1,xc=122,1790,958
    y0,y1,yc=288,835,565
    for x in range(x0+30,x1,48):
        for y in range(y0+17,y1,48): circle(im,(x,y),1,(32,45,56),-1)
    for x in (x0,xc,x1):
        line(im,(x,y0),(x,y1),(33,50,61))
    for y in (y0,yc,y1):
        line(im,(x0,y),(x1,y),(34,51,62))
    label(im,152,241,'图像与几何接口',28,MUTE)
    label(im,1000,241,'体素数据接口',28,CYAN)
    for y in (y0,yc,y1):
        line(im,(x0,y),(x0+14,y),MUTE)
        line(im,(x1-14,y),(x1,y),MUTE)
    u1=ease(t,.18,.95)
    u2=ease(t,.65,1.42)
    u3=ease(t,1.42,2.55)
    c1=mix((32,50,61),MUTE,.3+.7*u1)
    c2=mix((32,50,61),MUTE,.3+.7*u2)
    xx=274
    for i in range(3): tiny_screen(im,(xx+i*57,424+(i%2)*8),[.72,.15,-.5][i],c1)
    label(im,496,407,'多视角截图 VLM',39,WHITE,'bold',opacity=.25+.75*u1)
    topology(im,337,695,c2)
    label(im,496,681,'B-Rep 脚本 API',39,WHITE,'bold',opacity=.25+.75*u2)
    x,y=1356,500
    r1=122+4*math.sin(t*.92)
    for radius,shade in [(r1+12,(28,53,61)),(r1,(45,85,93))]:
        cv2.ellipse(im,(x,y),(round(radius),round(radius)),0,200,342,shade,1,cv2.LINE_AA)
        cv2.ellipse(im,(x,y),(round(radius),round(radius)),0,20,162,shade,1,cv2.LINE_AA)
    cube(im,x,y,107,mix((55,85,93),CYAN,.3+.7*u3),t)
    label(im,x,683,'立方体原生交互',47,mix(MUTE,WHITE,u3),'bold',anchor='center')
    label(im,x,768,'现有参考与优化库稀缺',29,mix(DIM,CYAN,.16+.84*u3),anchor='center')
    return im


def frame(r,t):
    if t<4.36: return first(r,t)
    if t<4.70:
        k=ease(t,4.36,4.70)
        return cv2.addWeighted(first(r,t),1-k,second(r,max(0,t-4.5)),k,0)
    if t<8.88: return second(r,t-4.5)
    if t<9.20:
        k=ease(t,8.88,9.20)
        return cv2.addWeighted(second(r,t-4.5),1-k,third(r,max(0,t-9)),k,0)
    return third(r,t-9)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--preview',nargs=2,metavar=('SECONDS','PNG'))
    args=parser.parse_args()
    renderer=Renderer()
    if args.preview:
        seconds,where=args.preview
        Image.fromarray(frame(renderer,float(seconds))).save(where)
    else:
        out=HERE/'架构与交互路线.mp4'
        encoder=subprocess.Popen(['ffmpeg','-hide_banner','-loglevel','error','-y',
            '-f','rawvideo','-pix_fmt','rgb24','-s','1920x1080','-r',str(FPS),'-i','-',
            '-an','-c:v','libx264','-threads','5','-preset','fast','-crf','16','-pix_fmt','yuv420p',
            '-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709',
            '-movflags','+faststart',str(out)],stdin=subprocess.PIPE)
        for i in range(15*FPS):
            encoder.stdin.write(frame(renderer,i/FPS).tobytes())
        encoder.stdin.close()
        if encoder.wait(): raise SystemExit('Video encode failed')
