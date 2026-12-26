"""
MicaCV | Step 6：最终确认版 Markdown -> 1 页纸 ATS 友好 PDF 导出引擎
产品设计意图：
1. Markdown-First：只对用户最终确认无误的 Markdown 简历执行渲染；
2. 自动清洗内部标记：导出前自动剥离 `## 🧭 MicaCV 顾问批注区` 与 `[溯源: exp_xx]` 指针；
3. ATS 友好单栏排版：纯矢量可选文字（非图片），干净单栏 + 清晰层级 + 原生中英文字体；
4. 自动页数巡检：导出后用 pypdf 校验页数，超过 1 页立即温和提示用户精简。
"""

import base64
import html as html_lib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
import markdown as md_lib
from pypdf import PdfReader

BROWSER_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def _find_headless_browser() -> str:
    for path in BROWSER_CANDIDATES:
        if Path(path).exists():
            return path
    for cmd in ("msedge", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(cmd)
        if found:
            return found
    raise RuntimeError("未检测到本机 Edge 或 Chrome 浏览器，无法执行无头 PDF 渲染。")


def clean_resume_md_for_export(full_md: str) -> str:
    """剥离文末顾问批注区、内部标题与 [溯源: ...] 标记，得到纯净可投递正文。"""
    text = full_md
    for marker in ("## 🧭 MicaCV 顾问批注区", "## 🧭 MicaCV Advisor Notes"):
        if marker in text:
            text = text[: text.index(marker)]

    # 移除溯源标签（含反引号包裹形式）
    text = re.sub(r"\s*`?\[溯源:[^\]]+\]`?", "", text)
    # 移除顶部“# 定制简历正文”占位大标题（姓名栏由顶部专用 Header 渲染）
    text = re.sub(r"^\s*#\s*(?:定制简历正文|Tailored Resume)\s*\n+", "", text, flags=re.IGNORECASE)
    # 移除末尾多余分割线
    text = re.sub(r"\n+---\s*$", "", text.strip())
    # 1) 清除行尾孤立竖线 `|` / `｜`（如无起止日期时模型多打的末尾竖线）
    # 2) 若标题行（含 `**...**` 和日期）紧跟 `主修方向` / `相关课程` 等说明行且缺空行，自动拆成独立段落以保证日期右对齐
    # 3) 确保非列表行紧跟 `- ` / `* ` 列表项时自动补一个空行，防止 Python-Markdown 把项目符号压扁成一段文字
    fixed_lines = []
    for raw_ln in text.splitlines():
        ln = re.sub(r"\s*[|｜]\s*$", "", raw_ln)
        is_bullet = bool(re.match(r"^\s*[-*+]\s+", ln))
        if fixed_lines:
            prev = fixed_lines[-1]
            prev_is_bullet = bool(re.match(r"^\s*[-*+]\s+", prev))
            prev_is_title = prev.lstrip().startswith("**") and bool(re.search(r"(?:20\d{2}|至今|Present)", prev))
            if is_bullet and prev.strip() and not prev_is_bullet and not prev.lstrip().startswith("#"):
                fixed_lines.append("")
            elif prev_is_title and ln.strip() and not ln.lstrip().startswith("#") and not is_bullet:
                fixed_lines.append("")
        fixed_lines.append(ln)
    return "\n".join(fixed_lines).strip()


_ENTRY_DATE_RE = re.compile(
    r"<(p|h3)>(<strong>(?:(?!</\1>|<p\b|<h[1-6]\b|<ul\b).)+?)(?:\s*[|｜]\s*|\s+)(?=(?:20\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+20\d{2}))([^<]+?)</\1>",
    re.S,
)


def _align_entry_dates_html(body_html: str) -> str:
    """将 `**标题** | 2026.09–至今` 自动排版为左标题、右对齐日期的专业简历标题行。"""
    def _repl(m):
        left = m.group(2).strip()
        right = m.group(3).strip()
        # 避免把含多句正文的长段落误当成标题行
        if len(re.sub(r"<[^>]+>", "", right)) > 36 or "。" in right:
            return m.group(0)
        return (
            f'<div class="entry-head">'
            f'<span class="entry-title">{left}</span>'
            f'<span class="entry-date">{right}</span>'
            f'</div>'
        )
    return _ENTRY_DATE_RE.sub(_repl, body_html)


def render_resume_html(
    clean_md: str,
    candidate_name: str = "",
    contact_line: str = "",
    subtitle_line: str = "",
    lang: str = "ZH",
    photo_bytes: bytes | None = None,
    photo_mime: str = "image/jpeg",
    compact: bool = False,
) -> str:
    """
    将纯净简历 Markdown 渲染为单栏、A4 一页纸优化、ATS 友好的专业排版 HTML。
    跨境规范：
      - 中文版（ZH）：支持右上角证件照（不额外占用垂直高度）；
      - 英文版（EN）：强制隐藏照片，遵循海外/外企反歧视与 ATS 规范。
    """
    body_html = _align_entry_dates_html(md_lib.markdown(clean_md, extensions=["extra", "sane_lists"]))
    is_zh = lang.upper() == "ZH"
    font_family = (
        "'Microsoft YaHei', 'PingFang SC', 'Noto Sans CJK SC', 'Segoe UI', sans-serif"
        if is_zh
        else "'Segoe UI', 'Inter', 'Helvetica Neue', Arial, sans-serif"
    )
    use_photo = is_zh and bool(photo_bytes)

    header_html = ""
    safe_name = html_lib.escape(candidate_name.strip())
    safe_contact = html_lib.escape(contact_line.strip())
    safe_sub = html_lib.escape(subtitle_line.strip())
    sub_html = f'<p class="sub-meta">{safe_sub}</p>' if safe_sub else ""
    if safe_name or safe_contact or safe_sub or use_photo:
        if use_photo:
            b64 = base64.b64encode(photo_bytes).decode("ascii")
            header_html = f"""
            <header class="resume-header with-photo">
                <div class="header-text">
                    <h1>{safe_name}</h1>
                    <p class="contact">{safe_contact}</p>
                    {sub_html}
                </div>
                <img class="id-photo" src="data:{photo_mime};base64,{b64}" alt="ID Photo" />
            </header>
            """
        else:
            header_html = f"""
            <header class="resume-header">
                <h1>{safe_name}</h1>
                <p class="contact">{safe_contact}</p>
                {sub_html}
            </header>
            """

    page_margin = "7mm 11.5mm" if compact else "8.5mm 12.5mm"
    base_fs = "8.05pt" if compact else "8.65pt"
    base_lh = "1.31" if compact else "1.39"
    h2_margin = "5pt 0 2.5pt 0" if compact else "6.2pt 0 3.2pt 0"
    entry_margin = "3.5pt 0 1.2pt 0" if compact else "4.5pt 0 1.5pt 0"
    li_mb = "1.2pt" if compact else "1.8pt"

    return f"""<!DOCTYPE html>
<html lang="{ 'zh-CN' if is_zh else 'en' }">
<head>
<meta charset="utf-8">
<style>
  @page {{
    size: A4;
    margin: {page_margin};
  }}
  * {{
    box-sizing: border-box;
  }}
  body {{
    font-family: {font_family};
    font-size: {base_fs};
    line-height: {base_lh};
    color: #1a1d21;
    margin: 0;
    padding: 0;
  }}
  .resume-header {{
    text-align: left;
    padding-bottom: 0;
    margin-bottom: 2pt;
  }}
  .resume-header.with-photo {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    text-align: left;
  }}
  .resume-header .header-text {{
    flex: 1;
    padding-right: 12pt;
  }}
  .resume-header .id-photo {{
    width: 17.5mm;
    height: 22.5mm;
    object-fit: cover;
    object-position: center top;
    border-radius: 2pt;
    flex-shrink: 0;
  }}
  .resume-header h1 {{
    font-size: 19pt;
    font-weight: 700;
    margin: 0 0 3.5pt 0;
    letter-spacing: 0.4pt;
    color: #111418;
  }}
  .resume-header .contact {{
    font-size: 8.7pt;
    color: #374151;
    margin: 0;
    line-height: 1.48;
    word-break: break-word;
  }}
  .resume-header .sub-meta {{
    font-size: 8.6pt;
    color: #4b5563;
    margin: 1.5pt 0 0 0;
    line-height: 1.45;
  }}
  .entry-head {{
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 10pt;
    margin: {entry_margin};
    page-break-after: avoid;
  }}
  .entry-title {{
    color: #111418;
  }}
  .entry-date {{
    font-size: 8.3pt;
    color: #4b5563;
    white-space: nowrap;
    flex-shrink: 0;
  }}
  a {{
    color: #2563eb;
    text-decoration: underline;
  }}
  h2 {{
    font-size: 10pt;
    font-weight: 700;
    color: #0f172a;
    border-bottom: 0.9pt solid #cbd5e1;
    padding-bottom: 1.5pt;
    margin: {h2_margin};
    page-break-after: avoid;
  }}
  .resume-header + h2 {{
    margin-top: 3pt;
  }}
  h3 {{
    font-size: 9.6pt;
    font-weight: 700;
    color: #111827;
    margin: 5pt 0 2pt 0;
    page-break-after: avoid;
  }}
  p {{
    margin: 1.5pt 0 2.8pt 0;
    text-wrap: pretty;
    line-break: strict;
  }}
  ul {{
    margin: 1.5pt 0 3.5pt 0;
    padding-left: 14pt;
  }}
  li {{
    margin-bottom: {li_mb};
    text-align: justify;
    text-wrap: pretty;
    line-break: strict;
  }}
  hr {{
    display: none;
  }}
  strong {{
    color: #0f172a;
  }}
</style>
</head>
<body>
{header_html}
<main>
{body_html}
</main>
</body>
</html>
"""


def export_resume_pdf(
    full_md: str,
    output_pdf_path: Path,
    candidate_name: str = "",
    contact_line: str = "",
    subtitle_line: str = "",
    lang: str = "ZH",
    photo_bytes: bytes | None = None,
    photo_mime: str = "image/jpeg",
) -> dict:
    """将确认后的 Markdown 简历一键渲染为单栏矢量 PDF，并返回页数巡检结果。"""
    browser = _find_headless_browser()
    clean_md = clean_resume_md_for_export(full_md)
    output_pdf_path = Path(output_pdf_path).resolve()
    output_pdf_path.parent.mkdir(parents=True, exist_ok=True)

    def _print_once(compact_flag: bool) -> tuple[int, int]:
        html_s = render_resume_html(
            clean_md,
            candidate_name=candidate_name,
            contact_line=contact_line,
            subtitle_line=subtitle_line,
            lang=lang,
            photo_bytes=photo_bytes,
            photo_mime=photo_mime,
            compact=compact_flag,
        )
        with tempfile.TemporaryDirectory(dir=str(output_pdf_path.parent)) as tmp_dir:
            html_file = Path(tmp_dir) / "resume.html"
            profile_dir = Path(tmp_dir) / "chrome_profile"
            html_file.write_text(html_s, encoding="utf-8")
            cmd = [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--no-first-run",
                "--disable-extensions",
                "--disable-crash-reporter",
                "--disable-background-networking",
                "--no-pdf-header-footer",
                f"--user-data-dir={profile_dir}",
                f"--print-to-pdf={output_pdf_path}",
                html_file.as_uri(),
            ]
            last_exc = None
            for _attempt in range(2):
                try:
                    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=50)
                    if proc.returncode == 0 and output_pdf_path.exists():
                        last_exc = None
                        break
                    last_exc = RuntimeError(f"PDF 渲染失败 (code={proc.returncode}): {proc.stderr[:300]}")
                except subprocess.TimeoutExpired as te:
                    last_exc = te
            if last_exc is not None:
                raise last_exc
        rd = PdfReader(str(output_pdf_path))
        return len(rd.pages), sum(len(p.extract_text() or "") for p in rd.pages)

    page_count, extracted_chars = _print_once(compact_flag=False)
    # 若超出 1 页，自动触发一次紧凑排版重渲染，尽量锁死严格 1 页 A4
    if page_count > 1:
        page_count, extracted_chars = _print_once(compact_flag=True)

    return {
        "pdf_path": str(output_pdf_path),
        "page_count": page_count,
        "fits_one_page": page_count == 1,
        "ats_text_selectable": extracted_chars > 50,
        "extracted_chars": extracted_chars,
    }
