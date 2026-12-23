#!/usr/bin/env python3
"""
Makes the free version of the site: plain files, no server.

    python3 tools/build.py --out _site --base /entry-level-job-finder/ --repo owner/name --site https://owner.github.io/name

Copies site/ and marks the pages as static. Text between <!--server--> and <!--/server--> is taken out, and
text inside <!--static ... static--> is put in, so both versions come from the same pages. With --site it also makes what
helps people find the site: pages by kind of job and country (landing.py), link previews and a site map. Stdlib only.
"""
import argparse
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import landing   # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
# The host cannot send security headers, so the page carries its own rules.
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; font-src 'self'; "
       "img-src 'self' data:; worker-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'")


INDEXNOW = "764af17a02da8c99b6a149d2b5df7b89"   # not a secret: search engines read it from the site to see that a ping about the site is real


def preview(html, address, site):
    """What a link to the page looks like in WhatsApp, LinkedIn and the rest, and its one true address."""
    title = re.search(r"<title>(.*?)</title>", html, re.S).group(1)
    desc = re.search(r'<meta name="description" content="([^"]*)">', html).group(1)
    html = re.sub(r'<meta (?:property="og:|name="twitter:)[^>]*>\n', "", html)
    tags = [f'<link rel="canonical" href="{site}/{address}">'] + [
        f'<meta property="og:{k}" content="{v}">' for k, v in (("type", "website"), ("site_name", "Entry-Level Job Finder"), ("title", title), ("description", desc),
        ("url", f"{site}/{address}"), ("image", f"{site}/share.png"), ("image:width", "1200"), ("image:height", "630"),
        ("image:alt", "Entry-Level Job Finder: entry-level jobs, straight from employers"))] + ['<meta name="twitter:card" content="summary_large_image">']
    return html.replace("</head>", "\n".join(tags) + "\n</head>", 1)


def page(html, name, base, repo):
    html = re.sub(r"<!--server-->.*?<!--/server-->", "", html, flags=re.S)
    html = re.sub(r"<!--static(.*?)static-->", r"\1", html, flags=re.S)
    html = html.replace('<html lang="en">', f'<html lang="en" data-static data-repo="{repo}">', 1)
    html = html.replace('<meta charset="utf-8">', f'<meta charset="utf-8">\n<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
                        '<meta name="referrer" content="strict-origin-when-cross-origin">', 1)
    if name == "404.html":   # shown at any address, so its links are written in full
        html = re.sub(r'((?:href|src)=")/', r"\g<1>" + base, html)
    return html


def reach(out, site, shell):
    """The pages for search engines, the site map, and the key that lets the site tell them it changed."""
    with open(os.path.join(out, "jobs.json"), encoding="utf-8") as f:
        data = json.load(f)
    shell = re.sub(r'((?:href|src)=")(?!https?:|#|/)(?:\./)?', r"\1../", shell)   # these pages sit one folder down
    pages, listed = landing.make(data, (shell[:shell.index('<main id="main">')], shell[shell.index("<footer>"):]), site)
    os.makedirs(os.path.join(out, "jobs"))
    for name, html in pages.items():
        with open(os.path.join(out, "jobs", name), "w", encoding="utf-8") as f:
            f.write(preview(html, "jobs/" + ("" if name == "index.html" else name), site))
    day = data["generated"][:10]
    urls = [(f"{site}/", day)] + [(f"{site}/jobs/{n}", day) for n in listed] + [(f"{site}/{n}", "") for n in ("how-it-works.html", "privacy.html", "terms.html")]
    with open(os.path.join(out, "sitemap.xml"), "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                + "".join(f"<url><loc>{u}</loc>{f'<lastmod>{d}</lastmod>' if d else ''}</url>\n" for u, d in urls) + "</urlset>\n")
    with open(os.path.join(out, INDEXNOW + ".txt"), "w") as f:
        f.write(INDEXNOW)
    print(f"{len(pages)} job pages, {len(listed)} of them for search engines")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--out", default=os.path.join(ROOT, "_site"))
    ap.add_argument("--base", default="/", help="the folder the site lives in, with slashes")
    ap.add_argument("--repo", default="", help="owner/name on GitHub, where reports of bad jobs go")
    ap.add_argument("--site", default="", help="the site's full address, without a slash at the end")
    a = ap.parse_args()
    if a.site and not re.fullmatch(r"https?://[\w.:-]+(/[\w.-]+)*", a.site):
        raise SystemExit("--site is a full address with no slash at the end")
    if not re.fullmatch(r"(/[\w.-]+)*/", a.base) or not re.fullmatch(r"([\w.-]+/[\w.-]+)?", a.repo):
        raise SystemExit("--base needs slashes at both ends, --repo is owner/name")
    if os.path.exists(a.out):
        shutil.rmtree(a.out)
    shutil.copytree(os.path.join(ROOT, "site"), a.out, ignore=shutil.ignore_patterns("*.tmp", ".*", "robots.txt"))
    for name in sorted(os.listdir(a.out)):
        if name.endswith(".html"):
            p = os.path.join(a.out, name)
            with open(p, encoding="utf-8") as f:
                html = page(f.read(), name, a.base, a.repo)
            if name == "how-it-works.html":
                shell = html
            if name == "404.html":
                html = html.replace("</head>", '<meta name="robots" content="noindex">\n</head>', 1)
            elif a.site:
                html = preview(html, "" if name == "index.html" else name, a.site)
            with open(p, "w", encoding="utf-8") as f:
                f.write(html)
    if a.site:
        reach(a.out, a.site, shell)
    open(os.path.join(a.out, ".nojekyll"), "w").close()


if __name__ == "__main__":
    main()
