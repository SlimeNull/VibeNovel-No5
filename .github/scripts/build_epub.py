#!/usr/bin/env python3
"""Build EPUB 3.0 ebooks from Markdown chapters under 输出文件夹/<书名>/."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import re
import uuid
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape
import zipfile


CHAPTER_FILE_RE = re.compile(r"^第0*(\d+)章(?:\s+(.+))?\.md$")
HEADING_RE = re.compile(r"^#\s+(.+?)\s*$")
HR_RE = re.compile(r"^(?:---+|\*\*\*+|___+)\s*$")
INLINE_TOKEN_RE = re.compile(r"(\*\*(.+?)\*\*|\*(.+?)\*|`([^`]+)`)")
HANZI_RE = re.compile(r"[\u4e00-\u9fff]")

STYLE_CSS = """\
@charset "UTF-8";

body {
  margin: 0;
  padding: 0 4%;
  line-height: 1.8;
  font-family: "Songti SC", "STSong", "Noto Serif CJK SC", "Source Han Serif SC", serif;
}

p {
  text-indent: 2em;
  margin: 0.5em 0;
  text-align: justify;
  word-break: break-word;
}

h1.chapter-title {
  font-size: 1.35em;
  font-weight: bold;
  line-height: 1.4;
  margin: 1.6em 0 1.2em;
  text-indent: 0;
}

hr.scene-break {
  width: 28%;
  margin: 1.6em auto;
  border: 0;
  border-top: 1px solid currentColor;
  opacity: 0.35;
}

blockquote.log {
  margin: 1.2em 0.6em;
  padding: 0.55em 0.95em;
  border-left: 3px solid currentColor;
  opacity: 0.92;
}

blockquote.log p {
  text-indent: 0;
  margin: 0.25em 0;
  font-size: 0.95em;
}

div.title-page {
  margin-top: 18%;
  text-align: center;
}

div.title-page h1 {
  font-size: 1.8em;
  margin-bottom: 0.6em;
  text-indent: 0;
}

div.title-page p {
  text-indent: 0;
  margin: 0.4em 0;
  opacity: 0.82;
  font-size: 0.95em;
}

div.cover-page {
  margin: 0;
  padding: 0;
  text-align: center;
}

img.cover-img {
  max-width: 100%;
  max-height: 95vh;
  width: auto;
  height: auto;
}

nav#toc ol {
  padding-left: 1.4em;
  line-height: 1.75;
}

