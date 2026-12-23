#!/usr/bin/env python3
import csv, gzip, hashlib, ipaddress, json, pathlib, re, shutil, subprocess, tarfile, tempfile
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote

HERE = pathlib.Path(__file__).resolve().parent
XML = HERE / "../dumps/wiki-current-2026-11-30.xml.gz"
IMAGES = HERE / "../dumps/images-2026-11-30.tar.gz"
CREDITS = HERE / "../review/contributors-by-page.csv"
SUMMARY = HERE / "../review/pages.csv"
PAGES = ["Main Page", "MinMars", "Minimalist Human Mars Mission", "MinMars/Surface Power", "MATLAB Simulation", "Ethylene", "File:Apollo15Traverses.jpg",
         "File:Simulation.zip", "File:Sim 2007 Oct 1.zip", "File:IAC 2008 Minimalist Mars.pdf", "File:AIAA2007-OpeningSpaceforHumanity.pdf"]
PANDOC = ["docker", "run", "--rm", "-i", "--network", "none", "pandoc/core:3.8", "--wrap=none"]
NSX = "{http://www.mediawiki.org/xml/export-0.11/}"
INTERWIKI = {"dsorg": "https://developspace.org/", "g": "http://www.google.com/search?q=",
             "svn": "http://svn.developspace.net/svn/", "wp": "http://en.wikipedia.org/wiki/"}
EMAIL = re.compile(r"(?:mailto:)?[\w.+-]+(?:@(?!developspace\.(?:org|net)\b)[\w-]+(?:\.[\w-]+)+| at [\w-]+(?: dot [\w-]+)+)", re.I)
PICTURE = re.compile(r"\.(jpe?g|png|gif|svg)$", re.I)
OPTION = re.compile(r"(thumb|thumbnail|frame|frameless|border|left|right|center|none|upright(=.*)?|(alt|link|page|class|lang)=.*|\d*x?\d+px)$")


def norm(name):
    name = re.sub(r"[ _]+", "_", name).strip("_")
    return name[:1].upper() + name[1:]


def page_url(title):
    return "/" + quote(norm(title), safe="/:@$!*(),;~")


def file_url(name):
    name = norm(name)
    h = hashlib.md5(name.encode()).hexdigest()
    return f"/w/images/{h[0]}/{h[:2]}/" + quote(name, safe="@$!*(),;~")


def link_url(target, files):
    target = unquote(target).lstrip(":")
    title, hash_, section = target.partition("#")
    prefix, colon, rest = title.partition(":")
    ns = prefix.strip("_ ").lower()
    anchor = hash_ + section.replace(" ", "_")
    if colon and ns in INTERWIKI:
        return INTERWIKI[ns] + rest + anchor
    if colon and ns in ("file", "image", "media"):
        files.add(norm(rest))
        return file_url(rest) if ns == "media" else page_url("File:" + norm(rest)) + anchor
    return (page_url(title) if title else "") + anchor


def embed(m):
    name, *opts = (s.strip() for s in m[1].split("|"))
    caption = next((o for o in reversed(opts) if o and not OPTION.match(o)), "")
    if not PICTURE.search(name):
        return f"[[:File:{name}|{caption or 'File:' + name}]]"
    return f"[[File:{name}|thumb|{caption or name}]]"


def flatten(inlines):
    return [i for n in inlines for i in (flatten(n["c"][1]) if n["t"] == "Link" else [n])]


def fix(node, files):
    if isinstance(node, list):
        for n in node:
            fix(n, files)
    elif isinstance(node, dict):
        if node.get("t") == "Link" and "wikilink" in node["c"][0][1]:
            node["c"] = [["", [], []], flatten(node["c"][1]), [link_url(node["c"][2][0], files), ""]]
        elif node.get("t") == "Image":
            files.add(norm(unquote(node["c"][2][0])))
            node["c"][2] = [file_url(unquote(node["c"][2][0])), ""]
        for v in node.values():
            fix(v, files)


def pandoc(text, src, dst):
    return subprocess.run([*PANDOC, "-f", src, "-t", dst], input=text, capture_output=True, text=True, check=True).stdout


def to_markdown(title, text, files):
    if title.startswith("File:"):
        name = title.removeprefix("File:")
        # Pictures are shown; other files get a download link
        text = (f"[[{title}]]" if PICTURE.search(name) else f"[[Media:{name}|Download {name}]]") + f"\n\n{text}"
    text = re.sub(r"\[\[\s*(?:Image|File)\s*:([^\[\]]+)\]\]", embed, text, flags=re.I)
    text = re.sub(r"\[(mailto:[^\s\]]+)[^\]]*\]", lambda m: m[0] if not EMAIL.search(m[1]) else m[1], text)
    text = EMAIL.sub("''email removed''", text)
    text = text.replace("<math>Insert formula here</math>", "")  # MediaWiki toolbar placeholder
    text = re.sub(r"<(/?math)>", r"&lt;\1&gt;", text)
    text = re.sub(r"__(NOTOC|FORCETOC|TOC|NOEDITSECTION|NEWSECTIONLINK|NOGALLERY)__", "", text)
    doc = json.loads(pandoc(text, "mediawiki", "json"))
    doc["blocks"] = [b for b in doc["blocks"] if not (b["t"] == "RawBlock" and re.match(r"\s*</?div\b", b["c"][1]))]
    fix(doc["blocks"], files)
    return pandoc(json.dumps(doc), "json", "gfm")


