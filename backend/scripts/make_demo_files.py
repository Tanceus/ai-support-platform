"""Generate the binary demo documents: uv run python scripts/make_demo_files.py"""

from pathlib import Path

from docx import Document
from fpdf import FPDF

OUT = Path(__file__).parents[2] / "demo" / "northwind"

doc = Document()
doc.add_heading("Refund policy", 0)
doc.add_heading("When you receive your money", 1)
doc.add_paragraph(
    "We issue refunds to the original payment method within 5 business days after we receive your "
    "return. Your bank may need another 3 to 5 business days to show the money in your account."
)
doc.add_heading("Refund review", 1)
doc.add_paragraph(
    "A member of our team reviews every refund request before any money is sent. "
    "We reply within 2 business days."
)
doc.add_heading("What we refund", 1)
table = doc.add_table(rows=1, cols=2)
table.rows[0].cells[0].text, table.rows[0].cells[1].text = "Situation", "Refund"
for row in (
    ("Item returned in original condition", "Item price, minus the 6.95 USD return label"),
    ("Faulty or wrong item", "Item price and original shipping cost"),
    ("Parcel lost by the carrier", "Item price and original shipping cost"),
    ("Order cancelled before shipping", "Full amount paid"),
):
    cells = table.add_row().cells
    cells[0].text, cells[1].text = row
doc.add_heading("Damaged items", 1)
doc.add_paragraph("Report damage within 7 days of delivery and include a photo of the item.")
doc.save(str(OUT / "refund-policy.docx"))

pdf = FPDF()
for title, body in (
    (
        "Product warranty",
        "Northwind Outfitters guarantees its own-brand tents, backpacks and sleeping bags for 2 "
        "years from the date of purchase against defects in materials and workmanship.\n\n"
        "The warranty does not cover normal wear, accidents, or damage caused by incorrect care.",
    ),
    (
        "Making a claim",
        "To make a warranty claim, send us your order number and photos that show the defect. We "
        "repair the item first. If a repair is not possible, we replace it.\n\n"
        "Products from other brands are covered by the warranty of their manufacturer.",
    ),
):
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.multi_cell(0, 10, title)
    pdf.ln(4)
    pdf.set_font("Helvetica", size=11)
    pdf.multi_cell(0, 6, body)
pdf.output(str(OUT / "warranty.pdf"))
