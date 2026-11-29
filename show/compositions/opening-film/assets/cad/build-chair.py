"""Build the perforated visitor chair and its independently addressable B-rep pieces."""
from pathlib import Path
from math import ceil
import json
import cadquery as cq

out = Path(__file__).resolve().parent
parts = []
colors = {'shell':'#b4c5c4', 'steel':'#849293', 'pad':'#4c5557', 'fastener':'#b39c72'}
YUP = lambda s: s.rotate((0,0,0), (1,0,0), -90)
def add(name, shape, role):
    parts.append((name, YUP(shape), role))

def rod(start,end,r):
    a,b=cq.Vector(start),cq.Vector(end)
    d=b.sub(a)
    return cq.Solid.makeCylinder(r,d.Length,a,d.normalized())
def plate(w,h,t,r):
    return cq.Workplane("XY").box(w,h,t).edges("|Z").fillet(r)
holes = []
def patterned(w,h,t,r,rows,cols):
    loc=[(i*41+(20.5 if j%2 else 0),j*40) for j in rows for i in cols if abs(i*41+(20.5 if j%2 else 0))<w/2-30]
    holes.append(len(loc))
    return plate(w,h,t,r).faces(">Z").workplane().pushPoints(loc).hole(16).val()
# Seat and lumbar shell are independent manufacturable blanks.
add('seat-shell', patterned(462,410,12,40,range(-4,5),range(-5,6)).translate((0,4,430)), 'shell')
add('back-shell', patterned(460,292,12,44,range(-3,4),range(-5,6)).rotate((0,0,0),(1,0,0),81).translate((0,218,639)), 'shell')
# Four legs and two side armrests. End-cap spheres make smooth frame junctions.
for side in [-1,1]:
    s='L' if side<0 else 'R'
    x=side*211
    railFront=(x,-145,416); railBack=(x,174,416)
    for key,a,b,rad in [
        ('front-leg',(side*240,-195,15),railFront,13),
        ('rear-leg',(side*240,212,15),railBack,13),
        ('seat-rail',railFront,railBack,13),
        ('back-upright',railBack,(x,239,754),11),
        ('arm-front',(x,-113,416),(side*246,-109,592),10),
        ('arm-rail',(side*246,-109,592),(side*246,138,592),10),
        ('arm-rear',(side*246,138,592),railBack,10)]:
        add(s+'-'+key, rod(a,b,rad),'steel')
    for tag,y in [('front',-195),('rear',212)]:
        add(s+'-'+tag+'-glide',cq.Workplane('XY').box(38,43,13).edges('|Z').fillet(8).val().translate((side*240,y,9)),'pad')
    add(s+'-arm-pad',plate(41,222,17,13).val().translate((side*246,15,603)),'pad')
    for y in (-145,148):
        add(s+f'-seat-rivet-{y}',rod((side*201,y,433),(side*201,y,438),5.7),'fastener')
    for h in (547,736):
        add(s+f'-back-rivet-{h}',rod((side*207,200+(h-547)*.16,h),(side*207,211+(h-547)*.16,h),5.7),'fastener')
for y in (-145,146):
    add(f'crossbar-{y}',rod((-211,y,416),(211,y,416),12),'steel')
compound=cq.Compound.makeCompound([s for _,s,_ in parts])
cq.exporters.export(compound,str(out/'Perforated Visitor Chair.step'))
mesh=[]
for name, shape, role in parts:
    vertices, triangles=shape.tessellate(1.25,0.33)
    xyz=lambda v:[round(float(t),2) for t in v.toTuple()]
    edges=[]
    for edge in shape.Edges():
        n=2 if edge.geomType()=='LINE' else min(44,max(11,ceil(edge.Length()/7)))
        pts=[xyz(p) for p in edge.positions([i/(n-1) for i in range(n)])]
        edges.append([a for pos in pts for a in pos])
    mesh.append(dict(name=name,role=role,color=colors[role],vertices=[a for v in vertices for a in xyz(v)],triangles=[a for tri in triangles for a in tri],edges=edges))
stats={'solids':len(compound.Solids()),'faces':len(compound.Faces()),'brep_edges':len(compound.Edges()),'through_holes':sum(holes),'seat_holes':holes[0],'back_holes':holes[1],'diameter_mm':16,'pitch_x_mm':41,'pitch_y_mm':40,'sheet_thickness_mm':12,'mesh_triangles':sum(len(p['triangles'])//3 for p in mesh)}
(out/'chair-mesh.json').write_text(json.dumps(dict(unit='mm',up='Y',groups=mesh,stats=stats),separators=(',',':')),encoding='utf8')
print(stats)
