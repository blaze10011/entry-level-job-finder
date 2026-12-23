#!/usr/bin/env python3
"""
Tells search engines that take part in IndexNow (Bing, Yandex, Naver, Seznam and others; not Google) which pages changed.

    python3 tools/ping.py _site            # does nothing unless the list was made in the first 9 hours of a UTC day
    python3 tools/ping.py _site --now

One call a day is plenty, and the refresh runs two or three times. Sends the site's own public addresses and nothing else.
"""
import json
import os
import re
import ssl
import sys
import urllib.request

import certifi

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build import INDEXNOW   # noqa: E402

out = sys.argv[1]
with open(os.path.join(out, "jobs.json"), encoding="utf-8") as f:
    hour = int(json.load(f)["generated"][11:13])
if hour >= 9 and "--now" not in sys.argv:
    sys.exit("not this time: search engines are told once a day")
with open(os.path.join(out, "sitemap.xml"), encoding="utf-8") as f:
    urls = re.findall(r"<loc>(.*?)</loc>", f.read())
site = urls[0].rstrip("/")
body = {"host": site.split("/")[2], "key": INDEXNOW, "keyLocation": f"{site}/{INDEXNOW}.txt", "urlList": urls}
req = urllib.request.Request("https://api.indexnow.org/indexnow", data=json.dumps(body).encode(), headers={"Content-Type": "application/json; charset=utf-8"})
with urllib.request.urlopen(req, timeout=30, context=ssl.create_default_context(cafile=certifi.where())) as r:
    print("told search engines about", len(urls), "pages:", r.status)
