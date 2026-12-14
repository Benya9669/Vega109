"""VEGA SU-109. Millimetres, front at Y=0, print face at Z=0."""
from pathlib import Path
import math
import manifold3d as md
from matplotlib.font_manager import FontProperties
from matplotlib.textpath import TextPath
import trimesh

OUT = Path(__file__).resolve().parent
M = md.Manifold
W, D, H = 150, 84, 40.4
WALL, SPLIT = 2.2, 17.4
X, Y, Z = W / 2 - 43, D - 18.2, 8  # underside centre of Zero 2W
PITCH = 58, 23
STOP = 16  # from PCB bottom to pressure pads incl. fasteners
OLED_W, OLED_H, OLED_OFFSET = 25.2, 26.0, 0.0  # SKU 66632198949, centred image assumed
OLED_PITCH = 21.0, 21.8  # vertical 858.27 mil, for visual reference only
GLASS_W, GLASS_H = 25.2, 19.0
WINDOW_W, WINDOW_H = 23.8, 14.6
SEAT, BOSS = 2.2, 4.2
M3, M25 = 2.65, 2.15
SIDES = (-1, 1)
SCREWS = [(s*(W/2-5.8), y) for s in SIDES for y in (11, D-5.2)]
MOUNTS = [(X+s*PITCH[0]/2, Y+t*PITCH[1]/2) for s in SIDES for t in SIDES]
CLIPS = [(s*(OLED_W/2+3.8), t*(OLED_H/2-1.8)) for s in SIDES for t in SIDES]


def box(x, y, z, width, depth, height, radius=0):
    profile = md.CrossSection.square((width-2*radius, depth-2*radius), True)
    if radius:
        profile = profile.offset(radius, quality=32)
    return profile.extrude(height).translate((x, y, z))


def pin(x, y, z, diameter, height, end=None):
    return M.cylinder(height, diameter/2, (end or diameter)/2, 40).translate((x, y, z))


def union(parts):
    return M.batch_boolean(parts, md.OpType.Add)


def shell(h):
    core = box(0, D/2, WALL, W-2*WALL, D-2*WALL, h, 1)
    body = box(0, D/2, 0, W, D, h, 3.2) - core
    opening = box(0, 0, WALL, W-13, 6, h)
    bosses = [pin(x, y, 0, 8.2, h) for x, y in SCREWS]
    guides = [box(s*(W/2-5), 5.9, 0, 5, 1.8, h) for s in SIDES]
    return union([body-opening, *bosses, *guides])


def base():
    supports = [pin(x,y,0,8.2,Z)-pin(x,y,WALL,6.4,Z) for x,y in MOUNTS]
    for s in SIDES:
        for t in SIDES:
            supports.append(box(X+s*33.85, Y+t*12.7, 0, 2, 5, Z+2))
            supports.append(box(X+s*30.7, Y+t*16.25, 0, 3.6, 1.8, Z+2))
    body = union([shell(SPLIT), *supports])
    cuts = [box(X,D,4.6,57.6,5,SPLIT), box(W/2,Y-.6,3.8,8,18,SPLIT)]
    for x,y in SCREWS:
        cuts.extend([pin(x,y,-1,3.5,SPLIT+2), pin(x,y,-.1,7,1.8,3.4)])
    for centre in (X,-X):
        cuts.extend(box(centre+i*4,Y-5,-1,2.2,21,WALL+2,1) for i in range(-5,6))
    return body-union(cuts)


def lid():
    # Turn over about X, preserving the offset of the board toward the SD slot.
    h = H-SPLIT
    posts = [pin(x,D-y,0,6.8,H-Z-STOP) for x,y in MOUNTS]
    cuts = [pin(x,D-y,h-12,M3,13) for x,y in SCREWS]
    for centre in (X,-X):
        for i in range(-6,7):
            for y in (D-19,D-41):
                cuts.append(box(centre+i*4,y,-1,2.2,18,WALL+2,1))
    # Build with the same rear/front orientation as the base, then mirror Y.
    return union([shell(h).mirror((0,1,0)).translate((0,D,0)),*posts])-union(cuts)


def text_cut(label,x,y,w,font):
    # The outer contours are clockwise before the Y flip.
    path = TextPath((0,0),label,size=64,prop=FontProperties(family=font,weight="bold"))
    bounds = path.get_extents()
    k = w/bounds.width
    contours = [((p-[(bounds.x0+bounds.x1)/2,(bounds.y0+bounds.y1)/2])*[k,-k])+[x,y]
                for p in path.to_polygons()]
    shape = md.CrossSection(contours).simplify(.025)
    if shape.area() < 1:
        raise ValueError(f"Bad marking {label}")
    return shape.extrude(.6).translate((0,0,-.2))


def panel(test=False):
    # The face prints on the bed. Negative Y points to the pin header.
    w = 46 if test else W-7.2
    parts = [box(0,0,0,w,H-2*WALL-.6,WALL,.65)]
    cuts = [box(0,-OLED_OFFSET,-1,WINDOW_W,WINDOW_H,WALL+2,.65)]
    flare = md.CrossSection.square((25.4,15.4),True).offset(1,quality=32)
    cuts.append(flare.extrude(1.6,scale_top=(.86,.83)).translate((0,-OLED_OFFSET,-.05)))
    for x,y in CLIPS:
        parts.append(pin(x,y,0,6,WALL+BOSS))
        cuts.append(pin(x,y,1.2,M25,6))
        parts.append(box(math.copysign(OLED_W/2-2.5,x),y+math.copysign(.5,y),0,4.8,2.4,WALL+SEAT))
    for s in SIDES:
        parts.append(box(s*(OLED_W/2+1.1),0,0,1.5,15,WALL+BOSS))
        for t in SIDES:
            parts.append(box(t*9.5,s*(OLED_H/2+1.1),0,4,1.5,WALL+BOSS))
    if not test:
        cuts += [text_cut("Vega",-55,-3,19,"DejaVu Serif"),
                 text_cut("SU-109",55,-3,17,"DejaVu Sans"),
                 text_cut("STEREO",55,3.4,15,"DejaVu Sans"),
                 box(-55,3.4,-.2,18,.65,.6)]
        for s in SIDES:
            cuts.append(box(0,s*14.8,-.2,W-16,.6,.6))
    return union(parts)-union(cuts)


