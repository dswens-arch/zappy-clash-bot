"""
bloom_art.py — the eight surprise blooms and the closed bud, drawn with Pillow.
Every sprite is 110x120 pixels with the stem entering the ground at BASE.
"""

import math
import random
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter


def _outline(layer, col):
    out = Image.new("RGBA", layer.size, col + (255,))
    out.putalpha(layer.getchannel("A").filter(ImageFilter.MaxFilter(3)))
    out.alpha_composite(layer)
    return out


def _shade(c, f):
    return tuple(max(0, min(255, int(v * f))) for v in c)


W,H=110,120; BASE=(55,114)
def new(): return Image.new("RGBA",(W,H),(0,0,0,0))
def ol(l,c): return _outline(l,c)
def put(dst,fn,edge):
    l=new(); fn(ImageDraw.Draw(l)); dst.alpha_composite(ol(l,edge))
def bez(p0,p1,p2,n=40):
    return [tuple((1-t)**2*p0[i]+2*(1-t)*t*p1[i]+t*t*p2[i] for i in range(2)) for t in (k/n for k in range(n+1))]
def stem(img,pts,w=3,c=(64,142,98),e=(30,70,62)): put(img,lambda d:d.line(pts,fill=c,width=w,joint="curve"),e)
def leaf(img,x,y,s,L=14,c=(92,176,112)):
    put(img,lambda d:d.polygon([(x,y),(x+s*L*.5,y-L*.55),(x+s*L,y-L*.4),(x+s*L*.55,y+2)],fill=c),(30,80,62))
def twink(d,x,y,c,s=2):
    d.line([x-s,y,x+s,y],fill=c); d.line([x,y-s,x,y+s],fill=c); d.point((x,y),fill=(255,255,255))
def dot(d,x,y,r,c): d.ellipse([x-r,y-r,x+r,y+r],fill=c)

def firework():
    im=new(); stem(im,bez(BASE,(62,86),(55,48)),3); leaf(im,57,92,1); leaf(im,56,76,-1)
    d=ImageDraw.Draw(im); r=random.Random(5)
    def burst(cx,cy,R0,n,c1,c2):
        for k in range(n):
            a=k*6.283/n+.2; L=R0*(1 if k%2 else .68)
            ex,ey=cx+math.cos(a)*L,cy+math.sin(a)*L
            d.line([(cx+math.cos(a)*4,cy+math.sin(a)*4),(ex,ey)],fill=c1,width=1)
            put(im,lambda q:dot(q,ex,ey,2 if k%2 else 1,c2),(130,50,30))
    burst(55,44,34,18,(255,150,60),(255,214,60))
    burst(55,44,18,10,(255,236,140),(255,110,60))
    for sx,sy in [(24,16),(90,24),(88,74)]:
        stem(im,bez((55,48),((55+sx)/2,sy+14),(sx,sy)),1,(120,150,80),(50,60,40)); d=ImageDraw.Draw(im); burst(sx,sy,10,10,(255,196,60),(255,240,150))
    put(im,lambda q:dot(q,55,44,5,(255,250,210)),(180,110,40))
    return im
