"""Clip stroke centre lines against eraser samples and their swept interiors."""
import math

from .wire import require


def band(value, delta, low, high):
    if not delta:
        return (0., 1.) if low <= value <= high else (1., 0.)
    a, b = (low-value)/delta, (high-value)/delta
    return min(a,b), max(a,b)


def cuts(x, y, dx, dy, erasers):
    """Parameter intervals on one segment. Separate eraser paths never join."""
    length = dx*dx+dy*dy
    for marks in erasers:
        previous = None
        for u,v,size in marks:
            radius = size/2
            px,py = u-x,v-y
            if length:
                mid = (px*dx+py*dy)/length
                span = radius**2 - (px*dy-py*dx)**2/length
                if span > 0:
                    half = math.sqrt(span/length)
                    yield mid-half,mid+half
            elif px*px+py*py < radius**2:
                yield 0.,1.
            if previous:
                # Approximate a variable-width sweep by the narrower strip plus end disks.
                a,b,r = previous
                ux,uy = u-a,v-b
                distance = math.hypot(ux,uy)
                if distance:
                    ux,uy = ux/distance,uy/distance
                    i,j = band((x-a)*ux+(y-b)*uy,dx*ux+dy*uy,0,distance)
                    width = min(r,radius)
                    k,l = band((x-a)*uy-(y-b)*ux,dx*uy-dy*ux,-width,width)
                    yield max(i,k),min(j,l)
            previous = u,v,radius


def surviving_runs(points, erasers, *, limit=1_000_000):
    """Keep gaps even when a long segment has no sample inside an eraser."""
    xy = [(x,y) for x,y,_ in points]
    if not erasers:
        require(len(xy)<=limit,'输出端点过多')
        return [xy]
    runs = []
    count = 0
    for (x,y),(u,v) in zip(xy,xy[1:] or xy):
        dx,dy = u-x,v-y
        intervals = []
        for lo,hi in cuts(x,y,dx,dy,erasers):
            if max(lo,0) < min(hi,1):
                intervals.append((max(lo,0),min(hi,1)))
                require(len(intervals)<=100000,'单段擦除轨迹过多')
        start = 0.
        intervals.sort()
        intervals.append((1.,1.))
        for lo,hi in intervals:
            if lo > start:
                first = (x,y) if not start else (x+dx*start,y+dy*start)
                last = (u,v) if lo==1 else (x+dx*lo,y+dy*lo)
                split = not runs or first!=runs[-1][-1]
                limit -= 2 if split else 1
                require(limit>=0,'输出端点过多')
                if split:
                    runs.append([first])
                runs[-1].append(last)
                count += 1
                require(count<=500000,'擦除后笔画片段过多')
            start = max(start,hi)
    return runs