nav#toc li {
  margin: 0.25em 0;
}
"""


def format_inline(text: str) -> str:
    """Escape XML entities and render basic inline Markdown (**bold**, *em*, `code`)."""
    parts: list[str] = []
    last = 0
    for m in INLINE_TOKEN_RE.finditer(text):
        if m.start() > last:
            parts.append(escape(text[last : m.start()]))
        if m.group(2) is not None:
            parts.append(f"<strong>{escape(m.group(2))}</strong>")
        elif m.group(3) is not None:
            parts.append(f"<em>{escape(m.group(3))}</em>")
        elif m.group(4) is not None:
            parts.append(f"<code>{escape(m.group(4))}</code>")
        last = m.end()
    if last < len(text):
        parts.append(escape(text[last:]))
    return "".join(parts)


def parse_chapter(md_path: Path, fallback_num: int) -> dict:
    """Parse one chapter Markdown file into title, XHTML body, and Hanzi count."""
    raw = md_path.read_text(encoding="utf-8")
    lines = raw.splitlines()

    title = md_path.stem
    body_start = 0
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        m_head = HEADING_RE.match(stripped)
        if m_head:
            title = m_head.group(1).strip()
            body_start = idx + 1
        break

    body_lines = lines[body_start:]
    hanzi_count = len(HANZI_RE.findall("\n".join(body_lines)))

    html_blocks: list[str] = [f'<h1 class="chapter-title">{escape(title)}</h1>']
    quote_buf: list[str] = []
    para_buf: list[str] = []

    def flush_para() -> None:
        if para_buf:
            joined = "".join(para_buf).strip()
            if joined:
                html_blocks.append(f"<p>{format_inline(joined)}</p>")
            para_buf.clear()

    def flush_quote() -> None:
        if quote_buf:
            inner = "\n".join(f"  <p>{format_inline(q)}</p>" for q in quote_buf)
            html_blocks.append(f'<blockquote class="log">\n{inner}\n</blockquote>')
            quote_buf.clear()

    for line in body_lines:
        stripped = line.strip()
        if not stripped:
            flush_para()
            flush_quote()
            continue

        if stripped.startswith(">"):
            flush_para()
            q_text = stripped.lstrip(">").strip()
            if q_text:
                quote_buf.append(q_text)
            continue

        flush_quote()

        if HR_RE.match(stripped):
            flush_para()
            html_blocks.append('<hr class="scene-break" />')
            continue

        m_sub = re.match(r"^(#{2,6})\s+(.+?)\s*$", stripped)
        if m_sub:
            flush_para()
            level = min(len(m_sub.group(1)), 4)
            html_blocks.append(f"<h{level}>{format_inline(m_sub.group(2))}</h{level}>")
            continue

        para_buf.append(stripped)

    flush_para()
    flush_quote()

    m_file = CHAPTER_FILE_RE.match(md_path.name)
    chap_num = int(m_file.group(1)) if m_file else fallback_num

    return {
        "num": chap_num,
        "title": title,
        "body_html": "\n".join(html_blocks),
        "hanzi": hanzi_count,
        "source_name": md_path.name,
    }


def xhtml_doc(title: str, body_inner: str, extra_ns: str = "") -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<!DOCTYPE html>\n"
        f'<html xmlns="http://www.w3.org/1999/xhtml"{extra_ns} xml:lang="zh-CN" lang="zh-CN">\n'
        "<head>\n"
        '  <meta charset="UTF-8" />\n'
        f"  <title>{escape(title)}</title>\n"
        '  <link rel="stylesheet" type="text/css" href="style.css" />\n'
        "</head>\n"
        "<body>\n"
        f"{body_inner}\n"
        "</body>\n"
        "</html>\n"
    )


def verify_epub(epub_path: Path) -> None:
    """Self-check OCF container order and XML well-formedness for every XML/XHTML entry."""
    with zipfile.ZipFile(epub_path, "r") as zf:
        names = zf.namelist()
        if not names or names[0] != "mimetype":
            raise RuntimeError(f"{epub_path}: first ZIP entry must be 'mimetype'")
        info = zf.getinfo("mimetype")
        if info.compress_type != zipfile.ZIP_STORED:
            raise RuntimeError(f"{epub_path}: 'mimetype' must be stored uncompressed")
        for name in names:
            if name.endswith((".xml", ".opf", ".ncx", ".xhtml")):
                data = zf.read(name)
                try:
                    ET.fromstring(data)
                except ET.ParseError as exc:
                    raise RuntimeError(f"{epub_path}: invalid XML in {name}: {exc}") from exc


COVER_CANDIDATES = [
    ("cover.png", "image/png"),
    ("cover.jpg", "image/jpeg"),
    ("cover.jpeg", "image/jpeg"),
    ("cover.webp", "image/webp"),
]


def find_cover_image(book_dir: Path) -> tuple[Path, str] | None:
    for filename, mime in COVER_CANDIDATES:
        candidate = book_dir / filename
        if candidate.is_file():
            return candidate, mime
    return None


def build_book_epub(book_dir: Path, output_dir: Path, author: str) -> dict | None:
    md_files = [p for p in book_dir.glob("*.md") if p.is_file()]
    if not md_files:
        return None

    def sort_key(p: Path) -> tuple[int, int, str]:
        m = CHAPTER_FILE_RE.match(p.name)
        if m:
            return (0, int(m.group(1)), p.name)
        return (1, 0, p.name)

    md_files.sort(key=sort_key)
    chapters = [parse_chapter(p, idx) for idx, p in enumerate(md_files, 1)]
    cover_found = find_cover_image(book_dir)

    book_name = book_dir.name
    first_num = chapters[0]["num"]
    last_num = chapters[-1]["num"]
    total_hanzi = sum(c["hanzi"] for c in chapters)

    tz_cn = timezone(timedelta(hours=8))
    now_utc = datetime.now(timezone.utc)
    now_cn = now_utc.astimezone(tz_cn)
    modified_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    date_cn = now_cn.strftime("%Y-%m-%d")

    book_uuid = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"vibenovel.epub.{book_name}"))
    safe_book_name = re.sub(r'[\\/:*?"<>|\s]+', "_", book_name)
    epub_filename = f"{safe_book_name}_第{first_num:03d}-{last_num:03d}章.epub"
    epub_path = output_dir / epub_filename

    title_body = (
        '<div class="title-page">\n'
        f"  <h1>{escape(book_name)}</h1>\n"
        f"  <p>第 {first_num} 章 ～ 第 {last_num} 章（共 {len(chapters)} 章）</p>\n"
        f"  <p>正文汉字：{total_hanzi:,} 字</p>\n"
        f"  <p>构建日期：{date_cn}</p>\n"
        "</div>"
    )
    title_xhtml = xhtml_doc(book_name, title_body)

    nav_items: list[str] = []
    ncx_points: list[str] = []
    manifest_items = [
        '    <item id="style" href="style.css" media-type="text/css" />',
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav" />',
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml" />',
    ]
    spine_items: list[str] = []
    extra_meta = ""
    cover_xhtml = ""
    cover_href = ""

    play_order = 1
    if cover_found is not None:
        cover_path, cover_mime = cover_found
        cover_href = f"images/{cover_path.name}"
        extra_meta = '    <meta name="cover" content="cover-img" />\n'
        manifest_items.append(
            f'    <item id="cover-img" href="{cover_href}" media-type="{cover_mime}" properties="cover-image" />'
        )
        manifest_items.append(
            '    <item id="coverpage" href="cover.xhtml" media-type="application/xhtml+xml" />'
        )
        spine_items.append('    <itemref idref="coverpage" />')
        nav_items.append('      <li><a href="cover.xhtml">封面</a></li>')
        ncx_points.append(
            f'    <navPoint id="navPoint-cover" playOrder="{play_order}">\n'
            "      <navLabel><text>封面</text></navLabel>\n"
            '      <content src="cover.xhtml" />\n'
            "    </navPoint>"
        )
        play_order += 1
        cover_body = (
            '<div class="cover-page">\n'
            f'  <img class="cover-img" src="{escape(cover_href)}" alt="{escape(book_name)}" />\n'
            "</div>"
        )
        cover_xhtml = xhtml_doc("封面", cover_body)

    manifest_items.append(
        '    <item id="titlepage" href="title.xhtml" media-type="application/xhtml+xml" />'
    )
    spine_items.append('    <itemref idref="titlepage" />')
    nav_items.append('      <li><a href="title.xhtml">书名页</a></li>')
    ncx_points.append(
        f'    <navPoint id="navPoint-0" playOrder="{play_order}">\n'
        "      <navLabel><text>书名页</text></navLabel>\n"
        '      <content src="title.xhtml" />\n'
        "    </navPoint>"
    )
    play_order += 1

    chapter_files: list[tuple[str, str]] = []
    for idx, chap in enumerate(chapters, 1):
        fname = f"chap_{idx:04d}.xhtml"
        cid = f"chap_{idx:04d}"
        chapter_files.append((fname, xhtml_doc(chap["title"], chap["body_html"])))
        nav_items.append(f'      <li><a href="{fname}">{escape(chap["title"])}</a></li>')
        ncx_points.append(
            f'    <navPoint id="navPoint-{idx}" playOrder="{play_order}">\n'
            f'      <navLabel><text>{escape(chap["title"])}</text></navLabel>\n'
            f'      <content src="{fname}" />\n'
            "    </navPoint>"
        )
        play_order += 1
        manifest_items.append(
            f'    <item id="{cid}" href="{fname}" media-type="application/xhtml+xml" />'
        )
        spine_items.append(f'    <itemref idref="{cid}" />')

    nav_body = (
        '<nav epub:type="toc" id="toc">\n'
        "  <h1>目录</h1>\n"
        "  <ol>\n"
        + "\n".join(nav_items)
        + "\n  </ol>\n"
        "</nav>"
    )
    nav_xhtml = xhtml_doc("目录", nav_body, extra_ns=' xmlns:epub="http://www.idpf.org/2007/ops"')

    toc_ncx = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        "  <head>\n"
        f'    <meta name="dtb:uid" content="urn:uuid:{book_uuid}" />\n'
        '    <meta name="dtb:depth" content="1" />\n'
        '    <meta name="dtb:totalPageCount" content="0" />\n'
        '    <meta name="dtb:maxPageNumber" content="0" />\n'
        "  </head>\n"
        f"  <docTitle><text>{escape(book_name)}</text></docTitle>\n"
        "  <navMap>\n"
        + "\n".join(ncx_points)
        + "\n  </navMap>\n"
        "</ncx>\n"
    )

    content_opf = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="zh-CN">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'    <dc:identifier id="bookid">urn:uuid:{book_uuid}</dc:identifier>\n'
        f"    <dc:title>{escape(book_name)}</dc:title>\n"
        "    <dc:language>zh-CN</dc:language>\n"
        f"    <dc:creator>{escape(author)}</dc:creator>\n"
        f'    <meta property="dcterms:modified">{modified_iso}</meta>\n'
        f"{extra_meta}"
        "  </metadata>\n"
        "  <manifest>\n"
        + "\n".join(manifest_items)
        + "\n  </manifest>\n"
        '  <spine toc="ncx">\n'
        + "\n".join(spine_items)
        + "\n  </spine>\n"
        "</package>\n"
    )

    container_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/epub+xml" />\n'
        "  </rootfiles>\n"
        "</container>\n"
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(epub_path, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/style.css", STYLE_CSS.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", content_opf.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/toc.ncx", toc_ncx.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        if cover_found is not None:
            zf.writestr(f"OEBPS/{cover_href}", cover_found[0].read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
            zf.writestr("OEBPS/cover.xhtml", cover_xhtml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/title.xhtml", title_xhtml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        for fname, content in chapter_files:
            zf.writestr(f"OEBPS/{fname}", content.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)

    verify_epub(epub_path)

    return {
        "book_name": book_name,
        "epub_file": epub_filename,
        "epub_path": str(epub_path),
        "chapter_count": len(chapters),
        "first_chapter_num": first_num,
        "last_chapter_num": last_num,
        "latest_chapter_title": chapters[-1]["title"],
        "total_hanzi": total_hanzi,
        "date_cn": date_cn,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build EPUB 3.0 from 输出文件夹.")
    parser.add_argument("--source-root", default="输出文件夹", help="Root folder containing book directories.")
    parser.add_argument("--book", default="", help="Optional specific book folder name.")
    parser.add_argument("--output-dir", default="dist", help="Directory for generated EPUB and metadata.")
    parser.add_argument("--author", default="VibeNovel", help="Creator metadata for EPUB.")
    args = parser.parse_args()

    source_root = Path(args.source_root)
    if not source_root.is_dir():
        raise SystemExit(f"Source directory not found: {source_root}")

    if args.book.strip():
        target_dir = source_root / args.book.strip()
        if not target_dir.is_dir():
            raise SystemExit(f"Specified book folder not found: {target_dir}")
        book_dirs = [target_dir]
    else:
        book_dirs = sorted(p for p in source_root.iterdir() if p.is_dir() and not p.name.startswith("."))

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    results = []
    for bdir in book_dirs:
        info = build_book_epub(bdir, output_dir, args.author)
        if info is not None:
            results.append(info)
            print(
                f"Built: {info['epub_path']} "
                f"({info['chapter_count']} chapters, {info['total_hanzi']:,} Hanzi)"
            )

    if not results:
        raise SystemExit("No chapters (*.md) found under 输出文件夹.")

    primary = results[0]
    date_compact = primary["date_cn"].replace("-", "")
    if len(results) == 1:
        wan = primary["total_hanzi"] / 10000
        default_tag = f"ch{primary['last_chapter_num']:03d}-{date_compact}"
        default_title = (
            f"《{primary['book_name']}》"
            f"第 {primary['first_chapter_num']}～{primary['last_chapter_num']} 章（{wan:.1f} 万字）"
        )
    else:
        total_all = sum(r["total_hanzi"] for r in results)
        wan = total_all / 10000
        default_tag = f"epub-{date_compact}"
        default_title = f"小说合集 EPUB（共 {len(results)} 本，{wan:.1f} 万字）"

    notes_lines = ["## EPUB 构建信息", ""]
    for r in results:
        notes_lines.extend(
            [
                f"### 《{r['book_name']}》",
                f"- **收录范围**：第 {r['first_chapter_num']} 章 ～ 第 {r['last_chapter_num']} 章（共 {r['chapter_count']} 章）",
                f"- **最新章节**：{r['latest_chapter_title']}",
                f"- **正文汉字**：{r['total_hanzi']:,} 字",
                f"- **文件名称**：`{r['epub_file']}`",
                "",
            ]
        )

    meta = {
        "default_tag": default_tag,
        "default_title": default_title,
        "books": results,
    }
    (output_dir / "release-meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "release-notes.md").write_text("\n".join(notes_lines), encoding="utf-8")


if __name__ == "__main__":
    main()
