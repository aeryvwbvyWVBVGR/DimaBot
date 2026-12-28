"""Full-size emoji effects on a 9×9 grid, each resolving into its own symbol."""
from math import atan2, cos, hypot, pi, sin

import heart


def pulse(x, y, t):
    if heart.HEART[y][x] == ".":
        edge, pos = divmod(t%32, 8)
        sparkle = ((pos, 0), (8, pos), (8-pos, 8), (0, 8-pos))[edge]
        return "✨" if t < 61 and (x, y) == sparkle else "🤍"
    radius = max(abs(x-4), abs(y-4))
    if t < 28:
        # Keep the silhouette visible while the double heartbeat travels through it.
        beat = (t-1) % 14
        if radius == beat or radius == beat-5:
            return "🩷"
        if beat == 4 or beat == 9:
            return "💗" if radius == 3 else "❤️"
        return "❤️"
    band = (x+y if t < 45 else x+8-y) - (t-28)%17
    return "🩷" if -2 <= band <= -1 else ("💜" if band == 0 else "❤️")


def bloom(x, y, t):
    if y > 4:
        leaf = (y == 7 and abs(x-4) == 1) or (y == 6 and abs(x-4) == 2)
        if x == 4 or leaf:
            return "💚"
    sway = round(sin(t*pi/14)) if y < 4 else 0
    dx = x-4-sway
    width = 1 if y == 4 or (y <= 2 and t%20 in (9, 10, 11)) else 2
    if 1 <= y <= 4 and abs(dx) <= width and (y != 1 or dx%2 == 0):
        return ("❤️", "🩷", "💜", "🩷")[(abs(dx)+y+t//4) % 4]
    if (x, y) in ((1, 8-t%9), (7, 8-(t+4)%9), (t%9, 0)):
        return "✨"
    return "🤍"


def star(x, y, t):
    a, b = x-4, y-4
    r = hypot(a, b)
    phase = t*pi/30
    theta = atan2(a, -b)-phase
    edge = 3.17 + 1.4*cos(5*theta)
    if r <= edge:
        return "💛" if r <= edge-1 else "⭐"
    if (x, y) == (round(4+4*cos(phase*2)), round(4+4*sin(phase*2))):
        return "✨"
    return "💙"


def fire(x, y, t):
    h = 8-y
    dx = x-4-round(1.3*sin(t*.53+h*.85)*h/8)
    if abs(dx) <= (2, 3, 3, 3, 2, 2, 1, 1, 0)[h]:
        if h <= 5 and abs(dx) + h/2 + sin(t*.6+h) < 2.3:
            return "💛"
        return "🧡" if h + abs(dx)*2 + sin(t+h) < 7 else "❤️"
    if h > 4 and (x+h+t//2)%8 == 3 and h == 5+t%4:
        return "✨"
    return "🖤"


def wave(x, y, t):
    # A continuous rise and descent, with a second dolphin following the first.
    path = (6, 5, 4, 3, 2, 1, 1, 1, 2, 3, 4, 5, 6)
    for i in (0, 10):
        k = (t+i)%20
        if k < len(path):
            col = round(k*8/(len(path)-1))
            if (x, y) == (col if i == 0 else 8-col, path[k]):
                return "🐬"
    if (x, y) == (7, 1):
        return "☀️"
    line = round(4.5+1.4*sin((x-.72*t)*pi/4))
    return "🤍" if y < line else ("🩵", "💙", "💙", "💜")[min(3, y-line)]


def party(x, y, t):
    # Open on a burst. The next rocket rises while the previous sparks fall.
    for i, (start, cx, cy) in enumerate(((-9, 4, 4), (8, 3, 3), (25, 5, 4), (42, 4, 4))):
        k = t-start
        if i == 3 and k >= 13:
            k = 12 - (k-12)//2
        if not 0 <= k < 18:
            continue
        if k < 5:
            if x == cx and 8-k <= y <= 10-k:
                return "🚀" if y == 8-k else "✨"
            continue
        fall = max(0, k-11)//2
        dx, dy = abs(x-cx), abs(y-cy-fall)
        if dx == dy == 0 and k <= 10:
            return "🎉"
        age = k-5-max(dx, dy)-fall
        if (not dx or not dy or dx == dy) and 0 <= age < 5:
            return ("✨", "💛", "🩷", "💜", "🩵", "💚")[(age+i)%6]
    return "🖤"


def wings(x, y, t):
    d = abs(x-4)
    if d == 0 and y == 4:
        return "🦋"
    if (d == 0 and 2 <= y <= 6) or (d == 1 and y == 1):
        return "🖤"
    radius = (0, 0, 3, 4, 3, 2, 3, 2, 0)[y]
    folded = round((1-cos(t*pi/7))*1.15)
    if 0 < d <= max(1, radius-folded) and radius:
        if d == max(1, radius-folded):
            return "💜"
        return ("🩵", "💙", "🩷", "💛")[(d+y+t//4)%4]
    return "✨" if (x in (0, 8) and (y+t+x)%9 == 0) else "🤍"


def rainbow(x, y, t):
    if (x, y) == (round(4-4*cos(t*pi/24)), round(6-5*abs(sin(t*pi/24)))):
        return "🌟"
    if y >= 6:
        return "🤍" if (x+t//2)%7 not in (2, 3) or y == 8 else "🩵"
    r = round(hypot(1.25*(x-4), y-6))
    if 1 <= r <= 5:
        return ("💜", "💙", "💚", "💛", "❤️")[r-1]
    return "🩵"


def moon(x, y, t):
    a, b = x-4, y-4
    if a*a+b*b <= 12:
        edge = cos(t*pi/15)*max(0, 12-b*b)**.5
        lit = (a if t%30 < 15 else -a) <= edge
        return ("💛" if (x, y) in ((3, 2), (5, 5), (2, 4)) else "🤍") if lit else "💙"
    if (x, y) in ((t%9, 0), ((t+4)%9, 8), (0, (t+2)%9), (8, (t+6)%9)):
        return "✨"
    return "🖤"


def gem(x, y, t):
    w = (0, 2, 3, 4, 3, 2, 1, 0, -1)[y]
    dx = abs(x-4)
    if 1 <= y <= 7 and dx <= w:
        if (x+y-t)%12 == 0:
            return "✨"
        if y == 3 or dx == w or y+2*dx == 6:
            return "🩵"
        return ("💜", "💙", "🩵", "💙")[(t//5+dx)%4]
    return "✨" if (y, dx) == (t%9, 3) else "🖤"


def orbit(x, y, t):
    angle = t*pi/15
    a, b = x-4, y-4
    radius = max(.15, min(1, (67-t)/9))
    if (a, b) == (round(4*radius*cos(angle)), round(3*radius*sin(angle))):
        return "🌍"
    if (a, b) == (round(2*radius*cos(-2*angle)), round(2*radius*sin(-2*angle))):
        return "🪐"
    if a == b == 0:
        return "☀️"
    if abs(a)+abs(b) == 1:
        return "💛" if t%3 else "🧡"
    return "✨" if (a*a+b*b > 12 and (3*x+y+t//2)%12 == 0) else "🖤"


# A closed path, each move one cell. The tail follows the head around the bends.
TRACK = ([(x, 1) for x in range(1, 8)] + [(7, y) for y in range(2, 8)] +
         [(x, 7) for x in range(6, 0, -1)] + [(1, y) for y in range(6, 4, -1)] +
         [(x, 5) for x in range(2, 6)] + [(5, 4)] +
         [(x, 3) for x in range(5, 0, -1)] + [(1, 2)])


def snake(x, y, t):
    if (x, y) == TRACK[t%len(TRACK)]:
        return "🐍"
    if (x, y) == TRACK[((t//8+1)*8)%len(TRACK)]:
        return "🍎"
    for age in range(1, 9+t//8):
        if (x, y) == TRACK[(t-age)%len(TRACK)]:
            return "💚" if age%2 else "💛"
    return "🖤"


def letter(x, y, t):
    k = min(t+6, 65)%22
    flap = min(6, k, 21-k)
    if (x, y) == (4, 7):
        return "💌"
    if 1 <= x <= 7 and 4 <= y <= 7:
        return "💙" if y == 4+min(x-1, 7-x) else "🤍"
    if y <= 3 and flap > 1:
        h = y-6+flap
        if (h == 0 and abs(x-4) in (1, 2)) or (1 <= h <= 3 and abs(x-4) <= 3-h):
            return "❤️" if k%4 else "🩷"
    if abs(x-4) <= 3 and y < 4 and 4-y+abs(x-4) <= min(flap, 4):
        return "🩵"
    return "✨" if x in (0, 8) and y == (x+t)%9 else "💜"


# Command, button, drawing function, duration in full-size ticks.
SHOWS = (
    ("pulse", "💓 Пульс", pulse, 62),
    ("bloom", "🌷 Тюльпан", bloom, 56),
    ("star", "⭐ Звезда", star, 60),
    ("fire", "🔥 Пламя", fire, 56),
    ("wave", "🌊 Волна", wave, 60),
    ("party", "🎆 Салют", party, 54),
    ("wings", "🦋 Бабочка", wings, 56),
    ("rainbow", "🌈 Радуга", rainbow, 64),
    ("moon", "🌙 Луна", moon, 55),
    ("gem", "💎 Алмаз", gem, 56),
    ("orbit", "🪐 Орбита", orbit, 59),
    ("snake", "🐍 Змейка", snake, 55),
    ("letter", "💌 Письмо", letter, 59),
)


def render(pattern, tick, side, icon):
    """Continue moving inside a closing window. Keep compound emoji intact."""
    start = (9-side)//2

    def cell(x, y):
        if side <= 4 and x == y == 4:
            return icon
        return pattern(x, y, tick)

    window = range(start, start+side)
    return "\n".join("".join(cell(x, y) for x in window) for y in window)


def show(pattern, count, icon):
    previous = None
    for tick in range(count+8):
        side = min(9, count+8-tick)
        frame = render(pattern, tick, side, icon)
        if frame != previous:
            yield frame
        previous = frame


FRAMES = {"gogo": heart.FRAMES}
LABELS = {"gogo": "❤️ Сердце"}
for key, label, pattern, count in SHOWS:
    FRAMES[key] = tuple(show(pattern, count, label.split()[0]))
    LABELS[key] = label
