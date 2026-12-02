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

MAX_RESUME_MARKDOWN_CHARS = 100_000
MAX_RESUME_LINES = 2_000
MAX_RESUME_PDF_PAGES = 10
MAX_RESUME_PDF_BYTES = 2 * 1024 * 1024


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
    max_markdown_chars: int = MAX_RESUME_MARKDOWN_CHARS,
    max_lines: int = MAX_RESUME_LINES,
    max_pages: int = MAX_RESUME_PDF_PAGES,
    max_pdf_bytes: int = MAX_RESUME_PDF_BYTES,
) -> PdfExportResult:
    """Render tailored_resume_md into an ATS-friendly single-column PDF file with resource caps."""
    if job_id < 1:
        raise ValueError("job_id must be a positive integer.")

    raw_md = resume_md or ""
    if len(raw_md) > max_markdown_chars:
        raise ValueError(
            f"Resume Markdown length ({len(raw_md)} chars) exceeds maximum allowed "
            f"{max_markdown_chars} characters."
        )

    lines = raw_md.splitlines()
    if len(lines) > max_lines:
        raise ValueError(
            f"Resume Markdown line count ({len(lines)}) exceeds maximum allowed "
            f"{max_lines} lines."
        )

    target_dir = (
        exports_dir
        if exports_dir is not None
        else get_settings().resolved_application_exports_dir
    ).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    filename = f"job_{job_id}_resume.pdf"
    output_path = (target_dir / filename).resolve()
    if not output_path.is_relative_to(target_dir):
        raise ValueError("Resolved PDF output path escaped export directory.")

    pdf = _AtsResumePdf()
    content_width = pdf.epw

    if not any(line.strip() for line in lines):
        lines = [f"# Candidate Resume (Job #{job_id})"]

    for raw_line in lines:
        if pdf.page > max_pages:
            raise ValueError(
                f"Generated resume PDF exceeded maximum allowed {max_pages} pages."
            )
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

    if pdf.page > max_pages:
        raise ValueError(
            f"Generated resume PDF exceeded maximum allowed {max_pages} pages."
        )

    rendered_bytes = bytes(pdf.output())
    if len(rendered_bytes) > max_pdf_bytes:
        raise ValueError(
            f"Generated resume PDF ({len(rendered_bytes)} bytes) exceeds maximum allowed "
            f"{max_pdf_bytes} bytes."
        )

    output_path.write_bytes(rendered_bytes)
    return PdfExportResult(
        job_id=job_id,
        file_path=output_path,
        filename=filename,
        size_bytes=len(rendered_bytes),
        exported_at=utcnow(),
    )
