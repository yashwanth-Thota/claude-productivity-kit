---
name: PDF Processing Pro
description: PDF processing with pdfplumber/pypdf — text extraction, table extraction, form analysis, OCR guidance. Use when working with PDF files: extracting text or tables, analyzing form fields, or processing scanned documents.
---

# PDF Processing

PDF toolkit built on `pdfplumber` and `pypdf`. One bundled script (`scripts/analyze_form.py`); everything else is done inline with the libraries below.

## Quick start

### Extract text

```python
import pdfplumber

with pdfplumber.open("document.pdf") as pdf:
    text = pdf.pages[0].extract_text()
```

### Extract tables

```python
import pdfplumber

with pdfplumber.open("report.pdf") as pdf:
    for page in pdf.pages:
        for table in page.extract_tables():
            print(table)  # list of rows; write to CSV with the csv module
```

### Analyze PDF form (bundled script)

```bash
python scripts/analyze_form.py input.pdf --output fields.json
# Returns: JSON with all form fields, types, and positions
```

### Fill a form (inline with pypdf)

```python
from pypdf import PdfReader, PdfWriter

reader = PdfReader("form.pdf")
writer = PdfWriter(clone_from=reader)
writer.update_page_form_field_values(writer.pages[0], {"field_name": "value"})
with open("filled.pdf", "wb") as f:
    writer.write(f)
```

### Merge / split (inline with pypdf)

```python
from pypdf import PdfWriter, PdfReader

# Merge
writer = PdfWriter()
for path in ["a.pdf", "b.pdf"]:
    writer.append(path)
writer.write("merged.pdf")

# Split into pages
reader = PdfReader("input.pdf")
for i, page in enumerate(reader.pages):
    w = PdfWriter()
    w.add_page(page)
    w.write(f"pages/page_{i + 1}.pdf")
```

## Advanced topics

- **Form processing** (field detection, filling, checkboxes, multi-page): see [FORMS.md](FORMS.md)
- **Table extraction** (multi-page, merged cells, CSV/Excel export): see [TABLES.md](TABLES.md)
- **OCR for scanned PDFs** (Tesseract, preprocessing, batch): see [OCR.md](OCR.md)

## Dependencies

```bash
pip install pdfplumber pypdf pillow pytesseract pandas
```

For OCR, also install the tesseract system package (`brew install tesseract` on macOS).

## Tips

- Process large PDFs (>50MB) page by page instead of loading whole documents
- Validate inputs early; check form field names with `analyze_form.py` before filling
- For scanned documents, always OCR — `extract_text()` returns nothing for image-only pages
