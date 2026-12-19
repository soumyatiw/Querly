"""User-scoped PDF indexing and retrieval, including legacy chunk records."""
import asyncio
import heapq
import os
import re
import uuid
from collections import Counter
from math import log, sqrt

import fitz
from bson import ObjectId
from db import knowledge_collection

# Render can run without downloading a model or keeping PyTorch in memory.
SEMANTIC = os.getenv("QUERLY_SEMANTIC_SEARCH", "0" if os.getenv("RENDER") else "1") == "1"
_model = None


def _embed(texts):
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer("all-MiniLM-L6-v2")
    return _model.encode(texts, normalize_embeddings=True).tolist()


def _extract(data):
    try:
        with fitz.open(stream=data, filetype="pdf") as pdf:
            if pdf.needs_pass:
                raise ValueError("Unlock this PDF before uploading it.")
            chunks = []
            for page in pdf:
                words = page.get_text().split()
                for offset in range(0, len(words), 250):
                    chunks.append({"page": page.number + 1,
                                   "chunk_text": " ".join(words[offset:offset + 250])})
                    if len(chunks) > 1000:
                        raise ValueError("This PDF has too much text. Split it into smaller files.")
    except (fitz.FileDataError, RuntimeError) as exc:
        raise ValueError("Could not read this PDF. Try exporting it again.") from exc
    if not chunks:
        raise ValueError("No readable text found. Run OCR on scanned pages before uploading.")
    return chunks


async def ingest_pdf(uid, filename, file_bytes):
    chunks = await asyncio.to_thread(_extract, file_bytes)
    document_id = uuid.uuid4().hex
    for chunk in chunks:
        chunk.update(uid=uid, source_filename=filename, document_id=document_id)
    if SEMANTIC:
        vectors = await asyncio.to_thread(_embed, [c["chunk_text"] for c in chunks])
        for chunk, vector in zip(chunks, vectors):
            chunk["embedding"] = vector
    try:
        await knowledge_collection.insert_many(chunks)
    except Exception:
        await knowledge_collection.delete_many({"uid": uid, "document_id": document_id})
        raise
    return len(chunks)


async def list_documents(uid):
    # Old uploads have no document_id. Group their chunks by filename.
    cursor = knowledge_collection.aggregate([
        {"$match": {"uid": uid}},
        {"$group": {"_id": {"id": "$document_id", "name": "$source_filename"},
                    "first": {"$min": "$_id"}, "chunks": {"$sum": 1}}},
        {"$sort": {"first": -1}},
    ])
    return [{"id": row["_id"].get("id") or str(row["first"]),
             "name": row["_id"]["name"], "chunks": row["chunks"],
             "uploaded": row["first"].generation_time} async for row in cursor]


async def document_filter(uid, document_id):
    if ObjectId.is_valid(document_id):
        legacy = await knowledge_collection.find_one(
            {"uid": uid, "_id": ObjectId(document_id), "document_id": {"$exists": False}})
        if legacy:
            return {"uid": uid, "source_filename": legacy["source_filename"],
                    "document_id": {"$exists": False}}
    return {"uid": uid, "document_id": document_id}


_STOP = set("the and are you your for can could would should what when where how please this that with from into about have our their there any will thanks thank hello regards does tell more need want know like".split())


def _terms(text):
    return {word.removesuffix("s") if len(word) > 4 else word
            for word in re.findall(r"\w{3,}", text.casefold()) if word not in _STOP}


def _rank(docs, query, limit):
    terms = _terms(query)
    vocab = [_terms(d["chunk_text"]) for d in docs]
    counts = Counter(term for words in vocab for term in words & terms)
    vector = _embed([query])[0] if SEMANTIC and any(d.get("embedding") for d in docs) else None

    def score(i):
        shared = terms & vocab[i]
        lexical = sum(1 + log(len(docs) / counts[t]) for t in shared) / sqrt(1 + len(vocab[i]))
        if vector and docs[i].get("embedding"):
            similarity = sum(x * y for x, y in zip(vector, docs[i]["embedding"]))
            if similarity >= 0.35:
                return lexical + similarity
        return lexical

    best = heapq.nlargest(limit, ((score(i), i) for i in range(len(docs))))
    return [{"id": str(d["_id"]), "name": d["source_filename"],
             "page": d.get("page"), "text": d["chunk_text"]}
            for value, i in best if value > 0 for d in [docs[i]]]


async def query_knowledge_base(uid, query, top_k=3):
    fields = {"source_filename": 1, "chunk_text": 1, "page": 1}
    if SEMANTIC:
        fields["embedding"] = 1
    docs = await knowledge_collection.find({"uid": uid}, fields).to_list(length=None)
    return await asyncio.to_thread(_rank, docs, query, top_k) if docs else []


async def read_sources(uid, ids):
    cursor = knowledge_collection.find(
        {"uid": uid, "_id": {"$in": [ObjectId(i) for i in ids if ObjectId.is_valid(i)]}},
        {"chunk_text": 1, "source_filename": 1, "page": 1})
    return [{"name": d["source_filename"], "page": d.get("page"), "text": d["chunk_text"]}
            async for d in cursor]