def bezel():
    # Applied separately with thin transfer tape. No support bridges or change of filament.
    return box(0,0,0,84,20,1.4,1) - box(0,0,-1,28,17,4,.8)


def clip():
    return box(-2,0,0,9.6,5.6,2,2)-pin(0,0,-1,2.9,4)


def front(part, depth, up=0):
    return part.rotate((-90,0,0)).translate((0,depth,H/2+up))


def assembly(models):
    bottom,top,face,trim,tab = models
    parts = [bottom,top.rotate((180,0,0)).translate((0,D,H)),front(face,2.5),
             front(trim,1,OLED_OFFSET)]
    for x,y in CLIPS:
        oriented = tab if x>0 else tab.rotate((0,0,180))
        parts.append(front(oriented,2.5+WALL+BOSS,-y).translate((x,0,0)))
    return parts


def verify(parts):
    # Check worst-case board displacement and the active image at normal incidence.
    for glass, board, window, image in ((GLASS_W,OLED_W,WINDOW_W,21.74),
                                        (GLASS_H,OLED_H,WINDOW_H,10.86)):
        if window < image+.7 or window+.7 > min(glass,board):
            raise ValueError("Insufficient allowance for OLED motion")
    if abs(OLED_OFFSET)+GLASS_H/2+.35 >= OLED_H/2-2.5:
        raise ValueError("Glass could hit corner supports")
    seat = 2.5+WALL+SEAT
    spaces = {"Orange Pi":box(X,Y,Z,65,30,14),
              "cables":box(X,D+1.5,5,57,8,12),
              "microSD":box(X+40.5,Y-.6,5,16,16,10),
              "antenna":box(-X,D-3.4,21,64,2,14),
              "OLED":front(box(0,0,0,OLED_W,OLED_H,1.6),seat),
              "OLED glass":front(box(0,0,0,GLASS_W,GLASS_H,2),seat-2,OLED_OFFSET),
              "header":front(box(0,0,0,12,3,14),seat+1.6,OLED_H/2-1.5),
              "solder":front(box(0,0,0,12,3,2),seat-2,OLED_H/2-1.5),
              "display":front(box(0,0,0,22.44,11.56,seat-2),0,OLED_OFFSET),
              "GPIO cable":box(X,Y-13,Z+8,50,5,18)}
    for i,(x,y) in enumerate(MOUNTS):
        spaces[f"nut {i}"] = pin(x,y,3,5.8,5)
    for i,part in enumerate(parts):
        for name,other in spaces.items():
            overlap = (part ^ other).volume()
            if overlap > .0001:
                raise ValueError(f"Part {i} intersects {name} by {overlap:.3f} mm3")
        spaces[f"part {i}"] = part


def mesh(part):
    solid = part.simplify(1e-6)
    if solid.status()!=md.Error.NoError or len(solid.decompose())!=1:
        raise ValueError("Invalid solid")
    raw = solid.to_mesh()
    result = trimesh.Trimesh(raw.vert_properties[:,:3], raw.tri_verts)
    if not result.is_volume:
        raise ValueError("Mesh not watertight")
    return result


def save(name, part):
    path = OUT/(name+".stl")
    mesh(part).export(path)
    check = trimesh.load_mesh(path)
    if not check.is_volume or abs(check.bounds[0,2])>1e-5:
        raise ValueError(f"{name} failed STL validation")
    print(name, check.extents.round(2), round(check.volume/1000,2), "cm3")
    return check


def plate(name, items):
    scene = trimesh.Scene()
    for model,x,y in items:
        item = model.copy()
        scene.add_geometry(item.apply_translation([x-item.bounds[0,0],y-item.bounds[0,1],0]))
    path = OUT/(name+".3mf")
    scene.export(path)
    placed = trimesh.load_scene(path).dump()
    if len(placed)!=len(items) or not all(p.is_volume for p in placed):
        raise ValueError("Invalid 3MF plate")
    for i,part in enumerate(placed):
        lo,hi = part.bounds
        if abs(lo[2])>1e-5 or min(lo[:2])<0 or max(hi[:2])>180:
            raise ValueError("Part outside 180 mm bed")
        for other in placed[:i]:
            a,b = other.bounds
            if not ((hi[:2]<a[:2]).any() or (b[:2]<lo[:2]).any()):
                raise ValueError("Overlapping parts on bed")


if __name__=="__main__":
    models = [base(),lid(),panel(),bezel(),clip()]
    verify(assembly(models))
    names = ["base","lid","face","bezel","clip-x4"]
    bottom,top,face,trim,tab = [save(n,m) for n,m in zip(names,models)]
    coupon = save("oled-test",panel(test=True))
    plate("01-graphite",[(bottom,15,3),(top,15,93)])
    plate("02-silver",[(face,18,70)] + [(tab,61+i*16,112) for i in range(4)])
    plate("03-black",[(trim,48,80)])
    plate("fit-test",[(coupon,66,72)]+[(tab,60+i*16,114) for i in range(4)])
