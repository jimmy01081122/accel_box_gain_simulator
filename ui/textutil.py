"""Small text helpers: display width (wide characters count 2 columns), fitting and wrapping."""
import unicodedata


def char_width(ch):
    """Columns taken by one character on a terminal (0 for combining marks, 2 for wide East Asian)."""
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def display_width(text):
    return sum(char_width(c) for c in text)


def fit(text, width, pad=False):
    """Cut `text` to at most `width` columns (a cut text ends with '..'); with pad=True fill with spaces to exactly `width`."""
    if width <= 0:
        return ""
    if display_width(text) <= width:
        return text + " " * (width - display_width(text)) if pad else text
    mark = ".." if width >= 4 else ""
    room = width - len(mark)
    out = []
    used = 0
    for c in text:
        w = char_width(c)
        if used + w > room:
            break
        out.append(c)
        used += w
    res = "".join(out) + mark
    if pad:
        res += " " * (width - display_width(res))
    return res


def wrap(text, width):
    """Wrap one paragraph to `width` columns; breaks between words, or between any characters where there are no spaces (Chinese text)."""
    if width <= 0:
        return [""]
    lines = []
    cur = ""
    cur_w = 0
    for token in _tokens(text):
        tw = display_width(token)
        if cur_w + tw <= width:
            cur += token
            cur_w += tw
            continue
        if cur.strip():
            lines.append(cur.rstrip())
        cur, cur_w = "", 0
        token = token.lstrip()
        tw = display_width(token)
        while tw > width:
            piece = fit_exact(token, width)
            lines.append(piece)
            token = token[len(piece):]
            tw = display_width(token)
        cur, cur_w = token, tw
    if cur.strip() or not lines:
        lines.append(cur.rstrip())
    return lines


def fit_exact(text, width):
    """The longest prefix of `text` that fits in `width` columns (at least one character)."""
    out = []
    used = 0
    for c in text:
        w = char_width(c)
        if used + w > width and out:
            break
        out.append(c)
        used += w
    return "".join(out)


NO_LINE_START = "，。、；：！？）」』》】〉…,.;:!?)"      # a line must not begin with these: they stay with the character before


def _tokens(text):
    """Words with their trailing space; every wide character is a token of its own (a line may break after it),
    except that closing punctuation stays with the character before it."""
    prev = None
    for t in _raw_tokens(text):
        if prev is not None and t[0] in NO_LINE_START and char_width(t[0]) == 2:
            prev += t
            continue
        if prev is not None:
            yield prev
        prev = t
    if prev is not None:
        yield prev


def _raw_tokens(text):
    tok = ""
    for c in text:
        if char_width(c) == 2:
            if tok:
                yield tok
                tok = ""
            yield c
        elif c == " " or c == "/":
            tok += c
            yield tok
            tok = ""
        else:
            tok += c
    if tok:
        yield tok


def wrap_block(text, width, indent=""):
    """Wrap a text with newlines (paragraphs); every wrapped line after the first of a paragraph starts with `indent`."""
    out = []
    for para in text.split("\n"):
        if not para.strip():
            out.append("")
            continue
        lines = wrap(para, max(1, width - display_width(indent)))
        out.append(lines[0])
        out.extend(indent + x for x in lines[1:])
    return out
