"""Deterministic document, presentation, note, and image helpers for Wind."""

from __future__ import annotations

from html import escape
import json
from pathlib import Path
import urllib.parse
import urllib.request
import zipfile


def download_url_to_file(query_or_url: str, dest: Path, timeout: float = 15.0) -> Path:
    """Download an image URL (or fetch the first Wikimedia Commons match for a query) to dest."""
    raw = query_or_url.strip()
    if raw.lower().startswith(("http://", "https://")):
        url = raw
    else:
        api = (
            "https://commons.wikimedia.org/w/api.php?action=query&generator=search"
            f"&gsrnamespace=6&gsrsearch={urllib.parse.quote(raw)}&gsrlimit=3"
            "&prop=imageinfo&iiprop=url|mime&format=json"
        )
        req = urllib.request.Request(api, headers={"User-Agent": "windows-wind/0.1"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        pages = list((data.get("query") or {}).get("pages", {}).values())
        url = ""
        for page in pages:
            info = (page.get("imageinfo") or [{}])[0]
            mime = str(info.get("mime", ""))
            cand = str(info.get("url", ""))
            if cand and mime in {"image/jpeg", "image/png", "image/webp"}:
                url = cand
                break
        if not url:
            raise ValueError(f"no suitable image found for query {raw!r}")

    req = urllib.request.Request(url, headers={"User-Agent": "windows-wind/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        blob = resp.read()
    if not blob:
        raise ValueError("downloaded empty image")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(blob)
    return dest


def build_docx(
    dest: Path,
    content: str = "",
    title: str = "",
    sections: list[dict] | None = None,
) -> Path:
    """Create a .docx document (uses python-docx if installed, else zero-dep OOXML zip)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    clean_title = str(title or "").strip()
    clean_content = str(content or "")
    clean_sections = [s for s in (sections or []) if isinstance(s, dict)]

    try:
        from docx import Document  # type: ignore[import-not-found]

        doc = Document()
        if clean_title:
            doc.add_heading(clean_title, level=0)
        if clean_content:
            for line in clean_content.replace("\r\n", "\n").split("\n"):
                doc.add_paragraph(line)
        for sec in clean_sections:
            heading = str(sec.get("heading", "")).strip()
            body = str(sec.get("body", ""))
            if heading:
                doc.add_heading(heading, level=1)
            if body:
                for line in body.replace("\r\n", "\n").split("\n"):
                    doc.add_paragraph(line)
        doc.save(str(dest))
        return dest
    except ImportError:
        pass

    paragraphs: list[str] = []
    if clean_title:
        paragraphs.append(
            f'<w:p><w:r><w:rPr><w:b/><w:sz w:val="36"/></w:rPr>'
            f'<w:t xml:space="preserve">{escape(clean_title)}</w:t></w:r></w:p>'
        )
    if clean_content or not clean_sections:
        for line in clean_content.replace("\r\n", "\n").split("\n"):
            paragraphs.append(
                f'<w:p><w:r><w:t xml:space="preserve">{escape(line)}</w:t></w:r></w:p>'
            )
    for sec in clean_sections:
        heading = str(sec.get("heading", "")).strip()
        body = str(sec.get("body", ""))
        if heading:
            paragraphs.append(
                f'<w:p><w:r><w:rPr><w:b/><w:sz w:val="28"/></w:rPr>'
                f'<w:t xml:space="preserve">{escape(heading)}</w:t></w:r></w:p>'
            )
        if body:
            for line in body.replace("\r\n", "\n").split("\n"):
                paragraphs.append(
                    f'<w:p><w:r><w:t xml:space="preserve">{escape(line)}</w:t></w:r></w:p>'
                )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{"".join(paragraphs)}<w:sectPr/></w:body></w:document>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    )
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", doc_xml)
    return dest


def _resolve_slide_image(slide_data: dict, idx: int) -> Path | None:
    """Return a local image file path for a slide, downloading if given a URL or query."""
    spec = str(slide_data.get("image_path") or slide_data.get("image_query_or_path") or "").strip()
    if not spec:
        return None
    cand = Path(spec).expanduser()
    if cand.is_file():
        return cand
    cache_dir = Path.home() / ".windows_wind_cache"
    cache_dest = cache_dir / f"slide_{idx}_{abs(hash(spec)) % 1000000}.jpg"
    try:
        return download_url_to_file(spec, cache_dest)
    except Exception:
        return None


def build_pptx(dest: Path, slides: list[dict]) -> Path:
    """Create a .pptx deck (uses python-pptx if installed, else zero-dep OOXML zip)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not slides:
        slides = [{"title": "Presentation", "bullets": []}]
    try:
        from pptx import Presentation  # type: ignore[import-not-found]
        from pptx.util import Inches  # type: ignore[import-not-found]

        prs = Presentation()
        for idx, slide_data in enumerate(slides):
            title = str(slide_data.get("title", "")).strip()
            bullets = [str(b).strip() for b in (slide_data.get("bullets") or []) if str(b).strip()]
            layout = prs.slide_layouts[0 if idx == 0 and not bullets else 1]
            slide = prs.slides.add_slide(layout)
            if slide.shapes.title:
                slide.shapes.title.text = title
            if bullets and len(slide.placeholders) > 1:
                tf = slide.placeholders[1].text_frame
                tf.text = bullets[0]
                for b in bullets[1:]:
                    tf.add_paragraph().text = b
            img_file = _resolve_slide_image(slide_data, idx)
            if img_file is not None and img_file.is_file():
                try:
                    slide.shapes.add_picture(str(img_file), Inches(5.5), Inches(2.0), width=Inches(3.8))
                except Exception:
                    pass
        prs.save(str(dest))
        return dest
    except ImportError:
        pass

    slide_xmls: list[tuple[str, str]] = []
    for i, s in enumerate(slides, start=1):
        title = escape(str(s.get("title", "")).strip())
        bullets = [escape(str(b).strip()) for b in (s.get("bullets") or []) if str(b).strip()]
        body_paras = "".join(
            f'<a:p><a:r><a:rPr lang="en-US" sz="2000"/><a:t>• {b}</a:t></a:r></a:p>'
            for b in bullets
        ) or '<a:p><a:r><a:t></a:t></a:r></a:p>'
        sxml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            '<p:cSld><p:spTree>'
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
            '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            '<p:spPr><a:xfrm><a:off x="609600" y="457200"/><a:ext cx="7924800" cy="914400"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
            f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="en-US" sz="3600" b="1"/>'
            f'<a:t>{title}</a:t></a:r></a:p></p:txBody></p:sp>'
            '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Content"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            '<p:spPr><a:xfrm><a:off x="609600" y="1600200"/><a:ext cx="7924800" cy="4572000"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
            f'<p:txBody><a:bodyPr/><a:lstStyle/>{body_paras}</p:txBody></p:sp>'
            '</p:spTree></p:cSld></p:sld>'
        )
        slide_xmls.append((f"ppt/slides/slide{i}.xml", sxml))

    overrides = "".join(
        f'<Override PartName="/{name}" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        for name, _ in slide_xmls
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/ppt/presentation.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        f'{overrides}</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="ppt/presentation.xml"/></Relationships>'
    )
    pres_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="rId{i}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
            f'Target="slides/slide{i}.xml"/>'
            for i in range(1, len(slide_xmls) + 1)
        )
        + '</Relationships>'
    )
    sld_ids = "".join(
        f'<p:sldId id="{255 + i}" r:id="rId{i}"/>'
        for i in range(1, len(slide_xmls) + 1)
    )
    presentation_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        f'<p:sldIdLst>{sld_ids}</p:sldIdLst>'
        '<p:sldSz cx="9144000" cy="6858000" type="screen4x3"/>'
        '<p:notesSz cx="6858000" cy="9144000"/>'
        '</p:presentation>'
    )
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("ppt/presentation.xml", presentation_xml)
        zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels)
        for name, xml in slide_xmls:
            zf.writestr(name, xml)
    return dest
