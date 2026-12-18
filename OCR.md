# Read a selected scanned document

JARVIS normally skips photos during automatic inbox processing. Use a
non-sensitive scanned PDF to try this optional feature. Keep private media
outside the inbox and never use a real personal document in a public issue.

## Check the local tools

From the repository root, with JARVIS installed in the virtual environment, run

```sh
.venv/bin/python scripts/setup_ocr.py --check
```

An available runtime can use the system installation of Tesseract. For Linux
distributions with APT, the relevant packages typically include `bubblewrap`,
`util-linux`, `poppler-utils`, `tesseract-ocr`, `tesseract-ocr-eng` and
`tesseract-ocr-osd`. Verify that sandboxed commands are allowed by the OS.
The image decoder requires a Python interpreter installed under `/usr` and
the Pillow package from the project environment.

If only Tesseract is missing and your distribution provides compatible APT
packages, the following optional command downloads and extracts a private
English runtime. Review `scripts/setup_ocr.py` first. It requires `apt-get`,
`apt-cache`, `dpkg-deb`, `bwrap`, `prlimit`, `pdfinfo`, `pdftoppm` and
`pdftotext`. It does not run package maintainer scripts or replace an
existing private runtime.

```sh
.venv/bin/python scripts/setup_ocr.py
.venv/bin/python scripts/setup_ocr.py --check
```

If the check still fails, review the reported missing package or ask your
system administrator. Keep sandbox restrictions enabled.

## Extract and check

1. Import a small scanned PDF. Open **Library → Images / PDFs**.
2. Search by filename and select the intended document. Choose one page
   first, its language and a layout. For mixed pages, inspect whether the
   existing text already covers the page.
3. Choose **Extract selected pages** and monitor the job. A job covers
   at most 50 pages or frames.
4. Verify extracted text against the original before using names or numbers.
   Keep the text, original file, database, previews and backups private.