def lantern():
    im=new(); stem(im,bez(BASE,(40,20),(66,16)),4,(110,90,70),(52,36,30)); stem(im,bez((66,16),(92,14),(98,34)),2,(110,90,70),(52,36,30))
    leaf(im,51,88,-1,18); leaf(im,50,70,1,16)
    for x,y,top,s in [(30,48,(48,40),1.0),(68,42,(70,18),1.2),(96,60,(98,34),.9),(46,74,(48,62),.7)]:
        d=ImageDraw.Draw(im); d.line([top,(x,y-12*s)],fill=(60,40,30))
        g=Image.new("RGBA",im.size,(0,0,0,0)); dot(ImageDraw.Draw(g),x,y,17*s,(255,170,60,70)); im.alpha_composite(g.filter(ImageFilter.GaussianBlur(3)))
        def body(q):
            q.ellipse([x-10*s,y-12*s,x+10*s,y+11*s],fill=(244,100,60))
        put(im,body,(120,36,30)); d=ImageDraw.Draw(im)
        d.ellipse([x-5*s,y-11*s,x+5*s,y+10*s],fill=(255,160,70)); d.ellipse([x-2*s,y-8*s,x+2*s,y+7*s],fill=(255,230,130))
        d.rectangle([x-4*s,y-13*s,x+4*s,y-11*s],fill=(90,60,40)); d.line([(x,y+11*s),(x,y+17*s)],fill=(255,214,90))
        d.rectangle([x-1,y+16*s,x+1,y+19*s],fill=(255,214,90))
    d=ImageDraw.Draw(im)
    for x,y in [(14,34),(82,86),(20,70)]: put(im,lambda q:dot(q,x,y,2,(190,255,140)),(40,110,70))
    return im
def crystal():
    im=new()
    def shard(bx,by,tx,ty,w,light,mid,dark):
        dx,dy=tx-bx,ty-by; L=math.hypot(dx,dy); nx,ny=-dy/L*w,dx/L*w
        a=(bx+nx*.6,by+ny*.6); b=(bx+dx*.72+nx,by+dy*.72+ny); c=(tx,ty); e=(bx+dx*.72-nx,by+dy*.72-ny); f=(bx-nx*.6,by-ny*.6)
        put(im,lambda q:q.polygon([a,b,c,e,f],fill=mid),(34,50,110))
        d=ImageDraw.Draw(im); d.polygon([a,b,c,(bx+dx*.7,by+dy*.7),(bx,by)],fill=light); d.line([(bx,by),c],fill=(240,255,255)); d.line([e,f],fill=dark)
    C=((170,240,255),(100,190,245),(70,120,210)); P=((220,200,255),(160,130,245),(104,80,190))
    shard(48,112,14,60,8,*P); shard(62,112,98,56,8,*P); shard(52,112,32,30,9,*C); shard(58,112,80,26,9,*C); shard(55,113,56,6,12,*C)
    shard(46,114,26,90,6,*C); shard(66,114,88,92,6,*P)
    d=ImageDraw.Draw(im)
    for x,y,s in [(56,6,5),(18,34,3),(96,34,3),(40,14,2),(86,74,2)]: twink(d,x,y,(210,250,255),s)
    return im
def frost_lily():
    im=new(); stem(im,bez(BASE,(46,80),(55,52)),4); leaf(im,52,106,-1,30); leaf(im,53,96,1,28)
    def petal(a,L,w,c):
        ca,sa=math.cos(a),math.sin(a); cx,cy=55,52
        pts=[]
        for t in range(0,21):
            u=t/20; s=math.sin(u*math.pi)*w; pts.append((cx+ca*L*u-sa*s, cy+sa*L*u+ca*s+ (u**3)*14))
        for t in range(20,-1,-1):
            u=t/20; s=math.sin(u*math.pi)*w; pts.append((cx+ca*L*u+sa*s, cy+sa*L*u-ca*s+(u**3)*14))
        put(im,lambda q:q.polygon(pts,fill=c),(80,110,170))
        ImageDraw.Draw(im).line([(cx+ca*L*u/20,cy+sa*L*u/20+(u/20)**3*14) for u in range(3,16)],fill=(150,200,255))
    for a in (-2.75,-.39,-1.57): petal(a,40,11,(206,228,255))
    for a in (-2.15,-.99,-1.57): petal(a,34,10,(250,253,255))
    d=ImageDraw.Draw(im)
    for dx,dy in [(-11,-24),(0,-30),(12,-23)]:
        d.line([(55,50),(55+dx,50+dy)],fill=(120,170,220)); put(im,lambda q:dot(q,55+dx,50+dy,2,(255,214,90)),(150,100,40)); d=ImageDraw.Draw(im)
    for x,y in [(14,22),(96,18),(24,70),(92,72),(55,6)]: twink(d,x,y,(220,240,255),3)
    return im
