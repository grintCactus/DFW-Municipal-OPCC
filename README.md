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

| Folder | What it is |
|---|---|
| `web/` | What a click on the page uses: the page, the reading of a takeoff, the estimate, the worksheet and the exports |
| `shared/` | What the page and the data work both use: Same-Item Matching, the reader of one bid tabulation, the OCR of a page, the text model |
| `data_intake/` | What runs only when new bids come in: finding and reading the public documents, the tables, the library of same items, the checks |
| `deploy/` | What fetches the data, and what puts the page on a server |
| `tests/` | The tests, the checks and the programs that measure accuracy |

**The data come in a second step,** as one file of a release of this repository (56 MB), which `deploy/tools/fetch_data.py` fetches and puts in place. All of it was made from public documents:

- **the bid prices:** 205,000 unit prices from 971 public bid tabulations of 2020 to 2026, with the public page that each came from (a person's name, telephone number or e-mail address printed with a bidder's name is left out);
- **the library of same items:** what each of 33,499 public wordings is, and 22,682 pairs that a review found to be the same item;
- **the language model's answers** about the lines of these projects, so that the back-test can price them again without asking it;
- **the locked test set:** the bid prices of 71 more public tabulations, drawn at random, from which no price is ever made.

Without the data the page opens, but it gives no price.

Not here: a key for the language model, and the maintainers' documents, to which some comments in the programs point. Most of the public documents themselves are at https://github.com/grintCactus/texas-public-works-bid-tabs, with the source page of each file.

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

232 public city projects bid from January 2024 to November 2026 were priced again, each one only from bids made before it and with its real number of bidders. Compared are the 8,920 unit-priced lines that have an earlier bid of the same item. `tests/back_test.py` prints these figures again from the data (below). The data file there was made on December 17, 2026, and lacks DeepSeek's answers to 1,416 of the questions: with it alone the first figure comes out as 17%, and 1,811 lines have 5 to 9 earlier projects. With a key, `tests/back_test.py --ask` gets the missing answers first.

| Project totals | |
|---|---|
| Half of the P50 figures were within | 18% of the low bid |
| The low bid was above P70 on | 28% of the projects (aim: 30%) |
| The low bid was above P80 on | 13% of the projects (limit: 20%) |

| Earlier projects with the same item | Lines | Half of them were within |
|---|---|---|
| 1 | 391 | 52% of the middle bidder's price |
| 2 | 353 | 42% |
| 3 to 4 | 647 | 36% |
| 5 to 9 | 1,273 | 30% |
| 10 to 19 | 1,832 | 27% |
| 20 or more | 4,424 | 22% |

- Another 797 unit-priced lines of these projects had no earlier bid of the same item and got no price.
- About one reference in six is wrong, most often because the item has a part more or less than the line. All references are listed: look at them where a price matters.
- The page shows these figures beside each line. Every earlier project with the same item that is found is used, however many there are.
- The competition discount and the margins to P70 and P80 are today's numbers of the program, worked out on bids up to November 2026, these projects among them. Worked out anew for each bid date they come out nearly the same: a line 1.482 times off instead of 1.483, the low bid above P80 on 13.4% of the projects instead of 12.9%.
- City data is thin. Many items have few earlier bids, and scanned tabulations lose lines.

## Running it

Python 3.12 on macOS or Linux. It does not start on Windows.

```bash
git clone https://github.com/grintCactus/DFW-Municipal-OPCC.git
cd DFW-Municipal-OPCC
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python deploy/tools/fetch_model.py       # the small text model (133 MB)
.venv/bin/python deploy/tools/fetch_data.py        # the data (56 MB)
.venv/bin/python web/run.py                         # http://127.0.0.1:8017/
```

**The key.** Lines of a new takeoff go to DeepSeek, and that needs a key. It never belongs in a file of the project.

```bash
security add-generic-password -a deepseek -s deepseek-api-key -w      # on a Mac, once: asks for the key and keeps it in the Keychain
read -rs DEEPSEEK_API_KEY && export DEEPSEEK_API_KEY                   # anywhere, for this window: paste the key, it is not shown
```

Without a key the page gives a price only for a line that a city has bid before in the same words. The page keeps DeepSeek's answers only while it stays open: opened again, it asks again. The tests and the back-test need no key.

- Reading PDF takeoffs needs `pdftotext` (poppler), scanned ones Tesseract too (macOS: `brew install poppler tesseract`; Debian/Ubuntu: `apt-get install poppler-utils tesseract-ocr`).
- The page has its own user manual. To put it on a server, see [`deploy/README.md`](deploy/README.md).
- New bids come in as documents under `data/external/`; `bash data_intake/rebuild_all.sh` makes the tables from them.

## Testing it

```bash
.venv/bin/python web/run.py --test                  # every test of the program, half a minute
.venv/bin/python tests/integration_check.py tests/fixtures/takeoff_public_creek_bank.csv --bidders 5 --bid-date 2025-03-10
.venv/bin/python tests/back_test.py                 # how close it comes: the 232 projects above, a minute
```

None of the three asks DeepSeek.

- **The tests** that need PDF tools, a browser (`requirements-dev.txt`) or the source documents are skipped where these are missing. None may fail.
- **The check** prices a public schedule of 43 lines. It must give P50 $665,134.51, P70 $742,738.83 and P80 $865,465.55 and end with `IDENTICAL`.
- **The back-test** prices with the same program as the page. Run it before and after a change of the method.
- **The locked test set** has not been priced with this method yet. `tests/back_test.py --locked "WHY" --ask` does it and puts about 3,000 questions to DeepSeek. It is there to confirm, once, a decision that was written down before: a set that a method was tuned on says nothing about new projects any more.

## The rules it keeps

- **Public bid tabulations only.** No file of a client or a company prices a line or tunes a number.
- **An engineer's estimate is a yardstick, never an input.**
- **The estimator's own prices stay out of the data.**
- **Every accuracy figure is forward in time:** each project is priced only from bids made before it.

## Version 1

The [Texas Public Works OPCC Estimator](https://github.com/grintCactus/texas-public-works-opcc-estimator) is version 1. It also prices work of the Texas Department of Transportation and finds its references in another way.

## License

No license has been chosen; all rights reserved by the author.
