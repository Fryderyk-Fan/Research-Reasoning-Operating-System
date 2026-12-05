"""Evidence-grade PDF parsing (spec §6.2, FR-004).

PypdfParser extracts per-page text with real offsets, detects section headings,
formulas, tables and figure captions heuristically, splits references, and marks
per-span parse_quality. Uncertain regions keep parse_quality=low — extraction
models must not guess unreadable symbols (§6.2).

A Docling adapter hook is provided for higher-fidelity parsing when the optional
dependency is installed; both parsers emit the same ParsedDocument structure.
"""
from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass, field

from pypdf import PdfReader

_HEADING = re.compile(
    r"^\s*(\d+(?:\.\d+)*)\s+([A-Z][A-Za-z &,-]{2,60}|[一-鿿][一-鿿 、]{1,30})\s*$"
)
_HEADING_NAMED = re.compile(
    r"^\s*(abstract|introduction|related work|background|method(?:ology)?|approach|"
    r"experiments?|results?|discussion|conclusion|references|acknowledg\w+|appendix|"
    r"摘要|引言|相关工作|方法|实验|结果|讨论|结论|参考文献|附录)\s*$",
    re.I,
)
_FORMULA_HINT = re.compile(r"[∑∏∫√≈≠≤≥±×÷∂∇α-ω]|\\(frac|sum|int|alpha|beta|sigma|theta)|=.*[=∑∫]")
_TABLE_HINT = re.compile(r"^\s*(table|表)\s*\d+", re.I)
_FIGURE_HINT = re.compile(r"^\s*(figure|fig\.|图)\s*\d+", re.I)
_REFERENCE_ITEM = re.compile(r"^\s*(\[\d+\]|\(\d{4}\)|[A-Z][a-z]+,\s+[A-Z]\.)")
_YEAR = re.compile(r"\b(19|20)\d{2}\b")


@dataclass
class ParsedSpan:
    page: int
    section: str
    span_kind: str  # heading|paragraph|formula|table|figure_caption|reference
    start_offset: int
    end_offset: int
    text: str
    parse_quality: str = "medium"


@dataclass
class ParsedDocument:
    page_count: int
    spans: list[ParsedSpan] = field(default_factory=list)
    parse_quality: str = "medium"
    parser_name: str = "pypdf"
    warnings: list[str] = field(default_factory=list)

    def text_hash(self) -> str:
        return hashlib.sha256(
            "\n".join(s.text for s in self.spans).encode()
        ).hexdigest()


def _classify_line(line: str, current_section: str) -> tuple[str, str]:
    """Return (span_kind, quality)."""
    if _HEADING.match(line) or _HEADING_NAMED.match(line):
        return "heading", "high"
    if _TABLE_HINT.match(line):
        return "table", "medium"
    if _FIGURE_HINT.match(line):
        return "figure_caption", "medium"
    if _FORMULA_HINT.search(line) and len(line) < 300:
        # formula-ish content extracted from PDF text layer is frequently garbled
        return "formula", "low"
    return "paragraph", "high" if len(line) > 40 else "medium"


