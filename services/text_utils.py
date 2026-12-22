"""Text normalization helpers shared by the scoring services."""

import functools
import re
import html as _html

_TAG_RE = re.compile(r'<[^>]+>')
_WS_RE = re.compile(r'\s+')
_SENTENCE_SPLIT_RE = re.compile(r'(?<=[.!?;])\s+|\n+|(?:^|\s)[\u2022\-\*]\s+')


def clean_html(text):
    """Strip tags and entities, collapse whitespace."""
    if not text:
        return ''
    # Scoring one posting cleans the same description dozens of times.
    return _clean_html(text if isinstance(text, str) else str(text))


@functools.lru_cache(maxsize=256)
def _clean_html(text):
    out = _TAG_RE.sub(' ', text)
    out = _html.unescape(out)
    return _WS_RE.sub(' ', out).strip()


def normalize(text):
    """Lowercase, de-tagged, whitespace-collapsed text for matching."""
    return clean_html(text).lower()


def sentences(text, min_len=12, max_len=400):
    """Split description text into sentence-ish chunks usable as evidence."""
    return list(_sentences(clean_html(text), min_len, max_len))


@functools.lru_cache(maxsize=256)
def _sentences(cleaned, min_len, max_len):
    # find_evidence splits the same posting once per pattern it looks for.
    if not cleaned:
        return []
    parts = _SENTENCE_SPLIT_RE.split(cleaned)
    out = []
    for part in parts:
        if not part:
            continue
        part = part.strip(' \t-*\u2022')
        if min_len <= len(part) <= max_len:
            out.append(part)
        elif len(part) > max_len:
            out.append(part[:max_len].rsplit(' ', 1)[0] + '...')
    return tuple(out)


def find_evidence(text, pattern):
    """Return the sentence containing the first regex match, or None.

    Used so every classification can quote its own source text rather than
    asserting a conclusion without proof.
    """
    if not text:
        return None
    for sentence in sentences(text):
        if re.search(pattern, sentence, re.I):
            return sentence
    match = re.search(pattern, clean_html(text), re.I)
    if match:
        full = clean_html(text)
        start = max(0, match.start() - 90)
        end = min(len(full), match.end() + 90)
        # Cut at word boundaries: a raw window quoted "tness benefits ... We
        # do sponsor" and "h long-term business needs" on the card.
        if start > 0:
            space = full.find(' ', start, match.start())
            start = space + 1 if space != -1 else match.start()
        if end < len(full):
            space = full.rfind(' ', match.end(), end)
            end = space if space > 0 else end
        return full[start:end].strip()
    return None


def word_present(term, text):
    """Whole-word/phrase presence test that avoids substring false positives.

    'ssis' must not match 'assistant'; 'r' must not match every word with r.
    """
    if not term or not text:
        return False
    term_l = term.lower()
    # Every match contains the term's text up to its first space verbatim
    # (only spaces widen to separators), so a plain substring test rules
    # most terms out before any regex runs. Scoring one posting asks this
    # tens of thousands of times; the regex scan alone made storing a
    # 65-row feed take ~25s.
    if term_l.split(' ', 1)[0] not in text.lower():
        return False
    return bool(_word_pattern(term_l).search(text))


@functools.lru_cache(maxsize=8192)
def _word_pattern(term_l):
    # Tolerate a trailing plural on the last token ("data pipeline" must match
    # "data pipelines") without loosening short/ambiguous terms like "r".
    plural = r's?' if len(term_l) >= 4 and term_l[-1].isalpha() and term_l[-1] != 's' else ''
    if re.search(r'[^a-z0-9]', term_l):
        # Multi-token or punctuated term (c++, power bi, ci/cd): match loosely
        # but anchor the start/end on non-alphanumeric boundaries.
        escaped = re.escape(term_l).replace(r'\ ', r'[\s\-_/]+')
        pattern = rf'(?<![a-z0-9]){escaped}{plural}(?![a-z0-9])'
    else:
        pattern = rf'(?<![a-z0-9]){re.escape(term_l)}{plural}(?![a-z0-9])'
    return re.compile(pattern, re.I)


def tokens(text):
    return [t for t in re.split(r'[^a-z0-9+#]+', (text or '').lower()) if t]
