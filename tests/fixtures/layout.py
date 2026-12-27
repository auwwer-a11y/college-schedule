"""Generate isolated vector PDFs with real grid cells and embedded Cyrillic text."""

import pymupdf

FONT = pymupdf.Font("cjk")
COLUMNS = (28, 147, 177, 395, 485, 670, 725)


def pdf(*tables):
    with pymupdf.open() as document:
        for day, rows, group in tables:
            page = document.new_page(width=760, height=400)
            page.insert_font(fontname="Fixture", fontbuffer=FONT.buffer)
            # Rows are [pair, title, room, neighbour title, neighbour room].
            # None extends the cell above, and "" is a real empty cell.
            data = [[day, "", group, "", "461", ""]] + [["", *row] for row in rows]
            for r, values in enumerate(data):
                for c, value in enumerate(values):
                    if value is None:
                        continue
                    end = r + 1
                    while end < len(data) and data[end][c] is None:
                        end += 1
                    rect = (COLUMNS[c], 30 + 26 * r, COLUMNS[c + 1], 30 + 26 * end)
                    page.draw_rect(rect, width=0.5)
                    if value:
                        page.insert_text((rect[0] + 3, rect[1] + 13), value, fontname="Fixture", fontsize=9)
        document.subset_fonts()
        return document.tobytes(garbage=4, deflate=True)


def row(number, subject="", rooms=""):
    return [str(number) if number is not None else None, subject, rooms, "Соседняя группа", "999"]
