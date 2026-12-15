#!/usr/bin/env python3
"""Offline tests of the fetcher: paper dedup (the same paper is never proposed twice), forum
co-authors, ePrint affiliations, and a failed lookup not losing a candidate.

Run:  python3 tools/test_fetch_publications.py   (no network: the sources are replaced by fixed results)
"""
import importlib.util, pathlib

path = pathlib.Path(__file__).resolve().parent / "fetch_publications.py"
spec = importlib.util.spec_from_file_location("fetch_publications", path)
fp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fp)  # also runs the fetcher's own self-checks


def paper(title, authors, url):
    return fp.entry(fp.PAPER, title, "2026-12-01", authors, url)


def run(arxiv=(), eprint=(), listed=(), forum=()):
    """URLs fetch() proposes, with each source replaced by fixed results (no network)."""
    def source(items):
        return lambda since: iter([dict(e) for e in items])
    fp.writings, fp.arxiv, fp.eprint, fp.discourse = source(()), source(arxiv), source(eprint), source(forum)
    new, errors = fp.fetch("2026-11-01", set(), listed)
    assert not errors, errors
    run.new = new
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

# Forum post: co-authors named in the post are added; a thanks line is not authorship.
post = fp.entry(fp.POST, "A Take on Quick Slots", "2026-11-02", "Burak Öz (Flashbots)",
                "https://collective.flashbots.net/t/a-take-on-quick-slots/5979")
fp.first_post = lambda url: ("collective.flashbots.net",
    '<p>Co-authored with <a class="mention" href="/u/sarah.allen">@sarah.allen</a>, '
    '<a class="mention" href="/u/brunomr">@BrunoMr</a>, <a class="mention" href="/u/hasu">@Hasu</a><br>'
    'Thanks to <a class="mention" href="/u/quintus">@Quintus</a></p>')
assert run(forum=[post]) == [post["url"]]
assert run.new[0]["authors"] == "Burak Öz (Flashbots), Sarah Allen (Flashbots), Bruno Mazorra (Flashbots)", run.new[0]["authors"]
assert "@Hasu" in run.new[0]["note"]
# A post that can't be read is still proposed, with a note, and doesn't stop the source.
def unreadable(url):
    raise OSError("timeout")
fp.first_post = unreadable
assert run(forum=[post]) == [post["url"]] and "couldn't read the post" in run.new[0]["note"]

# A forum post with the title of a listed paper is its showcase only if it came after the paper.
fp.first_post = lambda url: ("collective.flashbots.net", "<p>Results.</p>")
paper_ = paper("The Free Option Problem of ePBS", "Christoph Schlegel (Flashbots)", "https://arxiv.org/abs/2509.24849")
paper_["date"] = "2025-09-29"
part1 = fp.entry(fp.POST, "The Free Option Problem in ePBS", "2025-07-23", "Christoph Schlegel (Flashbots)",
                 "https://collective.flashbots.net/t/the-free-option-problem-in-epbs/5115")
assert run(forum=[part1], listed=[paper_]) == [part1["url"]]           # before the paper: kept
assert run(forum=[{**part1, "date": "2025-10-01"}], listed=[paper_]) == []  # after it: a showcase, dropped

# ePrint affiliations: only each author's own block counts, not "Flashbots" in the abstract.
page = ('<div class="author"><span class="authorName">A One</span><span class="affiliation">, ZKSecurity</span></div>'
        '<div class="author"><span class="authorName">B Two</span><span class="affiliation">, Flashbots</span></div>'
        '<div class="author"><span class="authorName">C Three</span><span class="affiliation">, Ethereum Foundation</span></div>'
        '<h5>Abstract</h5><p>We study MEV on Flashbots MEV-Boost.</p>')
fp.get = lambda url, tries=5: page.encode()
assert fp.affiliations("https://eprint.iacr.org/2026/1", ["A One", "B Two", "C Three"])[0] == \
    {"A One": False, "B Two": True, "C Three": False}
print("ok: fetcher dedup, forum co-authors, showcases, ePrint affiliations, failed lookups")
