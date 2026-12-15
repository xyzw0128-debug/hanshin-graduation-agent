"""graduation_rules_source.txt → graduation_rules.pdf 변환. 발췌본을 고치면 다시 실행함.
실행: python data/make_rules_pdf.py   (프로젝트 폴더에서)
한 줄 = 한 문단. '1.1 조항명: 내용' 형식과 '제N장' 제목을 rag_tools.split_articles가 그대로 읽음.
"""
import html
import io
from pathlib import Path

import pymupdf

HERE = Path(__file__).resolve().parent
SRC = HERE / "graduation_rules_source.txt"
OUT = HERE / "graduation_rules.pdf"
FONT_DIR = Path("C:/Windows/Fonts")  # 맑은 고딕. 다른 OS는 한글 글꼴 경로로 바꿈

CSS = """
@font-face { font-family: kr; src: url(malgun.ttf); }
@font-face { font-family: kr; src: url(malgunbd.ttf); font-weight: bold; }
* { font-family: kr; font-size: 10pt; line-height: 1.45; }
h1 { font-size: 15pt; margin: 0 0 6pt 0; }
h2 { font-size: 12pt; margin: 12pt 0 4pt 0; }
p { margin: 0 0 5pt 0; text-align: justify; }
p.note { color: #555555; font-size: 9pt; }
"""


def to_html(lines):
    body = []
    for i, line in enumerate(lines):
        t = html.escape(line)
        if i == 0:
            body.append(f"<h1>{t}</h1>")
        elif i == 1:
            body.append(f'<p class="note">{t}</p>')
        elif line.startswith("제") and "장 " in line[:5]:
            body.append(f"<h2>{t}</h2>")
        else:
            body.append(f"<p>{t}</p>")
    return "\n".join(body)


def main():
    lines = [l.strip() for l in SRC.read_text(encoding="utf-8").splitlines() if l.strip()]
    story = pymupdf.Story(html=to_html(lines), user_css=CSS, archive=pymupdf.Archive(str(FONT_DIR)))
    buffer = io.BytesIO()
    writer = pymupdf.DocumentWriter(buffer)
    page = pymupdf.paper_rect("a4")
    box = page + (56, 56, -56, -56)
    more = True
    while more:
        dev = writer.begin_page(page)
        more, _ = story.place(box)
        story.draw(dev)
        writer.end_page()
    writer.close()
    doc = pymupdf.open("pdf", buffer.getvalue())
    doc.subset_fonts()  # 쓰인 글자만 남겨 파일 크기를 줄임
    doc.save(str(OUT), garbage=4, deflate=True)
    print(f"저장: {OUT.name} ({doc.page_count}쪽)")


if __name__ == "__main__":
    main()
