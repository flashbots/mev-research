#!/usr/bin/env python3
"""Offline test of the fetcher's paper dedup: the same paper must never be proposed twice.

Run:  python3 tools/test_fetch_publications.py   (no network: the sources are replaced by fixed results)
"""
import importlib.util, pathlib

path = pathlib.Path(__file__).resolve().parent / "fetch_publications.py"
spec = importlib.util.spec_from_file_location("fetch_publications", path)
fp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fp)  # also runs the fetcher's own self-checks


def paper(title, authors, url):
    return fp.entry(fp.PAPER, title, "2026-12-01", authors, url)


def run(arxiv=(), eprint=(), listed=()):
    fp.writings = fp.discourse = lambda since: iter(())
    fp.arxiv, fp.eprint = (lambda since: iter(arxiv)), (lambda since: iter(eprint))
    new, errors = fp.fetch("2026-11-01", set(), listed)
    assert not errors, errors
    return [e["url"] for e in new]


arx = paper("TimeBoost: Do Ahead-of-Time Auctions Work?", "Christoph Schlegel (Flashbots), Akaki Mamageishvili",
            "https://arxiv.org/abs/2611.00001")
epr = paper("Do Ahead-of-Time Auctions Work?", "Christoph Schlegel, Akaki Mamageishvili", "https://eprint.iacr.org/2026/9999")
other = paper("Do Ahead-of-Time Auctions Work?", "Someone Else", "https://eprint.iacr.org/2026/8888")
published = {**paper("Do Ahead-of-Time Auctions Work?", "Christoph Schlegel (Flashbots)", "https://dl.acm.org/doi/10.1145/0"),
             "also": None}

# The same paper on arXiv and ePrint in one run, titles differing: listed once, from arXiv.
# A paper with the same title by other authors is a different paper: kept.
assert run(arxiv=[arx], eprint=[epr, other]) == [arx["url"], other["url"]]
# Already listed under its publisher's url: not proposed again from arXiv.
assert run(arxiv=[arx], listed=[published]) == []
# The same paper twice from one source (two arXiv ids, e.g. a resubmission): once.
assert run(arxiv=[arx, {**arx, "url": "https://arxiv.org/abs/2611.00002"}]) == [arx["url"]]
print("ok: fetcher dedup")
