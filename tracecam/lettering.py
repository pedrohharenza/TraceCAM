"""Small single-stroke font for calibration power (S) and feed (F) labels."""

# Segment coordinates use a 0.6-wide, 1-high character cell, with Y upward.
_SEGMENTS = {
    'a': ((0, 1), (.6, 1)), 'b': ((.6, 1), (.6, .5)),
    'c': ((.6, .5), (.6, 0)), 'd': ((.6, 0), (0, 0)),
    'e': ((0, 0), (0, .5)), 'f': ((0, .5), (0, 1)),
    'g': ((0, .5), (.6, .5)), 'p': ((.25, 0), (.35, 0)),
    'h': ((0, 0), (.6, 1)), 'i': ((0, 1), (.6, 0)),
    'j': ((0, 1), (.3, .5)), 'k': ((.6, 1), (.3, .5)),
    'l': ((.3, .5), (.3, 0)),
}
_GLYPHS = dict(zip('0123456789', ('abcdef', 'bc', 'abged', 'abgcd', 'fgbc',
                                       'afgcd', 'afgecd', 'abc', 'abcdefg', 'abfgcd')))
_GLYPHS.update(S='afgcd', F='afge', X='hi', Y='jkl', **{'.': 'p'})
HEIGHT = 1.5
LINE_PITCH = 2.25


def label_text(power, feed, power_y=None, feed_y=None):
    def formatted(value):
        return f'{value:.4f}'.rstrip('0').rstrip('.') or '0'
    if power_y is not None and feed_y is not None and (power != power_y or feed != feed_y):
        return ('SX' + formatted(power), 'SY' + formatted(power_y),
                'FX' + formatted(feed), 'FY' + formatted(feed_y))
    return 'S' + formatted(power), 'F' + formatted(feed)


def text_width(text, height=HEIGHT):
    return ((len(text)-1)*.9 + .6) * height


def strokes(text, x, y, height=HEIGHT):
    for index, character in enumerate(text):
        for segment in _GLYPHS[character]:
            yield tuple((x + (index*.9 + px)*height, y + py*height)
                        for px, py in _SEGMENTS[segment])