def bubble():
    im=new(); stem(im,bez(BASE,(70,86),(52,62)),3,(90,150,160),(30,70,80)); leaf(im,60,92,1,14,(110,200,190))
    for x,y,r,c in [(50,46,24,(255,150,230)),(80,60,13,(140,230,255)),(24,66,11,(190,160,255)),(76,24,11,(150,255,220)),(26,22,8,(255,200,240)),(92,38,6,(190,160,255)),(52,8,5,(140,230,255))]:
        if r<23: ImageDraw.Draw(im).line(bez((52,62),((52+x)/2,(62+y)/2+8),(x,y+r)),fill=(90,150,160))
        l=new(); q=ImageDraw.Draw(l)
        q.ellipse([x-r,y-r,x+r,y+r],fill=c+(105,),outline=c+(255,),width=2)
        q.arc([x-r+4,y-r+4,x+r-4,y+r-4],180,260,fill=(255,255,255,255),width=2); dot(q,x+r*.4,y+r*.4,max(1,r*.1),(255,255,255,255))
        im.alpha_composite(l)
    d=ImageDraw.Draw(im)
    for x,y in [(44,50),(56,40),(54,56)]: twink(d,x,y,(255,240,150),3)
    return im
def totem():
    im=new(); r=random.Random(11)
    stem(im,[(55,114),(55,96),(51,96),(51,82),(58,82),(58,70)],3)
    for x,y,w,h,c in [(36,60,40,13,(244,80,200)),(46,46,34,13,(90,240,240)),(30,33,36,12,(255,212,56)),(48,20,26,12,(244,80,200)),(42,7,18,12,(90,240,240))]:
        put(im,lambda q:q.rectangle([x,y,x+w,y+h],fill=c),(40,20,70))
        d=ImageDraw.Draw(im); d.rectangle([x,y,x+w,y+2],fill=(255,255,255)); d.rectangle([x,y+h-3,x+w,y+h],fill=_shade(c,.65))
        d.rectangle([x+w//2-3,y+4,x+w//2+3,y+h-4],fill=(255,255,255))
    d=ImageDraw.Draw(im)
    for _ in range(26):
        x,y=r.randint(8,100),r.randint(6,84); s=r.choice([2,3,4])
        if not 32<x<78: d.rectangle([x,y,x+s,y+s],fill=r.choice([(244,80,200),(90,240,240),(255,212,56)]))
    for x0,y0,x1 in [(8,40,28),(80,64,104),(78,28,92)]: d.line([x0,y0,x1,y0],fill=(90,240,240),width=2)
    return im
def mushrooms():
    im=new()
    for x,y,rx,ry,c in [(24,88,15,10,(70,210,180)),(88,80,17,12,(90,220,150)),(55,46,32,22,(52,208,150)),(38,100,9,7,(160,240,170)),(72,102,10,7,(70,210,180))]:
        g=new(); dot(ImageDraw.Draw(g),x,y-ry//2,min(rx+6,y-ry//2-10),(90,255,190,45)); im.alpha_composite(g.filter(ImageFilter.GaussianBlur(4)))
        stem(im,bez((x,114),(x-4,(114+y)//2),(x,y)),max(3,rx//4),(232,236,210),(80,90,80))
        put(im,lambda q:q.pieslice([x-rx,y-ry,x+rx,y+ry],180,360,fill=c),(20,80,70))
        d=ImageDraw.Draw(im); d.line([x-rx+3,y+1,x+rx-3,y+1],fill=(255,244,170),width=2)
        for dx,dy,s in [(-.5,-.45,.14),(.1,-.72,.17),(.55,-.35,.12),(-.05,-.3,.08)]: dot(d,x+dx*rx,y+dy*ry,max(1,rx*s),(240,255,220))
    d=ImageDraw.Draw(im)
    for x,y in [(18,30),(92,34),(80,14),(30,56),(10,64)]: put(im,lambda q:dot(q,x,y,2,(255,238,110)),(150,110,30))
    return im

def saguaro():
    im=new()
    g=new(); dot(ImageDraw.Draw(g),55,46,36,(255,150,60,95)); im.alpha_composite(g.filter(ImageFilter.GaussianBlur(5)))
    d=ImageDraw.Draw(im)
    dot(d,55,46,30,(255,170,70,255))
    for y,h in [(50,2),(57,3),(65,4)]: d.rectangle([20,y,90,y+h-1],fill=(0,0,0,0))
    G,E=(70,170,110),(24,74,62)
    def body(q):
        q.rounded_rectangle([46,28,64,114],9,fill=G)
        q.rounded_rectangle([22,50,33,82],5,fill=G); q.rounded_rectangle([22,72,50,83],5,fill=G)
        q.rounded_rectangle([79,38,90,70],5,fill=G); q.rounded_rectangle([60,60,90,71],5,fill=G)
    put(im,body,E); d=ImageDraw.Draw(im)
    for x,y0,y1 in [(51,34,110),(58,32,112),(27,55,76),(84,43,64)]:
        d.line([x,y0,x,y1],fill=(44,128,92))
        for y in range(y0+3,y1,7): d.point((x-2,y),fill=(240,255,210)); d.point((x+2,y+3),fill=(240,255,210))
    def flower(cx,cy,R0):
        def petals(q):
            for k in range(7):
                a=math.pi+k*math.pi/6
                dot(q,cx+math.cos(a)*R0,cy+math.sin(a)*R0*.85,R0*.55,(255,86,160))
        put(im,petals,(130,24,90))
        put(im,lambda q:dot(q,cx,cy-1,R0*.55,(255,220,90)),(170,100,30))
    flower(55,28,11); flower(27,50,7); flower(85,38,8)
    for x,w,h,c in [(30,9,7,(214,150,90)),(80,11,8,(214,150,90)),(66,5,4,(190,126,80))]:
        put(im,lambda q:q.pieslice([x-w,114-h,x+w,114+h],180,360,fill=c),(100,60,40))
    d=ImageDraw.Draw(im)
    for x,y in [(14,22),(96,18),(100,92),(12,96)]: twink(d,x,y,(255,214,120))
    return im

def bud(col):
    im=new(); stem(im,bez((55,114),(50,92),(55,72)),3); leaf(im,53,100,-1,15); leaf(im,52,90,1,13)
    g=new(); dot(ImageDraw.Draw(g),55,58,25,col+(120,)); im.alpha_composite(g.filter(ImageFilter.GaussianBlur(6)))
    put(im,lambda q:q.polygon([(55,34),(66,46),(70,60),(64,72),(55,76),(46,72),(40,60),(44,46)],fill=col),(40,34,80))
    d=ImageDraw.Draw(im); d.line([(55,36),(50,54),(52,73)],fill=(255,255,255)); d.line([(57,38),(63,56),(58,73)],fill=_shade(col,.7))
    put(im,lambda q:(q.polygon([(55,78),(40,62),(47,76)],fill=(92,176,112)),q.polygon([(55,78),(70,62),(63,76)],fill=(92,176,112))),(30,80,62))
    d=ImageDraw.Draw(im)
    for x,y in [(30,40),(80,46),(55,22)]: twink(d,x,y,(255,244,190),3)
    return im


_SHAPES = {"saguaro": saguaro, "firework": firework, "lantern": lantern, "crystal": crystal,
           "bubble": bubble, "totem": totem, "glowcap": mushrooms, "frost": frost_lily}


@lru_cache(maxsize=32)
def _cached(key, color):
    return bud(color) if key == "bud" else _SHAPES[key]()


def draw(key: str, color: tuple = (196, 214, 255)):
    """A fresh copy of a bloom (by form key) or of a bud tinted `color`."""
    return _cached(key, color).copy()
