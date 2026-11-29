"""Extract the supplied Minecraft construction plates and three rectified exterior faces."""
from pathlib import Path
import cv2
import numpy as np

here = Path(__file__).resolve().parent
source = here.parents[1] / '视频-开场' / '我的世界的部分，注意删掉前面不用的' / '我的世界_剪去片头.mp4'
out = here / 'assets' / 'matchbox'
out.mkdir(exist_ok=True)
capture = cv2.VideoCapture(str(source))
first, last = 33, 138
crop = (474, 75, 710, 576)
tilew, tileh = 568, 460
columns, rows = 4, 3

def get(i):
    capture.set(cv2.CAP_PROP_POS_FRAMES, i)
    ok, f = capture.read()
    if not ok: raise RuntimeError(i)
    return f

def foreground(f):
    # The scene outside the geometry is a neutral low-luminance studio floor.
    # Edges are preserved, and filled components recover dark hair, clothes and gaps.
    x,y,w,h = crop
    a=f[y:y+h,x:x+w]
    low=a.min(axis=2).astype(np.int16)
    high=a.max(axis=2).astype(np.int16)
    mask=((high>49)|((high-low>15)&(high>35))).astype(np.uint8)*255
    mask=cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3,3),np.uint8))
    contours=cv2.findContours(mask,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)[0]
    keep=np.zeros_like(mask)
    for c in contours:
        if cv2.contourArea(c)>11: cv2.drawContours(keep,[c],0,255,-1)
    alpha=cv2.GaussianBlur(keep,(3,3),.48).astype(float)/255
    rgba=np.dstack((a*alpha[:,:,None],alpha*255)).astype(np.uint8)
    scaled=cv2.resize(rgba,(tilew,tileh),interpolation=cv2.INTER_AREA)
    scale=scaled[:,:,3:4].astype(float)/255
    scaled[:,:,:3]=np.clip(scaled[:,:,:3]/np.maximum(scale,.004),0,255).astype(np.uint8)
    return scaled

for seq,idx in enumerate(range(first,last+1)):
    slot=seq%(columns*rows)
    if slot==0: atlas=np.zeros((tileh*rows,tilew*columns,4),np.uint8)
    x=slot%columns*tilew; y=slot//columns*tileh
    atlas[y:y+tileh,x:x+tilew]=foreground(get(idx))
    if slot==columns*rows-1 or idx==last:
        cv2.imwrite(str(out/f'build-{seq//(columns*rows)}.webp'),atlas,[cv2.IMWRITE_WEBP_QUALITY,91])

frame=get(137)
def rectify(name,corners,w,h):
    target=np.float32([[0,0],[w-1,0],[w-1,h-1],[0,h-1]])
    mat=cv2.getPerspectiveTransform(np.float32(corners),target)
    patch=cv2.warpPerspective(frame,mat,(w,h),flags=cv2.INTER_CUBIC)
    cv2.imwrite(str(out/(name+'.webp')),patch,[cv2.IMWRITE_WEBP_QUALITY,95])
rectify('front',[(649,282),(1009,209),(974,487),(649,610)],560,392)
rectify('left',[(484,205),(649,282),(649,610),(498,477)],382,392)
rectify('roof',[(484,205),(804,159),(1009,209),(649,282)],560,390)
capture.release()
