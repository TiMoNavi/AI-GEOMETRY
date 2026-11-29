"""B-rep and presentation mesh for an adjustable architect's drafting table (mm)."""
from pathlib import Path
from math import ceil, cos, sin, radians
import json
import cadquery as cq

dest = Path(__file__).resolve().parent
palette = {
    "oak": "#ba8460", "walnut": "#76513e", "maple": "#dfb886", "graphite": "#465452",
    "enamel": "#537371", "brass": "#c49964", "paper": "#b4c5b8", "iron": "#36494d",
    "edge": "#e0c499", "rubber": "#344043"
}
parts = []
angle = radians(16)
def yup(p):
    x,y,z = p
    return [round(x,3),round(z,3),round(-y,3)]
def add(name,shape,role,explode):
    parts.append((name,shape.rotate((0,0,0),(1,0,0),-90),role,explode))
def board(w,d,h,r=0):
    q=cq.Workplane('XY').box(w,d,h)
    return (q.edges('|Z').fillet(min(r, min(w,d)*.25)) if r else q).val()
def cyl(a,b,r):
    v=cq.Vector(a); axis=cq.Vector(b).sub(v)
    return cq.Solid.makeCylinder(r,axis.Length,v,axis.normalized())
def box(name,x,y,z,w,d,h,role,exp,r=2):
    add(name,board(w,d,h,r).translate((x,y,z)),role,exp)
def strut(name,a,b,width,depth,role,exp):
    v=cq.Vector(a); axis=cq.Vector(b).sub(v); u=axis.normalized()
    base=(1,0,0) if abs(u.x)<.99 else (0,1,0)
    plane=cq.Plane(origin=v,xDir=base,normal=u)
    shape=cq.Workplane(plane).rect(width,depth).extrude(axis.Length).val()
    add(name,shape,role,exp)
def tilted_point(x,y,z):
    return (x, y*cos(angle)-z*sin(angle), 902+y*sin(angle)+z*cos(angle))
def tilted(name,x,y,z,w,d,h,role,exp,r=2):
    shape=board(w,d,h,r).translate((x,y,z)).rotate((0,0,0),(1,0,0),16).translate((0,0,902))
    add(name,shape,role,exp)
def board_anchor(x,y,z):
    return yup(tilted_point(x,y,z))

# Sloped timber drawing board with a recessed green drawing field, four edge rails and the pencil lip.
tilted('drawing-board',-190,0,0,1120,760,30,'oak',[0,180,-20],11)
tilted('drawing-field',-190,0,15.5,1054,695,2.4,'paper',[0,230,-30],5)
for name,x,y,w,d in [('left',-740,0,18,727),('right',360,0,18,727),('front',-190,-367,1108,20),('back',-190,367,1108,20)]:
    tilted('edge-'+name,x,y,16.1,w,d,6,'maple',[0,195,-22],3)
tilted('pencil-ledge',-190,-386,24,1040,19,36,'walnut',[0,74,161],5)
# An actual T square, resting on the board's left edge.
tilted('t-square-rule',-278,-155,19,921,31,4,'maple',[-30,265,35],2)
tilted('t-square-stock',-739,-155,18,37,228,12,'walnut',[-68,278,25],4)
for x in (-735,-720):
    a=tilted_point(x,-155,23);b=tilted_point(x,-155,26)
    add('rule-pin-'+str(x),cyl(a,b,3.5),'brass',[-62,287,20])

# Twin A-frame timber trestles, metal shoes and the lower stretcher.
for side,x in [('left',-572),('right',289)]:
    sx=-1 if side=='left' else 1
    for end,y in [('front',-288),('rear',288)]:
        strut(side+'-'+end+'-leg',(x,y,79),(x,y*.21,810),63,75,'oak',[sx*110,0,-y*.24])
        box(side+'-'+end+'-shoe',x,y,32,105,116,34,'iron',[sx*112,-50,-y*.24],9)
    box(side+'-foot',x,0,62,85,670,63,'walnut',[sx*120,-50,0],12)
    box(side+'-head',x,2,786,111,443,69,'walnut',[sx*112,30,0],9)
    for yy in [-111,111]:
        add(side+'-tenon-'+str(yy),cyl((x-35,yy,474),(x+35,yy,474),8.5),'brass',[sx*143,0,0])
    strut(side+'-brace',(x,-245,219),(x,210,268),45,39,'enamel',[sx*146,-42,0])
strut('lower-stretcher',(-635,0,263),(346,0,263),46,74,'enamel',[0,-95,94])
for y in [-148,145]:
    box('apron-'+str(y),-122,y,757,1080,48,87,'iron',[0,-62,-y*.57],3)
# Quarter brackets consist of actual circular B-rep seats in a milled 10 mm plate.
holes=0
for side,x in [('left',-588),('right',305)]:
    outline=[]
    for radius,angles in [(167,range(-9,87,5)),(111,range(86,-10,-5))]:
        outline.extend([(105+radius*cos(radians(a)),752+radius*sin(radians(a))) for a in angles])
    shape=cq.Workplane('YZ',origin=(x-5,0,0)).polyline(outline).close().extrude(10).val()
    for j,a in enumerate(range(1,82,10)):
        y,z=105+138*cos(radians(a)),752+138*sin(radians(a))
        shape=shape.cut(cyl((x-8,y,z),(x+8,y,z),8))
        holes+=1
    add(side+'-quadrant',shape,'brass',[(-1 if side=='left' else 1)*189,38,-22])
    for label,yy,zz in [('hinge',-170,824),('lock',200,852)]:
        add(side+'-'+label,cyl((x-42,yy,zz),(x+42,yy,zz),21),'iron',[(-1 if side=='left' else 1)*160,18,12])
        add(side+'-'+label+'-cap',cyl((x+42,yy,zz),(x+50,yy,zz),17),'brass',[(-1 if side=='left' else 1)*177,20,12])

