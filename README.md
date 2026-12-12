# Entry-Level Job Finder

A free search for jobs that ask for three years of experience or less, straight from employers' own job feeds and public job boards.

- `site/` is the website. `crawler/` reads the job feeds and checks every job. `.github/workflows/publish.yml` refreshes the list
  three times a day and publishes the site.
- Try it: `python3 tools/build.py --out _site`, then `python3 -m http.server 8000 --directory _site`.
- Checks: `python3 tests/run.py`.

Found a wrong, closed or fake job? Open an issue. Job adverts belong to the employers and boards that published them.
Fonts, pdf.js and mammoth in `site/vendor/` keep their own licences.
