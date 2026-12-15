#!/usr/bin/env python3
"""
Finds recent team publications missing from publications.yaml and appends
them as candidates for review.

Run:  python3 tools/fetch_publications.py [SINCE]   (YYYY-MM-DD, default: 45 days ago)
      python3 tools/fetch_publications.py --check   recall gate: must rediscover all of
                                                    publications.yaml from scratch

Sources: writings.flashbots.net RSS, Discourse (collective.flashbots.net,
ethresear.ch), arXiv API, IACR ePrint OAI-PMH. Prints a markdown summary
(used as the PR body by .github/workflows/fetch-publications.yml).
Requires PyYAML.
"""
import datetime, html, json, time, pathlib, re, sys, unicodedata, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
import yaml

# Categories are Paper or Post; where a post appeared (writings, a forum) is read off its url.
PAPER, POST = "Paper", "Post"
ER, WRITINGS = "ethresear.ch", "writings.flashbots.net"

# Forum -> Discourse category ids that count as research (None = all).
# Who is searched comes from team.yaml.
# ethresear.ch first: a post cross-posted to both forums is listed once, from ethresear.ch (wider audience).
FORUMS = {
    ER: None,
    # Research, The Flashbots Ship (+subs), Data, TEE (+sub); not 25, Research > References (reading notes)
    "collective.flashbots.net": {20, 18, 21, 17, 13, 28, 30},
}

# ponytail: subject filter against arXiv name collisions (e.g. "Fei Wu" in cs.AI); arXiv/ORCID author ids would be exact.
ARXIV_CATS = re.compile(r"^(cs\.(CR|GT|DC|NI|CE)|econ\.|q-fin\.)")

ROOT = pathlib.Path(__file__).resolve().parent.parent
YAML = ROOT / "publications.yaml"  # bot appends here; in publications-manual.yaml it only adds `also:` links
IGNORED = ROOT / "publications-ignored.yaml"  # URLs reviewers rejected; never proposed again
ROSTER = yaml.safe_load((ROOT / "team.yaml").read_text(encoding="utf-8"))


def norm(name):
    return unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower().strip()


# normalised names and aliases of current team members
TEAM = {norm(n) for m in ROSTER for n in [m["name"], *m.get("aliases", [])]}
# normalised name or alias -> GitHub handle, to @-mention authors on the PR
GITHUB = {norm(n): m["github"] for m in ROSTER if m.get("github") for n in [m["name"], *m.get("aliases", [])]}
# (forum, lowercased username) -> name; a member may have several usernames on one forum
HANDLES = {(host, u.lower()): m["name"] for m in ROSTER for host, us in m.get("forums", {}).items()
           for u in ([us] if isinstance(us, str) else us)}


def site(url):
    return urllib.parse.urlsplit(url).hostname.removeprefix("www.")


def showcased(e):
    """Papers and writings: the works a forum post may merely present."""
    return e["category"] == PAPER or site(e["url"]) == WRITINGS


def mentions(authors):
    handles = dict.fromkeys(GITHUB.get(norm(a.replace("(Flashbots)", ""))) for a in (authors or "").split(","))
    return " ".join(f"@{h}" for h in handles if h)


def affiliations(url, names):
    """({author: affiliated with Flashbots}, Flashbots mentioned anywhere on the page) from the
    paper's own author list, or (None, None) when the page has no per-author affiliations."""
    if m := re.search(r"arxiv\.org/abs/(.+)", url):
        try:
            page = get(f"https://arxiv.org/html/{m[1]}").decode("utf-8", "replace")
        except urllib.error.HTTPError:
            return None, None  # no HTML rendering for this paper
        finally:
            time.sleep(1)
        authors = page[page.find('class="ltx_authors"'):page.find('class="ltx_abstract"')]
        blocks = authors.split('ltx_role_author"')[1:]
    else:  # ePrint
        page = get(url).decode("utf-8", "replace")
        blocks = [b.split("</div>")[0] for b in page.split('<div class="author">')[1:]]
    # ponytail: blocks matched to authors by position; shared footnote affiliations ("†") are missed.
    if len(blocks) != len(names) or not any(
            re.search(r'ltx_role_affiliation|ltx_author_notes|class="affiliation"', b) for b in blocks):
        return None, None
    return ({n: "flashbots" in b.lower() for n, b in zip(names, blocks)},
            "flashbots" in page.lower())