def person(name):
    try:
        ipaddress.ip_address(name.strip())
        return "Anonymous"
    except ValueError:
        return name


def credited(rows, summary):
    """People whose text is still on the page. Reverted spam has 0 percent, so it drops out."""
    if not rows:  # redirects are only in the summary, as "Pwooster 100%; Hallam 0%"
        rows = [{"user": u, "percent": n} for u, n in re.findall(r"([^;]+?) (\d+)%(?:; |$)", summary)]
    return [r for r in rows if float(r["percent"]) > 0] or rows


def front_matter(title, date, credits, redirect):
    q = lambda s: json.dumps(s, ensure_ascii=False)
    # File pages end in .jpg, .pdf...: without .html the server would send the page as an image
    permalink = page_url(title) + (".html" if title.startswith("File:") else "")
    out = ["---", f"title: {q(title)}", f"permalink: {q(permalink)}", f"last_edit: {date}"]
    if redirect:
        out.append(f"redirect_to: {q(page_url(redirect))}")
    out.append("contributors:" if credits else "contributors: []")
    out += [f"  - {{name: {q(person(r['user']))}, " + (f"edits: {r['edits']}, " if "edits" in r else "") + f"percent: {r['percent']}}}" for r in credits]
    return "\n".join(out + ["---", "", ""])


def copy_files(files):
    want = {"images/" + unquote(file_url(f)).removeprefix("/w/images/") for f in files}
    with tempfile.TemporaryDirectory(prefix="wiki-images-") as tmp:
        with tarfile.open(IMAGES) as tar:
            for m in tar:
                if m.isfile() and m.name in want:
                    tar.extract(m, tmp, filter="data")
        missing = sorted(w for w in want if not (pathlib.Path(tmp) / w).is_file())
        if missing:
            raise SystemExit(f"not in the images archive: {missing}")
        for w in want:
            dst = HERE / "w" / w
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pathlib.Path(tmp) / w, dst)


def check():
    assert page_url("MinMars/Surface Power") == "/MinMars/Surface_Power"
    assert page_url("File:Apollo15Traverses.jpg") == "/File:Apollo15Traverses.jpg"
    assert file_url("rocket_sizing.xls") == "/w/images/a/a8/Rocket_sizing.xls"
    assert link_url("dsorg:grants/", set()) == "https://developspace.org/grants/"
    assert link_url(":Image:a b.pdf", f := set()) == "/File:A_b.pdf" and f == {"A_b.pdf"}
    assert person("10.0.0.1") == person("2001:db8::1") == "Anonymous" and person("Hallam") == "Hallam"

    assert EMAIL.sub("X", "(hallam at mit dot edu) a.b@mit.edu info@developspace.org") == "(X) X info@developspace.org"
    assert not EMAIL.search("info@developspace.net")
    assert credited([], "Pwooster 100%; Spam 0%") == [{"user": "Pwooster", "percent": "100"}]


def main():
    check()
    with gzip.open(XML) as f:
        found = {p.findtext(NSX + "title"): p for p in ET.parse(f).getroot().iter(NSX + "page")}
    with open(CREDITS, newline="", encoding="utf-8") as f:
        credits = list(csv.DictReader(f))
    with open(SUMMARY, newline="", encoding="utf-8") as f:
        summary = {r["title"]: r["surviving_text_by"] for r in csv.DictReader(f)}
    files = set()
    for title in PAGES:
        page = found[title]
        rev = page.find(NSX + "revision")
        red = page.find(NSX + "redirect")
        redirect = red.get("title") if red is not None else ""
        mine = credited([r for r in credits if r["page"] == title], summary[title])
        if redirect:
            body = f"This page redirects to [{redirect}]({page_url(redirect)}).\n"
        else:
            body = to_markdown(title, rev.findtext(NSX + "text") or "", files)
        out = HERE / "pages" / (norm(title).replace(":", "-") + ".md")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(front_matter(title, rev.findtext(NSX + "timestamp")[:10], mine, redirect) + body, encoding="utf-8")
        print(out.relative_to(HERE), "" if mine else "(no contributors in the CSV)")
    copy_files(files)
    print(len(files), "files in w/images")


if __name__ == "__main__":
    main()