# Right-hand fixed walnut cabinet and four recessed shallow plan drawers.
box('cabinet-top',548,2,800,357,593,32,'oak',[184,90,0],9)
box('cabinet-base',548,2,491,357,593,28,'walnut',[180,-65,8],6)
for name,x in [('left',384),('right',712)]:box('cabinet-'+name,x,2,646,18,580,287,'walnut',[140 if name=='left' else 220,24,0],3)
box('cabinet-back',548,279,646,316,16,289,'walnut',[171,12,-95],3)
for i in range(4):
    h=534+i*70;pull=130-i*4
    box('drawer-'+str(i),548,-276,h,306,27,62,'oak',[176,9,90+i*30],4)
    box('drawer-'+str(i)+'-pull',548,-309,h+2,pull,13,13,'brass',[177,10,134+i*30],4)
    for off in (-pull/2+9,pull/2-9):
        add('drawer-'+str(i)+'-post-'+str(off),cyl((548+off,-307,h+2),(548+off,-286,h+2),5.5),'brass',[177,10,119+i*30])
    box('drawer-'+str(i)+'-label',456,-291,h+1,56,3,18,'brass',[177,10,103+i*30],2)
for x in (405,690):
    strut('cabinet-support-'+str(x),(x,-181,71),(x,-106,493),41,51,'enamel',[188,-30,54])
box('cabinet-sled',544,-180,56,341,75,26,'iron',[185,-58,33],5)
# Front brass instrument rack with a visible row of holes, floating over the fixed top.
rackholes=[(xc,yc) for xc in (-115,-69,-23,23,69,115) for yc in (-24,24)]
rack=cq.Workplane('XY').box(304,104,9).edges('|Z').fillet(8).faces('>Z').workplane().pushPoints(rackholes).hole(22).val()
add('brass-tool-rack',rack.translate((548,-186,851)),'brass',[170,105,88]);holes+=len(rackholes)
for x in [407,689]:
    for y in [-222,-150]:
        add('rack-standoff-'+str(x)+'-'+str(y),cyl((x,y,816),(x,y,848),7),'iron',[177,60,57])
# Two small raised timber lips on the fixed work shelf finish the silhouette.
box('shelf-rear-lip',548,290,835,350,15,58,'walnut',[192,132,-68],3)
box('shelf-side-lip',718,10,834,15,550,55,'walnut',[224,133,-22],3)

comp=cq.Compound.makeCompound([s for n,s,r,e in parts])
assembly=cq.Assembly(name='Atlas Drafting Table')
for name,shape,role,exp in parts:
    c=palette[role]; rgb=[int(c[i:i+2],16)/255 for i in (1,3,5)]
    assembly.add(shape,name=name,color=cq.Color(*rgb))
assembly.export(str(dest/'Atlas Drafting Table.step'))
mesh=[]
for name,shape,role,explode in parts:
    vs,ts=shape.tessellate(.7,.32)
    xyz=lambda v:[round(float(t),2) for t in v.toTuple()]
    edges=[]
    for edge in shape.Edges():
        n=2 if edge.geomType()=='LINE' else min(44,max(9,ceil(edge.Length()/7)))
        edges.append([v for u in edge.positions([i/(n-1) for i in range(n)]) for v in xyz(u)])
    mesh.append(dict(name=name,role=role,color=palette[role],explode=explode,vertices=[v for p in vs for v in xyz(p)],triangles=[v for p in ts for v in p],edges=edges))

point=next(p for n,s,r,e in parts if n=='pencil-ledge' for p in sorted([list(v.Center().toTuple()) for v in s.Vertices()],key=lambda q: (-q[0],-q[1],-q[2])))
def ann(kind,part,pt,label,**kw):
    return dict(kind=kind,partName=part,point=[round(v,2) for v in pt],label=label,**kw)
annotations=[
 ann('point','pencil-ledge',point,'挡笔槽的顶点'),
 ann('edge','edge-front',board_anchor(-160,-377,19.1),'包边的轮廓线'),
 ann('face','drawing-field',board_anchor(-250,75,16.7),'倾斜绘图面'),
 ann('solid','drawer-3',yup((548,-289.5,744)),'图纸抽屉面板'),
 ann('hole','brass-tool-rack',yup((617,-210,855.5)),'工具孔 Ø22 mm',diameter_mm=22,normal=[0,1,0]),
 ann('dimension','drawing-board',board_anchor(-190,-380,0),'绘图板宽 1120 mm',endpoints=[board_anchor(-750,-369,0),board_anchor(370,-369,0)],value_mm=1120)]
stats=dict(solids=len(comp.Solids()),faces=len(comp.Faces()),brep_edges=len(comp.Edges()),mesh_triangles=sum(len(p['triangles'])//3 for p in mesh),through_holes=holes,tool_holes=12,adjustment_holes=18,diameter_mm=22,tilt_deg=16,board_width_mm=1120)
bounds=comp.BoundingBox()
(dest/'table-mesh.json').write_text(json.dumps(dict(unit='mm',up='Y',groups=mesh,stats=stats,annotations=annotations,bounds=[bounds.xmin,bounds.ymin,bounds.zmin,bounds.xmax,bounds.ymax,bounds.zmax]),separators=(',',':'),ensure_ascii=False),encoding='utf-8')
print(stats,flush=True)
