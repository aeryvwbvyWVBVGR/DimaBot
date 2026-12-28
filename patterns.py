"""Small, deterministic emoji animations. Coordinates run from 0 to 8."""
from math import atan2, cos, hypot, pi, sin

import heart


def canvas(pixel):
    return "\n".join("".join(pixel(x, y) for x in range(9)) for y in range(9))


def grow(frame, origin):
    """Expand a crop around the focal point, including both halves of ❤️."""
    grid = [row.replace("❤️", "❤") for row in frame.splitlines()]
    for size in range(1, 9):
        x, y = (min(9-size, max(0, v - size//2)) for v in origin)
        yield "\n".join(row[x:x+size].replace("❤", "❤️") for row in grid[y:y+size])


def pulse(x, y, t):
    if heart.HEART[y][x] == ".":
        return "🤍"
    radius = (0, 1, 2, 3, 2, 1, 2, 3, 4, 3)[t%10] if t < 20 else 4
    if max(abs(x-4), abs(y-4)) > radius:
        return "🤍"
    if 20 <= t < 50:
        band = (x+y if t < 30 or t >= 40 else x+8-y) - 2*(t%10)
        return "🩷" if -4 <= band <= -1 else ("💜" if band == 0 else "❤️")
    return "❤️"


def bloom(x, y, t):
    if y > 4:
        leaf = y == 7 and abs(x-4) == 1 or y == 6 and abs(x-4) == 2
        if (x == 4 or leaf and t > 3) and y >= 8-t:
            return "💚"
    if t >= 4:
        sway = round(sin((t-4)*pi/10)) if t > 10 and y < 4 else 0
        dx = x-4-sway
        width = min(2, (t-4)//2)
        if 1 <= y <= 4 and abs(dx) <= min(width, 1 if y == 4 else 2):
            if y != 1 or dx % 2 == 0:
                return ("❤️", "🩷", "💜", "🩷")[(abs(dx)+y+t//4) % 4]
    if t >= 10 and (x, y) in ((1, 8-t%9), (7, 8-(t+4)%9), (t%9, 0)):
        return "✨"
    return "🤍"


def star(x, y, t):
    if t < 5:
        if (x, y) == (8-t, t):
            return "⭐"
        return "✨" if x+y == 8 and t-3 <= y < t else "💙"
    a, b = x-4, y-4
    r = hypot(a, b)
    phase = (t-5)*pi/18
    theta = atan2(a, -b)-phase
    edge = (3.17 + 1.4*cos(5*theta)) * min(1, (t-4)/5)
    if r <= edge:
        return "💛" if r <= edge-1 else "⭐"
    if (x, y) == (round(4+4*cos(phase*2)), round(4+4*sin(phase*2))):
        return "✨"
    return "💙"


def fire(x, y, t):
    h = 8-y
    dx = x-4-round(1.3*sin(t*.71+h*.85)*h/8)
    if h <= t+1 and abs(dx) <= (2, 3, 3, 3, 2, 2, 1, 1, 0)[h]:
        if h <= 5 and abs(dx) + h/2 + sin(t*.82+h) < 2.3:
            return "💛"
        return "🧡" if h + abs(dx)*2 + sin(t+h) < 7 else "❤️"
    if h > 4 and ((x+h+t//2)%8 == 3 and h == 5+t%4):
        return "✨"
    return "🖤"


def wave(x, y, t):
    for i in (0, 9):
        k = (t+i)%18
        if k <= 8 and (x, y) == ((k if i == 0 else 8-k), (6, 4, 2, 1, 1, 2, 3, 5, 6)[k]):
            return "🐬"
    if (x, y) == (7, 1):
        return "☀"
    line = round(4.5+1.4*sin((x-t)*pi/4))
    return "🤍" if y < line else ("🩵", "💙", "💙", "💜")[min(3, y-line)]


def party(x, y, t):
    i, k = divmod(t, 14)
    dx, dy = abs(x-(4, 3, 5)[i]), y-(4, 3, 4)[i]
    if k < 5:
        return "🚀" if dx == 0 and y == 8-k else ("✨" if not dx and 8-k < y <= 10-k else "🖤")
    if k > 9 and dx == dy == 0:
        return "🎉"
    dy = abs(dy)
    age = min(k-5, 4) - max(dx, dy) if t == 39 else k-5-max(dx, dy)
    if (not dx or not dy or dx == dy) and 0 <= age < 4:
        return ("✨", "💛", "🩷", "💜", "🩵", "💚")[age+i]
    return "🖤"


def wings(x, y, t):
    d = abs(x-4)
    if d == 0 and y == 4:
        return "🦋"
    if (d == 0 and 2 <= y <= 6) or (d == 1 and y == 1):
        return "🖤"
    radius = (0, 0, 3, 4, 3, 2, 3, 2, 0)[y]
    folded = round((1-cos(t*pi/5))*1.15)
    if 0 < d <= max(1, radius-folded) and radius:
        if d == max(1, radius-folded):
            return "💜"
        return ("🩵", "💙", "🩷", "💛")[(d+y+t//3)%4]
    return "✨" if (x in (0, 8) and (y+t+x)%9 == 0) else "🤍"


def rainbow(x, y, t):
    if (x, y) == (round(4-4*cos(t*pi/20)), round(6-5*abs(sin(t*pi/20)))):
        return "🌟"
    if y >= 6:
        return "🤍" if (x+t//2)%7 not in (2, 3) or y == 8 else "🩵"
    r = round(hypot(1.25*(x-4), y-6))
    if 1 <= r <= 5 and x <= t:
        return ("💜", "💙", "💚", "💛", "❤️")[r-1]
    return "🩵"


def moon(x, y, t):
    a, b = x-4, y-4
    if a*a+b*b <= 12:
        edge = cos(t*pi/10)*max(0, 12-b*b)**.5
        lit = (a if t%20 < 10 else -a) <= edge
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
    angle = t*pi/10
    a, b = x-4, y-4
    if (a, b) == (round(4*cos(angle)), round(3*sin(angle))):
        return "🌍"
    if (a, b) == (round(2*cos(-2*angle)), round(2*sin(-2*angle))):
        return "🪐"
    if a == b == 0:
        return "☀"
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
    for age in range(1, 4+2*(t//8)):
        if (x, y) == TRACK[(t-age)%len(TRACK)]:
            return "💚" if age%2 else "💛"
    return "🖤"


def letter(x, y, t):
    k = t%21
    flap = min(6, k, 20-k)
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


# Command, button, drawing function, starting cell (x, y), full-size frame count.
SHOWS = (
    ("pulse", "💓 Пульс", pulse, (4, 4), 51),
    ("bloom", "🌷 Тюльпан", bloom, (4, 8), 42),
    ("star", "⭐ Звезда", star, (8, 0), 42),
    ("fire", "🔥 Пламя", fire, (4, 8), 42),
    ("wave", "🌊 Волна", wave, (0, 6), 45),
    ("party", "🎆 Салют", party, (4, 8), 40),
    ("wings", "🦋 Бабочка", wings, (4, 4), 41),
    ("rainbow", "🌈 Радуга", rainbow, (0, 6), 41),
    ("moon", "🌙 Луна", moon, (4, 4), 41),
    ("gem", "💎 Алмаз", gem, (4, 3), 42),
    ("orbit", "🪐 Орбита", orbit, (4, 4), 41),
    ("snake", "🐍 Змейка", snake, (1, 1), 42),
    ("letter", "💌 Письмо", letter, (4, 7), 36),
)


def show(pattern, origin, count):
    last = None
    for tick in range(count):
        frame = canvas(lambda x, y: pattern(x, y, tick))
        if last is None:
            yield from grow(frame, origin)
        if frame != last:
            yield frame
        last = frame


FRAMES = {"gogo": heart.FRAMES}
LABELS = {"gogo": "❤️ Сердце"}
for key, label, pattern, origin, count in SHOWS:
    FRAMES[key] = tuple(frame.replace("☀", "☀️") for frame in show(pattern, origin, count))
    LABELS[key] = label
