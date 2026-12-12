#!/usr/bin/env python3
"""
Makes the free version of the site: plain files, no server.

    python3 tools/build.py --out _site --base /entry-level-job-finder/ --repo owner/name

Copies site/ and marks the pages as static. Text between <!--server--> and <!--/server--> is taken out, and
text inside <!--static ... static--> is put in, so both versions come from the same pages. Stdlib only.
"""
import argparse
import os
import re
import shutil

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
# The host cannot send security headers, so the page carries its own rules.
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; font-src 'self'; "
       "img-src 'self' data:; worker-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'")


def page(html, name, base, repo):
    html = re.sub(r"<!--server-->.*?<!--/server-->", "", html, flags=re.S)
    html = re.sub(r"<!--static(.*?)static-->", r"\1", html, flags=re.S)
    html = html.replace('<html lang="en">', f'<html lang="en" data-static data-repo="{repo}">', 1)
    html = html.replace('<meta charset="utf-8">', f'<meta charset="utf-8">\n<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
                        '<meta name="referrer" content="strict-origin-when-cross-origin">', 1)
    if name == "404.html":   # shown at any address, so its links are written in full
        html = re.sub(r'((?:href|src)=")/', r"\g<1>" + base, html)
    return html


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--out", default=os.path.join(ROOT, "_site"))
    ap.add_argument("--base", default="/", help="the folder the site lives in, with slashes")
    ap.add_argument("--repo", default="", help="owner/name on GitHub, where reports of bad jobs go")
    a = ap.parse_args()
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
            with open(p, "w", encoding="utf-8") as f:
                f.write(html)
    open(os.path.join(a.out, ".nojekyll"), "w").close()


if __name__ == "__main__":
    main()
