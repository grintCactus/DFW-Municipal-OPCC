# DFW Municipal OPCC

A working aid for estimators who prepare an opinion of probable construction cost (OPCC) for city and county public works in Texas: first of all creek erosion, drainage and streambank work in the Dallas–Fort Worth area.

You give it a takeoff, a list of pay items with units and quantities. It does two things with it:

- **It shows the evidence.** For every line it lists the earlier public bids of the same item: project, date, quantity, the low and the middle bidder's unit price, with a link to the whole bid tabulation and to the public page that it came from.
- **It works out prices from these bids,** for each line and for the project:
  - **P50**, the expected low bid;
  - **P70**, the figure that it recommends for an OPCC for now;
  - **P80**, a "not-under" figure.

A line without an earlier bid of the same item gets no price. The page says so and asks the estimator for one; it never fills the gap with a guess. Lump sums and allowances are the estimator's as well.

The estimator stays in charge. Every price can be changed, and the result goes out as an Excel workbook or a PDF.

## What is here, and what is not

This is **the program only**.

| Folder | What it is |
|---|---|
| `web/` | What a click on the page uses: the page, the reading of a takeoff, the estimate, the worksheet and the exports |
| `shared/` | What the page and the data work both use: Same-Item Matching, the reader of one bid tabulation, the OCR of a page, the text model |
| `data_intake/` | What runs only when new bids come in: finding and reading the public documents, the tables, the library of same items, the checks |
| `deploy/` | What puts the page on a server |
| `tests/` | The tests, the checks and the programs that measure accuracy |

Not in the public repository:

- **the bid prices** (205,000 unit prices from 971 public bid tabulations of 2020 to 2026) **and the library of same items**;
- a key for the language model;
- the maintainers' documents, to which some comments in the programs point.

**So the program gives no prices by itself.** The page opens without the tables, but it cannot estimate. With tables of bid prices alone it still finds no same items, because the library is not there.

The public documents behind the prices are at https://github.com/grintCactus/texas-public-works-bid-tabs, with the source page of each file.

## How a price is made

```
each line ── the 40 earlier city items most like it in meaning
      ▼
same item? ── a language model (DeepSeek) compares them, a check of size,
              material, type and colour follows, and pairs reviewed before come in
      ▼
price ── the middle bid of every earlier project with the same item, brought to
         this bid's year and quantity; half all projects, half the newest ones
      ▼
sum × competition discount + the amounts you enter  →  P50
modelled part ÷ the margins + the amounts you enter  →  P70, P80
```

How the tables are made:

```
public bid tabulations (PDF, Excel, scans) from city and county bid archives and council agendas
      ▼
read ── text layer, coordinates, OCR (the best of four readings), arithmetic checks
      ▼
one row for each bidder and line: description, unit, quantity, unit price
      ▼
each new wording is read once: what kind of work it is, its attributes, what it is close to in meaning
```

**What leaves the computer:** the description and unit of each line go to DeepSeek, an outside service. No quantity, price, project name or file does.

## How close it comes

230 public city projects bid from January 2024 to November 2026 were priced again, each one only from bids made before it and with its real number of bidders. Compared are the 8,443 unit-priced lines that have an earlier bid of the same item.

| Project totals | |
|---|---|
| Half of the P50 figures were within | 17% of the low bid |
| The low bid was above P70 on | 25% of the projects (aim: 30%) |
| The low bid was above P80 on | 13% of the projects (limit: 20%) |

| Earlier projects with the same item | Half of the lines were within |
|---|---|
| 1 | 41% of the middle bidder's price |
| 2 | 33% |
| 3 to 4 | 32% |
| 5 to 9 | 25% |
| 10 or more | 22% |

- Another 982 unit-priced lines of these projects had no earlier bid of the same item and got no price.
- About one reference in six is wrong, most often because the item has a part more or less than the line. All references are listed: look at them where a price matters.
- The figures were measured with the language model in use until December 16, 2026. On 450 other lines DeepSeek found more of the right references (79% instead of 65%); the single prices were about as close.
- City data is thin. Many items have few earlier bids, and scanned tabulations lose lines.

## Running it

Python 3.12 on macOS or Linux.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python deploy/tools/fetch_model.py      # the small text model -> models/ (133 MB)
.venv/bin/python web/run.py                        # http://127.0.0.1:8017/
```

- Reading PDF takeoffs needs `pdftotext` (poppler), scanned ones Tesseract too (macOS: `brew install poppler tesseract`; Debian/Ubuntu: `apt-get install poppler-utils tesseract-ocr`).
- The tables belong in `data/clean/`. `bash data_intake/rebuild_all.sh` makes them from the documents under `data/external/`.
- The key for DeepSeek is read from `DEEPSEEK_API_KEY` or, on a Mac, from the Keychain (service `deepseek-api-key`). It never belongs in a file of the project.
- `.venv/bin/python web/run.py --test` runs the tests. Those that need the bid prices, PDF tools or a browser (`requirements-dev.txt`) are skipped where these are missing. None of them asks DeepSeek.
- The page has its own user manual. To put it on a server, see [`deploy/README.md`](deploy/README.md).

## The rules it keeps

- **Public bid tabulations only.** No file of a client or a company prices a line or tunes a number.
- **An engineer's estimate is a yardstick, never an input.**
- **The estimator's own prices stay out of the data.**
- **Every accuracy figure is forward in time:** each project is priced only from bids made before it.

## Version 1

The [Texas Public Works OPCC Estimator](https://github.com/grintCactus/texas-public-works-opcc-estimator) is version 1. It also prices work of the Texas Department of Transportation and finds its references in another way.

## License

No license has been chosen; all rights reserved by the author.
