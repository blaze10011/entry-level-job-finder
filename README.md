# Entry-Level Job Finder

**Use it here, free and with no account: https://blaze10011.github.io/entry-level-job-finder/**

![Entry-Level Job Finder: entry-level jobs, straight from employers](site/share.png)

A search for entry-level jobs, read straight from about 1,200 employers' own job feeds and a few public job boards. No advert that asks for more
than three years of experience is shown. The list covers the UK, India, Australia, New Zealand, Canada, the United States and dozens of other countries.

- **Browse:** [entry-level jobs by country and kind of job](https://blaze10011.github.io/entry-level-job-finder/jobs/)
- **Private:** the search runs in your browser. Your resume never leaves your device.
- **Checked:** most links are opened before a job is shown, and adverts that look fake, unpaid or like pyramid schemes are left out.
- **Fresh:** the list is refreshed two or three times a day and drops jobs after 30 days.
- **A tracker** for the jobs you saved or applied to, kept in your browser.

Found a wrong, closed or fake job? [Open an issue](https://github.com/blaze10011/entry-level-job-finder/issues).

## How it is made

Plain Python and one HTML page, with no framework. `crawler/` reads the job feeds and checks every job, `site/` is the website, `tools/` builds
it, and `.github/workflows/` refreshes and publishes it on GitHub Pages.

```bash
python3 tools/build.py --out _site && python3 -m http.server 8000 --directory _site
python3 tests/run.py
```

Job adverts belong to the employers and boards that published them. Fonts, pdf.js and mammoth in `site/vendor/` keep their own licences.