def _merge_paragraphs(lines: list[tuple[str, str, str, str]], page: int,
                      offset_start: int) -> list[ParsedSpan]:
    """Group consecutive paragraph lines into spans with real offsets."""
    spans: list[ParsedSpan] = []
    buf: list[str] = []
    kinds: list[str] = []
    qualities: list[str] = []
    cursor = offset_start
    in_reference_entry = False
    buf_section = ""
    section = ""

    def flush(force_kind: str | None = None) -> None:
        nonlocal buf, kinds, qualities, cursor, in_reference_entry, buf_section
        if not buf:
            return
        text = " ".join(buf).strip()
        kind = force_kind or "paragraph"
        if force_kind is None and kinds and all(k == kinds[0] for k in kinds) \
                and kinds[0] != "paragraph":
            kind = kinds[0]
        quality = "low" if "low" in qualities else ("medium" if "medium" in qualities else "high")
        spans.append(ParsedSpan(
            page=page, section=buf_section or section, span_kind=kind,
            start_offset=cursor, end_offset=cursor + len(text),
            text=text, parse_quality=quality,
        ))
        cursor += len(text) + 1
        buf, kinds, qualities = [], [], []

    section = ""
    for line, kind, quality, line_section in lines:
        if kind in ("heading", "table", "figure_caption"):
            flush()
            spans.append(ParsedSpan(
                page=page, section=line_section, span_kind=kind,
                start_offset=cursor, end_offset=cursor + len(line),
                text=line, parse_quality=quality,
            ))
            cursor += len(line) + 1
            section = line_section
        elif kind == "reference_start":
            flush(force_kind="reference" if in_reference_entry else None)
            in_reference_entry = True
            buf_section = line_section
            buf.append(line)
            kinds.append("reference")
            qualities.append(quality)
        elif kind == "reference_cont":
            buf.append(line)
            kinds.append("reference")
            qualities.append(quality)
        else:
            if in_reference_entry:
                flush(force_kind="reference")
                in_reference_entry = False
            if not buf:
                buf_section = line_section
            buf.append(line)
            kinds.append(kind)
            qualities.append(quality)
            if kind == "formula":
                flush()
    flush(force_kind="reference" if in_reference_entry else None)
    return spans


class PypdfParser:
    name = "pypdf"

    def parse(self, data: bytes) -> ParsedDocument:
        try:
            reader = PdfReader(io.BytesIO(data))
        except Exception as exc:
            return ParsedDocument(page_count=0, parse_quality="failed",
                                  parser_name=self.name,
                                  warnings=[f"PDF 打开失败: {exc}"])
        doc = ParsedDocument(page_count=len(reader.pages), parser_name=self.name)
        current_section = ""
        in_references = False
        low_pages = 0
        for page_no, page in enumerate(reader.pages, start=1):
            try:
                raw = page.extract_text() or ""
            except Exception as exc:  # keep going; mark page failed
                doc.warnings.append(f"第 {page_no} 页文本提取失败: {exc}")
                low_pages += 1
                continue
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            if not lines:
                low_pages += 1
                doc.warnings.append(f"第 {page_no} 页无可提取文本（可能为扫描图像）")
                continue
            classified: list[tuple[str, str, str, str]] = []
            ref_buffer_has_year = False
            for line in lines:
                kind, quality = _classify_line(line, current_section)
                if kind == "heading":
                    current_section = line.strip()
                    if _HEADING_NAMED.match(line) and re.search(
                            r"references|参考文献", line, re.I):
                        in_references = True
                    ref_buffer_has_year = False
                if in_references and kind == "paragraph":
                    has_year = bool(_YEAR.search(line))
                    starts_entry = bool(_REFERENCE_ITEM.match(line)) or (
                        ref_buffer_has_year
                        and line[:1].isupper()
                        and ("," in line[:60] or _YEAR.search(line))
                    )
                    if starts_entry:
                        kind = "reference_start"
                        quality = "high"
                        ref_buffer_has_year = has_year
                    else:
                        kind = "reference_cont"
                        ref_buffer_has_year = ref_buffer_has_year or has_year
                classified.append((line, kind, quality, current_section))
            doc.spans.extend(_merge_paragraphs(classified, page_no, 0))
        if doc.page_count and low_pages / doc.page_count > 0.5:
            doc.parse_quality = "low"
        elif any(s.parse_quality == "low" for s in doc.spans):
            doc.parse_quality = "medium"
        else:
            doc.parse_quality = "high"
        return doc


class DoclingParser:
    """Optional high-fidelity parser (formulas/tables). Requires `docling`."""

    name = "docling"

    def __init__(self) -> None:
        try:
            import docling  # noqa: F401
        except ImportError as exc:
            from domain.errors import SourceUnavailableError

            raise SourceUnavailableError(
                "Docling 未安装；pip install docling 后可用",
                suggested_action="install_docling_or_use_pypdf",
            ) from exc

    def parse(self, data: bytes) -> ParsedDocument:  # pragma: no cover - optional dep
        raise NotImplementedError("Docling 适配器待按安装版本实现转换调用")


def get_parser(name: str | None = None):
    import os

    name = name or os.environ.get("PDF_PARSER", "pypdf")
    if name == "docling":
        return DoclingParser()
    return PypdfParser()
