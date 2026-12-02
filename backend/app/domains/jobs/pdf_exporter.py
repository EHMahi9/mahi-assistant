import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from fpdf import FPDF

from backend.app.core.config import get_settings
from backend.app.domains.jobs.models import utcnow

_UNICODE_REPLACEMENTS = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "--",
        "\u2022": "-",
        "\u2026": "...",
        "\u00a0": " ",
        "\u2192": "->",
    }
)

_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_BOLD_ASTERISK_RE = re.compile(r"\*\*(.+?)\*\*")
_BOLD_UNDERSCORE_RE = re.compile(r"__(.+?)__")
_ITALIC_ASTERISK_RE = re.compile(r"(?<!\*)\*([^*]+?)\*(?!\*)")
_CODE_RE = re.compile(r"`([^`]+?)`")


@dataclass(frozen=True)
class PdfExportResult:
    """Metadata for a generated ATS-friendly resume PDF."""

    job_id: int
    file_path: Path
    filename: str
    size_bytes: int
    exported_at: datetime


def _sanitize_text(text: str) -> str:
    """Strip inline Markdown markers and normalize text to Latin-1 for core PDF fonts."""
    cleaned = _LINK_RE.sub(r"\1 (\2)", text)
    cleaned = _BOLD_ASTERISK_RE.sub(r"\1", cleaned)
    cleaned = _BOLD_UNDERSCORE_RE.sub(r"\1", cleaned)
    cleaned = _ITALIC_ASTERISK_RE.sub(r"\1", cleaned)
    cleaned = _CODE_RE.sub(r"\1", cleaned)
    cleaned = cleaned.translate(_UNICODE_REPLACEMENTS)
    return cleaned.encode("latin-1", errors="replace").decode("latin-1")


class _AtsResumePdf(FPDF):
    """Single-column ATS-parseable PDF renderer using core Helvetica fonts."""

    def __init__(self) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self.set_margins(left=15, top=15, right=15)
        self.set_auto_page_break(auto=True, margin=15)
        self.add_page()


def export_resume_markdown_to_pdf(
    *,
    job_id: int,
    resume_md: str,
    exports_dir: Path | None = None,
) -> PdfExportResult:
    """Render tailored_resume_md into an ATS-friendly single-column PDF file."""
    target_dir = (
        exports_dir
        if exports_dir is not None
        else get_settings().resolved_application_exports_dir
    )
    target_dir.mkdir(parents=True, exist_ok=True)

    filename = f"job_{job_id}_resume.pdf"
    output_path = (target_dir / filename).resolve()

    pdf = _AtsResumePdf()
    content_width = pdf.epw
    lines = (resume_md or "").splitlines()

    if not any(line.strip() for line in lines):
        lines = [f"# Candidate Resume (Job #{job_id})"]

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            pdf.ln(2.5)
            continue

        if stripped in {"---", "***", "___"}:
            y = pdf.get_y() + 1.5
            pdf.set_draw_color(180, 180, 180)
            pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
            pdf.ln(4)
            continue

        if stripped.startswith("### "):
            heading = _sanitize_text(stripped[4:].strip())
            pdf.ln(1.5)
            pdf.set_font("Helvetica", "B", 10.5)
            pdf.set_text_color(20, 20, 20)
            pdf.multi_cell(content_width, 5.5, heading, new_x="LMARGIN", new_y="NEXT")
            continue

        if stripped.startswith("## "):
            heading = _sanitize_text(stripped[3:].strip())
            pdf.ln(2.5)
            pdf.set_font("Helvetica", "B", 12)
            pdf.set_text_color(15, 23, 42)
            pdf.multi_cell(content_width, 6, heading, new_x="LMARGIN", new_y="NEXT")
            y = pdf.get_y()
            pdf.set_draw_color(140, 150, 165)
            pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
            pdf.ln(2)
            continue

        if stripped.startswith("# "):
            heading = _sanitize_text(stripped[2:].strip())
            pdf.set_font("Helvetica", "B", 16)
            pdf.set_text_color(10, 15, 30)
            pdf.multi_cell(content_width, 7.5, heading, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(1.5)
            continue

        if stripped.startswith("- ") or stripped.startswith("* "):
            bullet_body = _sanitize_text(stripped[2:].strip())
            pdf.set_font("Helvetica", "", 10)
            pdf.set_text_color(30, 30, 30)
            pdf.set_x(pdf.l_margin + 4)
            pdf.multi_cell(
                content_width - 4,
                5,
                f"- {bullet_body}",
                new_x="LMARGIN",
                new_y="NEXT",
            )
            continue

        body = _sanitize_text(stripped)
        pdf.set_font("Helvetica", "", 10)
        pdf.set_text_color(30, 30, 30)
        pdf.multi_cell(content_width, 5, body, new_x="LMARGIN", new_y="NEXT")

    pdf.output(str(output_path))
    return PdfExportResult(
        job_id=job_id,
        file_path=output_path,
        filename=filename,
        size_bytes=output_path.stat().st_size,
        exported_at=utcnow(),
    )
