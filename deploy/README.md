# Putting the page online, and the data on another computer

The online version of DFW Municipal OPCC is one container on a small cloud server. It stands beside version 1 (the Texas Public Works OPCC Estimator), which has its own repository, its own container and its own address, and which nothing here changes except for one entry in the web server that both share.

**Nothing is sent before the owner says so.** Another computer gets the text model and the data with `tools/fetch_model.py` and `tools/fetch_data.py` and needs nothing else of this folder.

## What is in this folder

| Path | What it is |
|---|---|
| `package/` | What turns the programs into an image: `Dockerfile`, `requirements.txt` (the Python packages at fixed versions), `.dockerignore`, and `known_answer/check.py`, the test that runs on the server. |
| `server/` | What runs on the server: `docker-compose.yml` (the container), `setup.sh` (installs or updates), `site.caddy` (the address). |
| `upload.sh` | Sends the package to the server and runs `setup.sh` there. |
| `tools/build_package.py` | Puts the package together. |
| `tools/check_package.py` | Shows that the package does what this checkout does. |
| `tools/fetch_model.py` | Fetches the small text model into `models/`. |
| `tools/fetch_data.py` | Fetches the bid prices and what belongs to them into `data/`: the file that `data_bundle.json` names. |
| `tools/build_data.py` | Makes that file. |
| `tools/scan_public.py` | Looks for private patterns, home paths and e-mail addresses in files. Prints counts only. |
| `dfw_package/`, `dfw_package_data/` | **Built, never committed.** The package, and the data file for a release. |

## Update the page

On the owner's working copy only: the library of same items is checked against rows that the data file for other computers does not have. Commit first: the package takes `web/` and `shared/` from the last commit.

```bash
.venv/bin/python deploy/tools/build_package.py       # about 1.5 minutes; must end with "scan CLEAN"
.venv/bin/python deploy/tools/check_package.py       # must end with "RESULT: READY"
DEPLOY_HOST=<public IP> DEPLOY_KEY=<SSH private key> bash deploy/upload.sh      # must end with "OK: https://... is up"
```

None of the three asks DeepSeek, except for one question at the end of the last, which shows that the key on the server works.

**The package** holds the programs, the rows of public city bid tabulations with the columns that the page reads, the library of same items, the vectors of the public wordings, the public page of each letting, and the text model. It is cut from the working copy's tables, which also hold a private test set and the locked public test set: their rows never go in, and a wording of the library that stands in no public row stops the build (`tests/test_deploy.py`). A public text that holds a private pattern of the owner's computer gets a neutral word in its place, the same one everywhere.

**The check** prices public lettings here and in the package and compares every number and text, then opens the package as the online page and goes through a visit, in which a stand-in on this computer answers for DeepSeek: one opening of the page asks once, another asks again. On a Mac the package is shut in meanwhile: it cannot read the checkout or reach the internet, and it can write nothing in its own folder. `upload.sh` refuses a package that has not passed.

## The data for another computer

The data file holds the tables of the package, DeepSeek's answers about the public lines, and the locked test set in files of their own. It is made from a package that has passed its check:

```bash
.venv/bin/python deploy/tools/build_data.py data-2026-12-21 data/llm_labels/deepseek_answers_*/answers.jsonl
```

This writes `dfw_package_data/dfw-opcc-data-2026-12-21.tar.gz` and `data_bundle.json`, which names the file with its size and SHA-256. Commit `data_bundle.json`: `fetch_data.py` takes no other file. On another computer `fetch_data.py` puts the answers into `data/llm_labels/deepseek_answers_release/`, where the back-test reads them; the page reads none. The answers that the page kept in `web/.local/` until 2026-12-17 never go in, because they may belong to a line that somebody typed; the program refuses that folder. After the owner's word the file goes into a release of the same name in the public repository.

## On the server

`~/dfw-opcc` holds everything of this page:

| Folder | What it is |
|---|---|
| `package/`, `server/` | Sent by `upload.sh`. |
| `secrets/` | Two files of the owner, readable by the owner's account only: `deepseek_api_key` and `access_code`. The owner writes them; no program here prints, copies or sends them. |

The page keeps DeepSeek's answers for each opening of the page, in memory only, and writes nothing on the disk. Until 2026-12-17 it kept them in `state/`, which the container no longer sees.

`setup.sh` first looks whether version 1 answers, the two secrets are there and there is room. Then it builds the image, prices the known answer in it and puts one question to DeepSeek, and only then starts the new container in the place of the old one. The first time it adds the page's address to version 1's Caddy; the file before that is kept as `~/dfw-opcc/Caddyfile.before`, and it goes back when version 1 does not answer afterwards. It can be run again at any time.

- **The container** has a read-only file system, `/tmp` in memory, no Linux capabilities, the owner's account instead of root, and at most 3 GB of memory. The page needs about 0.5 GB. No port is open to the internet: visitors come through Caddy, which brings the certificate.
- **After a new key or access code** in `secrets/`: `cd ~/dfw-opcc/server && docker compose restart`.
- **After an update of version 1** with its own scripts its Caddyfile is sent again, without this page's entry: run `./setup.sh <address>` again.
- **Log:** `docker compose logs -f`. Visits: `docker exec opcc-caddy-1 cat /data/dfw-opcc-access.log`. **Stop:** `docker compose down` in `~/dfw-opcc/server` (never in version 1's folder).

## The online version of the page

The server runs `web/run.py --public` (`web/public_mode.py`):

- nobody gets in without the access code;
- a line's description and unit go to DeepSeek as on the local page; without an access code the page would not ask DeepSeek at all, because every question costs the owner money;
- an uploaded file stays in memory and is deleted after the request; saved worksheets stay in the visitor's browser;
- reading with Claude, adding bid tabulations and the links to files of the server are off;
- at most 25 MB for a file, limits for each address, no details of the program in an error message.
