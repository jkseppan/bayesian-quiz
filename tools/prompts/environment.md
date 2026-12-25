# Working environment (for writer and checker agents)

- Today's date is in your task. "Today" in a question means the `today` field of the packet
  (or the date in your task when there is none).
- Run Python with `uv run -q --python 3.14 --with <packages> python script.py` (or a PEP 723
  script with `uv run -q script.py`). Pin the exact version a question names:
  `--with pandas==3.1.2`. Keep scripts and downloads inside your own folder.
- The network is open to public sites, through a proxy. Test a host once with
  `curl -sS -o /dev/null -m 10 -w '%{http_code}' <url>` and move on if it does not answer.
  Known to work: `pypi.org` (JSON API `https://pypi.org/pypi/<name>/json`), `pypistats.org`,
  `files.pythonhosted.org`, `raw.githubusercontent.com` (any public repository file at a tag or
  commit), `codeload.github.com` (tarballs, e.g.
  `https://codeload.github.com/python/cpython/tar.gz/refs/tags/v3.14.0`), `git clone` /
  `git ls-remote` from github.com, `hub.docker.com`, `registry.npmjs.org`, `conda.anaconda.org`,
  `huggingface.co`, `en.wikipedia.org` (and its REST and Action APIs), `arxiv.org` and
  `export.arxiv.org`, `www.python.org`, `docs.python.org`, `api.crossref.org`, `oeis.org`,
  `pxdata.stat.fi` (Statistics Finland PxWeb API), `api.worldbank.org`, `ssd.jpl.nasa.gov`
  (Horizons), `physics.nist.gov`, `www.top500.org`, `api.stackexchange.com`,
  `hacker-news.firebaseio.com`. Known not to work: `api.github.com` (403), `crates.io` (403),
  `query.wikidata.org`, `web.archive.org`.
- **Primary sources.** Wikipedia and search snippets are leads: open the document they cite
  (the standard, the paper, the statistics office table, the vendor's own page, the dataset)
  and take the number from there. Use the WebFetch tool or `curl`; send a plain generic
  User-Agent. If a site asks for contact details or a login, use another source.
- Data files that are reachable: seaborn-data (`raw.githubusercontent.com/mwaskom/seaborn-data`),
  Rdatasets (`raw.githubusercontent.com/vincentarelbundock/Rdatasets`), vega-datasets
  (`raw.githubusercontent.com/vega/vega-datasets`), Our World in Data repositories on GitHub
  (`raw.githubusercontent.com/owid/...`), and everything bundled in scikit-learn, statsmodels,
  SciPy and friends.
