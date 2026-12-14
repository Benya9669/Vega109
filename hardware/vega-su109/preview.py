"""Export real mesh coordinates and a virtual display for the offline viewer."""
import base64
import json
import sys
import numpy as np
from case import OUT, X, Y, Z, H, OLED_PITCH, GLASS_W, GLASS_H, OLED_W, OLED_H, OLED_OFFSET
from case import assembly, base, lid, panel, bezel, clip, box, front, pin, mesh, union

ROOT = OUT.parents[1]
sys.path.insert(0,str(ROOT / "backend"))
from vega.oled import Screen, Renderer, alignment_frame


def encode(data):
    return base64.b64encode(data.tobytes()).decode("ascii")


def scene():
    models = [base(),lid(),panel(),bezel(),clip()]
    result = []
    def add(part, color, shift, layer):
        m = mesh(part)
        pts = m.triangles.reshape(-1,3)
        normals = np.repeat(m.face_normals,3,axis=0)
        coords = np.concatenate((pts,normals),axis=1).astype("<f4")
        result.append([encode(coords),color,shift,layer])

    for i,part in enumerate(assembly(models)):
        delta = [[0,0,-12],[0,0,45],[0,-30,0],[0,-46,0]][i] if i<4 else [0,-5,0]
        color = ["34373b","34373b","d6d3c8","171c22"][i] if i<4 else "acb2ae"
        add(part,color,delta,i)
    # Approximate electronics are guides, never sent to the slicer.
    add(box(X,Y,Z,65,30,1.2,2.4),"176b66",[0,0,3],8)
    add(box(X-5,Y,Z+1.2,28,21,5,1.2),"a85b32",[0,0,3],9)
    for x,w in [(-20,10),(0,14),(20,10)]:
        add(box(X+x,Y+13,Z+1.2,w,6,3.8,.5),"a9abad",[0,0,3],9)
    oled = box(0,0,0,OLED_W,OLED_H,1.6)
    for sx in (-1,1):
        for sy in (-1,1):
            oled -= pin(sx*OLED_PITCH[0]/2,sy*OLED_PITCH[1]/2,-1,2,4)
    for i in range(4):
        add(front(pin((i-1.5)*2.54,-OLED_H/2+1.5,0,.7,12),5.5),"cfaf62",[0,-16,0],10)
    add(front(oled,6.9),"234c75",[0,-16,0],10)
    add(front(box(0,0,0,GLASS_W,GLASS_H,2,.8),4.9,OLED_OFFSET),"0a1119",[0,-16,0],11)
    for x in (-62,62):
        for y in (11,72):
            add(pin(x,y,-3,14,3,16),"212226",[0,0,-12],12)
    sample = Screen("Bluetooth","After Midnight","Night Transit","LDAC","38%",True,68)
    pixels = Renderer(ROOT/"frontend/fonts").image(sample,0)
    packed = np.frombuffer(alignment_frame(), dtype="uint8").reshape(8,128)
    pattern = np.unpackbits(packed[:,None,:],axis=1,bitorder="little")*255
    return {"pattern":encode(pattern),"screenZ":H/2+OLED_OFFSET,"parts":result,"pixels":encode(np.asarray(pixels,dtype="uint8")*255)}


if __name__=="__main__":
    (OUT/"geometry.js").write_text("const geometry="+json.dumps(scene())+";\n",encoding="ascii")
