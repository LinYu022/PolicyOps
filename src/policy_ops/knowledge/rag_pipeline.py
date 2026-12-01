"""Local BM25 and hybrid clause retrieval over a caller's policy database."""
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import lru_cache
from hashlib import blake2b
from math import log, sqrt
import re

from rank_bm25 import BM25Okapi


@dataclass
class Chunk:
    doc_id: str
    policy_code: str
    version: str
    effective_from: str
    effective_to: str | None
    status: str
    section: str
    text: str
    rrf_rank: int = 0
    rrf_score: float = 0
    rerank_rank: int = 0
    rerank_score: float = 0


def sections(body):
    headings = {}
    lines = []
    for line in body.splitlines():
        heading = re.match(r"^(#{1,3})\s+(.+)", line)
        numbered = re.match(r"^\s*\d+(?:\.\d+)*(?:[.)]|\s)\s*", line)
        if (heading or numbered) and lines:
            yield " / ".join(headings.values()), "\n".join(lines)
            lines = []
        if heading:
            depth = len(heading[1])
            headings = {level: title for level, title in headings.items() if level < depth}
            headings[depth] = heading[2]
        elif line.strip():
            lines.append(line.strip())
    if lines:
        yield " / ".join(headings.values()), "\n".join(lines)


def words(text):
    return re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", text.lower())


def features(tokens):
    items = Counter(tokens)
    for token in tokens:
        padded = "^" + token + "$"
        items.update("~" + padded[i:i+3] for i in range(len(padded)-2))
    return items


@lru_cache(maxsize=8192)
def projection(term):
    code = int.from_bytes(blake2b(term.encode(), digest_size=4).digest(), "little")
    return code % 256, (1 if code & 256 else -1)


def dense_vector(counts, idf):
    vector = [0.] * 256
    for term, count in sorted(counts.items()):
        if term in idf:
            index, sign = projection(term)
            vector[index] += sign * (1 + log(count)) * idf[term]
    norm = sqrt(sum(v*v for v in vector)) or 1
    return [v/norm for v in vector]


def interaction(query, chunk):
    tokens = words(chunk.section + " " + chunk.text)
    unique = set(query)
    coverage = len(unique.intersection(tokens)) / max(1, len(unique))
    title = len(unique.intersection(words(chunk.section))) / max(1, len(unique))
    pairs = set(zip(query, query[1:]))
    phrase = len(pairs.intersection(zip(tokens, tokens[1:]))) / max(1, len(pairs))
    return coverage + 0.8 * title + 0.7 * phrase


def search(db, query, *, strategy="v1-rrf", as_of_date=None, limit=5, pool=12, tenant_id: str | None = None):
    sql = "SELECT doc_id,policy_code,version,effective_from,effective_to,status,content_md FROM policy_docs"
    conditions = []
    params = []
    if tenant_id is not None:
        sql += " JOIN retail_policies USING(doc_id)"
        conditions.append("retail_policies.tenant_id=?")
        params.append(tenant_id)
    if strategy not in ("v0", "v1-rrf", "v1-rerank"):
        raise ValueError("unknown retrieval strategy")
    if strategy != "v0":
        day = date.fromisoformat(as_of_date) if as_of_date is not None else datetime.now(UTC).date()
        status = "status!='revoked'" if as_of_date is not None else "status='active'"
        conditions.append(f"{status} AND effective_from<=? AND (effective_to IS NULL OR effective_to>=?)")
        params.extend([day.isoformat(), day.isoformat()])
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    chunks = []
    for *meta, body in db.execute(sql + " ORDER BY doc_id", params):
        parts = (("", body[i:i+600]) for i in range(0, len(body), 600)) if strategy == "v0" else sections(body)
        chunks.extend(Chunk(*meta, section, text) for section, text in parts)
    if not chunks:
        return []
    tokens = [words(c.section + " " + c.text) for c in chunks]
    q = words(query)
    lexical = BM25Okapi(tokens).get_scores(q)
    ranks = sorted(range(len(chunks)), key=lexical.__getitem__, reverse=True)
    if strategy == "v0":
        return [chunks[i] for i in ranks[:limit]]
    docs = [features(t) for t in tokens]
    df = Counter(term for doc in docs for term in doc)
    idf = {term: 1 + log((1+len(docs))/(1+n)) for term, n in df.items()}
    vector = dense_vector(features(q), idf)
    cosine = [sum(x*y for x,y in zip(vector, dense_vector(doc,idf))) for doc in docs]
    for ranking in (ranks, sorted(range(len(chunks)), key=cosine.__getitem__, reverse=True)):
        for rank, i in enumerate(ranking, 1):
            chunks[i].rrf_score += 1 / (60 + rank)
    fused = sorted(chunks, key=lambda c: -c.rrf_score)
    for rank, chunk in enumerate(fused, 1):
        chunk.rrf_rank = rank
    if strategy == "v1-rrf":
        return fused[:limit]
    candidates = fused[:pool]
    for chunk in candidates:
        chunk.rerank_score = interaction(q, chunk)
    candidates.sort(key=lambda c: -c.rerank_score)
    for rank, chunk in enumerate(candidates, 1):
        chunk.rerank_rank = rank
    return candidates[:limit]
