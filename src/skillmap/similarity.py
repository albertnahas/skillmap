"""Text similarity without dependencies: TF-IDF vectors and cosine scores over an inverted index."""
import math
import re
from collections import Counter, defaultdict

_WORD = re.compile(r"[a-z][a-z0-9]+")
STOP = set("""a about above after again against all also an and any are as at be because been before being
below between both but by can could did do does doing down during each few for from further had has have
having here how if in into is it its itself just more most no nor not now of off on once only or other our
out over own same should so some such than that the their them then there these they this those through to
too under until up use used uses using very via was we were what when where which while who why will with
would you your skill skills claude agent user""".split())


def tokens(text):
    words = [w for w in _WORD.findall(text.lower()) if len(w) > 2 and w not in STOP]
    return words + [f"{a}_{b}" for a, b in zip(words, words[1:])]


def vectors(docs, min_df=2, max_df=0.5):
    """docs: {id: text} -> {id: {term: weight}} with unit length."""
    counts = {k: Counter(tokens(t)) for k, t in docs.items()}
    df = Counter(term for c in counts.values() for term in c)
    n = len(docs)
    keep = {t for t, d in df.items() if d >= min_df and d / max(n, 1) <= max_df}
    out = {}
    for k, c in counts.items():
        vec = {t: (1 + math.log(v)) * math.log((1 + n) / (1 + df[t])) for t, v in c.items() if t in keep}
        norm = math.sqrt(sum(w * w for w in vec.values())) or 1.0
        out[k] = {t: w / norm for t, w in vec.items()}
    return out


def pairs(vecs, threshold, min_terms=12):
    """All pairs with cosine >= threshold, as (a, b, score) with a < b. Very short texts are skipped:
    a handful of shared words says nothing about duplication."""
    vecs = {k: v for k, v in vecs.items() if len(v) >= min_terms}
    index = defaultdict(list)
    for k, vec in vecs.items():
        for t, w in vec.items():
            index[t].append((k, w))
    found = []
    for a, vec in vecs.items():
        scores = defaultdict(float)
        for t, w in vec.items():
            for b, wb in index[t]:
                if b > a:
                    scores[b] += w * wb
        found += [(a, b, round(s, 3)) for b, s in scores.items() if s >= threshold]
    return found


def search(vecs, query, limit=10):
    """Rank documents against free text using the same weighting."""
    q = Counter(tokens(query))
    norm = math.sqrt(sum(v * v for v in q.values())) or 1.0
    scored = [(sum(vec.get(t, 0.0) * v for t, v in q.items()) / norm, k) for k, vec in vecs.items()]
    return [(k, round(s, 3)) for s, k in sorted(scored, reverse=True)[:limit] if s > 0]
