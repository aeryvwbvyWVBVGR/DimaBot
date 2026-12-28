"""Heart choreography. Times are in 30 fps ticks. The recorded color cycle starts at 126."""

HEART = (
    ".........",
    "..##.##..",
    ".#######.",
    ".#######.",
    ".#######.",
    "..#####..",
    "...###...",
    "....#....",
    ".........",
)
PALETTE = ("🤍", "❤️", "🧡", "💛", "💚", "💙", "💜", "🖤", "🤎")

# Only the 34 cells inside the silhouette change color, in reading order.
# Even the two very brief patterns at 253 and 284 are intentional.
COLORS = (126, 133, 139, 148, 159, 166, 173, 182)
MOSAICS = (
    (191, "4433126271643441214362444342515434"),
    (198, "6414475156516424255344134574161143"),
    (210, "4424614252143437655426755117311275"),
    (219, "1744332316455316633764355351612145"),
    (225, "1671346536617225162374374341454465"),
    (234, "4327444252134265744413742347324143"),
    (240, "1263433212411437431435617635421754"),
    (253, "4474544353434444735577464543574541"),
    (256, "4132513441525175543617613755462646"),
    (265, "1352456663753346342454447641225743"),
    (274, "6635432666625246647734214612277661"),
    (284, "4444431163445141231462437541457467"),
    (288, "3463271362536554545124734667252266"),
    (299, "1625547177645253644554343657754524"),
    (305, "2743371446734411663415546744514344"),
)

# Time each white cell turns red. Two turn together at 375.
FILL = (
    315, 318, 324, 327, 334, 337, 344, 350, 357, 361, 364, 375, 375,
    382, 386, 389, 394, 398, 403, 407, 411, 417, 421, 426, 434, 443,
    449, 453, 456, 462, 465, 470, 476, 478, 483, 487, 492, 496, 501,
    505, 509, 515, 524, 527, 535, 541, 547,
)
SHRINK = (553, 559, 568, 574, 580, 589, 596, 602)
END = 608
FPS = 30


def silhouette(colors, filled=0):
    interior = iter(colors)
    border = iter("1" * filled + "0" * (len(FILL) - filled))
    return "\n".join("".join(PALETTE[int(next(interior if cell == "#" else border))]
                             for cell in line) for line in HEART)


def sequence():
    red = "1" * 34
    # Reverse the closing steps, then peel the border off the full square.
    for tick, side in zip(reversed(SHRINK), range(1, 9)):
        yield COLORS[0] - 25 - (tick - SHRINK[0]), "\n".join(["❤️" * side] * side)
    for radius in range(4, 1, -1):
        yield COLORS[0] - radius*5, "\n".join(
            "".join("❤️" if c == "#" or max(abs(y-4), abs(x-4)) <= radius else "🤍"
                    for x, c in enumerate(row)) for y, row in enumerate(HEART))
    for color, tick in enumerate(COLORS, 1):
        yield tick, silhouette(str(color) * 34)
    for tick, pattern in MOSAICS:
        yield tick, silhouette(pattern)
    yield 311, silhouette(red)
    for count, tick in enumerate(FILL, 1):
        if count == len(FILL) or FILL[count] != tick:
            yield tick, silhouette(red, count)
    for tick, side in zip(SHRINK, range(8, 0, -1)):
        yield tick, "\n".join(["❤️" * side] * side)


TICKS, FRAMES = zip(*sequence())
DELAYS = tuple((b-a) / FPS for a, b in zip(TICKS, TICKS[1:]))