def paper(title, date, names, url):
    """Candidate entry for a paper with a team author, or None if it isn't Flashbots work."""
    aff, mentioned = affiliations(url, names)
    if aff is None:
        fb, note = {n for n in names if norm(n) in TEAM}, "no affiliations on the paper; tagged current team members"
    elif any(aff.values()):
        fb, note = {n for n in names if aff[n]}, None
    elif mentioned:
        fb, note = set(), "Flashbots is on the paper but in no author's affiliation (acknowledgements?)"
    else:
        return None  # team member's work under another affiliation, before or after Flashbots
    authors = ", ".join(n + " (Flashbots)" if n in fb else n for n in names)
    return entry(PAPER, title, date, authors, url, note)


def key(url):
    """Canonical id so arXiv versions, ia.cr short links and Discourse slugs dedupe."""
    if m := re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})", url):
        return "arxiv:" + m[1]
    if m := re.search(r"(?:eprint\.iacr\.org|ia\.cr)/(\d{4}/\d+)", url):
        return "eprint:" + m[1]
    if m := re.search(r"//([^/]+)/t/(?:[^/]+/)?(\d+)", url):
        return f"{m[1]}:{m[2]}"
    return re.sub(r"^https?://(www\.)?", "", url).rstrip("/").lower()


def get(url, tries=5):
    req = urllib.request.Request(url, headers={"User-Agent": "flashbots-mev-research-publications"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()
    except urllib.error.HTTPError as e:  # before URLError, its parent class
        if e.code not in (429, 500, 502, 503, 504) or tries == 1:
            raise
        wait = e.headers.get("Retry-After") or ""
        time.sleep(int(wait) if wait.isdigit() else 30)
    except (urllib.error.URLError, TimeoutError):
        if tries == 1:
            raise
        time.sleep(30)
    return get(url, tries - 1)


def entry(category, title, date, authors, url, note=None):
    """`note` is shown to the PR reviewer, not written to publications.yaml."""
    return {"category": category, "title": " ".join(title.split()), "date": date,
            "authors": authors, "url": url, "note": note}


def writings(since):
    for it in ET.fromstring(get("https://writings.flashbots.net/rss.xml")).iter("item"):
        d = datetime.datetime.strptime(it.findtext("pubDate"), "%a, %d %b %Y %H:%M:%S %Z").date()
        if d >= since:  # the feed carries no authors: read them off the post's page
            page = get(it.findtext("link")).decode("utf-8", "replace")
            names = [html.unescape(n).strip() for n in re.findall(r'class="avatar__name"[^>]*>(?:<[^>]+>)*([^<]+)', page)]
            names = [n for n in dict.fromkeys(names) if n.lower() not in ("flashbots", "friends")]
            yield entry(POST, it.findtext("title"), d, ", ".join(n + " (Flashbots)" if norm(n) in TEAM else n for n in names),
                        it.findtext("link"))


def discourse(since):
    failed = []
    for host, cats in FORUMS.items():
        for user, name in [(u, n) for (h, u), n in HANDLES.items() if h == host]:
            # search, not /topics/created-by: the latter 404s for users who hide their activity
            q = urllib.parse.quote(f"@{user} in:first after:{since} order:latest")
            # 50 topics a page: up to 1000 per member and run, far above a month's (or the
            # 2023 backfill's) posts; hitting the cap fails the source rather than drop posts
            for page in range(1, 21):
                try:
                    topics = json.loads(get(f"https://{host}/search.json?q={q}&page={page}")).get("topics", [])
                except Exception as ex:
                    failed.append(f"{host}/{user}: {ex!r}")
                    break
                finally:
                    time.sleep(3)  # anonymous search is rate limited
                for t in topics:
                    d = datetime.date.fromisoformat(t["created_at"][:10])
                    if d >= since and (cats is None or t["category_id"] in cats):
                        yield entry(POST, t["title"], d, f"{name} (Flashbots)", f"https://{host}/t/{t['slug']}/{t['id']}")
                if len(topics) < 50:  # Discourse search page size
                    break
            else:
                failed.append(f"{host}/{user}: more than 1000 topics, raise the page cap")
    if failed:
        raise RuntimeError("; ".join(failed))


def arxiv(since):
    ns = {"a": "http://www.w3.org/2005/Atom", "os": "http://a9.com/-/spec/opensearch/1.1/"}
    q = " OR ".join(f'au:"{n}"' for n in TEAM)
    # Newest first, 200 a page, until older than `since` or out of results. arXiv serves at
    # most 30000 results per query; an incomplete listing fails the source, never truncates it.
    for start in range(0, 30000, 200):
        url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode(
            {"search_query": q, "sortBy": "submittedDate", "sortOrder": "descending",
             "start": start, "max_results": 200})
        feed = ET.fromstring(get(url))
        entries, total = feed.findall("a:entry", ns), int(feed.findtext("os:totalResults", namespaces=ns))
        for e in entries:
            d = datetime.date.fromisoformat(e.findtext("a:published", namespaces=ns)[:10])
            names = [a.findtext("a:name", namespaces=ns) for a in e.iterfind("a:author", ns)]
            cats = [c.get("term", "") for c in e.iterfind("a:category", ns)]
            if d >= since and TEAM & set(map(norm, names)) and any(map(ARXIV_CATS.match, cats)):
                abs_id = re.sub(r"v\d+$", "", e.findtext("a:id", namespaces=ns)).replace("http://", "https://")
                if p := paper(e.findtext("a:title", namespaces=ns), d, names, abs_id):
                    yield p
        if start + len(entries) >= total or (entries and d < since):
            return
        if len(entries) < 200:  # the API sometimes serves short pages mid-query
            raise RuntimeError(f"arXiv served {len(entries)} results at {start} of {total}")
        time.sleep(3)  # arXiv API etiquette
    raise RuntimeError("more than 30000 arXiv results: narrow the query")


def eprint(since):
    # OAI `from` filters on last-modified; dc:date is the original posting date.
    ns = {"o": "http://www.openarchives.org/OAI/2.0/", "dc": "http://purl.org/dc/elements/1.1/"}
    url = f"https://eprint.iacr.org/oai?verb=ListRecords&metadataPrefix=oai_dc&from={since}"
    while url:
        root = ET.fromstring(get(url))
        for r in root.iterfind(".//o:record", ns):
            names = [c.text for c in r.iterfind(".//dc:creator", ns)]
            d = r.findtext(".//dc:date", namespaces=ns) or r.findtext(".//o:datestamp", namespaces=ns)
            d = datetime.date.fromisoformat(d[:10])
            if d >= since and TEAM & set(map(norm, names)):
                if p := paper(r.findtext(".//dc:title", namespaces=ns), d, names,
                              r.findtext(".//dc:identifier", namespaces=ns)):
                    yield p
        token = root.findtext(".//o:resumptionToken", namespaces=ns)
        url = token and "https://eprint.iacr.org/oai?verb=ListRecords&resumptionToken=" + urllib.parse.quote(token)


# Venue short name -> how it shows up in arXiv comments, ePrint "Publication info" and OpenAlex/DOI data.
# Order matters: workshops before conferences, EuroS&P before S&P. Acronyms are case-sensitive, full names are not.
# A venue missing here only means the fetcher can't fill it in: reviewers set `venue:` by hand.
# Workshops without their own entry come out as their host ("NeurIPS 2023"): refine by hand.
VENUES = [
    ("SysTEX", r"(?i:systex)"),  # workshops first: they name their co-located host
    ("AFT", r"\bAFT\b|(?i:advances in financial technolog)"),
    ("FC", r"\bFC\b ?'?\d\d|(?i:financial cryptography)"),
    ("EC", r"\bEC\b ?'?\d\d|(?i:economics and computation)"),
    ("CCS", r"\bCCS\b|(?i:computer and communications security)"),
    ("EuroS&P", r"EuroS&P|(?i:european symposium on security and privacy)"),
    ("IEEE S&P", r"\bS&P\b|(?i:symposium on security and privacy)"),
    ("USENIX Security", r"(?i:usenix security)"),
    ("NDSS", r"\bNDSS\b"),
    ("CRYPTO", r"\bCRYPTO\b|(?i:international cryptology conference)"),
    ("EUROCRYPT", r"\bEUROCRYPT\b|(?i:eurocrypt)"),
    ("ASIACRYPT", r"\bASIACRYPT\b|(?i:asiacrypt)"),
    ("TCC", r"\bTCC\b|(?i:theory of cryptography conference)"),
    ("PKC", r"\bPKC\b"),  # acronym only: "public-key cryptography" is too common a phrase
    ("PODC", r"\bPODC\b|(?i:principles of distributed computing)"),
    ("WINE", r"\bWINE\b|(?i:web and internet economics)"),
    ("SBC", r"(?i:science of blockchain)"),
    ("PETS", r"\bPETS\b|\bPoPETs\b|(?i:privacy enhancing technologies)"),
    ("ESORICS", r"\bESORICS\b"),
    ("ICBC", r"\bICBC\b|(?i:international conference on blockchain and cryptocurrency)"),
    ("NeurIPS", r"\bNeurIPS\b|(?i:neural information processing systems)"),
    ("Mathematical Finance", r"(?i:mathematical finance)"),
]
NOT_YET = re.compile(r"(?i)submitted|under review|under submission|in submission")


def venue_in(text):
    """"AFT 2026" from text like "...to appear in ... (AFT 2026)" or "LIPIcs.AFT.2026.30"; None if no known venue."""
    for name, pattern in VENUES:
        for m in re.finditer(pattern, text):
            if NOT_YET.search(text[max(0, m.start() - 80):m.end() + 20]):
                continue
            year = re.search(r"\b(20\d\d)\b|'(\d\d)\b", text[m.start():m.end() + 40]) or re.search(r"\b(20\d\d)\b", text)
            return f"{name} {year[1] or '20' + year[2]}" if year else name
    return None


def venue(url):
    """Where a paper was published, from what arXiv / ePrint / OpenAlex record; None while unknown."""
    texts = []
    if m := re.search(r"arxiv\.org/abs/(.+)", url):
        e = ET.fromstring(get(f"https://export.arxiv.org/api/query?id_list={m[1]}"))
        texts += [x.text or "" for x in e.iter() if x.tag.endswith(("}comment", "}journal_ref"))]
        try:
            work = json.loads(get(f"https://api.openalex.org/works/doi:10.48550/arXiv.{m[1]}"))
            texts += [" ".join(str(v) for v in (l.get("landing_page_url"), l.get("raw_source_name"),
                                                 (l.get("source") or {}).get("display_name")) if v)
                      for l in work.get("locations", [])]
        except urllib.error.HTTPError:
            pass  # not in OpenAlex (yet)
        time.sleep(1)
    elif m := re.search(r"(?:eprint\.iacr\.org|ia\.cr)/(\d{4}/\d+)", url):  # ia.cr is ePrint's short link
        page = get(f"https://eprint.iacr.org/{m[1]}").decode("utf-8", "replace")
        info = page[page.find("Publication info"):][:600]
        texts.append(html.unescape(re.sub(r"<[^>]+>", " ", info)))
    return next((v for v in map(venue_in, texts) if v), None)


def surname(name):
    return norm(name.replace("(Flashbots)", "")).split()[-1] if name.strip() else ""


def preprint(urls):
    """The arXiv or ePrint copy among `urls` (arXiv first), as a canonical link; None if neither."""
    keys = sorted({key(u) for u in urls if key(u).startswith(("arxiv:", "eprint:"))})  # "arxiv:" < "eprint:"
    if not keys:
        return None
    kind, id_ = keys[0].split(":", 1)
    return f"https://arxiv.org/abs/{id_}" if kind == "arxiv" else f"https://eprint.iacr.org/{id_}"


def free_copy(r):
    """A free arXiv/ePrint copy of a paper listed by its publisher's page (a DOI in its url, maybe
    paywalled), or None. Searched by title on OpenAlex, arXiv and ePrint; a hit must have the
    same title (see same_work) and share an author surname."""
    title = " ".join(re.findall(r"[\w'-]+", r["title"]))  # punctuation breaks the search APIs
    hits = []  # (title, author names, url)
    works = json.loads(get("https://api.openalex.org/works?per_page=10&filter=title.search:"
                           + urllib.parse.quote(title)))["results"]
    hits += [(w["display_name"] or "", [a["author"]["display_name"] for a in w["authorships"]], l["landing_page_url"])
             for w in works for l in w["locations"] if l.get("landing_page_url")]
    time.sleep(1)
    feed = ET.fromstring(get("https://export.arxiv.org/api/query?max_results=5&search_query="
                             + urllib.parse.quote(f'ti:"{title}"')))
    A = "{http://www.w3.org/2005/Atom}"
    hits += [(e.findtext(A + "title") or "", [a.findtext(A + "name") or "" for a in e.iter(A + "author")],
              e.findtext(A + "id") or "") for e in feed.iter(A + "entry")]
    time.sleep(1)
    page = get("https://eprint.iacr.org/search?title=" + urllib.parse.quote(title)).decode("utf-8", "replace")
    hits += [(html.unescape(t), html.unescape(a).split(", "), f"https://eprint.iacr.org/{id_}") for id_, t, a in re.findall(
        r'class="paperlink" href="/(\d{4}/\d+)".*?<strong>(.*?)</strong>.*?class="fst-italic">(.*?)</span>', page, re.S)]
    return preprint(u for t, names, u in hits if same_paper(r, {"title": t, "authors": ", ".join(names)}))


STOPWORDS = {"a", "an", "the", "of", "in", "on", "for", "and", "to", "with", "is", "are", "at", "via", "from",
             "by", "how", "why", "what", "when", "do", "does", "paper"}


def words(title):
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", norm(title)) if w not in STOPWORDS}


def same_work(a, b, threshold=0.8):
    """Titles naming the same work, e.g. "Do Ahead-of-Time Auctions Work?" vs "TimeBoost: Do Ahead-of-Time Auctions Work?"."""
    A, B = words(a), words(b)
    return bool(A and B) and len(A & B) / len(A | B) >= threshold


def same_paper(a, b):
    """Entries for the same paper, e.g. its arXiv and ePrint copies: same title (see same_work), a shared author."""
    names = lambda e: {surname(n) for n in (e["authors"] or "").split(",")} - {""}
    return same_work(a["title"], b["title"]) and bool(names(a) & names(b))


def first_post(url):
    """(forum host, HTML of the topic's first post)."""
    host, topic = re.search(r"//([^/]+)/t/(?:[^/]+/)?(\d+)", url).groups()
    cooked = json.loads(get(f"https://{host}/t/{topic}.json"))["post_stream"]["posts"][0]["cooked"]
    time.sleep(0.5)
    return host, cooked


def coauthors(host, cooked):
    """(names, unknown @handles) of the co-authors a post names, e.g. "Co-authored with @a, @b",
    "joint work with @a", "cowritten with @a". Only that line: a thanks line next to it is not authorship."""
    names, unknown = [], []
    for line in re.split(r"<br\s*/?>|</p>", cooked):
        if re.search(r"(?i)co-?authored|co-?written|joint work|written with|together with", line):
            for h in re.findall(r'class="mention"[^>]*>@([\w.-]+)<', line):
                n = HANDLES.get((host, h.lower()))
                (names if n else unknown).append(n or "@" + h)
    return list(dict.fromkeys(names)), list(dict.fromkeys(unknown))


def showcase(post, works, first):
    """Forum posts presenting a listed paper or writing duplicate it: returns (drop, note).
    `first` is the HTML of the post, to check what it links to. A post from before the work
    (e.g. a first write-up of results the paper later published) is not a showcase of it."""
    if any(same_work(post["title"], w["title"]) and str(w["date"]) <= str(post["date"]) for w in works):
        return True, None
    linked = {key(html.unescape(h)) for h in re.findall(r'href="([^"]+)"', first)}
    hits = [w["title"] for w in works if key(w["url"]) in linked]
    return False, hits and f"links to {'; '.join(hits)}: a showcase of it (then drop), or separate work?"


def fetch(since, seen, listed=()):
    """New entries from all sources, skipping ids in `seen`; plus per-source errors.
    Forum posts showcasing a paper or writing (listed, or found in this run) are dropped."""
    new, errors = [], []
    for source in (writings, arxiv, eprint, discourse):  # forums last, to check them against papers
        try:
            for e in source(since):
                ids = {key(e["url"]), (e["category"], norm(e["title"]))}
                if ids & seen:
                    continue
                if e["category"] == PAPER and any(same_paper(e, w) for w in [*listed, *new] if w["category"] == PAPER):
                    continue  # the same paper from another source (arXiv first), or listed under another url
                if source is discourse:
                    known = [*listed, *new]
                    if site(e["url"]) != ER and any(site(w["url"]) == ER and same_work(e["title"], w["title"]) for w in known):
                        continue  # cross-posted: keep the ethresear.ch copy
                    try:  # one failed lookup must not end the whole source
                        host, first = first_post(e["url"])
                        drop, e["note"] = showcase(e, [w for w in known if showcased(w)], first)
                    except Exception as ex:
                        drop, e["note"] = False, f"couldn't read the post to check it ({ex!r}): showcase of a listed work?"
                    else:
                        names, unknown = coauthors(host, first)
                        poster = e["authors"].replace(" (Flashbots)", "")
                        e["authors"] = ", ".join([e["authors"], *(n + " (Flashbots)" for n in names if n != poster)])
                        if unknown:
                            e["note"] = "; ".join(filter(None, [e["note"], f"co-authors not on team.yaml: {', '.join(unknown)} (add their names)"]))
                    if drop:
                        continue
                seen |= ids
                new.append(e)
        except Exception as ex:  # one flaky source must not drop the others' results
            errors.append(f"{source.__name__}: {ex!r}")
    return new, errors


def check():
    """Recall gate: from scratch, the fetcher must rediscover every entry in publications.yaml."""
    listed = yaml.safe_load(YAML.read_text(encoding="utf-8"))
    since = min(datetime.date.fromisoformat(str(r["date"])) for r in listed)
    found, errors = fetch(since, set())
    ids = {key(e["url"]) for e in found} | {(e["category"], norm(e["title"])) for e in found}
    missing = [r for r in listed if key(r["url"]) not in ids and (r["category"], norm(r["title"])) not in ids]
    print(f"recall: {len(listed) - len(missing)}/{len(listed)} entries of publications.yaml rediscovered since {since}"
          f" ({len(found)} fetched)")
    for r in missing:
        print(f"  MISSING {r['date']} {r['category']}: {r['title']}  {r['url']}")
    tags = lambda a: {n.strip() for n in re.findall(r"([^,]+?) \(Flashbots\)", a or "")}
    by_key = {key(e["url"]): e for e in found}
    for r in listed:  # informational: listed tags vs what the paper says
        if (e := by_key.get(key(r["url"]))) and e["category"] == PAPER and tags(r["authors"]) != tags(e["authors"]):
            print(f"  TAGS {r['title'][:60]}: listed {sorted(tags(r['authors']))}, paper {sorted(tags(e['authors']))}"
                  + (f" ({e['note']})" if e["note"] else ""))
    for err in errors:
        print(f"  source failed: {err}")
    sys.exit(1 if missing or errors else 0)


def main():
    if sys.argv[1:] == ["--check"]:
        return check()
    since = (datetime.date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1
             else datetime.date.today() - datetime.timedelta(days=45))
    existing = [r for f in (YAML, ROOT / "publications-manual.yaml")
                for r in yaml.safe_load(f.read_text(encoding="utf-8")) or []]
    ignored = yaml.safe_load(IGNORED.read_text(encoding="utf-8")) or []
    # by url, and by title within a category (the same paper on arXiv and ePrint)
    seen = ({key(u) for r in existing for u in (r["url"], r.get("also")) if u}
            | {(r["category"], norm(r["title"])) for r in existing})
    new, errors = fetch(since, seen | {key(u) for u in ignored}, existing)

    def venue_or_none(url):  # one failed lookup must not abort the run and lose its candidates
        try:
            return venue(url)
        except Exception as ex:
            errors.append(f"venue of {url}: {ex!r}")
            return None

    for e in new:
        if e["category"] == PAPER and (v := venue_or_none(e["url"])):
            e["venue"] = v
    # Listed papers not yet known to be published: did a venue appear? ("venue: preprint" opts out.)
    text = YAML.read_text(encoding="utf-8")
    found = []
    for r in yaml.safe_load(text):
        if r["category"] == PAPER and not r.get("venue") and (v := venue_or_none(r["url"])):
            text = text.replace(f"  url: {r['url']}\n", f"  url: {r['url']}\n  " + yaml.safe_dump({"venue": v}), 1)
            found.append((r, v))
    YAML.write_text(text, encoding="utf-8")
    # Papers listed by a publisher's page (maybe paywalled): link a free arXiv/ePrint copy as `also`.
    # Both files, as it only adds a link; an entry that already has `also` is left alone.
    listed_keys = {key(u) for r in [*existing, *new] for u in (r["url"], r.get("also")) if u}
    copies, separate, none = [], [], []
    for f in (YAML, ROOT / "publications-manual.yaml"):
        text = f.read_text(encoding="utf-8")
        for r in yaml.safe_load(text) or []:
            if (r["category"] != PAPER or r.get("also") or key(r["url"]).startswith(("arxiv:", "eprint:"))
                    or not re.search(r"\b10\.\d{4,9}/", r["url"])):
                continue
            try:
                u = free_copy(r)
            except Exception as ex:
                errors.append(f"free copy of {r['title']!r}: {ex!r}")
                continue
            if not u:
                none.append(r)
            elif key(u) in listed_keys:
                separate.append((r, u))  # the preprint is its own entry: a duplicate to merge by hand
            else:
                text = text.replace(f"  url: {r['url']}\n", f"  url: {r['url']}\n  also: {u}\n", 1)
                copies.append((r, u))
                listed_keys.add(key(u))
        f.write_text(text, encoding="utf-8")
    for e in new:  # the other direction: a new paper or writing that a listed forum post was showcasing
        if showcased(e):
            posts = [r["url"] for r in existing
                     if not showcased(r) and same_work(r["title"], e["title"]) and str(r["date"]) >= str(e["date"])]
            if posts:
                e["note"] = f"listed forum post(s) {', '.join(posts)} showcase this: remove them"

    if new:
        with open(YAML, "a", encoding="utf-8") as f:
            rows = [{k: v for k, v in e.items() if k != "note"} for e in new]
            f.write("\n" + yaml.safe_dump(rows, allow_unicode=True, sort_keys=False, width=1000))

    print(f"Candidate publications since {since}, found by `tools/fetch_publications.py`.\n")
    print("Please review before merging: drop anything that isn't research, fill in missing "
          "authors, and check the *(Flashbots)* tags. Forum posts list the poster and the team members the post "
          "names as co-authors (others are flagged below the post). "
          "To reject a candidate for good, delete it and add its URL to `publications-ignored.yaml`.\n")
    for e in new:
        cc = mentions(e["authors"])
        print(f"- **{e['category']}** · {e['date']} · [{e['title']}]({e['url']}) · {e['authors'] or '_authors missing_'}"
              + (f" · *{e['venue']}*" if e.get("venue") else "")
              + (f" · cc {cc}" if cc else "") + (f"  \n  ⚠️ {e['note']}" if e["note"] else ""))
    if not new:
        print("_Nothing new._")
    if found:
        print("\nVenues found for listed papers (now in publications.yaml; "
              "set `venue: preprint` on a paper to stop checking it):\n")
        for r, v in found:
            print(f"- {v}: [{r['title']}]({r['url']})")
    if copies:
        print("\nFree copies found for papers listed by their publisher's page (now their `also:` link):\n")
        for r, u in copies:
            print(f"- [{r['title']}]({r['url']}): {u}")
    if separate:
        print("\nFree copies already listed as separate entries: merge each pair into one entry with `also:`:\n")
        for r, u in separate:
            print(f"- [{r['title']}]({r['url']}) and {u}")
    if none:
        print("\nNo arXiv or ePrint copy found for these papers, listed by their publisher's page only. "
              "Search the web for a free copy (an author's page, a university or funder repository) "
              "and add it as `also:`; otherwise ask the authors:\n")
        for r in none:
            q = urllib.parse.quote(f'"{r["title"]}"')
            print(f"- [{r['title']}]({r['url']}) · [search](https://duckduckgo.com/?q={q}+pdf) · "
                  f"[Scholar versions](https://scholar.google.com/scholar?q={q}) · cc {mentions(r['authors']) or '_no team handle_'}")
    for err in errors:
        print(f"\n> ⚠️ source failed: `{err}`")


# Self-checks, run on every invocation: a change that breaks URL dedupe, @-mentions,
# venue parsing or title matching fails the monthly run before it writes anything.
assert key("https://arxiv.org/abs/2509.21475v2") == key("http://arxiv.org/pdf/2509.21475") == "arxiv:2509.21475"
assert key("https://ia.cr/2025/1384") == key("https://eprint.iacr.org/2025/1384") == "eprint:2025/1384"
assert key("https://ethresear.ch/t/x/23635") == key("https://ethresear.ch/t/23635") == "ethresear.ch:23635"
assert site("https://www.ethresear.ch/t/x/1") == ER and site("https://writings.flashbots.net/x") == WRITINGS
assert showcased({"category": POST, "url": "https://writings.flashbots.net/x"})
assert not showcased({"category": POST, "url": "https://collective.flashbots.net/t/x/1"})
assert "burak oz" in TEAM and "ari juels" not in TEAM
assert mentions("Ari Juels, Burak Oez (Flashbots), Burak Öz") == "@boz1" and mentions("") == ""
assert venue_in("This is the full version. The proceedings is to appear in 8th Conference on Advances in Financial Technologeis (AFT 2026)") == "AFT 2026"
assert venue_in("In Financial Cryptography and Data Security 2026") == "FC 2026"
assert venue_in("https://doi.org/10.4230/LIPIcs.AFT.2024.30 Leibniz international proceedings in informatics") == "AFT 2024"
assert venue_in("Published elsewhere. Minor revision. Advances in Financial Technologies (AFT) DOI 10.4230/LIPIcs.AFT.2026.30") == "AFT 2026"
assert venue_in("Accepted at SysTEX 2026, co-located with EuroS&P") == "SysTEX 2026"
assert venue_in("A major revision of an IACR publication in PKC 2025") == "PKC 2025"
assert venue_in("Submitted to CCS 2025") is None and venue_in("12 pages, 3 figures") is None
assert preprint(["https://doi.org/10.1/x", "https://ia.cr/2024/246", "http://arxiv.org/abs/2210.00048v2"]) == "https://arxiv.org/abs/2210.00048"
assert preprint(["https://eprint.iacr.org/2024/246.pdf"]) == "https://eprint.iacr.org/2024/246" and preprint(["https://doi.org/10.1/x"]) is None
assert surname("Mark Simkin (Flashbots)") == "simkin" and surname(" ") == ""
assert coauthors("collective.flashbots.net", 'joint work with <a class="mention" href="/u/0xsybil">@0xSybil</a> and '
                 '<a class="mention" href="/u/x">@Stranger</a><br>Thanks to <a class="mention" href="/u/quintus">@Quintus</a>') \
    == (["Bruno Mazorra"], ["@Stranger"])
assert same_paper({"title": "TimeBoost: Do Ahead-of-Time Auctions Work?", "authors": "Christoph Schlegel (Flashbots), A B"},
                  {"title": "Do Ahead-of-Time Auctions Work?", "authors": "Christoph Schlegel"})
assert not same_paper({"title": "Do Ahead-of-Time Auctions Work?", "authors": "Christoph Schlegel"},
                      {"title": "Do Ahead-of-Time Auctions Work?", "authors": "Someone Else"})
assert same_work("Do Ahead-of-Time Auctions Work?", "TimeBoost: Do Ahead-of-Time Auctions Work?")
assert same_work("ZTEE: Trustless Supply Chains", "ZTEE - Trustless Supply Chains")
assert not same_work("The Free Option Problem in ePBS, Part II", "The Free Option Problem of ePBS")
assert not same_work("Trustless Payments", "Trustless payments and relays and more and more")

if __name__ == "__main__":
    main()
